//! delta-watch의 TOML 설정 파일을 읽고 검증하는 모듈.
//!
//! 여기서는 "설정이 문제 없는가"만 판단하며, 실제 수집이나 저장은 하지 않는다.

use std::{
    fs,
    path::{Path, PathBuf},
};

use anyhow::{bail, Context, Result};
use serde::Deserialize;

/// 설정에 값이 없을 때 쓰는 기본 동시 실행 개수.
pub fn default_max_concurrency() -> usize {
    4
}

/// 설정에 값이 없을 때 쓰는 기본 요청 타임아웃(초).
pub fn default_timeout_seconds() -> u64 {
    15
}

/// 기본 SQLite 저장 파일 경로.
pub fn default_database_path() -> PathBuf {
    PathBuf::from("delta_watch.db")
}

/// 기본 diff 출력 디렉터리.
pub fn default_output_dir() -> PathBuf {
    PathBuf::from("diffs")
}

/// 감시 대상 하나. TOML의 `[[sources]]` 블록과 대응된다.
#[derive(Clone, Debug, Deserialize)]
pub struct SourceTarget {
    /// 사람이 읽는 식별자. 출력 파일 이름에도 쓰인다.
    pub name: String,
    /// http 또는 https로 시작하는 주소.
    pub url: String,
}

/// 프로그램 전체 실행 설정.
#[derive(Debug, Deserialize)]
pub struct AppConfig {
    #[serde(default = "default_max_concurrency")]
    pub max_concurrency: usize,

    #[serde(default = "default_timeout_seconds")]
    pub timeout_seconds: u64,

    #[serde(default = "default_database_path")]
    pub database_path: PathBuf,

    #[serde(default = "default_output_dir")]
    pub output_dir: PathBuf,

    // 기본값이 없는 유일한 필드라서, 빠지면 곧바로 오류가 된다.
    pub sources: Vec<SourceTarget>,
}

/// 설정 파일을 읽어 검증까지 마친 설정을 돌려준다.
pub fn load_config(config_path: &Path) -> Result<AppConfig> {
    let raw_text = fs::read_to_string(config_path)
        .with_context(|| format!("설정 파일을 읽을 수 없습니다: {}", config_path.display()))?;

    let config = parse_config(&raw_text)
        .with_context(|| format!("설정 파일이 올바르지 않습니다: {}", config_path.display()))?;

    Ok(config)
}

/// TOML 문자열을 설정으로 바꾸고 값의 타당성까지 확인한다.
fn parse_config(raw_text: &str) -> Result<AppConfig> {
    // toml 크레이트가 필요하며, 알 수 없는 키는 무시하고 들어온다.
    let config: AppConfig = toml::from_str(raw_text).context("TOML 형식을 해석할 수 없습니다")?;

    validate_config(&config)?;
    Ok(config)
}

/// 실행에 필요한 값들이 전부 유효한지 확인한다.
fn validate_config(config: &AppConfig) -> Result<()> {
    if config.max_concurrency < 1 {
        bail!("동시 실행 개수는 1 이상이어야 합니다.");
    }

    if config.timeout_seconds < 1 {
        bail!("타임아웃은 1초 이상이어야 합니다.");
    }

    if config.sources.is_empty() {
        bail!("감시할 소스가 최소 한 개 이상 필요합니다.");
    }

    for (index, source) in config.sources.iter().enumerate() {
        // 사용자에게 어느 항목인지 알려야 하므로 1부터 시작하는 번호를 붙인다.
        let position = index + 1;
        let name = source.name.trim();
        if name.is_empty() {
            bail!("{}번째 소스의 이름이 비어 있습니다.", position);
        }

        let url = source.url.trim();
        if url.is_empty() {
            bail!("{}번째 소스({})의 주소가 비어 있습니다.", position, name);
        }

        let has_supported_scheme = url.starts_with("http://") || url.starts_with("https://");
        if !has_supported_scheme {
            bail!(
                "{}번째 소스({})의 주소는 http:// 또는 https://로 시작해야 합니다. 입력값: {}",
                position,
                name,
                url
            );
        }
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    const VALID_TOML: &str = r#"
max_concurrency = 2
timeout_seconds = 5

[[sources]]
name = "example"
url = "https://example.com/page"
"#;

    #[test]
    fn parses_valid_config_and_fills_defaults() {
        let config = parse_config(VALID_TOML).expect("유효한 설정은 파싱되어야 한다");

        assert_eq!(config.max_concurrency, 2);
        assert_eq!(config.timeout_seconds, 5);
        assert_eq!(config.database_path, default_database_path());
        assert_eq!(config.output_dir, default_output_dir());
        assert_eq!(config.sources.len(), 1);
        assert_eq!(config.sources[0].name, "example");
    }

    #[test]
    fn rejects_empty_sources() {
        let error = parse_config("max_concurrency = 1\nsources = []\n")
            .expect_err("소스가 없으면 실패해야 한다");

        assert!(error.to_string().contains("소스"));
    }

    #[test]
    fn rejects_invalid_url_scheme() {
        let text = "[[sources]]\nname = \"bad\"\nurl = \"ftp://example.com\"\n";
        let error = parse_config(text).expect_err("잘못된 스킴이면 실패해야 한다");

        assert!(error.to_string().contains("https://"));
    }

    #[test]
    fn rejects_zero_concurrency() {
        let text = "max_concurrency = 0\n[[sources]]\nname = \"a\"\nurl = \"http://a.test\"\n";

        assert!(parse_config(text).is_err());
    }

    #[test]
    fn reports_missing_file() {
        let missing = Path::new("delta-watch-missing-config.toml");

        assert!(load_config(missing).is_err());
    }
}
