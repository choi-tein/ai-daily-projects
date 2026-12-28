//! 샌드박스 실행 모듈입니다.
//!
//! 자식 프로세스를 띄운 뒤 메모리 제한, 시간 제한, 네트워크 격리를 적용하고
//! 표준 출력, 표준 오류, 종료 코드, 최고 메모리 사용량을 모아 돌려줍니다.

use std::fs;
use std::io::Read;
use std::os::unix::process::CommandExt;
use std::os::unix::process::ExitStatusExt;
use std::process::Child;
use std::process::Command;
use std::process::ExitStatus;
use std::process::Stdio;
use std::thread;
use std::time::Duration;
use std::time::Instant;

use crate::config::JailConfig;

// ---------------------------------------------------------------------------
// 리눅스 커널 인터페이스 선언
// ---------------------------------------------------------------------------

/// 커널 자원 제한 값을 담는 구조체입니다.
#[repr(C)]
#[allow(dead_code)]
struct RLimit {
    rlim_cur: u64,
    rlim_max: u64,
}

/// 시간 값 구조체입니다.
#[repr(C)]
#[allow(dead_code)]
struct TimeVal {
    tv_sec: i64,
    tv_usec: i64,
}

/// 프로세스 사용 자원 통계 구조체입니다.
///
/// `rest` 첫 번째 칸이 `ru_maxrss` 이며 단위는 킬로바이트입니다.
#[repr(C)]
#[allow(dead_code)]
struct RUsage {
    ru_utime: TimeVal,
    ru_stime: TimeVal,
    rest: [i64; RUSAGE_EXTRA_FIELD_COUNT],
}

/// 메모리 주소 공간 제한 종류입니다.
const RLIMIT_AS: i32 = 9;

/// 네트워크 네임스페이스를 새로 만드는 플래그입니다.
const CLONE_NEWNET: i32 = 0x4000_0000;

/// 사용자 네임스페이스를 새로 만드는 플래그입니다.
const CLONE_NEWUSER: i32 = 0x1000_0000;

/// 프로세스를 즉시 죽이는 신호 번호입니다.
const SIGKILL: i32 = 9;

/// 자식 프로세스 전체 통계를 묻는 옵션입니다.
const RUSAGE_CHILDREN: i32 = -1;

/// 커널 호출이 잘끝났을 때 돌려주는 값입니다.
const KERNEL_CALL_OK: i32 = 0;

/// 통계 구조체에서 예약 칸 개수입니다.
const RUSAGE_EXTRA_FIELD_COUNT: usize = 14;

/// 통계 구조체에서 최고 상주 메모리 칸 번호입니다.
const MAX_RSS_FIELD_INDEX: usize = 0;

// ---------------------------------------------------------------------------
// 동작 관련 상수
// ---------------------------------------------------------------------------

/// 종료 여부를 확인하는 주기입니다.
const POLL_INTERVAL_MS: u64 = 10;

/// 시간 초과로 죽인 프로세스의 종료 코드입니다.
const EXIT_CODE_FOR_TIMED_OUT: i32 = 137;

/// 내부 문제 때문에 쓴 종료 코드입니다.
const EXIT_CODE_FOR_INTERNAL_FAILURE: i32 = 1;

/// 신호 종료 코드를 만들 때 더하는 값입니다.
const SIGNAL_EXIT_CODE_OFFSET: i32 = 128;

/// 메모리 제한을 안 쓸 뜻인 값입니다.
const MEMORY_LIMIT_NONE: u64 = 0;

/// 시간 제한 값이 없을 때 쓰는 기본 초 단위 값입니다.
const FALLBACK_TIMEOUT_SECONDS: u64 = 30;

/// 프로세스 상태 파일에서 최고 상주 메모리를 찾는 문자입니다.
const PROC_MEMORY_FIELD_NAME: &str = "VmHWM:";

/// 격리가 가능한 환경일 때 쓰는 안내 문구입니다.
const NETWORK_ISOLATION_READY_MESSAGE: &str = "사용자 및 네트워크 네임스페이스 격리 활성화됨";

/// 격리가 막혀 있을 때 쓰는 안내 문구입니다.
const NETWORK_ISOLATION_BLOCKED_MESSAGE: &str =
    "커널 정책으로 네트워크 네임스페이스 격리 불가 - 제한 모드로 실행됨";

// ---------------------------------------------------------------------------
// 결과 구조체
// ---------------------------------------------------------------------------

/// 샌드박스 실행 한 번의 결과를 담습니다.
pub struct ExecutionResult {
    /// 명령이 쓴 종료 코드입니다.
    pub exit_code: i32,
    /// 시간 제한을 넘겨 강제 종료했는지 여부입니다.
    pub is_timed_out: bool,
    /// 실행에 걸린 시간입니다.
    pub elapsed_ms: u64,
    /// 관찰한 최고 상주 메모리입니다.
    pub max_rss_kb: u64,
    /// 네임스페이스 격리를 쓸 수 있는지 여부입니다.
    pub is_network_isolated: bool,
    /// 격리 상태 설명 문구입니다.
    pub network_isolation_note: String,
    /// 표준 출력 내용입니다.
    pub stdout: String,
    /// 표준 오류 내용입니다.
    pub stderr: String,
}

// ---------------------------------------------------------------------------
// 격리 환경 확인
// ---------------------------------------------------------------------------

/// 네임스페이스 격리를 쓸 수 있는지 작은 도구로 확인합니다.
pub fn probe_network_isolation() -> (bool, String) {
    let probe_result = Command::new("unshare")
        .args(["--net", "--user", "--map-root-user", "true"])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status();

    match probe_result {
        Ok(status) if status.success() => (true, NETWORK_ISOLATION_READY_MESSAGE.to_string()),
        _ => (false, NETWORK_ISOLATION_BLOCKED_MESSAGE.to_string()),
    }
}

// ---------------------------------------------------------------------------
// 커널 제한 적용 도우미
// ---------------------------------------------------------------------------

/// 주소 공간 제한을 적용해 메모리 사용을 막습니다.
fn apply_memory_limit(memory_limit_bytes: u64) {
    if memory_limit_bytes == MEMORY_LIMIT_NONE {
        return;
    }

    let limit = RLimit {
        rlim_cur: memory_limit_bytes,
        rlim_max: memory_limit_bytes,
    };

    // 안전하지 않은 호출: 커널 함수를 직접 부릅니다.
    // 실패해도 자식 실행을 계속해야 하므로 반환값을 확인하지 않습니다.
    unsafe {
        setrlimit(RLIMIT_AS, &limit);
    }
}

/// 사용자 네임스페이스와 네트워크 네임스페이스를 함께 새로 만듭니다.
///
/// 스레드가 여러 개인 프로세스에서는 실패할 수 있으므로 결과는 확인하지 않습니다.
fn activate_network_namespace() {
    let flags = CLONE_NEWUSER | CLONE_NEWNET;

    // 안전하지 않은 호출: 네임스페이스 생성은 실패할 수 있지만 치명적이지 않습니다.
    unsafe {
        unshare(flags);
    }
}

/// 자식 프로세스에 강제 종료 신호를 보냅니다.
fn send_kill_signal(child_pid: u32) {
    let kernel_pid = child_pid as i32;

    // 안전하지 않은 호출: 이미 끝난 프로세스면 실패만 반환합니다.
    unsafe {
        kill(kernel_pid, SIGKILL);
    }
}

// ---------------------------------------------------------------------------
// 사용 자원 측정 도우미
// ---------------------------------------------------------------------------

/// 비어 있는 사용 자원 통계 값을 만듭니다.
fn create_empty_r_usage() -> RUsage {
    RUsage {
        ru_utime: TimeVal {
            tv_sec: 0,
            tv_usec: 0,
        },
        ru_stime: TimeVal {
            tv_sec: 0,
            tv_usec: 0,
        },
        rest: [0; RUSAGE_EXTRA_FIELD_COUNT],
    }
}

/// 커널이 모은 자식 프로세스 통계에서 최고 상주 메모리를 읽습니다.
fn read_child_memory_usage_kb() -> u64 {
    let mut usage = create_empty_r_usage();

    // 안전하지 않은 호출: 커널이 구조체를 채웁니다.
    // 호출이 실패하면 0을 돌려주어 측정 결과를 쓰지 않습니다.
    let call_result = unsafe { getrusage(RUSAGE_CHILDREN, &mut usage) };
    if call_result != KERNEL_CALL_OK {
        return 0;
    }

    let max_rss_value = usage.rest[MAX_RSS_FIELD_INDEX];
    if max_rss_value > 0 {
        return max_rss_value as u64;
    }

    0
}

/// 프로세스 정보 파일에서 최고 상주 메모리를 읽습니다.
fn read_peak_memory_kb_from_proc(child_pid: u32) -> u64 {
    let status_path = format!("/proc/{}/status", child_pid);
    let status_text = match fs::read_to_string(status_path) {
        Ok(text) => text,
        Err(_) => return 0,
    };

    for line in status_text.lines() {
        if let Some(value_text) = line.strip_prefix(PROC_MEMORY_FIELD_NAME) {
            return parse_size_kb(value_text);
        }
    }

    0
}

/// 문자열에서 킬로바이트 숫자만 골라 정리합니다.
fn parse_size_kb(text: &str) -> u64 {
    let digit_text: String = text.chars().filter(|c| c.is_ascii_digit()).collect();

    match digit_text.parse::<u64>() {
        Ok(value) => value,
        Err(_) => 0,
    }
}

// ---------------------------------------------------------------------------
// 출력 수집 도우미
// ---------------------------------------------------------------------------

/// 파이프를 따로 읽는 스레드를 시작해 교착 상태를 막습니다.
fn spawn_output_reader_thread<T>(pipe: Option<T>) -> thread::JoinHandle<Vec<u8>>
where
    T: Read + Send + 'static,
{
    thread::spawn(move || {
        let mut pipe = match pipe {
            Some(pipe) => pipe,
            None => return Vec::new(),
        };

        let mut buffer = Vec::new();
        if pipe.read_to_end(&mut buffer).is_err() {
            buffer.clear();
        }
        buffer
    })
}

/// 읽기 스레드를 합쳐 결과를 돌려줍니다.
fn join_reader_thread(reader: thread::JoinHandle<Vec<u8>>) -> Vec<u8> {
    match reader.join() {
        Ok(buffer) => buffer,
        Err(_) => Vec::new(),
    }
}

// ---------------------------------------------------------------------------
// 실행 결과 정리 도우미
// ---------------------------------------------------------------------------

/// 종료 상태를 정수 종료 코드로 바꿔줍니다.
fn resolve_exit_code(status: &ExitStatus) -> i32 {
    if let Some(code) = status.code() {
        return code;
    }

    // 신호로 끝난 경우 유닉스 관례대로 128 + 신호 번호를 씁니다.
    match status.signal() {
        Some(signal) => SIGNAL_EXIT_CODE_OFFSET + signal,
        None => EXIT_CODE_FOR_INTERNAL_FAILURE,
    }
}

/// 자식이 끝났는지 확인하고 종료 코드를 돌려줍니다.
fn check_child_exit_status(child: &mut Child) -> Option<i32> {
    match child.try_wait() {
        Ok(Some(status)) => Some(resolve_exit_code(&status)),
        Ok(None) => None,
        Err(_) => Some(EXIT_CODE_FOR_INTERNAL_FAILURE),
    }
}

/// 설정에서 시간 제한 길이를 읽어옵니다.
fn read_timeout_duration(config: &JailConfig) -> Duration {
    let timeout_ms = config.timeout_ms;
    if timeout_ms == 0 {
        return Duration::from_secs(FALLBACK_TIMEOUT_SECONDS);
    }

    Duration::from_millis(timeout_ms)
}

/// 샌드박스 실행에 쓸 명령을 만듭니다.
///
/// 커널 제한은 `pre_exec` 안에서 자식 프로세스가 직접 적용합니다.
/// 실행 이름과 인자는 설정 값에서 가져오므로 이름이 다르면 이 함수만 고치면 됩니다.
fn build_sandbox_command(config: &JailConfig, is_network_isolation_applied: bool) -> Command {
    let memory_limit_bytes = config.memory_limit_bytes;

    let mut command = Command::new(&config.command[0]);
    command.args(&config.command[1..]);
    command.current_dir(&config.working_dir);
    command.stdout(Stdio::piped());
    command.stderr(Stdio::piped());
    // 안전성: pre_exec 안에서는 비동기 시그널 안전한 시스템 콜(setrlimit, unshare)만 호출합니다.
    unsafe {
        command.pre_exec(move || {
            apply_memory_limit(memory_limit_bytes);
            if is_network_isolation_applied {
                activate_network_namespace();
            }
            Ok(())
        });
    }

    command
}

// ---------------------------------------------------------------------------
// 메인 실행 함수
// ---------------------------------------------------------------------------

/// 샌드박스 설정대로 명령을 실행하고 결과를 모읍니다.
pub fn run_in_sandbox(config: &JailConfig) -> Result<ExecutionResult, String> {
    let timeout_duration = read_timeout_duration(config);
    let (is_network_isolated, network_isolation_note) = probe_network_isolation();
    let is_network_isolation_applied = config.is_network_blocked && is_network_isolated;

    let mut command = build_sandbox_command(config, is_network_isolation_applied);
    let mut child = match command.spawn() {
        Ok(child) => child,
        Err(error) => return Err(format!("명령을 시작하지 못했습니다: {}", error)),
    };

    let child_pid = child.id();
    let stdout_reader = spawn_output_reader_thread(child.stdout.take());
    let stderr_reader = spawn_output_reader_thread(child.stderr.take());

    let started_at = Instant::now();
    let mut observed_memory_kb = 0_u64;
    let exit_code;
    let mut is_timed_out = false;

    loop {
        if let Some(code) = check_child_exit_status(&mut child) {
            exit_code = code;
            break;
        }

        observed_memory_kb =
            observed_memory_kb.max(read_peak_memory_kb_from_proc(child_pid));

        if started_at.elapsed() >= timeout_duration {
            send_kill_signal(child_pid);
            let _ = child.wait();
            exit_code = EXIT_CODE_FOR_TIMED_OUT;
            is_timed_out = true;
            break;
        }

        thread::sleep(Duration::from_millis(POLL_INTERVAL_MS));
    }

    let elapsed_ms = started_at.elapsed().as_millis() as u64;
    let reported_memory_kb = read_child_memory_usage_kb();
    let max_rss_kb = observed_memory_kb.max(reported_memory_kb);

    let stdout_bytes = join_reader_thread(stdout_reader);
    let stderr_bytes = join_reader_thread(stderr_reader);

    Ok(ExecutionResult {
        exit_code,
        is_timed_out,
        elapsed_ms,
        max_rss_kb,
        is_network_isolated,
        network_isolation_note,
        stdout: String::from_utf8_lossy(&stdout_bytes).into_owned(),
        stderr: String::from_utf8_lossy(&stderr_bytes).into_owned(),
    })
}

// ---------------------------------------------------------------------------
// 커널 함수 선언
// ---------------------------------------------------------------------------

extern "C" {
    fn setrlimit(resource: i32, rlim: *const RLimit) -> i32;
    fn unshare(flags: i32) -> i32;
    fn kill(pid: i32, sig: i32) -> i32;
    fn getrusage(who: i32, usage: *mut RUsage) -> i32;
}
