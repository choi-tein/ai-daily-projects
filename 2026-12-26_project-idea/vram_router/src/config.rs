//! vram-router 의 "실행에 필요한 값"을 모아 관리하는 모듈입니다.
//!
//! 이 프록시는 클라이언트가 보내는 HTTP 요청을 받아서, 실제로 모델을 메모리에 올려두고
//! serving 중인 백엔드(예: vLLM, llama.cpp 서버)로 그대로 전달해 줍니다.
//! 즉 이 프로그램 자체가 모델을 돌리는 것은 아니고 "길안내자"에 가깝습니다.
//!
//! 그래서 이 모듈이 다루는 정보는 다음 네 가지뿐입니다.
//!   1. 클라이언트가 접속할 주소 (listen_addr)
//!   2. 요청을 전달할 백엔드 주소 (backend_url)
//!   3. 동시에 백엔드로 보낼 수 있는 요청 개수 (max_concurrent)
//!   4. 백엔드가 답줄 때까지 기다릴 최대 시간 (request_timeout_secs)
//!
//! 값은 환경 변수로 받되, 환경 변수가 없으면 [`DEFAULT_...`] 상수를 씁니다.
//! "설정을 안 해도 그냥 동작한다"가 이 프로젝트의 기본 태도이기 때문입니다.
//! 환경 변수는 여러 대역(개발용/실사용)에서 값이 조금씩 다를 수 있어서,
//! 코드를 고치지 않고 Also 실행 окру만으로 조정할 수 있도록 하는 것이 핵심 이유입니다.

use std::env;

/// 클라이언트가 프록시에 접속할 기본 주소입니다.
///
/// 로컬 프록시이므로 외부에서 임의로 접속하지 못하도록 루프백 주소만 기본값으로 둡니다.
/// (GPU가 있는 머신에서만 접속 가능한 용도라면 `0.0.0.0:8080`으로 덮어쓰면 됩니다.)
pub const DEFAULT_LISTEN_ADDR: &str = "127.0.0.1:8080";

/// 요청을 전달할 백엔드 서버의 기본 주소입니다.
///
/// vLLM / llama.cpp 같은 서버의 기본 포트인 8000을 가정합니다.
pub const DEFAULT_BACKEND_URL: &str = "http://127.0.0.1:8000";

/// 백엔드로 동시에 보낼 수 있는 요청 개수의 기본값입니다.
///
/// GPU 한 장에서 모델을 돌릴 때는 요청을 많이 보낸다고 빨라지는 게 아니라
/// 오히려 메모리만 잡아먹습니다. 그래서 보수적인 2를 기본값으로 둡니다.
pub const DEFAULT_MAX_CONCURRENT: usize = 2;

/// 백엔드 응답을 기다리는 기본 시간(초)입니다.
///
/// 큰 모델을 첫 요청으로 로드할 때는 수십 초가 걸릴 수 있어서,
/// 웹 서버처럼 30초짜리 짧은 기본값을 쓰면 중간에 잘려 나갑니다.
pub const DEFAULT_REQUEST_TIMEOUT_SECS: u64 = 300;

/// 프록시 전체에서 공유하는 설정 한 묶음입니다.
///
/// 실행 중에 바꿀 일이 거의 없으므로, 한 번 만들어서 각 요청 처리부에 복사해서 넘깁니다.
/// `Clone`을 파생시킨 이유는 "요청을 처리하는 worker 마다 자기 사본을 갖게" 하려는 의도입니다.
#[derive(Debug, Clone)]
pub struct RouterConfig {
    /// 클라이언트가 접속할 주소. 예: "127.0.0.1:8080"
    pub listen_addr: String,

    /// 전달할 백엔드 주소. 끝 슬래시는 없는 형태로 정규화해서 저장합니다.
    pub backend_url: String,

    /// 백엔드로 동시에 보낼 요청 개수. 0보다 커야 의미가 있습니다.
    pub max_concurrent: usize,

    /// 백엔드 응답 대기 최대 시간(초).
    pub request_timeout_secs: u64,
}

impl RouterConfig {
    /// 클라이언트가 요청하는 OpenAI 호환 엔드포인트의 실제 백엔드 주소를 만들어 줍니다.
    ///
    /// 백엔드 주소를 사람이 입력할 때 "http://127.0.0.1:8000/"처럼
    /// 끝에 슬래시를 붙이는 습관이 매우 흔합니다. 여기서 슬래시를 제거하고 이어 붙이면
    /// "//v1/chat/completions" 같은 잘못된 경로가 만들어지는 사고를 막을 수 있습니다.
    /// (load 시점에도 이미 정리하지만, 손으로 지어 만든 config 에 대해서도 안전하도록
    ///  여기서 한 번 더 정리하는 것을 의도적으로 중복이라고 봅니다.)
    pub fn chat_completions_url(&self) -> String {
        // trim_end_matches('/')는 끝의 슬래시를 전부 제거합니다.
        // "http://host//" 처럼 두 번 붙인 경우도 한 번에 정리됩니다.
        let backend_url_without_trailing_slash = self.backend_url.trim_end_matches('/');

        format!("{backend_url_without_trailing_slash}/v1/chat/completions")
    }
}

/// 환경 변수를 읽되, "설정을 안 한 것"과 "빈 값을 준 것"을 같은 취급합니다.
///
/// 셸에서 `VRAM_ROUTER_BACKEND_URL=` 처럼 이름만 만들어 두면 값이 빈 문자열이 됩니다.
/// 이걸 기본값 대신 빈 주소로 쓰면 프록시가 절대 동작하지 않으므로,
/// 문자열 앞뒤 공백을 잘라내고 비어 있으면 `None`으로 돌려줘서 기본값을 쓰게 만듭니다.
fn read_optional_env(env_var_name: &str) -> Option<String> {
    let raw_value = match env::var(env_var_name) {
        Ok(value_from_environment) => value_from_environment,
        // 환경 변수가 아예 없으면 정상적인 상황이라 기본값으로 진행합니다.
        Err(_) => return None,
    };

    let trimmed_value = raw_value.trim();
    if trimmed_value.is_empty() {
        None
    } else {
        Some(trimmed_value.to_string())
    }
}

/// 환경 변수에서 "1 이상의 정수"를 읽습니다.
///
/// 실패하면 영어 파싱 에러가 아니라 "무엇을 어떻게 고쳐야 하는지"를 한국어로 알려줍니다.
/// 이 프로그램은 GPU가 있는 서버를 처음 다루는 사용자도 켜는 것을 목표로 하므로,
/// 에러 메시지가 가이드 역할을 해야 합니다.
fn read_positive_usize(env_var_name: &str) -> Result<usize, String> {
    let raw_value = match read_optional_env(env_var_name) {
        Some(value) => value,
        None => return Ok(DEFAULT_MAX_CONCURRENT),
    };

    match raw_value.parse::<usize>() {
        Ok(parsed_value) if parsed_value >= 1 => Ok(parsed_value),
        Ok(parsed_value) => Err(format!(
            "{env_var_name} 값은 1 이상이어야 합니다. (현재 입력값: {parsed_value})\n\
             동시에 0개를 처리하도록 두면 어떤 요청도 백엔드로 전달되지 않습니다.\n\
             예: export {env_var_name}=2"
        )),
        Err(_) => Err(format!(
            "{env_var_name} 값은 숫자여야 합니다. (현재 입력값: {raw_value})\n\
             예: export {env_var_name}=2"
        )),
    }
}

/// 환경 변수에서 "1 이상의 정수"를 초 단위 값으로 읽습니다.
fn read_positive_request_timeout_secs(env_var_name: &str) -> Result<u64, String> {
    let raw_value = match read_optional_env(env_var_name) {
        Some(value) => value,
        None => return Ok(DEFAULT_REQUEST_TIMEOUT_SECS),
    };

    match raw_value.parse::<u64>() {
        Ok(parsed_value) if parsed_value >= 1 => Ok(parsed_value),
        Ok(parsed_value) => Err(format!(
            "{env_var_name} 값은 1초 이상이어야 합니다. (현재 입력값: {parsed_value}초)\n\
             0초로 두면 백엔드 응답을 기다리지 않고 바로 포기하게 됩니다.\n\
             예: export {env_var_name}=300"
        )),
        Err(_) => Err(format!(
            "{env_var_name} 값은 숫자(초)여야 합니다. (현재 입력값: {raw_value})\n\
             예: export {env_var_name}=300"
        )),
    }
}

/// 환경 변수로부터 [`RouterConfig`] 를 만듭니다.
///
/// 환경 변수 이름:
/// - `VRAM_ROUTER_LISTEN_ADDR`      : 클라이언트 접속 주소
/// - `VRAM_ROUTER_BACKEND_URL`      : 백엔드 주소
/// - `VRAM_ROUTER_MAX_CONCURRENT`   : 동시 처리 요청 수
/// - `VRAM_ROUTER_TIMEOUT_SECS`     : 백엔드 응답 대기 시간(초)
///
/// 전부 선택 사항이며, 없거나 비어 있으면 기본값을 사용합니다.
/// 반환 값의 `Err`은 "설정 파일/환경 변수를 고쳐야 하는 상황"을 사용자에게 그대로
/// 보여주기 위한 한국어 메시지입니다.
pub fn load_config_from_env() -> Result<RouterConfig, String> {
    // 접속 주소를 여기서 형식 검사까지 하지 않는 이유는, 잘못된 주소는 bind 실패 시
    // 소켓 계층이 훨씬 구체적인 에러("주소 체계를 사용할 수 없음" 등)를 주기 때문입니다.
    let listen_addr = read_optional_env("VRAM_ROUTER_LISTEN_ADDR")
        .unwrap_or_else(|| DEFAULT_LISTEN_ADDR.to_string());

    // 백엔드 주소는 이후 URL 을 계속 이어 붙이게 되므로, 저장하기 전에 끝 슬래시를
    // 미리 제거해 둡니다. 그래로 로그에 찍히는 주소 모양도 일관되게 유지됩니다.
    let backend_url = read_optional_env("VRAM_ROUTER_BACKEND_URL")
        .unwrap_or_else(|| DEFAULT_BACKEND_URL.to_string())
        .trim_end_matches('/')
        .to_string();

    let max_concurrent = read_positive_usize("VRAM_ROUTER_MAX_CONCURRENT")?;
    let request_timeout_secs = read_positive_request_timeout_secs("VRAM_ROUTER_TIMEOUT_SECS")?;

    Ok(RouterConfig {
        listen_addr,
        backend_url,
        max_concurrent,
        request_timeout_secs,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    // URL 이어 붙이기는 이 프록시가 가장 자주 망가뜨리는 부분이라,
    // 슬래시 유무에 대한 동작을 테스트로 고정해 둡니다.
    #[test]
    fn builds_chat_completions_url_from_backend_url() {
        let config_without_trailing_slash = RouterConfig {
            listen_addr: DEFAULT_LISTEN_ADDR.to_string(),
            backend_url: "http://127.0.0.1:8000".to_string(),
            max_concurrent: DEFAULT_MAX_CONCURRENT,
            request_timeout_secs: DEFAULT_REQUEST_TIMEOUT_SECS,
        };
        assert_eq!(
            config_without_trailing_slash.chat_completions_url(),
            "http://127.0.0.1:8000/v1/chat/completions"
        );

        let config_with_trailing_slash = RouterConfig {
            backend_url: "http://127.0.0.1:8000/".to_string(),
            ..config_without_trailing_slash
        };
        assert_eq!(
            config_with_trailing_slash.chat_completions_url(),
            "http://127.0.0.1:8000/v1/chat/completions"
        );
    }
}