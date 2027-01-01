//! snap-dedup 도구의 명령행 진입점이다.
//!
//! 이 파일은 "사용자에게 보이는 부분"만 담당한다.
//! 실제 중복 제거 로직은 `engine`, 청크 분할은 `chunker`, 저장 형식은 `storage`가 맡으므로
//! 여기서는 인자 파싱과 결과 출력만 수행해 각 부분의 책임을 분리한다.

mod chunker;
mod engine;
mod storage;

use std::path::{Path, PathBuf};
use std::process::exit;

use clap::{Parser, Subcommand};

use crate::engine::run_backup;
use crate::engine::run_restore;
use crate::engine::BackupSummary;
use crate::engine::RestoreSummary;

/// clap이 인자를 읽어 채워 주는 최상위 구조체다.
#[derive(Parser)]
#[command(
    name = "snap-dedup",
    version,
    about = "청크 단위 중복 제거 기반 백업/복원 도구",
    long_about = None
)]
struct CommandLineArgs {
    /// 수행할 작업을 선택한다.
    #[command(subcommand)]
    command: AppCommand,
}

/// 사용자가 사용할 수 있는 하위 명령 목록이다.
///
/// 열거형으로 두면 "백업"과 "복원"이라는 두 갈래 처리가 컴파일러에 의해 명확해져
/// 한쪽을 빠뜨렸을 때도 빌드 단계에서 바로 알려 준다.
#[derive(Subcommand)]
enum AppCommand {
    /// 원본 폴더를 스냅샷으로 저장소에 백업한다.
    Backup {
        /// 백업할 원본 폴더 경로
        src: PathBuf,

        /// 청크와 매니페스트를 저장할 저장소 폴더 경로
        repo: PathBuf,

        /// 스냅샷 식별자를 직접 지정한다. 생략하면 engine이 자동으로 만든다.
        #[arg(long, value_name = "id")]
        snapshot_id: Option<String>,
    },

    /// 저장소의 스냅샷을 대상 폴더로 복원한다.
    Restore {
        /// 복원할 스냅샷 식별자
        snapshot_id: String,

        /// 복원한 파일을 넣을 대상 폴더 경로
        dst: PathBuf,

        /// 저장소 폴더 경로. 기본값은 현재 폴더 기준 `./repo` 이다.
        #[arg(long, value_name = "repo", default_value = "./repo")]
        repo: PathBuf,
    },
}

/// 프로그램의 시작점이다.
///
/// 모든 실패를 `String`으로 받아 마지막에 한 번만 출력하므로
/// "어디서 터졌는지"보다 "사용자가 무엇을 고쳐야 하는지"에 집중할 수 있다.
fn main() {
    let args = parse_command_line_args();

    match run_selected_command(&args.command) {
        Ok(exit_code) => exit(exit_code),
        Err(message) => {
            // 오류는 표준 에러로 보내서 정상 출력과 섞이지 않게 한다.
            eprintln!("오류: {message}");
            exit(1);
        }
    }
}

/// 명령행 인자를 파싱해 결과 구조체를 반환한다.
///
/// 파싱 실패는 clap이 스스로 안내하고 종료하므로 여기서는 성공한 경우만 다룬다.
fn parse_command_line_args() -> CommandLineArgs {
    CommandLineArgs::parse()
}

/// 사용자가 고른 하위 명령에 맞춰 실제 일을 수행한다.
///
/// 반환 값은 프로세스 종료 코드로 쓰인다. (0 = 성공, 1 = 실패)
fn run_selected_command(command: &AppCommand) -> Result<i32, String> {
    match command {
        AppCommand::Backup {
            src,
            repo,
            snapshot_id,
        } => execute_backup_command(src, repo, snapshot_id.as_deref()),

        AppCommand::Restore {
            snapshot_id,
            dst,
            repo,
        } => execute_restore_command(repo, snapshot_id, dst),
    }
}

/// 백업 명령을 수행하고 결과를 화면에 출력한다.
fn execute_backup_command(src: &Path, repo: &Path, snapshot_id: Option<&str>) -> Result<i32, String> {
    println!("백업을 시작합니다.");
    println!("  원본 폴더   : {}", src.display());
    println!("  저장소 폴더 : {}", repo.display());

    let summary = run_backup(src, repo, snapshot_id)?;
    print_backup_summary(&summary);

    Ok(0)
}

/// 복원 명령을 수행하고 결과를 화면에 출력한다.
///
/// 해시가 다른 파일이 하나라도 있으면 복원 결과가 믿을 수 없으므로 종료 코드를 1로 만든다.
/// 이렇게 해야 쉘 스크립트나 CI에서 실패를 자동으로 잡아낼 수 있다.
fn execute_restore_command(repo: &Path, snapshot_id: &str, dst: &Path) -> Result<i32, String> {
    println!("복원을 시작합니다.");
    println!("  저장소 폴더 : {}", repo.display());
    println!("  대상 폴더   : {}", dst.display());

    let summary = run_restore(repo, snapshot_id, dst)?;
    print_restore_summary(&summary);

    if summary.all_hashes_matched {
        Ok(0)
    } else {
        eprintln!(
            "오류: 해시 검증에 실패한 파일이 {}개 있습니다. 복원 결과를 사용 전에 확인하세요.",
            summary.mismatched_files.len()
        );
        Ok(1)
    }
}

/// 백업 요약을 사람이 읽기 쉬운 한국어 문장으로 출력한다.
///
/// 원본 크기와 새로 저장한 크기를 같이 보여 주는 이유는
/// "이번 백업이 실제로 디스크를 얼마나 더 차지했는지"를 한눈에 알 수 있기 때문이다.
fn print_backup_summary(summary: &BackupSummary) {
    println!();
    println!("백업이 완료되었습니다.");
    println!("  스냅샷 ID            : {}", summary.snapshot_id);
    println!("  매니페스트 경로      : {}", summary.manifest_path.display());
    println!("  파일 개수            : {}", summary.file_count);
    println!("  전체 청크 개수       : {}", summary.total_chunks);
    println!("  새로 저장한 청크 개수: {}", summary.new_chunks);
    println!("  재사용한 청크 개수   : {}", summary.reused_chunks);
    println!("  전체 원본 크기       : {}", describe_byte_count(summary.total_raw_bytes));
    println!(
        "  새로 저장한 원본 크기 : {}",
        describe_byte_count(summary.new_raw_bytes)
    );
    println!(
        "  압축 후 저장 크기     : {}",
        describe_byte_count(summary.new_compressed_bytes)
    );
    // 중복 제거율은 소수점 둘째 자리까지 고정해 실행마다 같은 형식으로 보이게 한다.
    println!("  중복 제거율          : {:.2}%", summary.dedup_ratio_percent);
}

/// 복원 요약을 사람이 읽기 쉬운 한국어 문장으로 출력한다.
fn print_restore_summary(summary: &RestoreSummary) {
    println!();
    println!("복원이 완료되었습니다.");
    println!("  스냅샷 ID            : {}", summary.snapshot_id);
    println!("  복원된 파일 개수     : {}", summary.restored_file_count);
    println!("  복원된 데이터 크기   : {}", describe_byte_count(summary.restored_bytes));
    println!("  해시가 일치된 파일 개수: {}", summary.matched_file_count);
    println!(
        "  모든 해시 일치 여부   : {}",
        describe_boolean(summary.all_hashes_matched)
    );

    if summary.mismatched_files.is_empty() {
        println!("  해시 불일치 파일     : 없음");
        return;
    }

    // 불일치 파일이 있으면 목록을 먼저 보여 준 뒤, 다시 출력해도 좋도록 정렬해 보여 준다.
    println!(
        "  해시 불일치 파일     : {}개",
        summary.mismatched_files.len()
    );
    for file_path in &summary.mismatched_files {
        println!("    - {file_path}");
    }
}

/// 바이트 수를 "정확한 값 + 쉬운 단위" 두 가지로 바꿔 준다.
///
/// 정확한 바이트만 출력하면 자릿수를 세어 봐야 하므로 체감 크기를 알기 어렵고,
/// 쉬운 단위만 출력하면 실제 저장 용량을 계산할 수 없기 때문에 둘 together로 보여 준다.
fn describe_byte_count(bytes: u64) -> String {
    const BYTES_PER_KIB: f64 = 1024.0;
    const BYTES_PER_MIB: f64 = BYTES_PER_KIB * 1024.0;
    const BYTES_PER_GIB: f64 = BYTES_PER_MIB * 1024.0;

    let value = bytes as f64;

    if value < BYTES_PER_KIB {
        format!("{bytes} B")
    } else if value < BYTES_PER_MIB {
        format!("{bytes} B ({:.2} KiB)", value / BYTES_PER_KIB)
    } else if value < BYTES_PER_GIB {
        format!("{bytes} B ({:.2} MiB)", value / BYTES_PER_MIB)
    } else {
        format!("{bytes} B ({:.2} GiB)", value / BYTES_PER_GIB)
    }
}

/// 참/거짓을 한국어 예/아니오 문장으로 바꿔 준다.
fn describe_boolean(value: bool) -> &'static str {
    if value {
        "예"
    } else {
        "아니오"
    }
}
