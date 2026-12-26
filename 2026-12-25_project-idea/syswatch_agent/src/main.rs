//! `syswatch_agent` 실행 파일 (에이전트 진입점).
//!
//! `main()` 은 아래 순서로만 동작하도록 단순하게 유지합니다.
//!
//! 1. CLI 인자 파싱  ->  `config::parse_args`
//! 2. 설정 내용 출력(배너)  ->  `print_startup_banner`
//! 3. 초기 CPU 기준값 수집  ->  `collector::read_cpu_times`
//! 4. 감시 루프
//!    대기 -> 스냅샷 수집 -> 상태 한 줄 출력 -> 이상 탐지 -> 링 버퍼 저장 -> JSON 덤프
//!
//! 외부 크레이트는 전혀 쓰지 않고, `std` 만 사용합니다.

use std::process::ExitCode;
use std::time::Duration;

use syswatch_agent::collector::{collect_snapshot, read_cpu_times, SystemSnapshot};
use syswatch_agent::config::{parse_args, MonitorConfig, ParseOutcome};
use syswatch_agent::monitor::{write_dump_file, AnomalyDetector, MetricRingBuffer};

/// 프로그램 진입점.
///
/// 시작 단계에서 문제가 생기면 오류 메시지를 stderr 로 띄우고 종료 코드로 1 을 반환합니다.
fn main() -> ExitCode {
    // 1. CLI 인자 파싱 ------------------------------------------------------
    let config = match parse_args(std::env::args()) {
        Err(message) => {
            eprintln!("{message}");
            eprintln!("--help 로 사용법을 확인해 주세요.");
            return ExitCode::FAILURE;
        }
        Ok(ParseOutcome::ShowHelp(usage)) => {
            println!("{usage}");
            return ExitCode::SUCCESS;
        }
        Ok(ParseOutcome::Run(config)) => config,
    };

    // 2. 설정 출력 ---------------------------------------------------------
    print_startup_banner(&config);

    // 3. 초기 CPU 기준값 수집 ----------------------------------------------
    // 첫 샘플은 "이전 값"이 있어야 사용률을 계산할 수 있으므로 미리 기준점을 읽어 둡니다.
    let mut previous_cpu = match read_cpu_times() {
        Ok(value) => value,
        Err(error) => {
            eprintln!("초기 CPU 기준값을 읽지 못했습니다: {error}");
            eprintln!("/proc/stat 를 읽을 수 있는지 확인해 주세요.");
            return ExitCode::FAILURE;
        }
    };

    let mut detector = AnomalyDetector::new(&config);
    let mut buffer = MetricRingBuffer::new(config.buffer_capacity);

    println!(
        "감시를 시작합니다. {} 초 마다 지표를 수집합니다. (종료: Ctrl+C)",
        config.sample_interval_secs
    );

    // 4. 감시 루프 ---------------------------------------------------------
    let mut iteration: u64 = 0;

    loop {
        // 4-1. 설정한 간격만큼 대기
        std::thread::sleep(Duration::from_secs(config.sample_interval_secs));

        // 4-2. 스냅샷 수집 (실패해도 루프는 계속 진행해 에이전트가 죽지 않게 함)
        let (snapshot, current_cpu) = match collect_snapshot(previous_cpu) {
            Ok(pair) => pair,
            Err(error) => {
                eprintln!("경고: 지표 수집 실패 - 다음 주기에 다시 시도합니다. ({error})");
                continue;
            }
        };
        previous_cpu = current_cpu;

        iteration += 1;

        // 4-3. 한 줄 상태 출력
        println!("{}", format_status_line(&snapshot));

        // 4-4. 이상 탐지 (스냅샷을 버퍼로 옮기기 전에 평가합니다)
        let maybe_event = detector.evaluate(&snapshot);

        // 4-5. 링 버퍼에 저장 (오래된 지표는 자동으로 밀려 나감)
        buffer.push(snapshot);

        // 4-6. 이상 이벤트가 있다면 최근 스냅샷과 함께 JSON 덤프 작성
        if let Some(event) = maybe_event {
            let recent_snapshots = buffer.snapshots_in_order();
            match write_dump_file(&config.output_dir, &event, &recent_snapshots) {
                Ok(path) => println!(
                    "  [경고] 이상 감지: {} -> 덤프 저장: {}",
                    event.reasons.join(", "),
                    path.display()
                ),
                Err(error) => {
                    eprintln!(
                        "  [경고] 이상 감지: {} / 덤프 쓰기 실패: {error}",
                        event.reasons.join(", ")
                    );
                }
            }
        }

        // 4-7. 최대 반복 횟수를 채웠다면 깨끗하게 종료
        if let Some(max_iterations) = config.max_iterations {
            if iteration >= max_iterations {
                println!(
                    "요청한 반복 횟수({max_iterations}회)에 도달했습니다. 감시를 정상 종료합니다."
                );
                break;
            }
        }
    }

    println!(
        "감시를 종료합니다. 메모리 링 버퍼에는 최근 {} 개 스냅샷이 남아 있습니다.",
        buffer.len()
    );

    ExitCode::SUCCESS
}

/// 시작할 때 현재 적용된 설정을 보기 좋은 배너 형태로 출력하는 helper.
fn print_startup_banner(config: &MonitorConfig) {
    let max_iterations = match config.max_iterations {
        Some(value) => value.to_string(),
        None => "무한 (제한 없음)".to_string(),
    };

    println!("==================================================");
    println!(" syswatch_agent - 시스템 지표 감시 에이전트");
    println!("==================================================");
    println!(" 샘플링 간격      : {} 초", config.sample_interval_secs);
    println!(" 링 버퍼 용량     : {} 개 스냅샷", config.buffer_capacity);
    println!(" CPU 임계값       : {:.1} %", config.cpu_threshold_percent);
    println!(" VRAM 임계값      : {:.1} %", config.vram_threshold_percent);
    println!(" 임계값 지속 시간 : {} 초", config.sustained_secs);
    println!(" 알림 쿨다운      : {} 초", config.cooldown_secs);
    println!(" 덤프 출력 경로   : {}", config.output_dir.display());
    println!(" 최대 반복 횟수   : {max_iterations}");
    println!("==================================================");
}

/// 스냅샷을 사람이 읽기 쉬운 한 줄 문자열로 바꾸는 helper.
///
/// GPU 정보가 없는 환경에서는 VRAM 자리에 `N/A` 를 출력합니다.
fn format_status_line(snapshot: &SystemSnapshot) -> String {
    let vram = match &snapshot.gpu {
        Some(gpu) => format!("{:.1}%", gpu.memory_used_percent),
        None => "N/A".to_string(),
    };

    format!(
        "[{}] CPU {:>5.1}% | RAM {:>5.1}% | VRAM {:>6}",
        snapshot.timestamp_unix_secs,
        snapshot.cpu_usage_percent,
        snapshot.memory.used_percent,
        vram
    )
}