//! delta-watch 의 HTTP 조회 계층.
//!
//! 여러 소스를 동시에 조회하지만, tokio `Semaphore` 로 "실제로 동시에 나가는"
//! 요청 수를 제한한다. 어떤 소스가 실패해도 panic 을 던지지 않고 실패 결과를
//! 값으로 반환하기 때문에 전체 배치는 끝까지 진행된다.

use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result};
use tokio::sync::Semaphore;
use tokio::task::JoinSet;

use crate::config::SourceTarget;

/// 요청에 실어 보내는 User-Agent. 대상 서버가 어떤 클라이언트인지 바로 알 수 있게 적는다.
const USER_AGENT: &str = "delta-watch/0.1 (+local-change-detector)";

/// 소스 한 건의 조회 결과를 담는 구조체.
///
/// 성공 여부는 `is_success` 로만 판단하고, 실패라면 `error_message` 에
/// 화면에 그대로 보여줄 한국어 이유를 채운다.
#[derive(Debug, Clone)]
pub struct FetchResult {
    pub source: SourceTarget,
    pub status_code: Option<u16>,
    pub html_body: Option<String>,
    pub error_message: Option<String>,
    pub is_success: bool,
}

impl FetchResult {
    /// 2xx 응답과 본문을 정상적으로 받은 결과.
    fn success(source: SourceTarget, status_code: u16, html_body: String) -> Self {
        Self {
            source,
            status_code: Some(status_code),
            html_body: Some(html_body),
            error_message: None,
            is_success: true,
        }
    }

    /// 실패 결과. 배치를 중단시키지 않기 위해 panic 대신 값으로 만들어 반환한다.
    fn failure(source: SourceTarget, message: String) -> Self {
        Self {
            source,
            status_code: None,
            html_body: None,
            error_message: Some(message),
            is_success: false,
        }
    }
}

/// 조회에 쓸 `reqwest::Client` 를 만든다.
///
/// 타임아웃과 User-Agent 를 여기서 한 번에 고정해 두면 개별 요청 코드가 단순해지고,
/// 서버에도 우리 요청의 성격이 명확히 전달된다.
pub fn build_http_client(timeout_seconds: u64) -> Result<reqwest::Client> {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(timeout_seconds))
        .user_agent(USER_AGENT)
        .build()
        .context("reqwest 클라이언트를 만들 수 없습니다")
}

/// 소스의 표시 이름을 꺼낸다.
///
/// `SourceTarget` 의 필드 이름이 바뀌면 이 함수와 [`source_url`] 두 곳만 고치면 된다.
fn source_name(source: &SourceTarget) -> &str {
    &source.name
}

/// 조회할 URL 을 꺼낸다.
fn source_url(source: &SourceTarget) -> &str {
    &source.url
}

/// GET 요청 하나를 보내고 (상태 코드, 본문) 쌍을 돌려받는 헬퍼.
///
/// 실패 원인은 `anyhow::Error` 로 감싸서 올려보내므로, 호출부는 메시지 조립에만 집중한다.
async fn request_html(client: &reqwest::Client, url: &str) -> Result<(u16, String)> {
    let response = client
        .get(url)
        .send()
        .await
        .with_context(|| format!("요청 전송 실패: {url}"))?;

    let status_code = response.status().as_u16();
    if !response.status().is_success() {
        // 4xx/5xx 는 프로그램 오류가 아니라 "이 소스의 실패" 이므로 결과값으로 바꾼다.
        anyhow::bail!("HTTP 상태 코드 {status_code} (2xx 아님)");
    }

    let html_body = response.text().await.context("HTTP 본문 읽기 실패")?;
    if html_body.trim().is_empty() {
        anyhow::bail!("HTTP 본문이 비어 있음");
    }

    Ok((status_code, html_body))
}

/// 소스 하나로 GET 을 수행하고 `FetchResult` 를 만들어 반환한다.
///
/// 이 함수는 어떤 상황에서도 에러를 밖으로 던지지 않는다. 한 소스의 실패가
/// 다른 소스나 전체 배치로 전파되지 않게 하는 것이 목적이다.
async fn fetch_single_source(client: reqwest::Client, source: SourceTarget) -> FetchResult {
    // 실패 메시지에도 이름과 URL 이 남아 있어야 하므로 먼저 복사해 둔다.
    let name = source_name(&source).to_string();
    let url = source_url(&source).to_string();

    match request_html(&client, &url).await {
        Ok((status_code, html_body)) => FetchResult::success(source, status_code, html_body),
        Err(error) => FetchResult::failure(source, format!("{name} 조회 실패: {error:#}")),
    }
}

/// 소스 목록을 동시에 조회한다.
///
/// 동시 실행 수는 `Arc<Semaphore>` 로 제한한다. 세마포어는 정해진 개수의 "허가(permit)"
/// 를 가진 도어맨이라고 생각하면 쉽다. 태스크는 요청을 보내기 전에 `acquire()` 로
/// 허가를 하나 얻고, 얻은 허가(`_permit`)는 태스크가 끝날 때까지 들고 있는다.
/// 허가가 남아 있지 않으면 `acquire()` 에서 대기하므로, 네트워크로 나가는 요청은
///항상 `max_concurrency` 개 이하로 유지된다.
///
/// 반환 결과는 입력된 `sources` 순서를 그대로 유지한다.
pub async fn fetch_all_sources(
    sources: &[SourceTarget],
    max_concurrency: usize,
    timeout_seconds: u64,
) -> Result<Vec<FetchResult>> {
    let client = build_http_client(timeout_seconds).context("HTTP 클라이언트 초기화 실패")?;

    // 0 이 넘어오면 아무 요청도 못 보내므로 최소 1개로 보정한다.
    let permits = Arc::new(Semaphore::new(max_concurrency.max(1)));
    let mut tasks: JoinSet<(usize, FetchResult)> = JoinSet::new();

    for (index, source) in sources.iter().enumerate() {
        let client = client.clone();
        let permits = Arc::clone(&permits);
        let source = source.clone();

        tasks.spawn(async move {
            // 태스크 수가 아니라 "진행 중인 요청 수" 만 제한하는 지점이 바로 이 acquire() 이다.
            let _permit = match permits.acquire().await {
                Ok(permit) => permit,
                Err(error) => {
                    return (
                        index,
                        FetchResult::failure(source, format!("동시 실행 허가를 얻지 못함: {error}")),
                    );
                }
            };

            // _permit 는 스코프 끝까지 유지되며, 여기서 drop 되면 허가가 반납된다.
            let result = fetch_single_source(client, source).await;
            (index, result)
        });
    }

    // join_next() 는 끝난 태스크부터 돌려주므로 인덱스로 다시 정렬해 원본 순서를 복원한다.
    let mut ordered: Vec<(usize, FetchResult)> = Vec::with_capacity(sources.len());
    while let Some(joined) = tasks.join_next().await {
        match joined {
            Ok((index, result)) => ordered.push((index, result)),
            Err(error) => {
                // fetch_single_source 는 실패를 값으로 바꾸므로 정상 흐름에서는 도달하지 않는 방어 분기.
                let fallback_source = SourceTarget {
                    name: "unknown".to_string(),
                    url: String::new(),
                };
                ordered.push((
                    usize::MAX,
                    FetchResult::failure(fallback_source, format!("조회 작업 중단: {error}")),
                ));
            }
        }
    }

    ordered.sort_by_key(|(index, _)| *index);
    let results = ordered.into_iter().map(|(_, result)| result).collect();
    Ok(results)
}
