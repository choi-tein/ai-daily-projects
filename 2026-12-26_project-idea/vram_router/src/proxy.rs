//! vram-router 의 프록시 계층( proxy ).
//!
//! [이 파일이 하는 일]
//! 1. axum 라우터(`/health`, `/v1/chat/completions`)를 조립한다.
//! 2. 들어온 요청의 헤더에서 우선순위를 뽑아 `PriorityScheduler` 에 슬롯을 예약한다.
//!    (VRAM 이 한정된 환경에서 "낮은 우선순위 요청이 높은 우선순위 요청보다 오래
//!    백엔드를 점유하지 못하게" 하는 장치이며, 슬롯은 응답이 끝날 때까지 점유된다.)
//! 3. 백엔드 LLM 서버로 요청 본문을 그대로 전달하고, 응답을 스트리밍/버퍼 방식으로
//!    클라이언트에게 중계한다.
//! 4. 모든 요청에 대해 토큰 사용량·소요시간·상태코드를 로그로 남긴다.
//!    (프록시가 "보이지 않는"-black box 가 되지 않도록 관찰 가능성을 확보하는 것)

use axum::{
    body::Body,
    extract::State,
    http::{header, HeaderMap, HeaderValue, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use bytes::Bytes;
use futures_util::StreamExt;
use serde::Serialize;
use serde_json::Value;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc,
};
use std::time::Instant;
use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;

use crate::config::RouterConfig;
use crate::logging::{
    current_timestamp_epoch_ms, emit_request_log, extract_token_usage_from_json_bytes,
    merge_token_usage_from_sse_text, RequestLogEntry, TokenUsage,
};
use crate::metrics::{query_gpu_vram, GpuVramSnapshot, MetricsSnapshot, RouterMetrics};
use crate::priority::{
    parse_priority_from_headers, PriorityPermit, PriorityScheduler, RequestPriority,
    SchedulerSnapshot,
};

/// 스트리밍 중계에서 "백엔드 → 클라이언트" 사이 버퍼 채널의 용량.
///
/// 왜 필요한가?
/// - 백엔드(스트림 생성 측)와 클라이언트(스트림 소비 측)의 속도는 항상 다르다.
/// - 채널이 너무 작으면 백엔드가 자꾸 멈춰서 전체 지연이 늘고,
///   너무 크면 클라이언트가 느려도 메모리에 청크가 쌓인다.
/// - 32는 몇 청크 정도를 미리 받아두고 양쪽의 속도 차이를 흡수하는
///   무난한 값입니다. (LLM SSE 청크는 보통 수 KB 단위)
const STREAM_CHANNEL_CAPACITY: usize = 32;

/// 라우터 전역에서 공유되는 상태.
///
/// axum 은 요청마다 이 상태를 `Clone` 해서 핸들러에 넘겨주므로 `Clone` 이 필수다.
/// 그래서 안의 모든 필드도 클론 비용이 낮은 타입이어야 한다.
#[derive(Clone)]
pub struct AppState {
    /// 정적인 설정(백엔드 URL 등). 요청마다 바뀔 일이 없으므로 그대로 보관.
    pub config: RouterConfig,
    /// 재사용 HTTP 클라이언트.
    ///
    /// 왜 클라이언트를 매번 안 만드는가?
    /// - `reqwest::Client` 는 커널 풀(TLS 세션/연결 재사용)을 가지므로
    ///   요청마다 새로 만들면 핸드셰이크 비용이 매번 발생한다.
    pub http_client: reqwest::Client,
    /// 우선순위/동시성 제어기. 내부가 `Arc` 기반이라 클론해도 같은 스케줄러를 공유한다.
    pub scheduler: PriorityScheduler,
    /// 요청·토큰·지연 시간 누적 메트릭 집계기.
    pub metrics: RouterMetrics,
    /// 요청 순번. 로그에서 요청을 구분할 수 있게 `req-1`, `req-2` ... 를 만든다.
    /// `Arc<AtomicU64>` 인 이유는 핸들러가AppState 클론을 받기 때문에
    /// "카운터만" 여러 핸들러가 함께 증가시켜야 하기 때문이다.
    request_counter: Arc<AtomicU64>,
}

impl AppState {
    /// 서버 시작 시 한 번만 호출되어 라우터에 주입된다.
    pub fn new(
        config: RouterConfig,
        http_client: reqwest::Client,
        scheduler: PriorityScheduler,
    ) -> Self {
        Self {
            config,
            http_client,
            scheduler,
            metrics: RouterMetrics::new(),
            request_counter: Arc::new(AtomicU64::new(0)),
        }
    }

    /// 사람 읽기 좋은 요청 ID 를 발급한다.
    ///
    /// `fetch_add` 는 원자적으로 "더하고 이전 값을 반환" 하므로
    /// 동시에 여러 요청이 들어와도 번호가 겹치지 않는다.
    /// 정합성이 필요 없는 카운터이므로 `Relaxed` 로 충분하다(성능 이득).
    pub fn next_request_id(&self) -> String {
        format!("req-{}", self.request_counter.fetch_add(1, Ordering::Relaxed) + 1)
    }
}

/// `/health` 응답 본문.
///
/// `#[serde(flatten)]` 으로 스케줄러 스냅샷을 "같은 레벨" 에 펴서
/// `{"status":"ok","waiting":3,"active":1,...}` 같은 평탄한 JSON 을 만든다.
/// (모니터링 스크립트가 중첩 객체 없이 바로 파싱할 수 있도록 하기 위함)
#[derive(Serialize)]
struct HealthResponse {
    status: &'static str,
    #[serde(flatten)]
    scheduler: SchedulerSnapshot,
    gpu_vram: Option<GpuVramSnapshot>,
}

/// `/metrics` 응답 본문.
#[derive(Serialize)]
struct MetricsResponse {
    scheduler: SchedulerSnapshot,
    metrics: MetricsSnapshot,
    gpu_vram: Option<GpuVramSnapshot>,
}

/// 실제 라우트를 조립하는 진입점. `main.rs` 에서 이 함수의 결과를 serve 한다.
pub fn build_router(state: AppState) -> Router {
    Router::new()
        // 헬스체크: 프로세스가 살아있고 스케줄러가 응답할 수 있는지만 확인한다.
        .route("/health", get(handle_health))
        // 관측성 메트릭: 누적 요청/토큰/평균 지연 시간/GPU VRAM 상태를 JSON으로 반환한다.
        .route("/metrics", get(handle_metrics))
        // OpenAI 호환 chat completions 프록시. 경로를 그대로 둔다면
        // 클라이언트는 base URL 만 바꾸면 되고 코드 수정이 필요 없다.
        .route("/v1/chat/completions", post(handle_chat_completions))
        .with_state(state)
}

/// GET /health
async fn handle_health(State(state): State<AppState>) -> Json<HealthResponse> {
    // 큐 대기/실행 중 개수 같은 현재 상태를 함께 노출해
    // "왜 요청이 느려지지?" 를 운영 중 바로 확인할 수 있게 한다.
    Json(HealthResponse {
        status: "ok",
        scheduler: state.scheduler.snapshot(),
        gpu_vram: query_gpu_vram(),
    })
}

/// GET /metrics
async fn handle_metrics(State(state): State<AppState>) -> Json<MetricsResponse> {
    Json(MetricsResponse {
        scheduler: state.scheduler.snapshot(),
        metrics: state.metrics.snapshot(),
        gpu_vram: query_gpu_vram(),
    })
}

/// POST /v1/chat/completions
///
/// 헤더와 본문을 "원본 그대로" 받아서 백엔드에 전달하는 것이 핵심이다.
/// 본문을 `Bytes` 로 받는 이유: 토큰 계산 같은 부가 작업은 나중에 하려면
/// 원본 바이트를 한 번만 복사하면 되고, Forward 시 재직렬화할 필요가 없다.
async fn handle_chat_completions(
    State(state): State<AppState>,
    headers: HeaderMap,
    body_bytes: Bytes,
) -> Response {
    // (1) 추적용 ID 와 시작 시각. 이후의 모든 지연시간 로그는 여기서부터 계산한다.
    let request_id = state.next_request_id();
    let request_start = Instant::now();

    // (2) 헤더(X-Priority 등) 에서 우선순위를 결정한다.
    //     이 값은 "백엔드 슬롯을 얼마나 오래 점유할지" 에 대한 예약 등급이 된다.
    let priority = parse_priority_from_headers(&headers);

    // (3) 본문을 JSON 으로 먼저 검증한다.
    //     왜 여기서 파싱? - 잘못된 JSON 은 백엔드에 보내기 전에 400 으로 끝내는 편이
    //     백엔드 부기와 슬롯 점유 모두 아끼기 때문이다.
    let parsed_json: Value = match serde_json::from_slice::<Value>(&body_bytes) {
        Ok(json) => json,
        Err(error) => {
            let elapsed_ms = request_start.elapsed().as_millis();
            state.metrics.record_request(priority, false, elapsed_ms, None, None, None);
            // 실패한 요청도 로그에는 남겨야 "이상 요청 폭주"를 감지할 수 있다.
            emit_request_log(&RequestLogEntry {
                request_id,
                timestamp_epoch_ms: current_timestamp_epoch_ms(),
                is_streaming: false,
                priority,
                status_code: Some(StatusCode::BAD_REQUEST.as_u16()),
                elapsed_ms,
                prompt_tokens: None,
                completion_tokens: None,
                total_tokens: None,
                error: Some(format!("요청 본문 JSON 파싱 실패: {error}")),
            });
            return build_json_error_response(
                StatusCode::BAD_REQUEST,
                "요청 본문이 올바른 JSON 형식이 아닙니다.".to_string(),
            );
        }
    };

    // (4) 클라이언트가 스트리밍을 원했는지 확인한다.
    //     응답 처리 방식(청크 중계 vs 한 번에 모으기)이 이 플래그로 갈라진다.
    let is_streaming = parsed_json
        .get("stream")
        .and_then(|value| value.as_bool())
        .unwrap_or(false);

    // (5) 우선순위 슬롯을 "응답이 끝날 때까지" 점유한다.
    //     await 가 여기서 대기하므로, 백엔드가 바쁘면 낮은 우선순위 요청이 먼저 대기한다.
    let permit = state.scheduler.acquire(priority).await;

    // (6) 백엔드 요청 구성.
    //     - content-type: 본문을 그대로 전달하니 JSON 임을 명시적으로 알려준다.
    //     - authorization: 프록시는 토큰을 해석하지 않고 "통행" 만 하므로,
    //       백엔드가 인증을 처리할 수 있도록 그대로 넘겨준다.
    let backend_url = state.config.chat_completions_url();
    let mut request_builder = state
        .http_client
        .post(backend_url)
        .header("content-type", "application/json");

    if let Some(authorization) = headers.get("authorization").and_then(|value| value.to_str().ok())
    {
        request_builder = request_builder.header("authorization", authorization);
    }

    // (7) 전송. 연결 실패/타임아웃은 프록시 자신의 문제가 아니므로 502 로 분리해 알린다.
    let backend_response = match request_builder.body(body_bytes).send().await {
        Ok(response) => response,
        Err(error) => {
            let elapsed_ms = request_start.elapsed().as_millis();
            state.metrics.record_request(priority, false, elapsed_ms, None, None, None);
            // 이 시점에 `permit` 는 아직 살아 있지만, 여기서 함수를 반환하면서
            // 자동으로 Drop 되어 슬롯이 즉시 반납된다. (슬롯 누수 방지)
            emit_request_log(&RequestLogEntry {
                request_id,
                timestamp_epoch_ms: current_timestamp_epoch_ms(),
                is_streaming,
                priority,
                status_code: Some(StatusCode::BAD_GATEWAY.as_u16()),
                elapsed_ms,
                prompt_tokens: None,
                completion_tokens: None,
                total_tokens: None,
                error: Some(format!("백엔드 연결 실패: {error}")),
            });
            return build_json_error_response(
                StatusCode::BAD_GATEWAY,
                format!("백엔드 서버 연결에 실패했습니다: {error}"),
            );
        }
    };

    // (8)/(9) 스트리밍이었는데 백엔드가 정상 응답했다면 "청크 중계",
    //        그렇지 않다면(비스트리밍 요청 또는 백엔드 에러 응답) "한 번에 모아서 전달".
    //        에러 응답도 버퍼로 전달해야 클라이언트가 에러 본문을 읽을 수 있다.
    if is_streaming && backend_response.status().is_success() {
        forward_streaming_response(
            backend_response,
            request_id,
            priority,
            request_start,
            permit,
            state.metrics.clone(),
        )
    } else {
        forward_buffered_response(
            backend_response,
            request_id,
            priority,
            is_streaming,
            request_start,
            state.metrics.clone(),
        )
        .await
    }
}

/// SSE 스트리밍 응답을 청크 단위로 중계한다.
///
/// [왜 이 함수는 `async` 가 아닌가?]
/// - "본문을 만들어 반환" 하는 것만 담당하고, 실제 복사 작업은 `tokio::spawn` 한
///   백그라운드 태스크가 한다. 그래야 핸들러는 클라이언트에게 응답 헤더를
///   빨리 넘겨주고, 첫 토큰까지의 시간(TTFT) 이 짧아진다.
/// - 그래서 `permit`(슬롯) 과 `request_start` 를 태스크가 "소유" 한다.
///   즉 스트림이 완전히 끝날 때까지 슬롯을 점유하고, 마지막에 로그를 남긴다.
fn forward_streaming_response(
    backend_response: reqwest::Response,
    request_id: String,
    priority: RequestPriority,
    request_start: Instant,
    permit: PriorityPermit,
    metrics: RouterMetrics,
) -> Response {
    // 백엔드 상태코드를 그대로 클라이언트에 전달해야 한다(200 이어야 SSE 로 동작).
    let backend_status = backend_response.status();

    // 백그라운드 태스크 → 응답 본문 으로 흐르는 파이프.
    // 클라이언트가.disconnect 하면 이 채널의 Receiver 가 Drop 되어
    // 아래 태스크가 `send().await` 에서 에러를 감지할 수 있다(역압 + 종료 신호).
    let (sender, receiver) = mpsc::channel::<Result<Bytes, std::io::Error>>(STREAM_CHANNEL_CAPACITY);

    tokio::spawn(async move {
        // 토큰 사용량은 "마지막 청크" 에만 들어오는 경우가 많으므로 청크마다 누적한다.
        let mut token_usage = TokenUsage::default();
        // 아직 개행('\n')으로 끝나지 않은 "반쪽 라인" 보관용 버퍼.
        //
        // 왜 필요한가? - TCP 청크 경계는 SSE 라인 경계와 일치하지 않는다.
        // `{"usage":{...}}\n\n` 처럼 한 라인이 두 청크로 쪼개지면
        // 개별 청크만 보고 파싱하면 usage 를 놓친다. 그래서 "라인이 완성될 때까지" 모았다가 파싱한다.
        let mut partial_line: String = String::new();
        let mut failure: Option<String> = None;
        let mut byte_stream = backend_response.bytes_stream();

        loop {
            match byte_stream.next().await {
                Some(Ok(chunk)) => {
                    // (a) 라인 단위 누적 파싱 (토큰 계산용).
                    //     여기 토큰 집계는 보조 작업이므로 UTF-8 손실이 있어도 로그 품질에는 영향이 없습니다.
                    partial_line.push_str(&String::from_utf8_lossy(&chunk));
                    while let Some(newline_index) = partial_line.find('\n') {
                        let complete_line: String = partial_line[..newline_index].to_string();
                        // 완성된 라인(개행 포함) 을 버퍼에서 제거한다.
                        partial_line.drain(..=newline_index);
                        merge_token_usage_from_sse_text(&complete_line, &mut token_usage);
                    }

                    // (b) 클라이언트로 "원본 바이트" 를 그대로 중계(재직렬화 없음 = 지연 0 에 가까움).
                    if sender.send(Ok(chunk)).await.is_err() {
                        // Receiver 가 사라졌다 = 클라이언트가 연결을 끊었다.
                        // 백엔드에는 더 읽을 이유가 없으므로 루프를 끝낸다.
                        failure = Some("클라이언트가 연결을 끊어 스트리밍 중계를 중단했습니다".to_string());
                        break;
                    }
                }
                Some(Err(stream_error)) => {
                    // 백엔드 읽기 실패: 클라이언트에게도 에러로 전달한 뒤 종료한다.
                    let message = format!("백엔드 스트림 읽기 실패: {stream_error}");
                    failure = Some(message.clone());
                    let _ = sender
                        .send(Err(std::io::Error::new(
                            std::io::ErrorKind::Other,
                            message,
                        )))
                        .await;
                    break;
                }
                // 백엔드가 정상적으로 스트림을 닫았다.
                None => break,
            }
        }

        // 마지막 라인은 개행 없이 끝나는 경우가 있어 한 번 더 확인한다.
        if !partial_line.trim().is_empty() {
            merge_token_usage_from_sse_text(&partial_line, &mut token_usage);
        }

        // 스트림이 완전히 끝난 시점에 로그와 메트릭을 남긴다.
        // (슬롯 점유시간 == 클라이언트가 데이터를 다 받은 시간이어야 정확하기 때문)
        let elapsed_ms = request_start.elapsed().as_millis();
        metrics.record_request(
            priority,
            failure.is_none() && backend_status.is_success(),
            elapsed_ms,
            token_usage.prompt_tokens,
            token_usage.completion_tokens,
            token_usage.total_tokens,
        );
        emit_request_log(&RequestLogEntry {
            request_id,
            timestamp_epoch_ms: current_timestamp_epoch_ms(),
            is_streaming: true,
            priority,
            status_code: Some(backend_status.as_u16()),
            elapsed_ms,
            prompt_tokens: token_usage.prompt_tokens,
            completion_tokens: token_usage.completion_tokens,
            total_tokens: token_usage.total_tokens,
            error: failure,
        });

        // 여기서 Drop 되어 스케줄러 슬롯이 반납된다.
        // (명시적으로 써둔 것은 "슬롯은 이 태스크가 죽을 때까지 점유된다" 를 코드로 보여주기 위함)
        drop(permit);
    });

    // 응답 헤더를 먼저 클라이언트에 보낸다.
    // - text/event-stream : SSE 클라이언트가 스트림으로 해석하기 필요한 타입
    // - no-cache          : 중간 프록시/캐시가 SSE를 버퍼링하지 못하게 하는 설정
    Response::builder()
        .status(
            StatusCode::from_u16(backend_status.as_u16()).unwrap_or(StatusCode::OK),
        )
        .header(header::CONTENT_TYPE, "text/event-stream")
        .header(header::CACHE_CONTROL, "no-cache")
        .body(Body::from_stream(ReceiverStream::new(receiver)))
        .unwrap_or_else(|error| {
            (
                StatusCode::INTERNAL_SERVER_ERROR,
                format!("프록시 응답 생성 실패: {error}"),
            )
                .into_response()
        })
}

/// 논스트리밍 응답(또는 백엔드 에러 응답) 을 한 번에 모아서 전달한다.
///
/// 본문을 전부 모아야 하는 이유:
/// - JSON 본문에서 `usage`(토큰 사용량) 를 추출해 로그로 남겨야 하기 때문.
/// - 에러 응답도 그대로 전달해야 클라이언트가 에러 메시지를 읽을 수 있기 때문.
async fn forward_buffered_response(
    backend_response: reqwest::Response,
    request_id: String,
    priority: RequestPriority,
    is_streaming: bool,
    request_start: Instant,
    metrics: RouterMetrics,
) -> Response {
    let backend_status = backend_response.status();

    // content-type 은 백엔드 값을 보존한다(에러가 text/plain 이면 그대로 전달 등).
    let backend_content_type = backend_response
        .headers()
        .get("content-type")
        .and_then(|value| value.to_str().ok())
        .map(str::to_owned);

    let body_bytes = match backend_response.bytes().await {
        Ok(bytes) => bytes,
        Err(error) => {
            let elapsed_ms = request_start.elapsed().as_millis();
            metrics.record_request(priority, false, elapsed_ms, None, None, None);
            emit_request_log(&RequestLogEntry {
                request_id,
                timestamp_epoch_ms: current_timestamp_epoch_ms(),
                is_streaming,
                priority,
                status_code: Some(StatusCode::BAD_GATEWAY.as_u16()),
                elapsed_ms,
                prompt_tokens: None,
                completion_tokens: None,
                total_tokens: None,
                error: Some(format!("백엔드 응답 본문 읽기 실패: {error}")),
            });
            return build_json_error_response(
                StatusCode::BAD_GATEWAY,
                format!("백엔드 응답을 읽지 못했습니다: {error}"),
            );
        }
    };

    // 본문이 JSON 이라면 usage 를 뽑고, 아니라면 0 으로 남는다(로그 포맷은 항상 동일하게).
    let token_usage = extract_token_usage_from_json_bytes(&body_bytes);

    let elapsed_ms = request_start.elapsed().as_millis();
    metrics.record_request(
        priority,
        backend_status.is_success(),
        elapsed_ms,
        token_usage.prompt_tokens,
        token_usage.completion_tokens,
        token_usage.total_tokens,
    );
    emit_request_log(&RequestLogEntry {
        request_id,
        timestamp_epoch_ms: current_timestamp_epoch_ms(),
        is_streaming,
        priority,
        status_code: Some(backend_status.as_u16()),
        elapsed_ms,
        prompt_tokens: token_usage.prompt_tokens,
        completion_tokens: token_usage.completion_tokens,
        total_tokens: token_usage.total_tokens,
        // 성공이 아닌 응답은 "에러" 로 표시해야 로그만 보고도 실패율을 세올 수 있다.
        error: if backend_status.is_success() {
            None
        } else {
            Some("백엔드가 성공하지 않은 상태코드로 응답했습니다".to_string())
        },
    });

    // 이 함수를 반환하는 순간 `permit` 도 Drop 되어 슬롯이 반납된다.

    let header_value = backend_content_type
        .as_deref()
        .and_then(|raw| HeaderValue::from_str(raw).ok())
        .unwrap_or_else(|| HeaderValue::from_static("application/json"));

    Response::builder()
        .status(
            StatusCode::from_u16(backend_status.as_u16()).unwrap_or(StatusCode::BAD_GATEWAY),
        )
        .header(header::CONTENT_TYPE, header_value)
        .body(Body::from(body_bytes))
        .unwrap_or_else(|error| {
            (
                StatusCode::INTERNAL_SERVER_ERROR,
                format!("프록시 응답 생성 실패: {error}"),
            )
                .into_response()
        })
}

/// {"error": "..."} 형태의 JSON 에러 응답을 만드는 공통 헬퍼.
///
/// 왜 헬퍼로 분리? - 프록시가 내는 모든 실패 응답의 형식을 한 곳에서 통일해서,
/// 클라이언트가 에러를 항상 같은 방식으로 파싱할 수 있게 하기 위함이다.
fn build_json_error_response(status: StatusCode, message: String) -> Response {
    let payload = serde_json::json!({ "error": message });

    Response::builder()
        .status(status)
        .header(
            header::CONTENT_TYPE,
            HeaderValue::from_static("application/json; charset=utf-8"),
        )
        .body(Body::from(payload.to_string()))
        .unwrap_or_else(|error| {
            (
                StatusCode::INTERNAL_SERVER_ERROR,
                format!("프록시 에러 응답 생성 실패: {error}"),
            )
                .into_response()
        })
}