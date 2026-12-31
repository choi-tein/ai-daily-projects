//! # wt-swarm TUI (터미널 실시간 대시보드)
//!
//! 이 모듈은 `ratatui`를 사용해서 터미널 한 화면에 작업 목록과 최근 로그를 표시합니다.
//!
//! 화면 구성
//! - 위쪽(Header)  : 프로그램 제목과 작업 요약(실행 중 / 완료 / 실패 개수)
//! - 가운데(Main)  : 왼쪽 45%는 작업 목록, 오른쪽 55%는 선택한 작업의 최근 로그
//! - 아래쪽(Footer): 키보드 조작 안내 문구
//!
//! 동작 방식
//! 1. [`DashboardState`]가 "지금 화면에 보여줄 데이터"를 들고 있습니다.
//! 2. [`DashboardState::refresh`]가 작업 목록(`worktree::load_tasks`)과 로그
//!    (`runner::read_recent_logs`)를 디스크에서 다시 읽어 상태를 채웁니다.
//! 3. [`render_dashboard`]는 상태값을 "그리기만" 합니다 (계산하지 않음).
//! 4. [`run_tui`]가 키보드 입력을 기다리면서 [`REFRESH_INTERVAL_MS`] 마다
//!    2~3단계를 반복합니다.
//!
//! 다른 모듈에서 가져오는 값 (컴파일을 위해 다음 형태를 가정합니다)
//! - `crate::config`
//!   - `MAX_LOG_LINES`: 로그 패널에 보여줄 최대 줄 수 (현재 20줄)
//!   - `REFRESH_INTERVAL_MS`: 화면 자동 갱신 주기 (밀리초)
//!   - `SwarmPaths`: 워크트리/로그 등이 놓인 경로 정보
//!   - `TaskRecord { name: String, branch: String, status: TaskStatus,
//!                    started_at: DateTime<Utc>, finished_at: Option<DateTime<Utc>> }`
//!   - `TaskStatus`: `Running` / `Done` / `Failed` (값 복사가 가능한 `Copy` 타입 가정)
//! - `crate::worktree::load_tasks(&SwarmPaths) -> Result<Vec<TaskRecord>>`
//! - `crate::runner::read_recent_logs(&SwarmPaths, &TaskRecord) -> Result<Vec<String>>`

use std::io;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use chrono::{DateTime, Utc};
use crossterm::cursor::Show;
use crossterm::event::{self, Event, KeyCode, KeyEventKind};
use crossterm::terminal::{
    disable_raw_mode, enable_raw_mode, EnterAlternateScreen, LeaveAlternateScreen,
};
use crossterm::execute;
use ratatui::backend::CrosstermBackend;
use ratatui::layout::{Constraint, Direction, Layout, Rect};
use ratatui::style::{Color, Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{Block, Borders, List, ListItem, ListState, Paragraph, Wrap};
use ratatui::{Frame, Terminal};

use crate::config::{MAX_LOG_LINES, REFRESH_INTERVAL_MS, SwarmPaths, TaskRecord, TaskStatus};
use crate::runner::read_recent_logs;
use crate::worktree::load_tasks;

/// TUI에서 실제로 사용하는 터미널 타입 별칭입니다.
/// (`CrosstermBackend` + 표준 출력)
type UiTerminal = Terminal<CrosstermBackend<io::Stdout>>;

/// 화면에 그릴 데이터를 보관하는 구조체입니다.
///
/// 이 구조체 하나로 "지금 화면에 무엇이 보이는지"가 모두 결정됩니다.
pub struct DashboardState {
    /// 현재 워크트리에서 관리 중인 작업들 (위에서부터 아래로 표시)
    pub tasks: Vec<TaskRecord>,
    /// 작업 목록에서 커서(하이라이트)가 가리킨 작업의 번호. `0`이 첫 번째 작업.
    pub selected_index: usize,
    /// 선택한 작업의 로그 마지막 줄들 (최대 `MAX_LOG_LINES`개)
    pub recent_logs: Vec<String>,
    /// 헤더에Showing 보여줄 요약 문구 (예: "전체 3개 작업 | 실행 중 1 | 완료 1 | 실패 1")
    pub status_message: String,
}

impl DashboardState {
    /// 빈 상태로 시작합니다. (아직 디스크를 읽기 전)
    pub fn new() -> Self {
        Self {
            tasks: Vec::new(),
            selected_index: 0,
            recent_logs: Vec::new(),
            status_message: String::from("작업 목록을 불러오는 중..."),
        }
    }

    /// 디스크에서 작업 목록과 로그를 다시 읽어 상태를 갱신합니다.
    ///
    /// - 작업 목록을 새로고침합니다.
    /// - 작업이 줄거나 사라져서 선택 번호가 범위를 벗어나면 마지막 작업으로 당겨옵니다.
    /// - 선택된 작업의 로그 뒷부분(`MAX_LOG_LINES`줄)을 다시 읽습니다.
    /// - `status_message`를 "실행 중/완료/실패 개수" 요약으로 바꿉니다.
    pub fn refresh(&mut self, paths: &SwarmPaths) -> Result<()> {
        // 1) 작업 목록 새로고침
        self.tasks = load_tasks(paths).context("작업 목록을 불러오지 못했습니다.")?;

        // 2) 선택 번호 보정
        self.clamp_selection();

        // 3) 로그 새로고침 (실패해도 작업 목록은 이미 갱신된 상태입니다)
        let log_result = self.load_logs(paths);

        // 4) 요약 문구 갱신
        self.refresh_summary();

        // 로그 읽기 에러는 호출자(메인 루프)에게 알려서 상태 메시지에 표시하게 합니다.
        log_result
    }

    /// 다음 작업으로 커서를 이동합니다. (목록 끝에서는 그대로 멈춤)
    pub fn select_next(&mut self, paths: &SwarmPaths) {
        if self.tasks.is_empty() {
            return;
        }
        let last = self.tasks.len() - 1;
        self.selected_index = (self.selected_index + 1).min(last);
        self.reload_logs_or_report(paths);
    }

    /// 이전 작업으로 커서를 이동합니다. (목록 처음에서는 그대로 멈춤)
    pub fn select_previous(&mut self, paths: &SwarmPaths) {
        if self.tasks.is_empty() {
            return;
        }
        self.selected_index = self.selected_index.saturating_sub(1);
        self.reload_logs_or_report(paths);
    }

    /// 선택 번호가 작업 목록 범위를 넘어가지 않도록 정리합니다.
    fn clamp_selection(&mut self) {
        if self.tasks.is_empty() {
            self.selected_index = 0;
        } else if self.selected_index >= self.tasks.len() {
            self.selected_index = self.tasks.len() - 1;
        }
    }

    /// 선택된 작업의 로그를 다시 읽어 `recent_logs`를 채웁니다.
    fn load_logs(&mut self, _paths: &SwarmPaths) -> Result<()> {
        let index = self.selected_index;
        if index >= self.tasks.len() {
            // 보여줄 작업이 없으면 로그 패널도 비웁니다.
            self.recent_logs.clear();
            return Ok(());
        }

        let mut logs = read_recent_logs(&self.tasks[index].log_path, MAX_LOG_LINES);
        logs.truncate(MAX_LOG_LINES);
        self.recent_logs = logs;
        Ok(())
    }

    /// 로그를 다시 읽되, 에러가 나면 종료하지 않고 상태 메시지만 바꿔 화면에 알립니다.
    fn reload_logs_or_report(&mut self, paths: &SwarmPaths) {
        if let Err(err) = self.load_logs(paths) {
            self.status_message = format!("로그를 갱신하지 못했습니다: {err}");
        }
    }

    /// 작업 개수를 세서 요약 문구를 만듭니다.
    fn refresh_summary(&mut self) {
        let mut running = 0usize;
        let mut done = 0usize;
        let mut failed = 0usize;

        for task in &self.tasks {
            match task.status {
                TaskStatus::Running => running += 1,
                TaskStatus::Done => done += 1,
                TaskStatus::Failed => failed += 1,
            }
        }

        self.status_message = format!(
            "전체 {}개 작업 | 실행 중 {} | 완료 {} | 실패 {}",
            self.tasks.len(),
            running,
            done,
            failed
        );
    }
}

/// 작업 상태에 따라 사용할 색과 강조 스타일을 정합니다.
///
/// - `Running`: 노란색 + 굵은 글씨 (주의/진행 중)
/// - `Done`: 초록색 + 굵은 글씨 (성공)
/// - `Failed`: 빨간색 + 굵은 글씨 (문제 발생)
fn status_style(status: TaskStatus) -> Style {
    match status {
        TaskStatus::Running => Style::default()
            .fg(Color::Yellow)
            .add_modifier(Modifier::BOLD),
        TaskStatus::Done => Style::default()
            .fg(Color::Green)
            .add_modifier(Modifier::BOLD),
        TaskStatus::Failed => Style::default()
            .fg(Color::Red)
            .add_modifier(Modifier::BOLD),
    }
}

/// 시작 시각부터 "(종료 시각 또는) 지금 시각"까지 흐른 시간을 읽기 좋은 문자열로 바꿉니다.
///
/// 종료 시각이 없다면 아직 진행 중인 작업이므로 `Utc::now()`를 기준으로 계산합니다.
fn format_elapsed(started_at: DateTime<Utc>, finished_at: Option<DateTime<Utc>>) -> String {
    let end = finished_at.unwrap_or_else(Utc::now);
    let total_seconds = (end - started_at).num_seconds().max(0);

    let hours = total_seconds / 3600;
    let minutes = (total_seconds % 3600) / 60;
    let seconds = total_seconds % 60;

    if hours > 0 {
        format!("{hours}시간 {minutes}분")
    } else if minutes > 0 {
        format!("{minutes}분 {seconds}초")
    } else {
        format!("{seconds}초")
    }
}

/// 상태 라벨을 사람이 읽는 짧은 영문 단어로 바꿉니다.
fn status_label(status: TaskStatus) -> &'static str {
    match status {
        TaskStatus::Running => "running",
        TaskStatus::Done => "done",
        TaskStatus::Failed => "failed",
    }
}

/// 작업 한 건을 목록 한 줄(`ListItem`)로 그립니다.
fn task_line(task: &TaskRecord) -> ListItem<'static> {
    let name = format!("{:<24}", task.task_name);
    let elapsed = format_elapsed(task.started_at, task.finished_at);

    ListItem::new(Line::from(vec![
        // 작업 이름: 상태에 맞는 색으로 강조
        Span::styled(name, status_style(task.status)),
        // 상태 라벨
        Span::raw(format!(" [{}] ", status_label(task.status))),
        // 경과 시간
        Span::styled(
            format!("{elapsed:>8}"),
            Style::default().fg(Color::DarkGray),
        ),
        // 브랜치 이름
        Span::raw(" "),
        Span::styled(task.branch_name.clone(), Style::default().fg(Color::Blue)),
    ]))
}

/// 대시보드 전체를 그립니다.
///
/// 이 함수는 상태값을 "읽기만" 하며, `ListState`(커서/스크롤 상태)는
/// 함수 안에서 새로 만들어 사용합니다. 그래서 `&DashboardState`만 받아도 됩니다.
pub fn render_dashboard(frame: &mut Frame, state: &DashboardState) {
    let area = frame.area();

    // 1) 세로로 Header(3행) / Main / Footer(3행)로 나눕니다.
    let vertical = Layout::default()
        .direction(Direction::Vertical)
        .constraints([
            Constraint::Length(3),
            Constraint::Min(8),
            Constraint::Length(3),
        ])
        .split(area);

    render_header(frame, vertical[0], state);

    // 2) Main 영역을 가로로 45% (작업 목록) / 55% (로그) 로 나눕니다.
    let main = Layout::default()
        .direction(Direction::Horizontal)
        .constraints([Constraint::Percentage(45), Constraint::Percentage(55)])
        .split(vertical[1]);

    render_task_list(frame, main[0], state);
    render_logs(frame, main[1], state);
    render_footer(frame, vertical[2]);
}

/// 위쪽 헤더: 제목과 요약 문구를 보여줍니다.
fn render_header(frame: &mut Frame, area: Rect, state: &DashboardState) {
    let block = Block::default()
        .title(" wt-swarm 대시보드 (병렬 에이전트 워크트리 모니터) ")
        .borders(Borders::BOTTOM);

    let paragraph = Paragraph::new(Line::from(vec![
        Span::styled(
            "상태: ",
            Style::default().fg(Color::Cyan).add_modifier(Modifier::BOLD),
        ),
        Span::raw(state.status_message.as_str()),
    ]))
    .block(block);

    frame.render_widget(paragraph, area);
}

/// 왼쪽 패널: 작업 목록 (선택된 항목은 화살표로 강조)
fn render_task_list(frame: &mut Frame, area: Rect, state: &DashboardState) {
    let items: Vec<ListItem> = if state.tasks.is_empty() {
        vec![ListItem::new(Line::from(Span::raw(
            "표시할 작업이 없습니다.",
        )))]
    } else {
        state.tasks.iter().map(task_line).collect()
    };

    // 커서 상태를 렌더링 안에서 만듭니다. (DashboardState를 통째로 복사하지 않기 위함)
    let mut list_state = ListState::default();
    let selected = state.selected_index.min(items.len() - 1);
    list_state.select(Some(selected));

    let list = List::new(items)
        .block(
            Block::default()
                .title(format!(" 작업 목록 ({}개) ", state.tasks.len()))
                .borders(Borders::ALL),
        )
        .highlight_symbol(">> ")
        .highlight_style(
            Style::default()
                .bg(Color::DarkGray)
                .add_modifier(Modifier::BOLD),
        );

    frame.render_stateful_widget(list, area, &mut list_state);
}

/// 오른쪽 패널: 선택한 작업의 최근 로그 (긴 줄은 자동 줄바꿈)
fn render_logs(frame: &mut Frame, area: Rect, state: &DashboardState) {
    let title = match state.tasks.get(state.selected_index) {
        Some(task) => format!(" 로그: {} (최근 {}줄) ", task.task_name, MAX_LOG_LINES),
        None => String::from(" 로그: 선택된 작업 없음 "),
    };

    let lines: Vec<Line> = state
        .recent_logs
        .iter()
        .map(|line| Line::from(line.as_str()))
        .collect();

    let paragraph = Paragraph::new(lines)
        .block(Block::default().title(title).borders(Borders::ALL))
        .wrap(Wrap { trim: false })
        .style(Style::default().fg(Color::Gray));

    frame.render_widget(paragraph, area);
}

/// 아래쪽 푸터: 키보드 조작 안내
fn render_footer(frame: &mut Frame, area: Rect) {
    let paragraph = Paragraph::new(Line::from(Span::styled(
        "↑/↓ 또는 j/k: 작업 이동 | r: 새로고침 | q: 종료",
        Style::default().fg(Color::DarkGray),
    )))
    .block(Block::default().borders(Borders::TOP));

    frame.render_widget(paragraph, area);
}

/// 터미널을 TUI 모드로 바꾸기 전 상태로 되돌립니다.
///
/// 커서 다시 보이기 -> 원시 모드 끄기 -> 원래 화면으로 복귀 순서로 시도하고,
/// 여러 단계 중 하나라도 실패하면 마지막 에러를 반환합니다.
fn restore_terminal(terminal: &mut UiTerminal) -> Result<()> {
    let mut result: Result<()> = Ok(());

    if let Err(err) = terminal.show_cursor() {
        result = Err(anyhow::anyhow!("커서를 다시 보이지 못했습니다: {err}"));
    }

    if let Err(err) = disable_raw_mode() {
        result = Err(anyhow::anyhow!("원시 모드(raw mode)를 끌 수 없습니다: {err}"));
    }

    if let Err(err) = execute!(terminal.backend_mut(), LeaveAlternateScreen) {
        result = Err(anyhow::anyhow!("대체 화면을 종료할 수 없습니다: {err}"));
    }

    result
}

/// 키보드 입력과 주기적인 새로고침을 처리하는 메인 루프입니다.
///
/// `q` 또는 `Esc`를 누르면 종료하고, 그 외에는 에러가날 때까지 반복합니다.
fn run_event_loop(
    terminal: &mut UiTerminal,
    state: &mut DashboardState,
    paths: &SwarmPaths,
) -> Result<()> {
    let tick_rate = Duration::from_millis(REFRESH_INTERVAL_MS);
    let mut last_tick = Instant::now();

    loop {
        // (1) 화면 그리기
        terminal
            .draw(|frame| render_dashboard(frame, state))
            .context("화면을 그릴 수 없습니다.")?;

        // (2) 키 입력이 있으면 입력이 올 때까지 기다립니다. (최대 tick_rate)
        let timeout = tick_rate.saturating_sub(last_tick.elapsed());
        if event::poll(timeout).context("키보드 입력을 확인할 수 없습니다.")? {
            if let Event::Key(key) = event::read().context("키보드 입력을 읽을 수 없습니다.")? {
                // 일부 플랫폼에서는 키를 누를 때와 뗄 때 이벤트가 모두 옵니다.
                // "누르는" 이벤트(Press)만 처리해야 한 번의 입력이 한 번 동작합니다.
                if key.kind == KeyEventKind::Press {
                    match key.code {
                        KeyCode::Char('q') | KeyCode::Esc => break,
                        KeyCode::Char('j') | KeyCode::Down => state.select_next(paths),
                        KeyCode::Char('k') | KeyCode::Up => state.select_previous(paths),
                        KeyCode::Char('r') => {
                            if let Err(err) = state.refresh(paths) {
                                state.status_message = format!("새로고침 실패: {err}");
                            }
                        }
                        _ => {}
                    }
                }
            }
        }

        // (3) 정해진 주기가 지났으면 목록과 로그를 자동으로 새로고침합니다.
        if last_tick.elapsed() >= tick_rate {
            last_tick = Instant::now();
            if let Err(err) = state.refresh(paths) {
                // 새로고침 중 에러가 나도 대시보드는 계속 동작시킵니다.
                state.status_message = format!("새로고침 실패: {err}");
            }
        }
    }

    Ok(())
}

/// TUI 대시보드를 실행하는 진입점입니다.
///
/// 1. 원시 모드(on) + 대체 화면( alternate screen )으로 전환
/// 2. [`run_event_loop`]로 키 입력/자동 새로고침 반복
/// 3. 에러가 나더라도 반드시 터미널을 원래 상태로 복원하고 종료
pub fn run_tui(paths: &SwarmPaths) -> Result<()> {
    enable_raw_mode().context("원시 모드(raw mode)를 켤 수 없습니다.")?;

    let mut stdout = io::stdout();
    if let Err(err) = execute!(stdout, EnterAlternateScreen) {
        // 전환에 실패했으니 이미 바꾼 설정은 되돌립니다.
        let _ = disable_raw_mode();
        return Err(anyhow::anyhow!("대체 화면으로 전환할 수 없습니다: {err}"));
    }

    let mut terminal = match Terminal::new(CrosstermBackend::new(io::stdout())) {
        Ok(terminal) => terminal,
        Err(err) => {
            // 터미널 객체를 못 만들어도 화면 상태를 반드시 복원합니다.
            let _ = execute!(io::stdout(), Show);
            let _ = execute!(io::stdout(), LeaveAlternateScreen);
            let _ = disable_raw_mode();
            return Err(anyhow::anyhow!("터미널을 초기화할 수 없습니다: {err}"));
        }
    };

    // 첫 화면을 위해 한 번 데이터를 읽어옵니다.
    let mut state = DashboardState::new();
    if let Err(err) = state.refresh(paths) {
        state.status_message = format!("초기 데이터 로딩 실패: {err}");
    }

    // 루프를 실행하고(에러가 있어도) 항상 터미널을 복원합니다.
    let loop_result = run_event_loop(&mut terminal, &mut state, paths);
    let restore_result = restore_terminal(&mut terminal);

    // 루프에서 생긴 에러가 더 우선입니다.
    loop_result?;
    restore_result
}

#[cfg(test)]
mod tests {
    use super::*;
    use ratatui::backend::TestBackend;

    /// 테스트용 작업 한 건을 만들어습니다.
    fn sample_task() -> TaskRecord {
        TaskRecord {
            task_name: String::from("auth-refactor"),
            branch_name: String::from("wt/auth-refactor"),
            worktree_path: std::path::PathBuf::from("/tmp/wt-auth"),
            log_path: std::path::PathBuf::from("/tmp/wt-auth.log"),
            command: String::from("cargo test"),
            pid: Some(1234),
            exit_code: None,
            status: TaskStatus::Running,
            started_at: Utc::now(),
            finished_at: None,
        }
    }

    #[test]
    fn render_dashboard_handles_empty_state_without_panic() {
        // 실제 터미널 대신 TestBackend(가짜 화면)를 사용해 80x24 크기로 만듭니다.
        let backend = TestBackend::new(80, 24);
        let mut terminal = Terminal::new(backend).expect("TestBackend 초기화 실패");

        let state = DashboardState::new();
        terminal
            .draw(|frame| render_dashboard(frame, &state))
            .expect("빈 상태에서 그리기 실패");
    }

    #[test]
    fn render_dashboard_handles_one_sample_task_without_panic() {
        let mut state = DashboardState::new();
        state.tasks.push(sample_task());
        state.selected_index = 0;
        state.recent_logs = vec![
            String::from(" compiling..."),
            String::from(" done"),
        ];
        state.status_message = String::from("전체 1개 작업 | 실행 중 1 | 완료 0 | 실패 0");

        let backend = TestBackend::new(80, 24);
        let mut terminal = Terminal::new(backend).expect("TestBackend 초기화 실패");

        terminal
            .draw(|frame| render_dashboard(frame, &state))
            .expect("작업 1개가 있는 상태에서 그리기 실패");
    }

    #[test]
    fn format_elapsed_never_returns_negative_text() {
        // 아직 끝나지 않은 작업도 지금 시각 기준으로 계산됩니다.
        let text = format_elapsed(Utc::now(), None);
        assert!(text.ends_with("초") || text.ends_with("분"));
    }
}
