//! wt-swarm CLI 진입점
//!
//! 전체 실행 흐름:
//! 1. 명령줄 인자(clap)를 해석한다.
//! 2. 현재 디렉터리를 기준으로 Git 저장소 루트와 `.wt-swarm` 경로를 찾는다.
//! 3. `new` / `list` / `logs` / `tui` / `remove` / 내부 `run-worker` 작업을 수행한다.

mod config;
mod runner;
mod tui;
mod worktree;

use std::path::PathBuf;

use anyhow::{Context, Result};
use chrono::Utc;
use clap::{Parser, Subcommand};

use config::{validate_task_name, SwarmPaths};
use runner::{read_default_recent_logs, run_worker_command, spawn_background_task};
use tui::run_tui;
use worktree::{create_worktree, find_repo_root, load_tasks, remove_worktree};

/// 병렬 AI 코딩 에이전트용 Git Worktree 매니저 및 실시간 TUI 대시보드
#[derive(Debug, Parser)]
#[command(name = "wt-swarm", version, about = "병렬 AI 에이전트용 Git Worktree 매니저")]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Debug, Subcommand)]
enum Commands {
    /// 독립된 Git worktree와 브랜치를 만들고 백그라운드 명령을 실행합니다.
    New {
        /// 작업 이름 (영문, 숫자, '-', '_' 사용)
        task_name: String,

        /// worktree 안에서 백그라운드로 실행할 명령
        #[arg(
            long,
            default_value = "echo '작업이 시작되었습니다' && sleep 1 && echo '작업 완료'"
        )]
        cmd: String,

        /// 새 브랜치를 만들 기준 커밋/브랜치 (생략 시 현재 HEAD)
        #[arg(long)]
        base: Option<String>,

        /// 생성 직후 실시간 TUI 대시보드를 바로 엽니다.
        #[arg(long, default_value_t = false)]
        watch: bool,
    },

    /// 등록된 모든 worktree 작업 상태를 표 형태로 출력합니다.
    List,

    /// 특정 작업의 최근 로그(최대 20줄)를 출력합니다.
    Logs {
        /// 조회할 작업 이름
        task_name: String,
    },

    /// 실시간 TUI 대시보드를 엽니다.
    Tui,

    /// 작업 worktree와 작업 기록을 정리합니다.
    Remove {
        /// 정리할 작업 이름
        task_name: String,

        /// 연결된 브랜치도 함께 삭제할지 여부
        #[arg(long, default_value_t = true)]
        remove_branch: bool,
    },

    /// 내부 백그라운드 워커용 숨김 서브커맨드
    #[command(hide = true)]
    RunWorker {
        #[arg(long)]
        repo_root: PathBuf,

        #[arg(long)]
        task: String,

        #[arg(last = true, required = true)]
        command: Vec<String>,
    },
}

/// 현재 작업 디렉터리에서 Git 저장소 루트와 `.wt-swarm` 경로 묶음을 구합니다.
fn resolve_swarm_paths() -> Result<SwarmPaths> {
    let current_dir = std::env::current_dir()
        .context("현재 작업 디렉터리를 확인할 수 없습니다.")?;
    let repo_root = find_repo_root(&current_dir)?;
    Ok(SwarmPaths::from_repo_root(&repo_root))
}

fn handle_new(task_name: &str, cmd: &str, base: Option<&str>, watch: bool) -> Result<()> {
    let paths = resolve_swarm_paths()?;
    let (branch_name, worktree_path) = create_worktree(&paths, task_name, base)?;
    let record = spawn_background_task(&paths, task_name, branch_name.clone(), worktree_path.clone(), cmd)?;

    println!("새 워크트리 작업을 시작했습니다.");
    println!("  작업 이름 : {}", record.task_name);
    println!("  브랜치    : {}", record.branch_name);
    println!("  경로      : {}", record.worktree_path.display());
    println!("  로그 파일 : {}", record.log_path.display());
    println!("  실행 명령 : {}", record.command);
    if let Some(pid) = record.pid {
        println!("  워커 PID  : {pid}");
    }
    println!();
    println!("상태 확인: wt-swarm list | 로그 확인: wt-swarm logs {} | 대시보드: wt-swarm tui", record.task_name);

    if watch {
        run_tui(&paths)?;
    }

    Ok(())
}

fn handle_list() -> Result<()> {
    let paths = resolve_swarm_paths()?;
    let tasks = load_tasks(&paths)?;

    if tasks.is_empty() {
        println!("등록된 워크트리 작업이 없습니다.");
        println!("예시: wt-swarm new demo-task --cmd \"echo hello && sleep 1\"");
        return Ok(());
    }

    let now = Utc::now();
    println!(
        "{:<20} {:<10} {:<10} {:<10} {}",
        "작업 이름", "상태", "실행 시간", "종료 코드", "브랜치"
    );
    println!("{}", "-".repeat(76));

    for task in &tasks {
        let exit_code_text = match task.exit_code {
            Some(code) => code.to_string(),
            None => "-".to_string(),
        };
        println!(
            "{:<20} {:<10} {:<10} {:<10} {}",
            task.task_name,
            task.status.as_label(),
            task.format_elapsed(now),
            exit_code_text,
            task.branch_name
        );
    }

    Ok(())
}

fn handle_logs(task_name: &str) -> Result<()> {
    validate_task_name(task_name)?;
    let paths = resolve_swarm_paths()?;
    let log_path = paths.log_path_for(task_name);
    let lines = read_default_recent_logs(&log_path);

    println!("== {task_name} 최근 로그 ({}줄) ==", lines.len());
    for line in lines {
        println!("{line}");
    }

    Ok(())
}

fn handle_tui() -> Result<()> {
    let paths = resolve_swarm_paths()?;
    run_tui(&paths)
}

fn handle_remove(task_name: &str, remove_branch: bool) -> Result<()> {
    let paths = resolve_swarm_paths()?;
    remove_worktree(&paths, task_name, remove_branch)?;
    println!("작업 '{task_name}' 워크트리와 기록을 정리했습니다.");
    Ok(())
}

fn main() -> Result<()> {
    let cli = Cli::parse();

    match cli.command {
        Commands::New {
            task_name,
            cmd,
            base,
            watch,
        } => handle_new(&task_name, &cmd, base.as_deref(), watch),
        Commands::List => handle_list(),
        Commands::Logs { task_name } => handle_logs(&task_name),
        Commands::Tui => handle_tui(),
        Commands::Remove {
            task_name,
            remove_branch,
        } => handle_remove(&task_name, remove_branch),
        Commands::RunWorker {
            repo_root,
            task,
            command,
        } => {
            let joined_command = command.join(" ");
            run_worker_command(&repo_root, &task, &joined_command)
        }
    }
}
