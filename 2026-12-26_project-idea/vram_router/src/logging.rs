//! vram_router의 요청 로깅 관련 유틸리티 모듈.
//!
//! 이 모듈은 LLM 게이트웨이 요청 1건을 기록하기 위한 자료구조와,
//! 응답 본문(JSON 바이트 / SSE 텍스트)에서 토큰 사용량을 추출하는 헬퍼,
//! 그리고 최종 로그를 한 줄 JSON으로 출력하는 함수를 제공합니다.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::io::Write;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::priority::RequestPriority;

/// 응답에서 추출한 토큰 사용량.
///
/// 스트리밍 응답의 경우 앞쪽 청크에는 값이 없을 수 있으므로
/// 모든 필드를 [`Option`]으로 두고, 청크가 progresively 채워지도록 설계했습니다.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct TokenUsage {
    /// 프롬프트(입력) 토큰 수.
    #[serde(default)]
    pub prompt_tokens: Option<u64>,

    /// 생성(출력) 토큰 수.
    #[serde(default)]
    pub completion_tokens: Option<u64>,

    /// 전체 토큰 수(프롬프트 + 생성).
    #[serde(default)]
    pub total_tokens: Option<u64>,
}

impl TokenUsage {
    /// 세 필드 모두 값이 없는(비어 있는) 상태인지 판별합니다.
    fn is_empty(&self) -> bool {
        self.prompt_tokens.is_none()
            && self.completion_tokens.is_none()
            && self.total_tokens.is_none()
    }

    /// `source`에 있는 값으로 `self`의 빈 필드(None)만 채웁니다.
    ///
    /// 이미 값이 존재하는 필드는 덮어쓰지 않아, 초기 청크의 값이
    /// 이후 청크의 누적 값에 의해 덮어써지지 않도록 합니다.
    fn merge_from(&mut self, source: &TokenUsage) {
        if self.prompt_tokens.is_none() {
            self.prompt_tokens = source.prompt_tokens;
        }
        if self.completion_tokens.is_none() {
            self.completion_tokens = source.completion_tokens;
        }
        if self.total_tokens.is_none() {
            self.total_tokens = source.total_tokens;
        }
    }
}

/// 요청 1건에 대한 로깅 엔트리.
///
/// 게이트웨이 처리가 끝난 요청마다 1건 생성되어 JSON 한 줄로 출력됩니다.
#[derive(Debug, Clone, Serialize)]
pub struct RequestLogEntry {
    /// 요청을 식별하는 고유 ID.
    pub request_id: String,

    /// 요청 시작(또는 기록) 시각 - UNIX 에폭 기준 밀리초.
    pub timestamp_epoch_ms: u128,

    /// 요청의 우선순위(요정/보통/elay 등 라우팅 기준).
    pub priority: RequestPriority,

    /// 스트리밍(SSE) 응답 여부.
    pub is_streaming: bool,

    /// 최종 HTTP 상태 코드. 응답을 못 받으면 [`None`].
    pub status_code: Option<u16>,

    /// 처리에 소요된 시간 - 밀리초 단위.
    pub elapsed_ms: u128,

    /// 프롬프트(입력) 토큰 수. 알 수 없으면 [`None`].
    pub prompt_tokens: Option<u64>,

    /// 생성(출력) 토큰 수. 알 수 없으면 [`None`].
    pub completion_tokens: Option<u64>,

    /// 전체 토큰 수. 알 수 없으면 [`None`].
    pub total_tokens: Option<u64>,

    /// 실패 시 기록되는 오류 메시지. 성공 시 [`None`].
    pub error: Option<String>,
}

/// 현재 시각을 UNIX 에폭 기준 밀리초 단위로 반환합니다.
///
/// 시스템 시계 오류(에폭 이전 시각)로 [`std::time::SystemTime::duration_since`]가
/// 실패하더라도 panic하지 않도록 `0`을 반환합니다.
pub fn current_timestamp_epoch_ms() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_millis())
        .unwrap_or(0)
}

/// `Value::Number` 혹은 문자열 형태의 값에서 `u64`를 시도해 추출합니다.
///
/// 일부 업스트림 프로바이더는 토큰 수를 문자열로 반환하므로 оба 형태를 허용합니다.
fn value_as_u64(value: &Value) -> Option<u64> {
    match value {
        Value::Number(number) => number.as_u64(),
        Value::String(text) => text.trim().parse::<u64>().ok(),
        _ => None,
    }
}

/// JSON 객체에서 주어진 키 후보들 중 첫 번째로 해석 가능한 정수를 반환합니다.
fn first_u64(object: &serde_json::Map<String, Value>, keys: &[&str]) -> Option<u64> {
    keys.iter().filter_map(|key| object.get(*key)).find_map(value_as_u64)
}

/// JSON 객체에서 토큰 사용량 필드를 해석해 `target`의 빈 필드만 채웁니다.
fn apply_usage_object(object: &serde_json::Map<String, Value>, target: &mut TokenUsage) {
    if target.prompt_tokens.is_none() {
        target.prompt_tokens = first_u64(
            object,
            &[
                "prompt_tokens",
                "input_tokens",
                "prompt_token_count",
                "prompt_eval_count",
                "input",
            ],
        );
    }

    if target.completion_tokens.is_none() {
        target.completion_tokens = first_u64(
            object,
            &[
                "completion_tokens",
                "output_tokens",
                "completion_token_count",
                "eval_count",
                "output",
            ],
        );
    }

    if target.total_tokens.is_none() {
        target.total_tokens = first_u64(object, &["total_tokens", "total_token_count", "tokens"]);
    }
}

/// 응답 본문(JSON 바이트)에서 토큰 사용량을 추출합니다.
///
/// 아래 두 형태를 모두 지원합니다.
/// 1. 표준(OpenAI 호환) 형태: `{"usage": {"prompt_tokens": .., ...}}`
/// 2. 평탄화된 형태: `{"prompt_tokens": .., "completion_tokens": .., ...}`
///
/// 파싱에 실패하거나 사용량 정보가 없으면 기본값(`TokenUsage::default()`)을 반환하며,
/// 절대 panic하지 않습니다.
pub fn extract_token_usage_from_json_bytes(body_bytes: &[u8]) -> TokenUsage {
    let mut usage = TokenUsage::default();

    let parsed: Value = match serde_json::from_slice(body_bytes) {
        Ok(value) => value,
        Err(_) => return usage,
    };

    // 1) 표준 중첩 형태를 우선 시도합니다.
    if let Some(Value::Object(usage_object)) = parsed.get("usage") {
        apply_usage_object(usage_object, &mut usage);
    }

    // 2) 중첩 형태에서 찾지 못했다면 최상위 객체를 직접 확인합니다.
    if usage.is_empty() {
        if let Value::Object(root_object) = &parsed {
            apply_usage_object(root_object, &mut usage);
        }
    }

    usage
}

/// SSE(Server-Sent Events) 응답 텍스트에서 토큰 사용량을 추출해 병합합니다.
///
/// `data: {...}` 형태의 각 라인을 파싱하며, `data: [DONE]`이나
/// JSON이 아닌 라인은 무시합니다. 이미 [`TokenUsage`]에 채워진 값은
/// 덮어쓰지 않고 채워지지 않은 필드만 채웁니다.
pub fn merge_token_usage_from_sse_text(sse_text: &str, current_usage: &mut TokenUsage) {
    for raw_line in sse_text.lines() {
        let line = raw_line.trim_end_matches('\r');
        let trimmed = line.trim_start();

        // data 필드가 아닌 라인(예: `event:`, `id:`, `:` 하트비트)은 건너뜁니다.
        let payload = match trimmed.strip_prefix("data:") {
            Some(rest) => rest.trim_start(),
            None => continue,
        };

        if payload.is_empty() || payload.eq_ignore_ascii_case("[done]") {
            continue;
        }

        let parsed: Value = match serde_json::from_str(payload) {
            Ok(value) => value,
            Err(_) => continue,
        };

        // 청크 안의 `usage` 객체를 우선 처리합니다.
        if let Some(Value::Object(usage_object)) = parsed.get("usage") {
            apply_usage_object(usage_object, current_usage);
        }

        // `usage`가 없는 청크도 최상위 필드를 확인합니다.
        if let Value::Object(root_object) = &parsed {
            apply_usage_object(root_object, current_usage);
        }
    }
}

/// 요청 로그 엔트리를 한 줄 JSON으로 stdout에 출력합니다.
///
/// 로그 수집기(파일 기반 로그 수집기 등)가 파싱하기 쉽도록
/// 엔트리 하나당 한 줄(`\n` 종료)로 기록하고 버퍼를 플러시합니다.
/// 직렬화에 실패하면 stderr에 경고만 남기고 정상 종료합니다.
pub fn emit_request_log(entry: &RequestLogEntry) {
    match serde_json::to_string(entry) {
        Ok(line) => {
            let stdout = std::io::stdout();
            let mut handle = stdout.lock();

            if writeln!(handle, "{}", line).is_err() {
                eprintln!("[logging] stdout 기록 실패: request_id={}", entry.request_id);
                return;
            }

            let _ = handle.flush();
        }
        Err(err) => {
            eprintln!(
                "[logging] 로그 직렬화 실패: request_id={} error={}",
                entry.request_id, err
            );
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 표준 OpenAI 호환 형태의 usage 객체를 올바르게 추출하는지 검증합니다.
    #[test]
    fn extracts_usage_from_openai_style_body() {
        let body = br#"{"id":"x","usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}"#;
        let usage = extract_token_usage_from_json_bytes(body);

        assert_eq!(usage.prompt_tokens, Some(10));
        assert_eq!(usage.completion_tokens, Some(5));
        assert_eq!(usage.total_tokens, Some(15));
    }

    /// 잘못된 JSON은 빈 [`TokenUsage`]를 반환하고 panic하지 않는지 검증합니다.
    #[test]
    fn returns_default_for_invalid_json() {
        let usage = extract_token_usage_from_json_bytes(b"not-json");
        assert!(usage.is_empty());
    }

    /// SSE 텍스트에서 token 사용량을 병합할 때 기존 값을 보존하는지 검증합니다.
    #[test]
    fn merges_sse_usage_without_overwriting() {
        let sse = "data: {\"choices\":[{\"delta\":{\"content\":\"ok\"}}]}\n\
                   data: {\"usage\":{\"prompt_tokens\":7,\"completion_tokens\":3,\"total_tokens\":10}}\n\
                   data: [DONE]\n";

        let mut usage = TokenUsage {
            prompt_tokens: Some(7),
            ..TokenUsage::default()
        };

        merge_token_usage_from_sse_text(sse, &mut usage);

        assert_eq!(usage.prompt_tokens, Some(7));
        assert_eq!(usage.completion_tokens, Some(3));
        assert_eq!(usage.total_tokens, Some(10));
    }

    /// 타임스탬프가 합리적인 범위(2021년 이후)인지 검증합니다.
    #[test]
    fn timestamp_is_reasonable() {
        assert!(current_timestamp_epoch_ms() > 1_600_000_000_000);
    }
}