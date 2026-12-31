//! 백그라운드 작업 실행과 로그 조회를 담당하는 모듈 (`runner.rs`).
//!
//! ## 이 모듈이 하는 일
//!
//! 1. [`spawn_background_task`]
//!    작업 디렉터리(git worktree) 안에서 사용자 명령을 "백그라운드"로 띄운다.
//!    명령을 직접 실행하는 대신, 지금 실행 중인 wt-swarm 바이너리 자신을
//!    `wt-swarm run-worker ...` 형태로 다시 실행시켜 워커 역할을 시킨다.
//!    (자기 재실행, self-invocation 이라고 부른다.)
//!
//! 2. [`run_worker_command`]
//!    위에서 띄운 워커가 실제로 하는 일이다.
//!    `sh -c "<명령>"` 을 작업 디렉터리에서 실행하고 stdout/stderr 을 로그 파일로
//!    모은 뒤, 종료 코드에 따라 작업 상태를 `Done` 또는 `Failed` 로 갱신한다.
//!
//! 3. [`read_recent_logs`] / [`read_default_recent_logs`]
//!    로그 파일의 마지막 n줄을 "오래된 줄 -> 최신 줄" 순서로 돌려준다.
//!
//! ## 가정하는 외부 API
//!
//! `crate::config`
//! - `MAX_LOG_LINES: usize` : 기본적으로 보여 줄 로그 줄 수.
//! - `SwarmPaths`
//!   - `repo_root: PathBuf` 필드
//!   - `SwarmPaths::from_repo_root(repo_root: &Path) -> SwarmPaths`
//!   - `paths.log_path(task_name: &str) -> PathBuf`       // 작업 로그 파일 경로
//!   - `paths.worktree_path(task_name: &str) -> PathBuf`  // 작업 디렉터리 경로
//! - `TaskRecord` : `name`, `branch`, `command`, `worktree_path`, `log_path`,
//!   `status`, `started_at`, `finished_at`, `exit_code`, `pid` 필드를 가진 구조체.
//! - `TaskStatus` : `Running`, `Done`, `Failed` 같은 상태 값.
//!
//! `crate::worktree`
//! - `upsert_task(paths: &SwarmPaths, record: TaskRecord) -> Result<()>`
//! - `update_task_status(paths: &SwarmPaths, task_name: &str, status: TaskStatus,
//!   exit_code: Option<i32>, finished_at: Option<DateTime<Utc>>) -> Result<()>`

use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use anyhow::{bail, Context, Result};
use chrono::Utc;

use crate::config::{MAX_LOG_LINES, SwarmPaths, TaskRecord, TaskStatus};
use crate::worktree::{update_task_status, upsert_task};

/// 백그라운드 워커 프로세스를 새로 띄우고, 작업 기록(`TaskRecord`)을 만들어 돌려준다.
///
/// 이 함수는 명령이 끝날 때까지 기다리지 않는다. (일단 띄우고 바로 돌려준다.)
/// 워커 프로세스의 종료를 기다이는 일은 워커 자신이 [`run_worker_command`] 안에서 하고,
/// 그 결과를 로그 파일과 작업 기록으로 남긴다.
///
/// # 인자
///
/// - `paths`: 저장소 경로와 로그/작업 디렉터리 정보를 담고 있는 경로 설정 값.
/// - `task_name`: 작업 이름. 로그 파일 이름과 작업 기록의 식별자로 쓰인다.
/// - `branch_name`: 이 작업에서 사용할 브랜치 이름.
/// - `worktree_path`: 명령을 실행할 작업 디렉터리(git worktree) 경로.
/// - `command_str`: 사용자가 입력한 셸 명령 문자열.
pub fn spawn_background_task(
    paths: &SwarmPaths,
    task_name: &str,
    branch_name: String,
    worktree_path: PathBuf,
    command_str: &str,
) -> Result<TaskRecord> {
    // 빈 명령은 워커를 띄워 볼 필요가 없으므로 미리 막는다.
    if command_str.trim().is_empty() {
        bail!("실행할 명령이 비어 있습니다. (작업 이름: {task_name})");
    }

    // 지금 실행 중인 wt-swarm 바이너리 자신의 경로를 구한다.
    // 이 경로를 다시 실행시켜 "워커" 모드로 동작하게 만든다.
    let current_exe = std::env::current_exe()
        .context("현재 실행 중인 wt-swarm 바이너리 경로를 찾을 수 없습니다.")?;

    // 로그 파일이 들어갈 디렉터리가 아직 없으면 미리 만들어 둔다.
    let log_path = paths.log_path_for(task_name);
    if let Some(parent) = log_path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent)
                .with_context(|| format!("로그 디렉터리를 만들 수 없습니다: {}", parent.display()))?;
        }
    }

    // 아직 실행 전이므로 상태는 Running, 종료 시각/종료 코드는 아직 없다.
    let record = TaskRecord {
        task_name: task_name.to_string(),
        branch_name,
        command: command_str.to_string(),
        worktree_path: worktree_path.clone(),
        log_path: log_path.clone(),
        status: TaskStatus::Running,
        started_at: Utc::now(),
        finished_at: None,
        exit_code: None,
        pid: None,
    };

    // 워커 프로세스 시작:
    //   wt-swarm run-worker --repo-root <저장소> --task <작업 이름> -- "<사용자 명령>"
    let child = Command::new(current_exe)
        .arg("run-worker")
        .arg("--repo-root")
        .arg(&paths.repo_root)
        .arg("--task")
        .arg(task_name)
        .arg("--")
        .arg(command_str)
        .current_dir(&worktree_path)
        // 부모 터미널에 영향을 주지 않도록 표준 입출력은 전부 닫는다.
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .with_context(|| {
            format!("백그라운드 워커를 시작할 수 없습니다. (작업 이름: {task_name})")
        })?;

    // 프로세스 번호(pid)를 기록에 남긴다. 이후 "실행 중인지"를 확인할 때 쓸 수 있다.
    let mut record = record;
    record.pid = Some(child.id());
    // child 값을dropping 해도 자식 프로세스가 죽지는 않는다. (우리는 기다리지 않는다.)
    drop(child);

    upsert_task(paths, record.clone()).context("작업 기록을 저장할 수 없습니다.")?;

    Ok(record)
}

/// 워커 모드에서 실제 사용자 명령을 실행하고, 끝난 뒤 작업 상태를 기록한다.
///
/// [`spawn_background_task`] 가 띄운 자식 프로세스가 이 함수를 호출한다.
/// stdout/stderr 는 모두 로그 파일로 몰아넣기 때문에, 사용자는 나중에 로그 파일을
/// 열어 결과를 확인할 수 있다.
///
/// 주의: 이 함수는 "성공/실패"와 관계없이 [`anyhow::Result`] 는 [`Result::Ok`] 를
/// 돌려준다. 왜냐하면 실패는 로그 파일과 작업 기록(`Failed`)으로 이미 남았기 때문에,
/// 워커 프로세스는 조용히 정상 종료해야 하기 때문이다.
pub fn run_worker_command(repo_root: &Path, task_name: &str, command_str: &str) -> Result<()> {
    let paths = SwarmPaths::from_repo_root(repo_root);

    let log_path = paths.log_path_for(task_name);
    let worktree_path = paths.worktree_path_for(task_name);

    // 로그 디렉터리가 없으면 만들어 둔다. (안전장치)
    if let Some(parent) = log_path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent)
                .with_context(|| format!("로그 디렉터리를 만들 수 없습니다: {}", parent.display()))?;
        }
    }

    // 로그 파일은 매번 새로 만든다. (truncate = 기존 내용 지우고 다시 쓰기)
    let mut log_file = OpenOptions::new()
        .create(true)
        .truncate(true)
        .write(true)
        .open(&log_path)
        .with_context(|| format!("로그 파일을 열 수 없습니다: {}", log_path.display()))?;

    // stdout 과 stderr 는 서로 다른 파일 핸들이 필요하므로 핸들을 복제한다.
    let stdout_handle = log_file
        .try_clone()
        .context("로그 파일 핸들을 복사할 수 없습니다. (stdout 용도)")?;
    let stderr_handle = log_file
        .try_clone()
        .context("로그 파일 핸들을 복사할 수 없습니다. (stderr 용도)")?;

    // `sh -c "<명령>"` 을 작업 디렉터리에서 실행한다.
    // spawn 은 프로세스를 "띄우는" 것, wait 은 "끝날 때까지 기다리는" 것이다.
    let run_result = Command::new("sh")
        .arg("-c")
        .arg(command_str)
        .current_dir(&worktree_path)
        .stdin(Stdio::null())
        .stdout(Stdio::from(stdout_handle))
        .stderr(Stdio::from(stderr_handle))
        .spawn()
        .and_then(|mut child| child.wait());

    match run_result {
        Ok(status) => {
            // status.code() 는 종료 코드를 알려준다. (신호로 죽은 경우 None)
            let exit_code = status.code();
            // status.success() 는 "종료 코드가 Some(0)" 일 때만 true 이다.
            let final_status = if status.success() {
                TaskStatus::Done
            } else {
                TaskStatus::Failed
            };

            // 상태 저장에 실패해도 워커를 실패로 바꾸지는 않는다. (로그로만 남긴다.)
            if let Err(err) = update_task_status(
                &paths,
                task_name,
                final_status,
                exit_code,
                Some(Utc::now()),
            ) {
                eprintln!("작업 상태를 저장하지 못했습니다. (작업: {task_name}) 오류: {err}");
            }
        }
        Err(err) => {
            // `sh` 실행 실패 یا 종료 상태를 읽지 못한 경우:
            // 원인을 로그 파일에 남기고, 종료 코드는 모르므로 None 으로 실패 기록한다.
            if let Err(write_err) = writeln!(
                log_file,
                "[wt-swarm] 명령을 시작하지 못했거나 종료 상태를 읽지 못했습니다: {err}"
            ) {
                eprintln!("로그 파일에 오류 메시지를 쓰지 못했습니다: {write_err}");
            }

            if let Err(update_err) = update_task_status(
                &paths,
                task_name,
                TaskStatus::Failed,
                None,
                Some(Utc::now()),
            ) {
                eprintln!("작업 상태를 저장하지 못했습니다. (작업: {task_name}) 오류: {update_err}");
            }
        }
    }

    Ok(())
}

/// 로그 파일의 마지막 `max_lines` 줄을 오래된 줄부터 최신 줄 순서로 읽어 돌려준다.
///
/// - 파일이 없으면 "(아직 로그 출력이 없습니다.)" 를 돌려준다.
/// - 파일은 있는데 내용이 없으면 "(로그가 비어 있습니다.)" 를 돌려준다.
/// - UTF-8 이 아닌 바이트가 섞여 있어도_program_ 이 죽지 않도록 글자 손실(lossy)
///   변환으로 안전하게 읽는다.
pub fn read_recent_logs(log_path: &Path, max_lines: usize) -> Vec<String> {
    // 아직 워커가 로그 파일도 만들지 않았다면 아래 안내 문구를 보여 준다.
    if !log_path.exists() {
        return vec!["(아직 로그 출력이 없습니다.)".to_string()];
    }

    let file = match File::open(log_path) {
        Ok(file) => file,
        Err(err) => return vec![format!("(로그 파일을 열 수 없습니다: {err})")],
    };

    let mut reader = BufReader::new(file);
    let mut buffer: Vec<u8> = Vec::new();
    let mut lines: Vec<String> = Vec::new();

    // 한 줄씩 개행 문자(b'\n')까지 읽어온다.
    loop {
        buffer.clear();
        match reader.read_until(b'\n', &mut buffer) {
            // 0 바이트 읽으면 파일의 끝이다.
            Ok(0) => break,
            Ok(_) => {
                // 끝의 개행/캐리지리턴 문자는 보기 쉽게 제거한다.
                let text = String::from_utf8_lossy(&buffer);
                let trimmed = text.trim_end_matches(|c| c == '\n' || c == '\r');
                lines.push(trimmed.to_string());
            }
            Err(err) => {
                // 읽기 중 오류가 나면 전체를 버리지 않고 안내 줄만 넣고 멈춘다.
                lines.push(format!("(로그 줄을 읽지 못했습니다: {err})"));
                break;
            }
        }
    }

    if lines.is_empty() {
        return vec!["(로그가 비어 있습니다.)".to_string()];
    }

    // 0줄을 요구하는CALL 하면 아무것도 안 보이므로 최소 1줄은 보여 준다.
    let max_lines = max_lines.max(1);
    // 전체 개수에서 desired 개수를 빼면 "오래된 줄"의 시작 위치가 된다.
    // split_off 는 그 위치부터 끝까지(즉 최신 쪽 줄들)를 따로 떼어 돌려준다.
    let start = lines.len().saturating_sub(max_lines);
    lines.split_off(start)
}

/// 설정에 정해진 기본 줄 수(`MAX_LOG_LINES`)로 최근 로그를 읽어온다.
///
/// 대개 화면에 "최근 로그"를 보여 줄 때 이 함수를 사용한다.
pub fn read_default_recent_logs(log_path: &Path) -> Vec<String> {
    read_recent_logs(log_path, MAX_LOG_LINES)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    /// 테스트 이름과 프로세스 번호를 섞어, 서로 겹치지 않는 임시 파일 경로를 만든다.
    fn temp_log_path(tag: &str) -> PathBuf {
        let mut path = std::env::temp_dir();
        path.push(format!("wt-swarm-runner-{tag}-{}.log", std::process::id()));
        path
    }

    #[test]
    fn read_recent_logs_reports_placeholder_when_file_is_missing() {
        let path = temp_log_path("missing");
        // 이전 실행의 잔여물이 테스트 결과를 바꾸지 않도록 미리 지운다.
        let _ = fs::remove_file(&path);

        let lines = read_recent_logs(&path, 5);

        assert_eq!(lines, vec!["(아직 로그 출력이 없습니다.)".to_string()]);
    }

    #[test]
    fn read_recent_logs_reports_placeholder_when_file_is_empty() {
        let path = temp_log_path("empty");
        File::create(&path).expect("빈 로그 파일을 만들 수 없습니다.");

        let lines = read_recent_logs(&path, 5);

        assert_eq!(lines, vec!["(로그가 비어 있습니다.)".to_string()]);

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn read_recent_logs_returns_only_the_tail_in_chronological_order() {
        let path = temp_log_path("many-lines");
        {
            let mut file = File::create(&path).expect("로그 파일을 만들 수 없습니다.");
            for index in 1..=30 {
                writeln!(file, "line-{index}").expect("로그를 쓸 수 없습니다.");
            }
        }

        // 30줄 중 마지막 20줄만, 오래된 줄부터 최신 줄 순서로 받아야 한다.
        let lines = read_recent_logs(&path, 20);
        assert_eq!(lines.len(), 20);
        assert_eq!(lines.first().map(String::as_str), Some("line-11"));
        assert_eq!(lines.last().map(String::as_str), Some("line-30"));

        // 요구한 줄 수보다 로그가 적으면 전체를 그대로 돌려준다.
        let all = read_recent_logs(&path, 100);
        assert_eq!(all.len(), 30);
        assert_eq!(all.first().map(String::as_str), Some("line-1"));
        assert_eq!(all.last().map(String::as_str), Some("line-30"));

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn read_default_recent_logs_uses_configured_limit() {
        let path = temp_log_path("default-limit");
        {
            let mut file = File::create(&path).expect("로그 파일을 만들 수 없습니다.");
            for index in 1..=10 {
                writeln!(file, "default-{index}").expect("로그를 쓸 수 없습니다.");
            }
        }

        // 기본값으로 읽었을 때 1줄 이상, 그리고 설정 값보다 많지 않아야 한다.
        let lines = read_default_recent_logs(&path);
        assert!(!lines.is_empty());
        assert!(lines.len() <= MAX_LOG_LINES);

        let _ = fs::remove_file(&path);
    }
}
