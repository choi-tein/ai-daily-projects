//! agent-jail 경량 정책 파일(화이트리스트 / 차단 패턴) 모듈.
//!
//! 외부 TOML 크레이트 없이 표준 라이브러리만으로 단순한 `키 = 값` 및
//! 문자열 배열(`["echo", "ls"]`) 정책을 읽어 명령 실행 전에 검사합니다.

use std::fs;
use std::path::Path;

/// 샌드박스 실행 전 적용할 허용·차단 정책.
#[derive(Debug, Clone, Default)]
pub struct JailPolicy {
    /// 허용할 실행 파일 이름 화이트리스트 (비어 있으면 모든 명령 허용).
    pub allowed_commands: Vec<String>,
    /// 인자 전체 문자열에 포함되면 차단할 위험 문자열 목록.
    pub denied_substrings: Vec<String>,
}

impl JailPolicy {
    /// 지정한 정책 파일 경로에서 `JailPolicy`를 읽어 옵니다.
    pub fn load_from_file(path: &Path) -> Result<Self, String> {
        let content = fs::read_to_string(path)
            .map_err(|err| format!("정책 파일을 읽을 수 없습니다({}): {err}", path.display()))?;
        Self::parse(&content)
    }

    /// 단순 `키 = ["값1", "값2"]` 형식의 정책 텍스트를 파싱합니다.
    pub fn parse(content: &str) -> Result<Self, String> {
        let mut policy = Self::default();
        for raw_line in content.lines() {
            let line = raw_line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let Some((key, value)) = line.split_once('=') else {
                return Err(format!("잘못된 정책 줄 형식입니다: {line}"));
            };
            let key = key.trim();
            let items = parse_string_list(value.trim())?;
            match key {
                "allowed_commands" => policy.allowed_commands = items,
                "denied_substrings" => policy.denied_substrings = items,
                _ => {
                    return Err(format!("알 수 없는 정책 키입니다: {key}"));
                }
            }
        }
        Ok(policy)
    }

    /// 주어진 명령과 인자가 정책을 통과하는지 검사합니다.
    pub fn check_command(&self, command: &[String]) -> Result<(), String> {
        let Some(program) = command.first() else {
            return Err("실행할 명령이 비어 있습니다.".to_string());
        };
        if !self.allowed_commands.is_empty() {
            let program_name = Path::new(program)
                .file_name()
                .and_then(|name| name.to_str())
                .unwrap_or(program);
            if !self
                .allowed_commands
                .iter()
                .any(|allowed| allowed == program || allowed == program_name)
            {
                return Err(format!("정책상 허용되지 않은 명령입니다: {program}"));
            }
        }

        let joined = command.join(" ");
        for denied in &self.denied_substrings {
            if !denied.is_empty() && joined.contains(denied) {
                return Err(format!("정책상 차단된 패턴이 포함되었습니다: {denied}"));
            }
        }
        Ok(())
    }
}

fn parse_string_list(raw: &str) -> Result<Vec<String>, String> {
    let trimmed = raw.trim();
    if !trimmed.starts_with('[') || !trimmed.ends_with(']') {
        return Err(format!("배열 형식이 아닙니다: {raw}"));
    }
    let inner = trimmed[1..trimmed.len() - 1].trim();
    if inner.is_empty() {
        return Ok(Vec::new());
    }
    let mut items = Vec::new();
    for part in inner.split(',') {
        let value = part.trim().trim_matches('"').trim_matches('\'');
        if !value.is_empty() {
            items.push(value.to_string());
        }
    }
    Ok(items)
}

#[cfg(test)]
mod tests {
    use super::JailPolicy;

    #[test]
    fn parses_policy_and_enforces_whitelist() {
        let raw = r#"
            # 샌드박스 기본 정책
            allowed_commands = ["echo", "python3"]
            denied_substrings = ["rm -rf", "/etc/shadow"]
        "#;
        let policy = JailPolicy::parse(raw).expect("유효한 정책은 파싱되어야 합니다.");

        assert!(policy
            .check_command(&["echo".to_string(), "ok".to_string()])
            .is_ok());
        assert!(policy
            .check_command(&["curl".to_string(), "https://example.com".to_string()])
            .is_err());
        assert!(policy
            .check_command(&["python3".to_string(), "/etc/shadow".to_string()])
            .is_err());
    }
}
