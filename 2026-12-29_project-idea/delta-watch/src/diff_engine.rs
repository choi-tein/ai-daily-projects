//! 변경 감지 엔진: 이전/현재 텍스트를 비교해 통합 diff 리포트를 만든다.
//!
//! `similar` 로 텍스트를 비교하고, `serde`/`serde_json` 으로 리포트를 직렬화하며,
//! `chrono` 로 저장 시각(UTC)을 포맷한다.

use std::fs;
use std::path::{Path, PathBuf};

use anyhow::Result;
use chrono::Utc;
use serde::Serialize;
use similar::ChangeTag;

/// 소스 한 곳의 변경 결과를 담은 리포트.
#[derive(Debug, Clone, Serialize)]
pub struct DiffReport {
    /// 감지 대상 소스 이름 (저장 파일명에도 사용된다)
    pub source_name: String,
    pub url: String,
    pub detected_at: String,
    pub previous_hash: String,
    pub current_hash: String,
    pub unified_diff: String,
    pub added_lines: usize,
    pub removed_lines: usize,
}

/// 이전/현재 텍스트를 비교해 통합 diff와 추가/삭제 라인 수를 반환한다.
///
/// 변경이 없으면 `None`을 돌려주어 알람용 노이즈를 남기지 않는다.
pub fn build_unified_diff(
    previous_text: &str,
    current_text: &str,
    source_name: &str,
) -> Option<(String, usize, usize)> {
    // 문자열이 동일하면 비교 자체를 생략한다.
    if previous_text == current_text {
        return None;
    }

    let diff = similar::TextDiff::from_lines(previous_text, current_text);

    // 라인 단위 변경만 세므로 Context 계열 태그는 제외된다.
    let added_lines = diff
        .iter_all_changes()
        .filter(|change| change.tag() == ChangeTag::Insert)
        .count();
    let removed_lines = diff
        .iter_all_changes()
        .filter(|change| change.tag() == ChangeTag::Delete)
        .count();

    // 개행 정리 등으로 내용만 바뀌고 라인은 그대로인 경우 리포트할 필요가 없다.
    if added_lines == 0 && removed_lines == 0 {
        return None;
    }

    let unified_diff = diff
        .unified_diff()
        .context_radius(3)
        .header(&format!("a/{source_name}"), &format!("b/{source_name}"))
        .to_string();

    Some((unified_diff, added_lines, removed_lines))
}

/// 파일명으로 쓸 수 없도록 문자를 안전한 문자로 치환한다.
fn sanitize_source_name(source_name: &str) -> String {
    let sanitized: String = source_name
        .chars()
        .map(|ch| {
            if ch.is_ascii_alphanumeric() || ch == '-' || ch == '_' {
                ch
            } else {
                '-'
            }
        })
        .collect();

    // 모두 치환되어 빈 문자열이면 경로가 만들어질 수 없으므로 기본값을 쓴다.
    if sanitized.is_empty() {
        "source".to_string()
    } else {
        sanitized
    }
}

/// 리포트를 JSON 파일로 저장하고 저장된 경로를 반환한다.
pub fn save_diff_report_json(output_dir: &Path, report: &DiffReport) -> Result<PathBuf> {
    // 디렉터리가 없어도 저장에 실패하지 않도록 미리 만든다.
    fs::create_dir_all(output_dir)?;

    // 밀리초까지 포함한 UTC 시각으로 파일명 충돌을 피한다.
    let now = Utc::now();
    let file_name = format!(
        "{}_{:03}.json",
        sanitize_source_name(&report.source_name),
        format!("{}{}", now.format("%Y%m%d_%H%M%S"), now.timestamp_subsec_millis())
    );
    let file_path = output_dir.join(file_name);

    // 직렬화에 실패하면 파일이 남지 않도록 문자열로 먼저 만든다.
    let json_text = serde_json::to_string_pretty(report)?;
    fs::write(&file_path, json_text.as_bytes())?;

    Ok(file_path)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 테스트용 리포트를 만든다. 소스 이름에 위험한 문자를 섞어 파일명 처리도 함께 확인한다.
    fn make_report() -> DiffReport {
        DiffReport {
            source_name: "example site/v2".to_string(),
            url: "https://example.com/news".to_string(),
            detected_at: "2024-05-01T00:00:00Z".to_string(),
            previous_hash: "aaaa1111".to_string(),
            current_hash: "bbbb2222".to_string(),
            unified_diff: "--- a/example\n+++ b/example\n".to_string(),
            added_lines: 2,
            removed_lines: 1,
        }
    }

    #[test]
    fn returns_none_when_texts_are_identical() {
        let text = "첫째 줄\n둘째 줄\n";
        assert!(build_unified_diff(text, text, "news").is_none());
    }

    #[test]
    fn builds_diff_with_correct_line_counts() {
        let previous = "첫째 줄\n둘째 줄\n";
        let current = "첫째 줄\n셋째 줄\n넷째 줄\n";

        let (unified_diff, added, removed) =
            build_unified_diff(previous, current, "news").expect("변경이 있으므로 Some");

        assert_eq!(added, 2);
        assert_eq!(removed, 1);
        // 헤더에 지정한 이름과 실제 추가/삭제 내용이 반영되었는지 확인한다.
        assert!(unified_diff.contains("a/news"));
        assert!(unified_diff.contains("b/news"));
        assert!(unified_diff.contains("+셋째 줄"));
    }

    #[test]
    fn saves_report_as_valid_json_file() {
        // 병렬 실행 시에도 겹치지 않는 임시 디렉터리를 쓴다.
        let output_dir = std::env::temp_dir().join(format!(
            "delta-watch-tests-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));

        let report = make_report();
        let file_path = save_diff_report_json(&output_dir, &report).expect("저장은 성공해야 한다");

        assert!(file_path.exists());
        assert_eq!(
            file_path.extension().and_then(|value| value.to_str()).unwrap_or(""),
            "json"
        );
        assert!(file_path
            .file_name()
            .unwrap()
            .to_string_lossy()
            .starts_with("example-site-v2_"));

        let json_text = fs::read_to_string(&file_path).expect("UTF-8로 읽을 수 있어야 한다");
        let value: serde_json::Value = serde_json::from_str(&json_text).expect("유효한 JSON");
        assert_eq!(value["source_name"], serde_json::json!("example site/v2"));
        assert_eq!(value["added_lines"], serde_json::json!(2));

        let _ = fs::remove_dir_all(&output_dir);
    }
}
