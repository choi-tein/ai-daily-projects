//! 감금(sandbox) 실행에 쓸 설정 값을 만들고 확인하는 모듈입니다.
//!
//! [`parse_cli_args`] 는 명령행 인자를 받아 [`JailConfig`] 값을 만들고,
//! 잘못된 입력은 한국어 오류 메시지와 수정 방법을 함께 알려 줍니다.

use std::env;
use std::path::PathBuf;

/// 사용법 문구를 만들 때 쓰는 프로그램 이름입니다.
const PROGRAM_NAME: &str = "agent-jail";

/// 실행 시간 제한의 기본값입니다. 밀리초 단위입니다.
pub const DEFAULT_TIMEOUT_MS: u64 = 10_000;

/// 메모리 사용량 제한의 기본값입니다. 바이트 단위입니다.
pub const DEFAULT_MEMORY_LIMIT_BYTES: u64 = 2 * 1024 * 1024 * 1024;

/// 값 변화를 살필 때 따라가는 기본 최대 깊이입니다.
pub const DEFAULT_MAX_SNAPSHOT_DEPTH: usize = 6;

/// 한 번의 감금 실행에 필요한 모든 설정을 담는 값입니다.
pub struct JailConfig {
    /// 읽기 전용으로 허용할 경로 목록입니다. 반복 입력으로 여러 개 모읍니다.
    pub read_only_paths: Vec<PathBuf>,
    /// 읽고 쓰기 모두 허용할 경로 목록입니다. 반복 입력으로 여러 개 모읍니다.
    pub read_write_paths: Vec<PathBuf>,
    /// 명령을 실행할 작업 디렉터리입니다.
    pub working_dir: PathBuf,
    /// 실행 시간 제한입니다. 밀리초 단위이며 반드시 0보다 커야 합니다.
    pub timeout_ms: u64,
    /// 메모리 사용량 제한입니다. 바이트 단위이며 반드시 0보다 커야 합니다.
    pub memory_limit_bytes: u64,
    /// 네트워크를 막아야 하면 true 입니다. 기본값은 true 입니다.
    pub is_network_blocked: bool,
    /// 실행할 명령입니다. 첫 번째 값이 프로그램 이름이고 나머지는 인자입니다.
    pub command: Vec<String>,
}

impl Default for JailConfig {
    /// 기본값으로 채운 설정을 만듭니다. 입력은 없고 기본 설정이 결과입니다.
    fn default() -> Self {
        Self {
            read_only_paths: Vec::new(),
            read_write_paths: Vec::new(),
            working_dir: get_default_working_dir(),
            timeout_ms: DEFAULT_TIMEOUT_MS,
            memory_limit_bytes: DEFAULT_MEMORY_LIMIT_BYTES,
            is_network_blocked: true,
            command: Vec::new(),
        }
    }
}

/// 명령행 인자 배열을 받아 검증된 설정 값을 만듭니다.
///
/// 입력은 쪼갠 인자 조각들의 배열이고, 결과로 [`JailConfig`] 또는 오류 메시지를 줍니다.
pub fn parse_cli_args(raw_args: &[String]) -> Result<JailConfig, String> {
    if raw_args.is_empty() {
        return Err(format!(
            "인자를 하나도 전달하지 않았습니다.\n아래 사용법을 확인해 주세요.\n\n{}",
            format_usage()
        ));
    }

    let mut config = JailConfig::default();
    let mut command: Vec<String> = Vec::new();
    let mut current_index = 0usize;

    while current_index < raw_args.len() {
        let flag_text = raw_args[current_index].as_str();

        if flag_text == "--" {
            // 구분자 뒤에는 옵션을 더 해석하지 않고 전부 실행 명령으로 삼습니다.
            command.extend_from_slice(&raw_args[current_index + 1..]);
            break;
        }

        if flag_text == "--ro" {
            let path_text = read_flag_value(raw_args, current_index, flag_text)?;
            let path_text = get_required_path_text(&path_text, flag_text)?;
            config.read_only_paths.push(PathBuf::from(path_text));
            current_index += 2;
            continue;
        }

        if flag_text == "--rw" {
            let path_text = read_flag_value(raw_args, current_index, flag_text)?;
            let path_text = get_required_path_text(&path_text, flag_text)?;
            config.read_write_paths.push(PathBuf::from(path_text));
            current_index += 2;
            continue;
        }

        if flag_text == "--workdir" {
            let path_text = read_flag_value(raw_args, current_index, flag_text)?;
            let path_text = get_required_path_text(&path_text, flag_text)?;
            config.working_dir = PathBuf::from(path_text);
            current_index += 2;
            continue;
        }

        if flag_text == "--timeout" {
            let duration_text = read_flag_value(raw_args, current_index, flag_text)?;
            config.timeout_ms = parse_duration_ms(&duration_text)?;
            current_index += 2;
            continue;
        }

        if flag_text == "--mem" {
            let memory_text = read_flag_value(raw_args, current_index, flag_text)?;
            config.memory_limit_bytes = parse_memory_bytes(&memory_text)?;
            current_index += 2;
            continue;
        }

        if flag_text == "--allow-net" {
            config.is_network_blocked = false;
            current_index += 1;
            continue;
        }

        if flag_text == "--no-net" {
            config.is_network_blocked = true;
            current_index += 1;
            continue;
        }

        // 여기까지 오지 않았다면 알 수 없는 인자입니다.
        return Err(build_unknown_argument_error(flag_text));
    }

    if command.is_empty() {
        return Err(format!(
            "실행할 명령이 비어 있습니다.\n'--' 뒤에 명령과 인자를 적어 주세요.\n\
             예: {PROGRAM_NAME} --ro /usr -- ls -l"
        ));
    }

    config.command = command;
    validate_config(&config)?;
    Ok(config)
}

/// 시간 문자열을 밀리초로 바꿉니다.
///
/// 입력은 '500ms', '10s', '1m', '5' 같은 문자열이고, 결과로 밀리초 값 또는 오류 메시지를 줍니다.
pub fn parse_duration_ms(text: &str) -> Result<u64, String> {
    let trimmed_text = text.trim();
    if trimmed_text.is_empty() {
        return Err("시간 값이 비어 있습니다. 예: 500ms, 10s, 1m, 5".to_string());
    }

    let lower_text = trimmed_text.to_ascii_lowercase();

    // 'ms' 를 먼저 살펴야 'm' 단위로 잘못 읽히지 않습니다.
    if let Some(number_text) = lower_text.strip_suffix("ms") {
        return calculate_total_from_number(number_text, "ms", 1, trimmed_text);
    }
    if let Some(number_text) = lower_text.strip_suffix("s") {
        return calculate_total_from_number(number_text, "s", 1_000, trimmed_text);
    }
    if let Some(number_text) = lower_text.strip_suffix("m") {
        return calculate_total_from_number(number_text, "m", 60_000, trimmed_text);
    }

    // 단위를 생략하면 초 단위로 받아들입니다.
    calculate_total_from_number(&lower_text, "s", 1_000, trimmed_text)
}

/// 메모리 크기를 바이트로 바꿉니다.
///
/// 입력은 '512M', '2G', '1024KB', '4096' 같은 문자열이고, 결과로 바이트 값 또는 오류 메시지를 줍니다.
pub fn parse_memory_bytes(text: &str) -> Result<u64, String> {
    let trimmed_text = text.trim();
    if trimmed_text.is_empty() {
        return Err("메모리 값이 비어 있습니다. 예: 512M, 2G, 1024KB".to_string());
    }

    let lower_text = trimmed_text.to_ascii_lowercase();

    // 긴 단위부터 살펴야 'mb' 가 'b' 로 잘리지 않습니다.
    if let Some(number_text) = lower_text.strip_suffix("gb") {
        return calculate_total_from_number(number_text, "GB", 1024 * 1024 * 1024, trimmed_text);
    }
    if let Some(number_text) = lower_text.strip_suffix("mb") {
        return calculate_total_from_number(number_text, "MB", 1024 * 1024, trimmed_text);
    }
    if let Some(number_text) = lower_text.strip_suffix("kb") {
        return calculate_total_from_number(number_text, "KB", 1024, trimmed_text);
    }
    if let Some(number_text) = lower_text.strip_suffix("b") {
        return calculate_total_from_number(number_text, "B", 1, trimmed_text);
    }
    if let Some(number_text) = lower_text.strip_suffix("g") {
        return calculate_total_from_number(number_text, "G", 1024 * 1024 * 1024, trimmed_text);
    }
    if let Some(number_text) = lower_text.strip_suffix("m") {
        return calculate_total_from_number(number_text, "M", 1024 * 1024, trimmed_text);
    }
    if let Some(number_text) = lower_text.strip_suffix("k") {
        return calculate_total_from_number(number_text, "K", 1024, trimmed_text);
    }

    // 단위를 생략하면 바이트 단위로 받아들입니다.
    calculate_total_from_number(&lower_text, "B", 1, trimmed_text)
}

/// 명령행 사용법 문구를 만듭니다. 입력은 없고 결과로 문장 문자열을 줍니다.
pub fn format_usage() -> String {
    format!(
        "사용법: {PROGRAM_NAME} [옵션...] -- 실행할_명령 [인자...]\n\
         \n\
         옵션:\n\
         \x20 --ro <경로>        읽기 전용으로 허용할 경로입니다. 반복해서 쓸 수 있습니다.\n\
         \x20 --rw <경로>        읽고 쓰기 모두 허용할 경로입니다. 반복해서 쓸 수 있습니다.\n\
         \x20 --workdir <경로>   명령을 실행할 작업 디렉터리입니다. 기본값은 현재 디렉터리입니다.\n\
         \x20 --timeout <시간>   실행 시간 제한입니다. ms, s, m 단위를 쓰며 단위를 생략하면 초입니다.\n\
         \x20                    예: 500ms, 10s, 1m, 5\n\
         \x20 --mem <크기>       메모리 사용량 제한입니다. B, K, KB, M, MB, G, GB 단위를 씁니다.\n\
         \x20                    예: 512M, 2G, 1024KB\n\
         \x20 --allow-net        네트워크 사용을 허용합니다.\n\
         \x20 --no-net           네트워크를 막습니다. 기본값입니다.\n\
         \x20 --                 이 뒤의 모든 값은 실행할 명령과 인자입니다.\n\
         \n\
         기본값:\n\
         \x20 시간 제한: {DEFAULT_TIMEOUT_MS}밀리초\n\
         \x20 메모리 제한: {DEFAULT_MEMORY_LIMIT_BYTES}바이트\n\
         \x20 네트워크: 막음\n\
         \n\
         예시:\n\
         \x20 {PROGRAM_NAME} --ro /usr --rw ./out --workdir ./out --timeout 30s --mem 512M -- ls -l",
    )
}

/// 현재 작업 디렉터리를 쓰거나 못 구하면 '.' 을 돌려줍니다.
fn get_default_working_dir() -> PathBuf {
    env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

/// 옵션 이름 바로 뒤에 오는 값 하나를 꺼냅니다.
fn read_flag_value(args: &[String], current_index: usize, flag_name: &str) -> Result<String, String> {
    if current_index + 1 >= args.len() {
        return Err(format!(
            "'{flag_name}' 옵션 뒤에 값이 하나 필요합니다.\n수정 방법: {flag_name} 값"
        ));
    }
    Ok(args[current_index + 1].clone())
}

/// 경로 값이 비어 있지한지 확인하고 그대로 돌려줍니다.
fn get_required_path_text(path_text: &str, flag_name: &str) -> Result<String, String> {
    if path_text.is_empty() {
        return Err(format!(
            "'{flag_name}' 옵션의 경로 값이 비어 있습니다.\n수정 방법: {flag_name} ./out"
        ));
    }
    Ok(path_text.to_string())
}

/// 숫자 부분과 단위 배수를 받아 최종 값으로 계산합니다.
///
/// 입력은 숫자 문자열, 단위 이름, 단위 배수, 원래 문자열이고 결과로 계산 값 또는 오류 메시지를 줍니다.
fn calculate_total_from_number(
    number_text: &str,
    unit_name: &str,
    unit_multiplier: u64,
    original_text: &str,
) -> Result<u64, String> {
    let trimmed_number_text = number_text.trim();
    if trimmed_number_text.is_empty() {
        return Err(format!(
            "'{original_text}' 에서 숫자 부분이 비어 있습니다.\n수정 방법: 숫자와 단위를 이어 적어 주세요. 예: 512{unit_name}"
        ));
    }

    let count: u64 = trimmed_number_text.parse().map_err(|_| {
        format!(
            "'{original_text}' 의 숫자 부분 '{trimmed_number_text}' 을(를) 숫자로 읽을 수 없습니다.\n\
             수정 방법: 소수점을 쓰지 않는 정수만 지원합니다. 예: 512{unit_name}"
        )
    })?;

    if count == 0 {
        return Err(format!(
            "'{original_text}' 값은 0보다 커야 합니다.\n수정 방법: 1 이상의 수를 적어 주세요. 예: 512{unit_name}"
        ));
    }

    unit_multiplier.checked_mul(count).ok_or_else(|| {
        format!(
            "'{original_text}' 값이 너무 커서 계산할 수 없습니다.\n\
             수정 방법: {unit_name} 단위의 더 작은 값으로 바꿔 주세요."
        )
    })
}

/// 알 수 없는 인자일 때 쓰는 오류 문구를 만듭니다.
fn build_unknown_argument_error(flag_text: &str) -> String {
    let hint = if flag_text.starts_with("--") {
        format!(
            "'{flag_text}' 는 알 수 없는 옵션입니다.\n\
             수정 방법: 옵션 이름 철자를 확인하고 아래 목록에서 맞는 옵션을 골라 주세요."
        )
    } else {
        format!(
            "'{flag_text}' 는 옵션 형태가 아닙니다.\n\
             수정 방법: 실행할 명령은 '--' 뒤에 적어 주세요. 예: {PROGRAM_NAME} -- ls -l"
        )
    };
    format!("{hint}\n\n{}", format_usage())
}

/// 설정 값이 실행에 안전한지 확인합니다.
fn validate_config(config: &JailConfig) -> Result<(), String> {
    if config.command.is_empty() {
        return Err(format!(
            "실행할 명령이 비어 있습니다.\n수정 방법: '--' 뒤에 명령을 적어 주세요. 예: {PROGRAM_NAME} -- ls -l"
        ));
    }

    if config.timeout_ms == 0 {
        return Err(
            "실행 시간 제한이 0입니다.\n수정 방법: 1보다 큰 값을 적어 주세요. 예: --timeout 10s"
                .to_string(),
        );
    }

    if config.memory_limit_bytes == 0 {
        return Err(
            "메모리 사용량 제한이 0입니다.\n수정 방법: 1보다 큰 값을 적어 주세요. 예: --mem 512M"
                .to_string(),
        );
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn converts_duration_text_to_milliseconds() {
        assert_eq!(parse_duration_ms("500ms").unwrap(), 500);
        assert_eq!(parse_duration_ms("10s").unwrap(), 10_000);
        assert_eq!(parse_duration_ms("1m").unwrap(), 60_000);
        assert_eq!(parse_duration_ms("5").unwrap(), 5_000);
    }

    #[test]
    fn converts_memory_text_to_bytes() {
        assert_eq!(parse_memory_bytes("512M").unwrap(), 512 * 1024 * 1024);
        assert_eq!(parse_memory_bytes("2G").unwrap(), 2 * 1024 * 1024 * 1024);
        assert_eq!(parse_memory_bytes("1024KB").unwrap(), 1024 * 1024);
        assert_eq!(parse_memory_bytes("4096").unwrap(), 4096);
    }

    #[test]
    fn reports_error_for_zero_value() {
        assert!(parse_duration_ms("0s").is_err());
        assert!(parse_memory_bytes("0M").is_err());
    }

    #[test]
    fn parses_command_after_separator() {
        let raw_args: Vec<String> = vec![
            "--ro".to_string(),
            "/usr".to_string(),
            "--rw".to_string(),
            "./out".to_string(),
            "--timeout".to_string(),
            "30s".to_string(),
            "--allow-net".to_string(),
            "--".to_string(),
            "ls".to_string(),
            "-l".to_string(),
        ];
        let config = parse_cli_args(&raw_args).unwrap();

        assert_eq!(config.read_only_paths, vec![PathBuf::from("/usr")]);
        assert_eq!(config.read_write_paths, vec![PathBuf::from("./out")]);
        assert_eq!(config.timeout_ms, 30_000);
        assert_eq!(config.is_network_blocked, false);
        assert_eq!(config.command, vec!["ls".to_string(), "-l".to_string()]);
    }

    #[test]
    fn reports_error_when_command_is_missing() {
        let raw_args: Vec<String> = vec!["--timeout".to_string(), "30s".to_string()];
        assert!(parse_cli_args(&raw_args).is_err());
    }
}
