//! delta-watch 실행 진입점.
//!
//! 전체 흐름은 의도적으로 단순하게 유지한다.
//! 설정 읽기 -> 저장소 열기 -> 모든 소스 수집 -> 텍스트 정리/해시 비교
//! -> 실제로 변경된 소스만 diff JSON으로 내보낸다.

mod config;
mod diff_engine;
mod fetcher;
mod html_cleaner;
mod storage;

use std::path::{Path, PathBuf};

use anyhow::{bail, Context, Result};

/// 한 번의 실행 결과를 요약하는 값.
/// 화면에 그대로 출력할 용도이므로 단순한 개수만 담는다.
pub struct RunSummary {
    pub total_sources: usize,
    pub fetched_ok: usize,
    pub failed: usize,
    pub initial_saved: usize,
    pub unchanged: usize,
    pub changed_and_exported: usize,
}

impl RunSummary {
    /// 모든 카운터를 0으로 채운 요약을 새로 만든다.
    fn new() -> Self {
        Self {
            total_sources: 0,
            fetched_ok: 0,
            failed: 0,
            initial_saved: 0,
            unchanged: 0,
            changed_and_exported: 0,
        }
    }
}

/// 명령행 인자에서 설정 파일 경로를 뽑아낸다.
/// `--config <path>`가 있으면 그 값을, 없으면 기본값 `sources.toml`을 사용한다.
fn parse_config_path_from_args() -> Result<PathBuf> {
    // 인자를 지정하지 않았을 때 사용하는 기본 파일명.
    const DEFAULT_CONFIG_FILE: &str = "sources.toml";

    // 첫 번째 인자는 실행 파일 경로이므로 비교에서 제외한다.
    let mut args = std::env::args().skip(1);
    let mut config_path: Option<PathBuf> = None;

    while let Some(arg) = args.next() {
        if arg != "--config" {
            // 오타를 조용히 무시하면 엉뚱한 설정으로 실행되므로 바로 알린다.
            bail!("알 수 없는 명령행 인자입니다: {arg} (사용 예: --config sources.toml)");
        }

        match args.next() {
            Some(value) => config_path = Some(PathBuf::from(value)),
            // 값이 빠졌을 때 기본 파일을 대신 쓰면 혼란이 생기므로 명확한 오류를 낸다.
            None => {
                bail!("`--config` 인자에 파일 경로를 함께 입력해야 합니다. 예: --config sources.toml")
            }
        }
    }

    Ok(config_path.unwrap_or_else(|| PathBuf::from(DEFAULT_CONFIG_FILE)))
}

/// 설정 파일을 기준으로 소스 한 라운드(수집 -> 비교 -> 저장)를 순차 실행한다.
/// 병렬 처리는 fetcher 내부에서만 일어나고, 저장/비교는 순서대로 진행해 흐름을 쉽게 만든다.
async fn run_once(config_path: &Path) -> Result<RunSummary> {
    let config = config::load_config(config_path)
        .with_context(|| format!("설정 파일을 읽지 못했습니다: {}", config_path.display()))?;

    let store = storage::SnapshotStore::open(&config.database_path)
        .with_context(|| format!("SQLite 저장소를 열지 못했습니다: {}", config.database_path.display()))?;

    let results = fetcher::fetch_all_sources(
        &config.sources,
        config.max_concurrency,
        config.timeout_seconds,
    )
    .await?;

    let mut summary = RunSummary::new();
    summary.total_sources = results.len();

    for result in &results {
        // 네트워크/파싱 실패는 전체 실행을 중단시키지 않고 개수만 세우고 넘어간다.
        if !result.is_success {
            eprintln!(
                "[경고] {} 소스 수집 실패 ({}): {}",
                result.source.name,
                result.source.url,
                result.error_message.as_deref().unwrap_or("원인 미상")
            );
            summary.failed += 1;
            continue;
        }

        summary.fetched_ok += 1;

        // HTML 태그/공백을 정리한 본문을 기준으로 비교해야 위젯 변화에 휩쓸리지 않는다.
        let raw_html = result.html_body.as_deref().unwrap_or("");
        let clean_text = html_cleaner::extract_clean_text(raw_html);
        let current_hash = html_cleaner::compute_content_hash(&clean_text);
        let fetched_at = chrono::Utc::now().to_rfc3339();

        let previous = store.load_latest_snapshot(&result.source.url)?;

        // 이번이 첫 수집이면 기준선만 저장하고 diff JSON은 쓰지 않는다.
        let Some(previous) = previous else {
            store.save_snapshot(
                &result.source.name,
                &result.source.url,
                &current_hash,
                &clean_text,
                &fetched_at,
            )?;
            summary.initial_saved += 1;
            println!("[기준 저장] {} - 최초 스냅샷 저장", result.source.name);
            continue;
        };

        // 해시가 같으면 본문이 사실상 동일하므로 diff 파일을 만들 이유가 없다.
        if previous.content_hash == current_hash {
            summary.unchanged += 1;
            continue;
        }

        // 해시는 달라도 정리 후 텍스트가 같을 수 있으므로 unified diff로 한 번 더 판단한다.
        let diff =
            diff_engine::build_unified_diff(&previous.clean_text, &clean_text, &result.source.name);

        // diff 생성 결과와 관계없이 최신 본문은 다음 비교의 기준이므로 반드시 저장한다.
        store.save_snapshot(
            &result.source.name,
            &result.source.url,
            &current_hash,
            &clean_text,
            &fetched_at,
        )?;

        match diff {
            Some((unified_diff, added_lines, removed_lines)) => {
                let report = diff_engine::DiffReport {
                    source_name: result.source.name.clone(),
                    url: result.source.url.clone(),
                    detected_at: fetched_at,
                    previous_hash: previous.content_hash,
                    current_hash,
                    unified_diff,
                    added_lines,
                    removed_lines,
                };
                let saved_path = diff_engine::save_diff_report_json(&config.output_dir, &report)?;
                println!(
                    "[변경 감지] {} - diff JSON 저장: {}",
                    result.source.name,
                    saved_path.display()
                );
                summary.changed_and_exported += 1;
            }
            // 해시는 바뀌었지만 실제 내용 차이를 만들지 못한 경우.
            None => {
                summary.unchanged += 1;
            }
        }
    }

    Ok(summary)
}

#[tokio::main]
async fn main() -> Result<()> {
    let config_path = parse_config_path_from_args()?;
    let summary = run_once(&config_path).await?;

    // 숫자만 한 줄로 보여줘서 실행 결과를 바로 확인할 수 있게 한다.
    println!(
        "실행 완료 - 전체 {}건 / 성공 {}건 / 실패 {}건 / 최초 저장 {}건 / 변화 없음 {}건 / 변경 export {}건",
        summary.total_sources,
        summary.fetched_ok,
        summary.failed,
        summary.initial_saved,
        summary.unchanged,
        summary.changed_and_exported
    );

    Ok(())
}
