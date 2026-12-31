//! 작업 트리(worktree)와 작업 기록 파일(tasks.json)을 관리하는 모듈입니다.
//!
//! 이 모듈은 다음 두 가지 일을 차례대로 수행합니다.
//!
//! 1. git 저장소 안에 격리된 작업 폴더(worktree)를 만들고, 다 쓴 뒤 지우는 일.
//! 2. 각 작업의 이름/상태/종료 코드를 JSON 파일에 기록하고 다시 읽어 오는 일.
//!
//! 참고: 경로와 작업 기록의 자료 구조는 `crate::config` 에 정의되어 있다고 가정합니다.
//! - `SwarmPaths`: `state_dir`, `logs_dir`, `worktrees_dir` 경로를 알려주는 구조체
//! - `TaskRecord`: 한 작업에 대한 기록 (`task_name`, `status`, `exit_code`, `finished_at`)
//! - `TaskStatus`: 작업 상태 (`Pending`, `Running`, `Done`, `Failed` 등)
//! - `validate_task_name`: 작업 이름에 사용할 수 없는 문자가 있는지 확인하는 함수

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

use anyhow::{bail, Context, Result};
use chrono::Utc;

use crate::config::{validate_task_name, SwarmPaths, TaskRecord, TaskStatus};

/// 작업 기록이 저장되는 파일 이름입니다.
const TASKS_FILE_NAME: &str = "tasks.json";

/// 작업 이름으로 브랜치 이름을 만드는 규칙입니다.
/// 예: `fix-login` -> `wt/fix-login`
const BRANCH_PREFIX: &str = "wt/";

/// `tasks.json` 파일의 전체 경로를 만들어 돌려줍니다.
///
/// 별도 저장 경로를 정하지 않고 `state_dir` 안에 같이 두므로,
/// 상태 폴더만 통째로 복사하면 모든 기록이 함께 옮아 갑니다.
fn tasks_file_path(paths: &SwarmPaths) -> PathBuf {
    paths.state_dir.join(TASKS_FILE_NAME)
}

/// 작업 이름에 대응하는 브랜치 이름을 만들어 돌려줍니다.
fn branch_name_for(task_name: &str) -> String {
    format!("{BRANCH_PREFIX}{task_name}")
}

/// 작업 이름에 대응하는 작업 트리 폴더 경로를 만들어 돌려줍니다.
fn worktree_path_for(paths: &SwarmPaths, task_name: &str) -> PathBuf {
    paths.worktrees_dir.join(task_name)
}

/// 현재 상태 폴더 기준으로 git 저장소 최상위 경로를 찾아 돌려줍니다.
///
/// 상태 폴더가 아직 없다면(첫 실행) 현재 작업 디렉터리를 기준으로 확인합니다.
fn repo_root_for(paths: &SwarmPaths) -> Result<PathBuf> {
    let start_dir = if paths.state_dir.exists() {
        paths.state_dir.as_path()
    } else {
        Path::new(".")
    };
    find_repo_root(start_dir)
}

/// `start_dir`이 속한 git 저장소의 최상위(루트) 경로를 찾아 돌려줍니다.
///
/// `git -C <start_dir> rev-parse --show-toplevel` 명령을 실행하고,
/// 출력된 경로 양쪽의 빈 문자열과 줄바꿈을 잘라서 `PathBuf`로 돌려줍니다.
///
/// # 오류
/// git 명령 실행에 실패했거나, git 저장소가 아니면 한국어 오류 메시지를 돌려줍니다.
pub fn find_repo_root(start_dir: &Path) -> Result<PathBuf> {
    let output = Command::new("git")
        .arg("-C")
        .arg(start_dir)
        .arg("rev-parse")
        .arg("--show-toplevel")
        .output()
        .with_context(|| format!("git 명령을 실행하지 못했습니다 (경로: {})", start_dir.display()))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        bail!(
            "git 저장소가 아닙니다 (경로: {}): {}",
            start_dir.display(),
            stderr.trim()
        );
    }

    let stdout = String::from_utf8_lossy(&output.stdout);
    let root = stdout.trim();

    if root.is_empty() {
        bail!("git 저장소 최상위 경로를 비어 있어서 찾을 수 없습니다 (경로: {})", start_dir.display());
    }

    Ok(PathBuf::from(root))
}

/// 스웜이 사용하는 상태 폴더들을 필요하면 만들어줍니다.
///
/// `state_dir`, `logs_dir`, `worktrees_dir` 세 폴더를 모두 확인하고,
/// 없으면 새로 만듭니다. 이미 있으면 아무 일도 하지 않습니다.
pub fn ensure_state_dirs(paths: &SwarmPaths) -> Result<()> {
    for dir in [&paths.state_dir, &paths.logs_dir, &paths.worktrees_dir] {
        fs::create_dir_all(dir)
            .with_context(|| format!("폴더를 만들지 못했습니다: {}", dir.display()))?;
    }
    Ok(())
}

/// 저장된 모든 작업 기록을 읽어 옵니다.
///
/// 기록 파일이 아직 없거나 파일이 비어 있으면 빈 목록을 돌려줍니다.
/// (첫 실행에서도 오류가 나지 않도록 한 것입니다.)
pub fn load_tasks(paths: &SwarmPaths) -> Result<Vec<TaskRecord>> {
    let file = tasks_file_path(paths);

    if !file.exists() {
        return Ok(Vec::new());
    }

    let raw = fs::read_to_string(&file)
        .with_context(|| format!("작업 기록 파일을 읽지 못했습니다: {}", file.display()))?;

    if raw.trim().is_empty() {
        return Ok(Vec::new());
    }

    let tasks: Vec<TaskRecord> = serde_json::from_str(&raw)
        .with_context(|| format!("작업 기록 JSON을 해석하지 못했습니다: {}", file.display()))?;

    Ok(tasks)
}

/// 작업 기록 목록을 JSON 파일에 저장합니다.
///
/// 중간에 파일이 끊기는 것을 막기 위해 두 단계로 저장합니다.
/// 1. 같은 폴더에 `tasks.json.tmp` 임시 파일로 먼저 쓴다.
/// 2. 임시 파일을 `tasks.json`으로 이름바꾼다(rename).
///
/// 폴더가 없으면 먼저 만들어줍니다.
pub fn save_tasks(paths: &SwarmPaths, tasks: &[TaskRecord]) -> Result<()> {
    let file = tasks_file_path(paths);

    if let Some(parent) = file.parent() {
        fs::create_dir_all(parent)
            .with_context(|| format!("기록 파일 폴더를 만들지 못했습니다: {}", parent.display()))?;
    }

    // 보기 편하도록 줄바꿈과 들여쓰기가 있는 JSON으로 만듭니다.
    let json = serde_json::to_string_pretty(tasks).context("작업 기록을 JSON으로 바꾸지 못했습니다")?;

    // "tasks.json" -> "tasks.json.tmp" 형태로 임시 파일 이름을 만듭니다.
    let mut tmp_name = file.as_os_str().to_os_string();
    tmp_name.push(".tmp");
    let tmp_file = PathBuf::from(tmp_name);

    fs::write(&tmp_file, json).with_context(|| format!("임시 기록 파일을 쓰지 못했습니다: {}", tmp_file.display()))?;

    fs::rename(&tmp_file, &file)
        .with_context(|| format!("임시 기록 파일을 {} 로 이동하지 못했습니다", file.display()))?;

    Ok(())
}

/// 작업 기록 한 개를 추가하거나 갱신합니다.
///
/// 같은 `task_name` 기록이 이미 있으면 그 항목을 새 기록으로 바꾸고,
/// 없으면 목록 맨 뒤에 새로 추가한 뒤 저장합니다.
pub fn upsert_task(paths: &SwarmPaths, record: TaskRecord) -> Result<()> {
    let mut tasks = load_tasks(paths)?;

    let task_name = record.task_name.clone();

    match tasks.iter_mut().find(|task| task.task_name == task_name) {
        Some(existing) => {
            *existing = record;
        }
        None => {
            tasks.push(record);
        }
    }

    save_tasks(paths, &tasks)
}

/// 특정 작업의 상태, 종료 코드, 종료 시각을 갱신합니다.
///
/// `finished_at` 을 `Some(Utc::now())` 로 넘기면 "지금 종료됨"을 기록하고,
/// `None` 을 넘기면 아직 끝나지 않은 상태로 둡니다.
///
/// # 오류
/// 해당 `task_name` 기록이 없으면 한국어 오류 메시지를 돌려줍니다.
pub fn update_task_status(
    paths: &SwarmPaths,
    task_name: &str,
    status: TaskStatus,
    exit_code: Option<i32>,
    finished_at: Option<chrono::DateTime<Utc>>,
) -> Result<()> {
    let mut tasks = load_tasks(paths)?;

    let mut found = false;
    for task in tasks.iter_mut() {
        if task.task_name == task_name {
            task.status = status;
            task.exit_code = exit_code;
            task.finished_at = finished_at;
            found = true;
            break;
        }
    }

    if !found {
        bail!("작업 기록을 찾지 못했습니다: {}", task_name);
    }

    save_tasks(paths, &tasks)
}

/// 새 작업 트리를 만들고 브랜치 이름과 폴더 경로를 돌려줍니다.
///
/// 순서:
/// 1. 작업 이름이 규칙에 맞는지 확인한다.
/// 2. 필요한 상태 폴더를 만든다.
/// 3. 브랜치 이름(`wt/<작업 이름>`)과 작업 폴더 경로를 정한다.
/// 4. 같은 이름의 폴더가 이미 있으면 오류를 냈다(덮어쓰지 않음).
/// 5. `git worktree add -b <브랜치> <경로> [<기준 커밋>]` 를 실행한다.
///
/// `base_ref` 를 주면 그 커밋/브랜치를 기준으로, 주지 않으면 현재 `HEAD` 를 기준으로 나옵니다.
pub fn create_worktree(
    paths: &SwarmPaths,
    task_name: &str,
    base_ref: Option<&str>,
) -> Result<(String, PathBuf)> {
    // 작업 이름에 경로 구분자 같은 위험한 문자가 없는지 확인합니다.
    validate_task_name(task_name)?;

    ensure_state_dirs(paths)?;

    let repo_root = repo_root_for(paths)?;
    let branch_name = branch_name_for(task_name);
    let worktree_path = worktree_path_for(paths, task_name);

    if worktree_path.exists() {
        bail!("이미 같은 이름의 작업 폴더가 있습니다: {}", worktree_path.display());
    }

    let mut command = Command::new("git");
    command
        .arg("-C")
        .arg(&repo_root)
        .arg("worktree")
        .arg("add")
        .arg("-b")
        .arg(&branch_name)
        .arg(&worktree_path);

    if let Some(base) = base_ref {
        command.arg(base);
    }

    let output = command
        .output()
        .context("git worktree add 명령을 실행하지 못했습니다")?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        bail!("작업 트리를 만들지 못했습니다 (작업: {}): {}", task_name, stderr.trim());
    }

    Ok((branch_name, worktree_path))
}

/// 작업 트리와 브랜치, 그리고 작업 기록을 함께 정리합니다.
///
/// 순서:
/// 1. 기록 파일에서 해당 작업을 찾고, 없으면 오류를 냈다.
/// 2. 작업 폴더가 있으면 `git worktree remove --force <경로>` 로 지운다.
///    이미 정리되어 있어 실패해도 경고만 출력하고 계속 진행한다.
/// 3. `git worktree prune` 로 남아 있는 registro(등록 정보)를 정리한다.
/// 4. `remove_branch` 가 true 면 `git branch -D <브랜치>` 로 브랜치도 지운다.
///    브랜치가 없어 실패해도 경고만 출력한다.
/// 5. 기록 파일에서 해당 작업을 지우고 저장한다.
pub fn remove_worktree(paths: &SwarmPaths, task_name: &str, remove_branch: bool) -> Result<()> {
    let mut tasks = load_tasks(paths)?;

    // 지울 작업의 목록 위치(인덱스)를 찾습니다.
    let mut index = None;
    for (i, task) in tasks.iter().enumerate() {
        if task.task_name == task_name {
            index = Some(i);
            break;
        }
    }

    let index = match index {
        Some(i) => i,
        None => bail!("작업 기록을 찾지 못했습니다: {}", task_name),
    };

    let repo_root = repo_root_for(paths)?;
    let worktree_path = worktree_path_for(paths, task_name);

    // 1) 작업 폴더 삭제
    if worktree_path.exists() {
        let output = Command::new("git")
            .arg("-C")
            .arg(&repo_root)
            .arg("worktree")
            .arg("remove")
            .arg("--force")
            .arg(&worktree_path)
            .output()
            .context("git worktree remove 명령을 실행하지 못했습니다")?;

        if !output.status.success() {
            // 이미 폴더가 사라졌을 수 있으므로 실패를 오류로 바꾸지 않습니다.
            let stderr = String::from_utf8_lossy(&output.stderr);
            eprintln!(
                "경고: 작업 폴더를 지우지 못했습니다(이미 정리되었을 수 있음): {}",
                stderr.trim()
            );
        }
    }

    // 2) 남아 있는 작업 트리 등록 정보를 정리합니다.
    if let Ok(output) = Command::new("git")
        .arg("-C")
        .arg(&repo_root)
        .arg("worktree")
        .arg("prune")
        .output()
    {
        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            eprintln!("경고: git worktree prune 실행에 실패했습니다: {}", stderr.trim());
        }
    }

    // 3) 브랜치 삭제(선택)
    if remove_branch {
        let branch_name = branch_name_for(task_name);
        let output = Command::new("git")
            .arg("-C")
            .arg(&repo_root)
            .arg("branch")
            .arg("-D")
            .arg(&branch_name)
            .output()
            .context("git branch -D 명령을 실행하지 못했습니다")?;

        if !output.status.success() {
            // 브랜치가 이미 없거나 사용 중일 수 있으므로 경고만 남깁니다.
            let stderr = String::from_utf8_lossy(&output.stderr);
            eprintln!("경고: 브랜치를 지우지 못했습니다: {} ({})", branch_name, stderr.trim());
        }
    }

    // 4) 기록에서 삭제하고 저장합니다.
    tasks.remove(index);
    save_tasks(paths, &tasks)?;

    Ok(())
}
