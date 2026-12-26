//! vram-router 프록시 통합 테스트
//!
//! 실제 소켓에 바인딩된 "목업 백엔드"와 "프록시 서버"를 함께 띄운 뒤,
//! 클라이언트(reqwest)가 프록시를 경유해 백엔드를 호출하는 전체 경로를 검증한다.
//!
//! 검증 항목
//!   1. GET /health 가 스케줄러 스냅샷(status / max_concurrent / active_requests / queued_*)을 반환하는지
//!   2. 비스트리밍 POST /v1/chat/completions 중계(응답 본문 그대로 전달)
//!   3. SSE 스트리밍(stream=true) 중계(content-type 및 [DONE] 청크 보존)
//!   4. 우선순위 큐: high 요청이 low 요청보다 먼저 백엔드 슬롯을 점유하는지
//!   5. 잘못된 JSON 본문 요청에 대한 400 Bad Request 응답
//!   6. 내부 파싱 유틸리티(우선순위 파싱 / 토큰 사용량 추출·병합) 단위 테스트

use std::net::SocketAddr;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::extract::State;
use axum::http::header;
use axum::http::{HeaderMap, HeaderValue, StatusCode};
use axum::response::Response;
use axum::routing::post;
use axum::{Json, Router};
// reqwest 는 Client 만 사용한다 (미사용 Response 별칭은 제거).
use reqwest::Client;
use serde_json::{json, Value};
use tokio::net::TcpListener;

use vram_router::config::RouterConfig;
// logging::* 안에 extract_token_usage_from_json_bytes / merge_token_usage_from_sse_text 가 있다.
use vram_router::logging::*;
// priority::* 안에 parse_priority_from_headers 가 있으며, 열거형 이름은 RequestPriority 다.
use vram_router::logging::TokenUsage;
use vram_router::priority::RequestPriority;
use vram_router::priority::*;
use vram_router::proxy::{build_router, AppState};

// ---------------------------------------------------------------------------
// 테스트 헬퍼
// ---------------------------------------------------------------------------

/// 임의 포트(127.0.0.1:0)에 목업 백엔드 서버를 띄우고 base URL을 반환한다.
///
/// OS가 할당한 임의 포트를 사용하므로 테스트 병렬 실행 시 포트 충돌이 없다.
async fn spawn_mock_backend(router: Router) -> String {
    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("목업 백엔드 포트 바인딩 실패");
    let addr: SocketAddr = listener
        .local_addr()
        .expect("목업 백엔드 로컬 주소 조회 실패");

    // 테스트가 종료될 때까지 백그라운드에서 서빙을 유지한다.
    tokio::spawn(async move {
        axum::serve(listener, router)
            .await
            .expect("목업 백엔드 서버 실행 중 오류");
    });

    format!("http://{}", addr)
}

/// 설정(RouterConfig) · HTTP 클라이언트 · 우선순위 스케줄러를 조합해
/// 프록시 서버를 임의 포트에 띄우고 base URL을 반환한다.
///
/// 주의: `AppState::new` 는 `Arc<PriorityScheduler>` 가 아니라
/// `PriorityScheduler` 를 직접 인자로 받는다.
async fn spawn_proxy(backend_url: String, max_concurrent: usize) -> String {
    let config = RouterConfig {
        listen_addr: "127.0.0.1:0".into(),
        backend_url,
        max_concurrent,
        request_timeout_secs: 30,
    };

    let client = Client::builder()
        .build()
        .expect("reqwest 클라이언트 생성 실패");

    // Arc 로 감싸지 않고 스케줄러 값을 그대로 전달한다.
    let scheduler = PriorityScheduler::new(max_concurrent);
    let state = AppState::new(config, client, scheduler);
    let app = build_router(state);

    let listener = TcpListener::bind("127.0.0.1:0")
        .await
        .expect("프록시 포트 바인딩 실패");
    let addr: SocketAddr = listener
        .local_addr()
        .expect("프록시 로컬 주소 조회 실패");

    tokio::spawn(async move {
        axum::serve(listener, app)
            .await
            .expect("프록시 서버 실행 중 오류");
    });

    format!("http://{}", addr)
}

/// 목업 백엔드용 공통 요청 본문 생성 헬퍼.
/// `tag` 필드는 우선순위 순서 검증 테스트에서 사용한다.
fn chat_body(tag: &str) -> Value {
    json!({
        "model": "mock-model",
        "messages": [
            { "role": "user", "content": tag }
        ],
        "tag": tag
    })
}

// ---------------------------------------------------------------------------
// 목업 백엔드 핸들러
// ---------------------------------------------------------------------------

/// 비스트리밍 chat/completions 응답을 고정 JSON으로 반환하는 핸들러.
async fn mock_chat_completion_handler() -> Json<Value> {
    Json(json!({
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "model": "mock-model",
        "choices": [
            {
                "index": 0,
                "message": { "role": "assistant", "content": "안녕하세요" },
                "finish_reason": "stop"
            }
        ],
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 8,
            "total_tokens": 20
        }
    }))
}

/// SSE 스트리밍 응답을 반환하는 핸들러.
///
/// 데이터 청크 2개(두 번째 청크에 usage 포함) + `data: [DONE]` 으로 구성한다.
async fn mock_sse_handler() -> Response {
    let first_chunk = "data: {\"choices\":[{\"delta\":{\"role\":\"assistant\",\"content\":\"안녕\"}}]}\n\n";
    let second_chunk = "data: {\"choices\":[{\"delta\":{\"content\":\"하세요\"}}],\"usage\":{\"prompt_tokens\":12,\"completion_tokens\":8,\"total_tokens\":20}}\n\n";
    let done_chunk = "data: [DONE]\n\n";

    // 전체 SSE 본문을 하나의 바디로 구성한다(프록시는 content-type 만 보고 중계한다).
    let sse_text = format!("{}{}{}", first_chunk, second_chunk, done_chunk);

    Response::builder()
        .status(StatusCode::OK)
        .header(header::CONTENT_TYPE, "text/event-stream; charset=utf-8")
        .body(axum::body::Body::from(sse_text))
        .expect("SSE 응답 생성 실패")
}

/// 우선순위 검증용 핸들러.
///
/// 요청 본문의 `tag` 를 읽어 완료 순서를 공유 벡터에 기록한다.
/// `tag == "blocker"` 이면 250ms, 그 외에는 30ms 처리시간을 모사한다.
async fn mock_ordered_handler(
    State(order): State<Arc<Mutex<Vec<String>>>>,
    Json(body): Json<Value>,
) -> Json<Value> {
    let tag = body
        .get("tag")
        .and_then(Value::as_str)
        .unwrap_or("unknown")
        .to_string();

    let delay_ms = if tag == "blocker" { 250 } else { 30 };
    tokio::time::sleep(Duration::from_millis(delay_ms)).await;

    // 처리가 끝난 순서를 기록한다.
    order
        .lock()
        .expect("완료 순서 기록 락이 포이즌 상태")
        .push(tag.clone());

    Json(json!({
        "id": "chatcmpl-mock",
        "object": "chat.completion",
        "model": "mock-model",
        "choices": [
            {
                "index": 0,
                "message": { "role": "assistant", "content": tag },
                "finish_reason": "stop"
            }
        ]
    }))
}

// ---------------------------------------------------------------------------
// 테스트 1: 헬스 엔드포인트
// ---------------------------------------------------------------------------

/// /health 가 200 과 함께 스케줄러 스냅샷(상태·최대 동시수·진행 중·대기열 길이)을
/// 올바른 값으로 노출하는지 검증한다. 아직 요청이 없으므로 모든 카운터는 0 이어야 한다.
#[tokio::test]
async fn test_health_endpoint_returns_scheduler_snapshot() {
    let backend = spawn_mock_backend(Router::new()).await;
    let proxy = spawn_proxy(backend, 3).await;

    let client = Client::new();
    let resp = client
        .get(format!("{}/health", proxy))
        .send()
        .await
        .expect("/health 요청 전송 실패");

    assert_eq!(resp.status(), StatusCode::OK, "/health 는 200 이어야 합니다");

    let body: Value = resp.json().await.expect("/health 응답 JSON 파싱 실패");

    assert_eq!(body.get("status").and_then(Value::as_str), Some("ok"));
    assert_eq!(
        body.get("max_concurrent").and_then(Value::as_u64),
        Some(3),
        "설정된 max_concurrent(3)이 스냅샷에 반영되어야 합니다"
    );
    assert_eq!(
        body.get("active_requests").and_then(Value::as_u64),
        Some(0),
        "요청이 없는 상태에서 진행 중 요청은 0 이어야 합니다"
    );
    assert_eq!(
        body.get("queued_high").and_then(Value::as_u64),
        Some(0),
        "high 대기열이 비어 있어야 합니다"
    );
    assert_eq!(
        body.get("queued_low").and_then(Value::as_u64),
        Some(0),
        "low 대기열이 비어 있어야 합니다"
    );
}

// ---------------------------------------------------------------------------
// 테스트 2: 비스트리밍 중계
// ---------------------------------------------------------------------------

/// X-Priority: high 헤더와 함께 보낸 일반 chat/completions 요청이
/// 백엔드까지 중계되고, 응답 본문(내용 + usage)이 그대로 클라이언트에 전달되는지 검증한다.
#[tokio::test]
async fn test_non_streaming_chat_completions_proxy() {
    let backend_router = Router::new().route(
        "/v1/chat/completions",
        post(mock_chat_completion_handler),
    );
    let backend = spawn_mock_backend(backend_router).await;
    let proxy = spawn_proxy(backend, 4).await;

    let client = Client::new();
    let resp = client
        .post(format!("{}/v1/chat/completions", proxy))
        .header("x-priority", "high")
        .json(&chat_body("non-streaming"))
        .send()
        .await
        .expect("비스트리밍 중계 요청 전송 실패");

    assert_eq!(resp.status(), StatusCode::OK, "프록시는 200 을 반환해야 합니다");

    let body: Value = resp.json().await.expect("응답 JSON 파싱 실패");

    // 백엔드가 만든 내용/usage 가 변조되지 않고 전달되었는지 확인
    assert_eq!(
        body.pointer("/choices/0/message/content")
            .and_then(Value::as_str),
        Some("안녕하세요")
    );
    assert_eq!(
        body.pointer("/usage/prompt_tokens").and_then(Value::as_i64),
        Some(12)
    );
    assert_eq!(
        body.pointer("/usage/completion_tokens").and_then(Value::as_i64),
        Some(8)
    );
    assert_eq!(
        body.pointer("/usage/total_tokens").and_then(Value::as_i64),
        Some(20)
    );
}

// ---------------------------------------------------------------------------
// 테스트 3: SSE 스트리밍 중계
// ---------------------------------------------------------------------------

/// stream=true 요청이 SSE 로 중계될 때
///   - content-type 이 text/event-stream 을 유지하는지
///   - 두 개의 데이터 청크와 `data: [DONE]` terminator 가 온전히 통과하는지 검증한다.
#[tokio::test]
async fn test_sse_streaming_chat_completions_proxy() {
    let backend_router = Router::new().route(
        "/v1/chat/completions",
        post(mock_sse_handler),
    );
    let backend = spawn_mock_backend(backend_router).await;
    let proxy = spawn_proxy(backend, 4).await;

    let client = Client::new();
    let resp = client
        .post(format!("{}/v1/chat/completions", proxy))
        .header("x-priority", "low")
        .json(&json!({
            "model": "mock-model",
            "messages": [
                { "role": "user", "content": "스트리밍 테스트" }
            ],
            "stream": true
        }))
        .send()
        .await
        .expect("스트리밍 중계 요청 전송 실패");

    assert_eq!(resp.status(), StatusCode::OK, "스트리밍 중계도 200 이어야 합니다");

    // content-type 검증: text/event-stream 이 보존되어야 한다.
    let content_type = resp
        .headers()
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .to_string();
    assert!(
        content_type.contains("text/event-stream"),
        "content-type 이 text/event-stream 이어야 합니다 (actual: {})",
        content_type
    );

    // 본문 검증: 두 청크의 내용과 [DONE] terminator 가 모두 포함되어야 한다.
    let body = resp.text().await.expect("스트리밍 본문 읽기 실패");
    assert!(body.contains("안녕"), "첫 번째 청크가 누락되었습니다: {}", body);
    assert!(
        body.contains("하세요"),
        "두 번째 청크가 누락되었습니다: {}",
        body
    );
    assert!(
        body.contains("[DONE]"),
        "data: [DONE] terminator 가 누락되었습니다: {}",
        body
    );
    assert!(
        body.contains("\"usage\""),
        "usage 를 담은 청크가 누락되었습니다: {}",
        body
    );
}

// ---------------------------------------------------------------------------
// 테스트 4: 우선순위 큐 동작
// ---------------------------------------------------------------------------

/// max_concurrent = 1 환경에서
///   1) blocker 요청이 유일한 슬롯을 250ms 점유
///   2) 그 사이 low-1 요청이 로우 대기열에 진입
///   3) 이어서 high-1 요청이 하이 대기열에 진입
/// 한 뒤, 슬롯이 해방되는 순간 high-1 이 low-1 보다 먼저 백엔드에 전달되는지 검증한다.
#[tokio::test]
async fn test_priority_queue_serves_high_before_low() {
    // 백엔드가 실제 처리를 끝낸 순서를 기록하는 공유 상태
    let order = Arc::new(Mutex::new(Vec::<String>::new()));

    let backend_router = Router::new()
        .route("/v1/chat/completions", post(mock_ordered_handler))
        .with_state(Arc::clone(&order));
    let backend = spawn_mock_backend(backend_router).await;

    // 동시 실행 슬롯을 1개로 제한해 큐 동작을 관찰 가능하게 만든다.
    let proxy = spawn_proxy(backend, 1).await;
    let url = format!("{}/v1/chat/completions", proxy);

    // 1단계: blocker 가 유일한 실행 슬롯을 250ms 동안 점유한다.
    let blocker_task = {
        let url = url.clone();
        let body = chat_body("blocker");
        tokio::spawn(async move {
            Client::new()
                .post(&url)
                .json(&body)
                .send()
                .await
                .expect("blocker 요청 전송 실패")
        })
    };

    // 2단계: blocker 가 백엔드 처리 중인 상태로 확정되도록 잠깐 기다린다.
    tokio::time::sleep(Duration::from_millis(40)).await;

    // 3단계: low 우선순위 요청을 전송 → 슬롯이 없으므로 로우 대기열에서 대기한다.
    let low_task = {
        let url = url.clone();
        let body = chat_body("low-1");
        tokio::spawn(async move {
            Client::new()
                .post(&url)
                .header("x-priority", "low")
                .json(&body)
                .send()
                .await
                .expect("low-1 요청 전송 실패")
        })
    };

    // 4단계: low-1 이 로우 대기열에 안정적으로 진입하도록 잠깐 기다린다.
    tokio::time::sleep(Duration::from_millis(20)).await;

    // 5단계: high 우선순위 요청을 전송 → 하이 대기열 선두가 된다.
    let high_task = {
        let url = url.clone();
        let body = chat_body("high-1");
        tokio::spawn(async move {
            Client::new()
                .post(&url)
                .header("x-priority", "high")
                .json(&body)
                .send()
                .await
                .expect("high-1 요청 전송 실패")
        })
    };

    // 6단계: 세 요청의 완료를 모두 대기한다.
    let blocker_resp = blocker_task.await.expect("blocker 태스크 패닉 실패");
    let high_resp = high_task.await.expect("high-1 태스크 패닉 실패");
    let low_resp = low_task.await.expect("low-1 태스크 패닉 실패");

    assert_eq!(blocker_resp.status(), StatusCode::OK);
    assert_eq!(high_resp.status(), StatusCode::OK);
    assert_eq!(low_resp.status(), StatusCode::OK);

    // 기록된 처리 순서에서 high-1 이 low-1 보다 먼저인지 확인한다.
    let recorded = order.lock().expect("완료 순서 기록 락이 포이즌 상태").clone();
    let high_index = recorded
        .iter()
        .position(|tag| tag == "high-1")
        .expect("high-1 처리 기록이 없습니다");
    let low_index = recorded
        .iter()
        .position(|tag| tag == "low-1")
        .expect("low-1 처리 기록이 없습니다");

    assert!(
        high_index < low_index,
        "high-1 이 low-1보다 먼저 처리되어야 합니다 (recorded: {:?})",
        recorded
    );
}

// ---------------------------------------------------------------------------
// 테스트 5: 잘못된 JSON 입력
// ---------------------------------------------------------------------------

/// 본문을 JSON 으로 파싱할 수 없는 요청("{not-json")은 백엔드로 전달되지 않고
/// 프록시에서 400 Bad Request 로 차단되는지 검증한다.
#[tokio::test]
async fn test_invalid_json_returns_bad_request() {
    let backend_router = Router::new().route(
        "/v1/chat/completions",
        post(mock_chat_completion_handler),
    );
    let backend = spawn_mock_backend(backend_router).await;
    let proxy = spawn_proxy(backend, 2).await;

    let client = Client::new();
    let resp = client
        .post(format!("{}/v1/chat/completions", proxy))
        .header(header::CONTENT_TYPE, "application/json")
        .body("{not-json")
        .send()
        .await
        .expect("잘못된 JSON 요청 전송 실패");

    assert_eq!(
        resp.status(),
        StatusCode::BAD_REQUEST,
        "잘못된 JSON 본문은 400 Bad Request 로 거부되어야 합니다"
    );
}

// ---------------------------------------------------------------------------
// 테스트 6: 내부 유틸리티 단위 테스트
// ---------------------------------------------------------------------------

/// X-Priority 헤더 파싱 규칙 검증
///   - "high" / "HIGH"(대문자) → RequestPriority::High
///   - "low" → RequestPriority::Low
///   - 헤더 없음 → 기본값 Low
///   - 알 수 없는 값 → 기본값 Low
#[test]
fn test_parse_priority_from_headers() {
    // 소문자 high
    let mut headers = HeaderMap::new();
    headers.insert("x-priority", HeaderValue::from_static("high"));
    assert!(
        matches!(parse_priority_from_headers(&headers), RequestPriority::High),
        "x-priority: high 는 High 로 파싱되어야 합니다"
    );

    // 대문자 HIGH (대소문자 무관)
    let mut headers = HeaderMap::new();
    headers.insert("x-priority", HeaderValue::from_static("HIGH"));
    assert!(
        matches!(parse_priority_from_headers(&headers), RequestPriority::High),
        "x-priority: HIGH 도 대소문자 무관하게 High 로 파싱되어야 합니다"
    );

    // low
    let mut headers = HeaderMap::new();
    headers.insert("x-priority", HeaderValue::from_static("low"));
    assert!(
        matches!(parse_priority_from_headers(&headers), RequestPriority::Low),
        "x-priority: low 는 Low 로 파싱되어야 합니다"
    );

    // 헤더가 아예 없는 경우 → 기본값 Low
    let empty = HeaderMap::new();
    assert!(
        matches!(parse_priority_from_headers(&empty), RequestPriority::Low),
        "X-Priority 헤더가 없으면 기본값 Low 입니다"
    );

    // 알 수 없는 값 → 기본값 Low
    let mut headers = HeaderMap::new();
    headers.insert("x-priority", HeaderValue::from_static("urgent"));
    assert!(
        matches!(parse_priority_from_headers(&headers), RequestPriority::Low),
        "알 수 없는 우선순위 값은 기본값 Low 로 취급되어야 합니다"
    );
}

/// OpenAI 스타일 비스트리밍 응답 바이트에서 usage 블록을 추출하는 함수 검증
///
/// 이 함수는 `Option` 이 아니라 `TokenUsage` 를 직접 반환하며,
/// 각 필드(prompt_tokens / completion_tokens / total_tokens)가 `Option<u64>` 이다.
///   - usage 가 있으면 각 토큰 카운트가 Some 값으로 추출된다
///   - usage 가 없으면 각 필드가 None 이다
///   - 잘못된 JSON 바이트는 panic 없이 기본값(모두 None)을 반환한다
#[test]
fn test_extract_token_usage_from_json_bytes() {
    let with_usage = json!({
        "id": "chatcmpl-mock",
        "choices": [
            { "index": 0, "message": { "role": "assistant", "content": "안녕하세요" } }
        ],
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 8,
            "total_tokens": 20
        }
    })
    .to_string();

    let usage = extract_token_usage_from_json_bytes(with_usage.as_bytes());
    assert_eq!(usage.prompt_tokens, Some(12));
    assert_eq!(usage.completion_tokens, Some(8));
    assert_eq!(usage.total_tokens, Some(20));

    // usage 필드가 없는 응답 → 각 카운트는 None
    let without_usage = json!({
        "id": "chatcmpl-mock",
        "choices": [
            { "index": 0, "message": { "role": "assistant", "content": "안녕하세요" } }
        ]
    })
    .to_string();

    let usage = extract_token_usage_from_json_bytes(without_usage.as_bytes());
    assert!(
        usage.prompt_tokens.is_none(),
        "usage 가 없는 응답의 prompt_tokens 는 None 이어야 합니다"
    );
    assert!(
        usage.completion_tokens.is_none(),
        "usage 가 없는 응답의 completion_tokens 는 None 이어야 합니다"
    );
    assert!(
        usage.total_tokens.is_none(),
        "usage 가 없는 응답의 total_tokens 는 None 이어야 합니다"
    );

    // 잘못된 JSON 바이트 → panic 없이 기본값 반환
    let usage = extract_token_usage_from_json_bytes(b"{not-json");
    assert!(
        usage.prompt_tokens.is_none()
            && usage.completion_tokens.is_none()
            && usage.total_tokens.is_none(),
        "잘못된 JSON 바이트는 모든 카운터가 None 인 기본값을 반환해야 합니다"
    );
}

/// SSE 텍스트에서 usage 를 병합 추출하는 함수 검증
///
/// 시그니처: `merge_token_usage_from_sse_text(&str, &mut TokenUsage) -> ()`
/// 즉 반환값이 없으므로, 기본 `TokenUsage` 를 만들어 `&mut` 로 넘긴 뒤
/// 병합 결과를 해당 값에서 확인한다.
///   - usage 가 없는 청크 → 병합 후에도 그대로(모두 None)
///   - usage 를 담은 청크 → 토큰 카운트가 채워짐
///   - `data: [DONE]` terminator 가 섞여 있어도 안전하게 동작
///   - 중간에 잘린(부분) 청크는 panic 없이 아무 동작도 하지 않음
#[test]
fn test_merge_token_usage_from_sse_text() {
    let chunk_without_usage = "data: {\"choices\":[{\"delta\":{\"role\":\"assistant\",\"content\":\"안녕\"}}]}\n\n";
    let chunk_with_usage = "data: {\"choices\":[{\"delta\":{\"content\":\"하세요\"}}],\"usage\":{\"prompt_tokens\":12,\"completion_tokens\":8,\"total_tokens\":20}}\n\n";
    let done = "data: [DONE]\n\n";

    // usage 가 없는 청크만 있으면 병합 후에도 값이 채워지지 않는다.
    let mut usage = TokenUsage::default();
    merge_token_usage_from_sse_text(chunk_without_usage, &mut usage);
    assert!(usage.prompt_tokens.is_none());
    assert!(usage.completion_tokens.is_none());
    assert!(usage.total_tokens.is_none());

    // usage 청크 단독 → 토큰 카운트가 채워진다.
    let mut usage = TokenUsage::default();
    merge_token_usage_from_sse_text(chunk_with_usage, &mut usage);
    assert_eq!(usage.prompt_tokens, Some(12));
    assert_eq!(usage.completion_tokens, Some(8));
    assert_eq!(usage.total_tokens, Some(20));

    // 여러 청크 + [DONE] terminator 가 섞인 실제 스트림 형태
    let full_stream = format!("{}{}{}", chunk_without_usage, chunk_with_usage, done);
    let mut usage = TokenUsage::default();
    merge_token_usage_from_sse_text(&full_stream, &mut usage);
    assert_eq!(usage.prompt_tokens, Some(12));
    assert_eq!(usage.total_tokens, Some(20));

    // [DONE] 만 있는 경우 → 병합할 usage 가 없으므로 그대로 유지된다.
    let mut usage = TokenUsage::default();
    merge_token_usage_from_sse_text(done, &mut usage);
    assert!(usage.prompt_tokens.is_none() && usage.total_tokens.is_none());

    // 중간에 잘린 부분 청크(Incomplete JSON)는 panic 없이 아무것도 병합하지 않는다.
    let mut usage = TokenUsage::default();
    merge_token_usage_from_sse_text("data: {\"choices\":[{\"del", &mut usage);
    assert!(
        usage.prompt_tokens.is_none()
            && usage.completion_tokens.is_none()
            && usage.total_tokens.is_none(),
        "잘린 부분 청크는 panic 없이 기본값을 유지해야 합니다"
    );
}