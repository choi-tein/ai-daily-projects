//! # config
//!
//! 이 모듈은 `wt-swarm` 프로그램에서 "이름 규칙, 저장 경로, 상태 값" 을 정의하는
//! 가장 기초가 되는 부분입니다.
//!
//! 왜 이 파일이 따로_needed_일까요?
//! 프로젝트 여러 파일에 경로 나 문자열 규칙이 흩어지면, 나중에 폴더 구조를 바꾸거나
//! 브랜치 접두사를 바꿀 때마다 모든 코드를 고쳐야 하기 때문입니다.
//! (주의: 위 문장의 오타를 피하기 위해 다시 설명하면, 규칙을 한 곳에 모아두면
//!  수정할 때 이 파일만 고치면 되기 때문에 실수가 줄어듭니다.)
//!
//! 필요한 `Cargo.toml` 의존성:
//! - `anyhow`  : 간단한 에러 처리
//! - `chrono`  : `features = ["serde"]` (시간을 JSON으로 저장하기 위해 필요)
//! - `serde`   : `features = ["derive"]` (구조체를 JSON으로 변환하기 위해 필요)

use anyhow::{bail, Result};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::fmt;
use std::path::{Path, PathBuf};

/// 저장소 안에 만드는 상태 폴더의 이름입니다.
///
/// git 저장소 안, 하지만 `.git` 폴더와 같은 특별한 위치를 쓰지 않고
/// 프로젝트 루트 아래에 일반 폴더를 만듭니다. 이름 앞에 점이 붙어 있어
/// 많은 도구들이처럼 숨김 폴더로 취급됩니다.
pub const STATE_DIR_NAME: &str = ".wt-swarm";

/// 태스크 목록을 저장하는 JSON 파일 이름입니다.
///
/// 실행 중인 태스크, 종료된 태스크의 모든 기록을 이 파일 하나에 저장합니다.
/// JSON을 쓰는 이유는 사람이 직접 열어볼 수 있고, 나중에 파싱이 쉽기 때문입니다.
pub const TASKS_FILE_NAME: &str = "tasks.json";

/// 태스크별 로그 파일을 모아두는 폴더 이름입니다.
pub const LOGS_DIR_NAME: &str = "logs";

/// 각 태스크의 `git worktree`가 위치할 폴더 이름입니다.
pub const WORKTREES_DIR_NAME: &str = "worktrees";

/// 새로 만드는 브랜치 이름에 붙이는 접두사입니다.
///
/// 예: 태스크 이름이 `login-fix` 라면 브랜치는 `wt-swarm/login-fix` 가 됩니다.
/// 접두사를 붙이면 `git branch` 목록에서 도구가 만든 브랜치인지 바로 구분할 수 있습니다.
pub const BRANCH_PREFIX: &str = "wt-swarm/";

/// 화면(TUI)에 표시할 때 한 태스크에서 보여줄 최대 로그 줄 수입니다.
///
/// 로그 파일은 아주 길어질 수 있으므로, 화면에는 일부만 보여주고
/// 전체 내용이 필요하면 로그 파일을 직접 열면 됩니다.
pub const MAX_LOG_LINES: usize = 20;

/// 화면을 다시 그리는 주기(밀리초)입니다.
///
/// 너무 작으면 CPU를 많이 쓰고, 너무 크면 화면이 뚝뚝 끊긴 것처럼 보입니다.
pub const REFRESH_INTERVAL_MS: u64 = 250;

/// 태스크의 현재 상태를 나타내는 값입니다.
///
/// `Copy` 로 표시한 이유는, 이 값이 아주 작은 정열(enum)이라 복사해도
/// 비용이 거의 없고, 복사할 때마다 소유권 이슈를 생각하지 않아도 되기 때문입니다.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TaskStatus {
    /// 아직 실행 중인 상태
    Running,
    /// 명령이 성공적으로 끝난 상태
    Done,
    /// 명령이 실패하거나 프로세스가 비정상 종료된 상태
    Failed,
}

impl TaskStatus {
    /// 상태 이름을 고정된 문자열로 돌려줍니다.
    ///
    /// JSON에 넣을 때와 화면에 보여줄 때 같은 철자를 쓰기 위해 이 함수를
    /// 하나의 근거로 사용합니다.
    pub fn as_label(&self) -> &'static str {
        match self {
            TaskStatus::Running => "running",
            TaskStatus::Done => "done",
            TaskStatus::Failed => "failed",
        }
    }
}

/// `println!("{status}")` 처럼 상태값을 바로 출력할 수 있게 해주는 구현입니다.
impl fmt::Display for TaskStatus {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_label())
    }
}

/// 태스크 하나에 대한 모든 기록을 담는 구조체입니다.
///
/// 이 구조체들이 `tasks.json` 파일에 배열로 저장되어, 프로그램을 ꐤ꠨ ꐠꠁꠃ
/// ꠢꠠꠇ ꠘꠤꠡ꠬ 킬 수 있습니다.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskRecord {
    /// 사용자가 정한 태스크 이름. `validate_task_name` 검사를 통과한 값만 저장됩니다.
    pub task_name: String,
    /// 이 태스크를 위해 만든 브랜치 이름. `BRANCH_PREFIX` 가 포함됩니다.
    pub branch_name: String,
    /// worktree 가 실제로 만들어질(또는 만들어진) 경로
    pub worktree_path: PathBuf,
    /// 이 태스크의 출력(표준출력, 표준에러)을 기록할 로그 파일 경로
    pub log_path: PathBuf,
    /// 실행한 명령 문자열. 화면에 "무엇을 실행했는지" 보여줄 때 씁니다.
    pub command: String,
    /// 현재 상태
    pub status: TaskStatus,
    /// 실행 중인 프로세스 번호(PID). 아직 시작하지 않았거나 이미 종료되면 `None` 입니다.
    pub pid: Option<u32>,
    /// 프로세스가 남긴 종료 코드는 0이면 성공, 0이 아니면 실패입니다.
    /// 아직 종료되지 않았으면 `None` 입니다.
    pub exit_code: Option<i32>,
    /// 작업이 시작된 시각(UTC)
    pub started_at: DateTime<Utc>,
    /// 작업이 끝난 시각(UTC). 아직 실행 중이면 `None` 입니다.
    pub finished_at: Option<DateTime<Utc>>,
}

impl TaskRecord {
    /// 주어진 시각 기준으로 이 태스크가 몇 초 동안 진행되었는지 계산합니다.
    ///
    /// - 이미 끝난 태스크: `finished_at - started_at`
    /// - 아직 실행 중인 태스크: `현재시각 - started_at`
    ///
    /// 시스템 시계가 바뀌어 음수가 나올 수 있으므로, 그런 경우는 0으로 막습니다.
    /// 이렇게 해야 화면에 "-00:12" 같은 말이 안 되는 시간이 뜨지 않습니다.
    pub fn elapsed_seconds(&self, now: DateTime<Utc>) -> i64 {
        let end = self.finished_at.unwrap_or(now);
        let seconds = (end - self.started_at).num_seconds();
        if seconds < 0 {
            0
        } else {
            seconds
        }
    }

    /// 경과 시간을 읽기 쉬운 문자열로 바꾸습니다.
    ///
    /// - 1시간 미만이면 `MM:SS`  (예: `07:05`)
    /// - 1시간 이상이면 `HH:MM:SS` (예: `01:07:05`)
    ///
    /// 자릿수를 0으로 채워두면 표가 흔들리지 않아서 가독성이 좋아집니다.
    pub fn format_elapsed(&self, now: DateTime<Utc>) -> String {
        let total = self.elapsed_seconds(now);
        let hours = total / 3600;
        let minutes = (total % 3600) / 60;
        let seconds = total % 60;

        if hours > 0 {
            format!("{:02}:{:02}:{:02}", hours, minutes, seconds)
        } else {
            format!("{:02}:{:02}", minutes, seconds)
        }
    }
}

/// 프로젝트에서 쓰는 모든 경로를 한 번에 계산해두는 구조체입니다.
///
/// 저장소 위치를 한 번만 알면, 로그 폴더와 worktree 폴더 경로도
/// 이 구조체에서 만들어지므로 경로 조립 실수를 줄일 수 있습니다.
#[derive(Debug, Clone)]
pub struct SwarmPaths {
    /// git 저장소의 루트 경로
    pub repo_root: PathBuf,
    /// `.wt-swarm` 폴더 경로
    pub state_dir: PathBuf,
    /// `tasks.json` 파일 경로
    pub tasks_file: PathBuf,
    /// 로그를 모아두는 폴더 경로
    pub logs_dir: PathBuf,
    /// worktree들을 모아두는 폴더 경로
    pub worktrees_dir: PathBuf,
}

impl SwarmPaths {
    /// 저장소 루트 경로로부터 나머지 경로를 모두 만듭니다.
    ///
    /// `join` 을 쓰는 이유: 운영체제별로 경로 구분자가 다릅니다.
    /// Windows는 `\`, 유닉스류는 `/` 를 쓰는데, `Path::join` 이 자동으로
    /// 맞는 구분자를 사용하므로 플랫폼-independent 코드가 됩니다.
    pub fn from_repo_root(repo_root: &Path) -> Self {
        let state_dir = repo_root.join(STATE_DIR_NAME);
        Self {
            tasks_file: state_dir.join(TASKS_FILE_NAME),
            repo_root: repo_root.to_path_buf(),
            logs_dir: state_dir.join(LOGS_DIR_NAME),
            worktrees_dir: state_dir.join(WORKTREES_DIR_NAME),
            state_dir,
        }
    }

    /// 태스크 이름에 해당하는 로그 파일 경로를 만듭니다.
    ///
    /// 파일 이름에 확장자를 붙이면 "이건 로그 파일" 이라는 것을 바로 알 수 있습니다.
    pub fn log_path_for(&self, task_name: &str) -> PathBuf {
        self.logs_dir.join(format!("{task_name}.log"))
    }

    /// 태스크 이름에 해당하는 worktree 디렉터리 경로를 만듭니다.
    pub fn worktree_path_for(&self, task_name: &str) -> PathBuf {
        self.worktrees_dir.join(task_name)
    }

    /// 태스크 이름에 해당하는 브랜치 이름을 만듭니다.
    ///
    /// 이 함수는 `&self` 를 받지 않는 정적 함수입니다.
    /// 왜냐하면 브랜치 이름은 저장소 경로와 상관없이 태스크 이름에만
    /// 의존하기 때문입니다.
    pub fn branch_name_for(task_name: &str) -> String {
        format!("{BRANCH_PREFIX}{task_name}")
    }
}

/// 태스크 이름 안에서도 쓰면 안 되는 문자만 판단하는 작은 도우미 함수.
///
/// 허용되는 문자는 영어 대소문자, 숫자, 하이픈(-), 밑줄(_) 뿐입니다.
/// 다른 문자를 넣으면 브랜치 이름이나 파일 이름에서 문제가 생길 수 있습니다.
fn is_allowed_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '-' || c == '_'
}

/// 태스크 이름이 안전한지 검사합니다.
///
/// 이 검사를 하는 이유는, 태스크 이름이 그대로
/// 1) git 브랜치 이름, 2) 폴더 이름, 3) 파일 이름 으로 사용되기 때문입니다.
/// 따라서 운영체제나 git이 좋아하는 문자만allowed 합니다.
///
/// 성공하면 `Ok(())`, 실패하면 "왜 안 되는지" 와 "어떻게 고치면 되는지" 를
/// 알려주는 한국어 에러를 돌려줍니다.
pub fn validate_task_name(task_name: &str) -> Result<()> {
    // 1) 이름이 비어 있으면 어떤 경로도 브랜치도 만들 수 없습니다.
    if task_name.is_empty() {
        bail!("태스크 이름이 비어 있습니다. 예: wt-swarm add login-fix 처럼 이름을 하나 정해 주세요.");
    }

    // 2) '-' 로 시작하는 이름은 git에서 옵션처럼 해석될 수 있어 위험합니다.
    if task_name.starts_with('-') {
        bail!(
            "태스크 이름 '{task_name}' 은(는) '-' 로 시작할 수 없습니다. \
             git이 옵션으로 착각할 수 있기 때문입니다. 문자나 숫자로 시작하는 이름을 써 주세요."
        );
    }

    // 3) '..' 는 상위 폴더로 올라가는 의미라서, 다른 위치를 건드릴 수 있습니다.
    if task_name.contains("..") {
        bail!(
            "태스크 이름 '{task_name}' 에 '..' 를 포함할 수 없습니다. \
             다른 폴더를 가리키는 경로가 되어 버리기 때문입니다. 점(.)은 이름에 쓰지 말아 주세요."
        );
    }

    // 4) 점으로 시작하는 이름은 숨김 파일이 되어 찾기 어려우므로 막습니다.
    if task_name.starts_with('.') {
        bail!(
            "태스크 이름 '{task_name}' 은(는) '.' 로 시작할 수 없습니다. \
             숨김 파일이 되어 잘 보이기 때문입니다. 문자나 숫자로 시작하는 이름을 써 주세요."
        );
    }

    // 5) 허용된 문자만 남아 있는지 확인합니다.
    //    첫 번째 문제 문자를 찾아서 에러 메시지에 직접 알려주면 고치기 훨씬 쉽습니다.
    if let Some(bad) = task_name.chars().find(|c| !is_allowed_char(*c)) {
        bail!(
            "태스크 이름 '{task_name}' 에 허용되지 않는 문자 {bad:?} 가 있습니다. \
             영어 대소문자, 숫자, 하이픈(-), 밑줄(_) 만 사용할 수 있습니다. \
             예: login-fix, agent_2 처럼 써 주세요."
        );
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;

    // 테스트에서 쓰기 편하게 "연월일 시분초" 로 UTC 시각을 만드는 도우미
    fn utc(y: i32, mo: u32, d: u32, h: u32, mi: u32, s: u32) -> DateTime<Utc> {
        Utc.with_ymd_and_hms(y, mo, d, h, mi, s).single().expect("테스트용 시각은 항상 유효해야 함")
    }

    // 경과 시간 계산을 편하게 위해 최소한의 TaskRecord 를 만드는 도우미
    fn record(started_at: DateTime<Utc>, finished_at: Option<DateTime<Utc>>) -> TaskRecord {
        TaskRecord {
            task_name: "demo".to_string(),
            branch_name: SwarmPaths::branch_name_for("demo"),
            worktree_path: PathBuf::from("demo"),
            log_path: PathBuf::from("demo.log"),
            command: "echo hello".to_string(),
            status: TaskStatus::Running,
            pid: None,
            exit_code: None,
            started_at,
            finished_at,
        }
    }

    #[test]
    fn validate_accepts_safe_names() {
        for name in ["a", "login-fix", "agent_2", "API99", "A-b_c"] {
            assert!(
                validate_task_name(name).is_ok(),
                "이 이름은 통과해야 하는데 실패했습니다: {name}"
            );
        }
    }

    #[test]
    fn validate_rejects_empty_name() {
        let err = validate_task_name("").expect_err("빈 이름은 실패해야 합니다");
        assert!(err.to_string().contains("비어"), "에러 메시지에 이유가 있어야 함");
    }

    #[test]
    fn validate_rejects_leading_dash() {
        let err = validate_task_name("-task").expect_err("'-task' 는 실패해야 합니다");
        assert!(err.to_string().contains("'-'"), "어떤 문자 문제인지 알려야 함");
    }

    #[test]
    fn validate_rejects_dot_dot() {
        assert!(validate_task_name("..").is_err());
        assert!(validate_task_name("a..b").is_err());
        assert!(validate_task_name(".hidden").is_err());
    }

    #[test]
    fn validate_rejects_space_and_symbols() {
        for name in ["my task", "task/name", "task#1", "task.name", "task+1"] {
            assert!(
                validate_task_name(name).is_err(),
                "이 이름은 실패해야 합니다: {name}"
            );
        }
    }

    #[test]
    fn elapsed_is_zero_before_anything_happens() {
        let start = utc(2024, 1, 1, 0, 0, 0);
        let rec = record(start, None);
        assert_eq!(rec.elapsed_seconds(start), 0);
        assert_eq!(rec.format_elapsed(start), "00:00");
    }

    #[test]
    fn elapsed_formats_minutes_and_seconds() {
        let start = utc(2024, 1, 1, 0, 0, 0);
        let rec = record(start, None);

        assert_eq!(rec.elapsed_seconds(utc(2024, 1, 1, 0, 0, 59)), 59);
        assert_eq!(rec.format_elapsed(utc(2024, 1, 1, 0, 0, 59)), "00:59");

        assert_eq!(rec.elapsed_seconds(utc(2024, 1, 1, 0, 1, 5)), 65);
        assert_eq!(rec.format_elapsed(utc(2024, 1, 1, 0, 1, 5)), "01:05");
    }

    #[test]
    fn elapsed_switches_to_hours_format() {
        let start = utc(2024, 1, 1, 0, 0, 0);
        let rec = record(start, None);

        assert_eq!(rec.elapsed_seconds(utc(2024, 1, 1, 1, 0, 0)), 3600);
        assert_eq!(rec.format_elapsed(utc(2024, 1, 1, 1, 0, 0)), "01:00:00");

        assert_eq!(rec.format_elapsed(utc(2024, 1, 1, 1, 1, 1)), "01:01:01");
    }

    #[test]
    fn finished_task_ignores_now() {
        let start = utc(2024, 1, 1, 0, 0, 0);
        let end = utc(2024, 1, 1, 0, 2, 30);
        let rec = record(start, Some(end));

        // 지금 시각이 아무리 지나도, 끝난 태스크의 시간은 변하지 않아야 합니다.
        assert_eq!(rec.elapsed_seconds(utc(2030, 5, 5, 5, 5, 5)), 150);
        assert_eq!(rec.format_elapsed(utc(2030, 5, 5, 5, 5, 5)), "02:30");
    }

    #[test]
    fn elapsed_never_goes_negative() {
        let start = utc(2024, 1, 1, 0, 0, 0);
        let rec = record(start, Some(utc(2023, 1, 1, 0, 0, 0)));
        assert_eq!(rec.elapsed_seconds(start), 0);
        assert_eq!(rec.format_elapsed(start), "00:00");
    }

    #[test]
    fn branch_name_uses_prefix() {
        assert_eq!(SwarmPaths::branch_name_for("login-fix"), "wt-swarm/login-fix");
    }
}
