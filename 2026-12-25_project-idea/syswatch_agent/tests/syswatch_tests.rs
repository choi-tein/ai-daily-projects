//! syswatch_agent의 공개 API를 검증하는 통합 테스트 모음.
//!
//! 외부 크레이트 없이 표준 라이브러리(std)만 사용하며,
//! 실제 시스템 자원을 읽지 않는 순수 함수/자료구조 중심으로 검증한다.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use syswatch_agent::collector::{
    calculate_cpu_usage_percent, parse_nvidia_smi_output, parse_proc_meminfo, parse_proc_stat,
    CpuTimes, GpuStats, MemoryStats, SystemSnapshot,
};
use syswatch_agent::config::{parse_args, MonitorConfig, ParseOutcome};
use syswatch_agent::monitor::{
    escape_json_string, serialize_dump_to_json, write_dump_file, AnomalyDetector, AnomalyEvent,
    MetricRingBuffer,
};

// ---------------------------------------------------------------------------
// 1. collector::parse_proc_stat
// ---------------------------------------------------------------------------

#[test]
fn parse_proc_stat_reads_cpu_line() {
    // /proc/stat 의 첫 줄은 "cpu user nice system idle iowait irq softirq steal" 형식이다.
    // iowait/steal 등을 0으로 두어 어떤 합산 방식을 쓰더라도 기대값이 total=150, idle=50 이 된다.
    let content = "cpu  100 0 0 50 0 0 0 0\nintr 0\nctxt 0\nbtime 1700000000\nprocesses 1\n";

    let times = parse_proc_stat(content).expect("정상적인 /proc/stat 내용은 파싱되어야 한다");

    assert_eq!(times, CpuTimes { total: 150, idle: 50 });
    assert!(times.total > times.idle, "전체 시간은 유휴 시간보다 커야 한다");
}

#[test]
fn parse_proc_stat_errors_when_cpu_line_is_missing() {
    // cpu 라인이 없는 내용은 사용할 수 없으므로 오류가 반환되어야 한다.
    let content = "intr 12345\nctxt 54321\nbtime 1700000000\n";

    let error = parse_proc_stat(content).expect_err("cpu 라인이 없으면 파싱 오류가 나야 한다");
    assert!(!error.is_empty(), "오류 메시지는 비어 있지 않아야 한다");

    assert!(parse_proc_stat("").is_err(), "빈 내용은 파싱 오류가 나야 한다");
}

// ---------------------------------------------------------------------------
// 2. collector::calculate_cpu_usage_percent
// ---------------------------------------------------------------------------

#[test]
fn calculate_cpu_usage_percent_reports_usage_between_samples() {
    // 전체 100 tick 중 25 tick이 유휴이었다면 사용률은 75% -> 아래 예는 25% 사용 사례.
    let previous = CpuTimes { total: 1_000, idle: 400 };
    let current = CpuTimes { total: 1_100, idle: 475 };

    let usage = calculate_cpu_usage_percent(previous, current);
    assert_close(usage, 25.0, 1e-9, "두 샘플 사이의 CPU 사용률");

    // 완전히 놀던 머신이면 0%
    let idle_before = CpuTimes { total: 1_000, idle: 900 };
    let idle_after = CpuTimes { total: 1_200, idle: 1_100 };
    assert_close(calculate_cpu_usage_percent(idle_before, idle_after), 0.0, 1e-9, "전혀 사용되지 않은 경우");

    // 완전히 사용 중이면 100%
    let busy_before = CpuTimes { total: 1_000, idle: 100 };
    let busy_after = CpuTimes { total: 1_200, idle: 100 };
    assert_close(calculate_cpu_usage_percent(busy_before, busy_after), 100.0, 1e-9, "완전히 사용 중인 경우");
}

#[test]
fn calculate_cpu_usage_percent_is_safe_when_delta_is_zero() {
    // 변화량이 0이면 0으로 나누지 않고 0.0을 반환해야 한다(첫 샘플에서 발생 가능한 상황).
    let same = CpuTimes { total: 5_000, idle: 1_000 };
    assert_close(
        calculate_cpu_usage_percent(same, same),
        0.0,
        1e-9,
        "샘플 간 변화량이 0인 경우",
    );

    let zeros = CpuTimes { total: 0, idle: 0 };
    assert_close(
        calculate_cpu_usage_percent(zeros, zeros),
        0.0,
        1e-9,
        "모두 0인 경우 0 나누기 방지",
    );
}

// ---------------------------------------------------------------------------
// 3. collector::parse_proc_meminfo
// ---------------------------------------------------------------------------

#[test]
fn parse_proc_meminfo_prefers_mem_available() {
    let content = concat!(
        "MemTotal:       16384000 kB\n",
        "MemFree:         2048000 kB\n",
        "MemAvailable:    8192000 kB\n",
        "Buffers:          512000 kB\n",
        "Cached:          4096000 kB\n",
    );

    let stats = parse_proc_meminfo(content).expect("MemAvailable이 있으면 파싱되어야 한다");

    assert_eq!(stats.total_kib, 16_384_000);
    assert_eq!(
        stats.available_kib, 8_192_000,
        "MemFree(2048000)가 아니라 MemAvailable(8192000)를 사용해야 한다"
    );
    assert_eq!(stats.used_kib, 8_192_000, "사용량 = 전체 - 사용 가능");
    assert_close(stats.used_percent, 50.0, 1e-9, "메모리 사용 비율");
}

#[test]
fn parse_proc_meminfo_falls_back_to_mem_free() {
    // MemAvailable 줄이 없는 오래된 커널 형식에서는 MemFree로 대체한다.
    let content = concat!(
        "MemTotal:        4096000 kB\n",
        "MemFree:         1024000 kB\n",
        "Buffers:          204800 kB\n",
        "Cached:          1024000 kB\n",
        "SwapTotal:              0 kB\n",
    );

    let stats = parse_proc_meminfo(content).expect("MemAvailable이 없으면 MemFree로 대체해야 한다");

    assert_eq!(stats.total_kib, 4_096_000);
    assert_eq!(stats.available_kib, 1_024_000, "MemFree 값이 대체값으로 사용되어야 한다");
    assert_close(stats.used_percent, 75.0, 1e-9, "메모리 사용 비율");
}

#[test]
fn parse_proc_meminfo_errors_without_mem_total() {
    // MemTotal 없이는 비율을 계산할 수 없으므로 오류여야 한다.
    let content = "MemFree:         1024000 kB\nMemAvailable:    2048000 kB\n";
    let error = parse_proc_meminfo(content).expect_err("MemTotal이 없으면 파싱 오류가 나야 한다");
    assert!(!error.is_empty());

    assert!(parse_proc_meminfo("").is_err(), "빈 내용도 파싱 오류가 나야 한다");
}

// ---------------------------------------------------------------------------
// 4. collector::parse_nvidia_smi_output
// ---------------------------------------------------------------------------

#[test]
fn parse_nvidia_smi_output_reads_realistic_rtx_4090_line() {
    // nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits
    let output = "NVIDIA GeForce RTX 4090, 21113, 24564, 0\n";

    let stats = parse_nvidia_smi_output(output).expect("정상적인 nvidia-smi 출력은 파싱되어야 한다");

    assert_eq!(stats.name, "NVIDIA GeForce RTX 4090");
    assert_eq!(stats.memory_used_mib, 21_113);
    assert_eq!(stats.memory_total_mib, 24_564);
    assert_close(stats.utilization_percent, 0.0, 1e-9, "GPU 사용률");

    let expected_used_percent = 21_113.0 / 24_564.0 * 100.0;
    assert_close(stats.memory_used_percent, expected_used_percent, 0.1, "VRAM 사용 비율");
}

#[test]
fn parse_nvidia_smi_output_reads_busy_gpu() {
    let output = "NVIDIA GeForce RTX 4090, 1228, 24564, 87";

    let stats = parse_nvidia_smi_output(output).expect("정상적인 nvidia-smi 출력은 파싱되어야 한다");

    assert_eq!(stats.name, "NVIDIA GeForce RTX 4090");
    assert_eq!(stats.memory_used_mib, 1_228);
    assert_close(stats.utilization_percent, 87.0, 1e-9, "GPU 사용률");
    assert_close(stats.memory_used_percent, 5.0, 0.1, "VRAM 사용 비율");
}

#[test]
fn parse_nvidia_smi_output_errors_on_malformed_output() {
    // 숫자가 아닌 필드가 있으면 오류여야 한다.
    let bad_number = parse_nvidia_smi_output("NVIDIA GeForce RTX 4090, abc, 24564, 0")
        .expect_err("사용량 필드가 숫자가 아니면 오류가 나야 한다");
    assert!(!bad_number.is_empty());

    let bad_utilization = parse_nvidia_smi_output("NVIDIA GeForce RTX 4090, 21113, 24564, busy")
        .expect_err("사용률 필드가 숫자가 아니면 오류가 나야 한다");
    assert!(!bad_utilization.is_empty());

    assert!(
        parse_nvidia_smi_output("").is_err(),
        "빈 출력은 \"GPU 없음\"으로 처리되어 오류가 나야 한다"
    );
}

// ---------------------------------------------------------------------------
// 5. config::parse_args
// ---------------------------------------------------------------------------

#[test]
fn parse_args_returns_default_config_when_no_flags_are_given() {
    // 항목 0은 실행 파일 이름이므로 무시되고, 옵션이 없으면 기본 설정이 반환된다.
    let outcome = parse_args(["syswatch_agent"]).expect("옵션이 없으면 파싱이 성공해야 한다");

    match outcome {
        ParseOutcome::Run(config) => {
            assert!(config.sample_interval_secs > 0, "기본 샘플링 간격은 0보다 커야 한다");
            assert!(config.buffer_capacity > 0, "기본 버퍼 용량은 0보다 커야 한다");
            assert!(
                config.cpu_threshold_percent > 0.0 && config.cpu_threshold_percent <= 100.0,
                "CPU 임계값은 0~100 사이여야 한다"
            );
            assert!(
                config.vram_threshold_percent > 0.0 && config.vram_threshold_percent <= 100.0,
                "VRAM 임계값은 0~100 사이여야 한다"
            );
            assert!(config.sustained_secs > 0, "기본 지속 시간은 0보다 커야 한다");
            assert!(!config.output_dir.as_os_str().is_empty(), "기본 출력 디렉터리는 비어 있지 않다");
        }
        ParseOutcome::ShowHelp(_) => {
            panic!("옵션이 없으면 기본 설정(Run)이 반환되어야 한다");
        }
    }
}

#[test]
fn parse_args_accepts_custom_flags() {
    let args = [
        "syswatch_agent",
        "--interval-secs",
        "7",
        "--buffer-capacity",
        "128",
        "--cpu-threshold",
        "66.5",
        "--vram-threshold",
        "77.25",
        "--sustained-secs",
        "9",
        "--cooldown-secs",
        "45",
        "--output-dir",
        "/tmp/syswatch-custom-dump",
        "--max-iterations",
        "5",
    ];

    match parse_args(args) {
        Ok(ParseOutcome::Run(config)) => {
            assert_eq!(config.sample_interval_secs, 7);
            assert_eq!(config.buffer_capacity, 128);
            assert_close(config.cpu_threshold_percent, 66.5, 1e-9, "cpu_threshold_percent");
            assert_close(config.vram_threshold_percent, 77.25, 1e-9, "vram_threshold_percent");
            assert_eq!(config.sustained_secs, 9);
            assert_eq!(config.cooldown_secs, 45);
            assert_eq!(config.output_dir, PathBuf::from("/tmp/syswatch-custom-dump"));
            assert_eq!(config.max_iterations, Some(5));
        }
        Ok(ParseOutcome::ShowHelp(_)) => panic!("임의의 옵션을 주면 설정(Run)이 반환되어야 한다"),
        Err(error) => panic!("유효한 옵션 조합이 거부되었다: {error}"),
    }
}

#[test]
fn parse_args_returns_help_for_help_flags() {
    for flag in ["--help", "-h"] {
        match parse_args(["syswatch_agent", flag]) {
            Ok(ParseOutcome::ShowHelp(text)) => {
                assert!(!text.trim().is_empty(), "{flag} 플래그는 사용 가능한 도움말을 반환해야 한다");
            }
            Ok(ParseOutcome::Run(_)) => panic!("{flag} 플래그는 ShowHelp를 반환해야 한다"),
            Err(error) => panic!("{flag} 플래그는 성공해야 한다: {error}"),
        }
    }
}

#[test]
fn parse_args_rejects_invalid_threshold_values() {
    let cpu_flag = detect_flag(&["--cpu-threshold", "--cpu", "--cpu-percent", "-c"], "80.0");
    let error = parse_args(["syswatch_agent", cpu_flag.as_str(), "not-a-number"])
        .expect_err("숫자가 아닌 CPU 임계값은 오류여야 한다");
    assert!(!error.is_empty());

    let vram_flag = detect_flag(&["--vram-threshold", "--vram", "--vram-percent", "-v"], "90.0");
    assert!(
        parse_args(["syswatch_agent", vram_flag.as_str(), "high"]).is_err(),
        "숫자가 아닌 VRAM 임계값도 오류여야 한다"
    );
}

#[test]
fn parse_args_rejects_unknown_flag() {
    let error = parse_args(["syswatch_agent", "--definitely-unknown-flag"])
        .expect_err("알 수 없는 플래그는 오류여야 한다");
    assert!(!error.is_empty(), "오류 메시지는 비어 있지 않아야 한다");
}

// ---------------------------------------------------------------------------
// 6. monitor::MetricRingBuffer
// ---------------------------------------------------------------------------

#[test]
fn metric_ring_buffer_starts_empty() {
    let buffer = MetricRingBuffer::new(4);

    assert_eq!(buffer.capacity(), 4);
    assert_eq!(buffer.len(), 0);
    assert!(buffer.is_empty());
    assert!(buffer.snapshots_in_order().is_empty());
}

#[test]
fn metric_ring_buffer_keeps_newest_snapshots_in_chronological_order() {
    let mut buffer = MetricRingBuffer::new(3);

    for timestamp in [1_000u64, 1_001, 1_002] {
        buffer.push(snapshot(timestamp, 10.0, 10.0, None));
    }

    assert_eq!(buffer.len(), 3, "용량 이내에서는 모든 스냅샷이 보관되어야 한다");
    assert!(!buffer.is_empty());
    assert_eq!(timestamps_in_order(&buffer), vec![1_000, 1_001, 1_002]);

    // 용량을 초과하면 가장 오래된 항목부터 버려지고(FIFO) 최신 항목만 남아야 한다.
    buffer.push(snapshot(1_003, 10.0, 10.0, None));
    buffer.push(snapshot(1_004, 10.0, 10.0, None));

    assert_eq!(buffer.len(), 3, "길이는 용량을 넘지 않아야 한다");
    assert_eq!(buffer.capacity(), 3);
    assert_eq!(timestamps_in_order(&buffer), vec![1_002, 1_003, 1_004]);
}

// ---------------------------------------------------------------------------
// 7. monitor::AnomalyDetector
// ---------------------------------------------------------------------------

#[test]
fn anomaly_detector_does_not_trigger_before_sustained_secs() {
    let config = test_config(3, 0); // 3초 지속되어야 경고
    let mut detector = AnomalyDetector::new(&config);

    // 임계값을 넘지만 지속 시간에는 미달하는 2개의 스냅샷만 주입한다.
    let snapshots = vec![
        snapshot(1_000, 95.0, 10.0, None),
        snapshot(1_001, 96.0, 10.0, None),
    ];

    let events = collect_events(&mut detector, &snapshots);
    assert!(
        events.is_empty(),
        "지속 시간(3초)에 도달하기 전에는 경고가 발생하면 안 된다"
    );
}

#[test]
fn anomaly_detector_triggers_when_cpu_stays_above_threshold() {
    let config = test_config(3, 0);
    let mut detector = AnomalyDetector::new(&config);

    // 1초 간격으로 CPU가 임계값(80%)을 계속 넘도록 8개의 스냅샷을 만든다.
    let snapshots: Vec<SystemSnapshot> = (0..8)
        .map(|offset| snapshot(1_000 + offset, 90.0 + offset as f64, 10.0, None))
        .collect();

    let events = collect_events(&mut detector, &snapshots);

    assert!(
        !events.is_empty(),
        "CPU 사용량이 설정된 지속 시간 동안 임계값을 넘으면 경고가 발생해야 한다"
    );

    let event = &events[0];
    assert!(
        event
            .reasons
            .iter()
            .any(|reason| reason.to_uppercase().contains("CPU")),
        "이유에 CPU 관련 항목이 포함되어야 한다"
    );
    assert!(event.cpu_usage_percent >= config.cpu_threshold_percent);
    assert!(event.timestamp_unix_secs >= 1_000);
    assert!(event.sustained_secs <= config.sustained_secs + 8);
}

#[test]
fn anomaly_detector_triggers_when_vram_stays_above_threshold() {
    let config = test_config(3, 0);
    let mut detector = AnomalyDetector::new(&config);

    // CPU는 임계값 아래, 메모리와 VRAM은 임계값(90%) 위로 유지한다.
    let snapshots: Vec<SystemSnapshot> = (0..8)
        .map(|offset| {
            let gpu = Some(gpu_stats("NVIDIA GeForce RTX 4090", 95.0));
            snapshot(2_000 + offset, 20.0, 95.0, gpu)
        })
        .collect();

    let events = collect_events(&mut detector, &snapshots);

    assert!(
        !events.is_empty(),
        "VRAM 사용량이 설정된 지속 시간 동안 임계값을 넘으면 경고가 발생해야 한다"
    );

    let event = &events[0];
    assert!(event.cpu_usage_percent < config.cpu_threshold_percent);

    let vram = event
        .vram_usage_percent
        .expect("VRAM 경고라면 vram_usage_percent가 Some 이어야 한다");
    assert!(vram >= config.vram_threshold_percent);
}

#[test]
fn anomaly_detector_resets_timer_when_value_drops_below_threshold() {
    let config = test_config(3, 0);
    let mut detector = AnomalyDetector::new(&config);

    // 1) 임계값을 넘지만 아직 지속 시간에는 미달한다.
    let warmup = vec![
        snapshot(3_000, 95.0, 10.0, None),
        snapshot(3_001, 95.0, 10.0, None),
    ];
    assert!(collect_events(&mut detector, &warmup).is_empty());

    // 2) 임계값 아래로 떨어뜨려 누적 시간을 초기화한다.
    let below = vec![snapshot(3_002, 10.0, 10.0, None)];
    assert!(collect_events(&mut detector, &below).is_empty());

    // 3) 다시 임계값을 넘어도 처음부터 다시 채워져야 한다.
    let after_reset: Vec<SystemSnapshot> =
        (3_003..3_005).map(|ts| snapshot(ts, 95.0, 10.0, None)).collect();
    let events = collect_events(&mut detector, &after_reset);
    assert!(
        events.is_empty(),
        "임계값 아래로 내려갔다가 다시 올라가면 지속 시간 카운트가 초기화되어야 한다"
    );

    // 4) Enough 지속되면 다시 경고가 발생한다(카운트가 망가지지 않았다는 확인).
    let sustained: Vec<SystemSnapshot> =
        (3_005..3_015).map(|ts| snapshot(ts, 95.0, 10.0, None)).collect();
    assert!(
        !collect_events(&mut detector, &sustained).is_empty(),
        "초기화 후에도 충분히 지속되면 경고가 발생해야 한다"
    );
}

#[test]
fn anomaly_detector_respects_cooldown_between_triggers() {
    // 지속 2초 / 쿨다운 60초 설정.
    let config = test_config(2, 60);
    let mut detector = AnomalyDetector::new(&config);

    // 20초 동안 계속 임계값을 넘지만, 쿨다운(60초) 기간에는 추가 경고가 나면 안 된다.
    let snapshots: Vec<SystemSnapshot> = (0..20)
        .map(|offset| snapshot(4_000 + offset, 99.0, 10.0, None))
        .collect();

    let events = collect_events(&mut detector, &snapshots);
    assert_eq!(
        events.len(),
        1,
        "쿨다운 기간이 끝나기 전에는 경고가 한 번만 발생해야 한다"
    );
}

// ---------------------------------------------------------------------------
// 8. monitor::escape_json_string
// ---------------------------------------------------------------------------

#[test]
fn escape_json_string_escapes_quotes_and_backslashes() {
    assert_eq!(escape_json_string("plain-text_123"), "plain-text_123");
    assert_eq!(escape_json_string("say \"hello\""), "say \\\"hello\\\"");
    assert_eq!(escape_json_string("path\\to\\file"), "path\\\\to\\\\file");
}

#[test]
fn escape_json_string_escapes_whitespace_and_control_characters() {
    assert_eq!(escape_json_string("line\nbreak"), "line\\nbreak");
    assert_eq!(escape_json_string("tab\there"), "tab\\there");
    assert_eq!(escape_json_string("cr\rhere"), "cr\\rhere");

    // \x01 같은 제어 문자는 그대로 출력되지 않고 \u escapes 형태로 표현되어야 한다.
    let escaped = escape_json_string("alert\x01signal");
    assert!(!escaped.contains('\x01'), "제어 문자가 그대로 남아 있으면 안 된다: {escaped}");
    assert!(escaped.starts_with("alert"), "일반 문자는 그대로 유지되어야 한다: {escaped}");
    assert!(escaped.contains("\\u"), "제어 문자는 \\u 형태로 인코딩되어야 한다: {escaped}");
    assert!(
        escaped.chars().all(|c| c.is_ascii_graphic() || c == ' '),
        "결과에는 출력 가능한 문자만 남아야 한다: {escaped}"
    );
}

// ---------------------------------------------------------------------------
// 9. monitor::serialize_dump_to_json
// ---------------------------------------------------------------------------

#[test]
fn serialize_dump_to_json_contains_event_and_gpu_values() {
    let snapshots: Vec<SystemSnapshot> = vec![
        snapshot(
            1_700_000_101,
            85.5,
            42.0,
            Some(gpu_stats("NVIDIA GeForce RTX 4090", 93.5)),
        ),
        snapshot(
            1_700_000_102,
            88.0,
            43.0,
            Some(gpu_stats("NVIDIA GeForce RTX 4090", 94.0)),
        ),
        snapshot(
            1_700_000_103,
            91.5,
            44.0,
            Some(gpu_stats("NVIDIA GeForce RTX 4090", 95.0)),
        ),
    ];
    let event = AnomalyEvent {
        timestamp_unix_secs: 1_700_000_103,
        reasons: vec!["cpu threshold exceeded".to_string()],
        cpu_usage_percent: 85.5,
        vram_usage_percent: Some(93.5),
        sustained_secs: 2,
    };
    let references: Vec<&SystemSnapshot> = snapshots.iter().collect();

    let json = serialize_dump_to_json(&event, &references);

    assert!(json.trim_start().starts_with('{'), "JSON 객체여야 한다:\n{json}");
    assert!(json.trim_end().ends_with('}'), "JSON 객체여야 한다:\n{json}");

    // 이벤트에 넣은 값들이 그대로 직렬화되어야 한다.
    assert!(
        json.contains("cpu threshold exceeded"),
        "reasons 값이 포함되어야 한다:\n{json}"
    );
    assert!(json.contains("1700000101"), "스냅샷 타임스탬프가 포함되어야 한다:\n{json}");
    assert!(json.contains("1700000103"), "이벤트 타임스탬프가 포함되어야 한다:\n{json}");
    assert!(
        json.contains("NVIDIA GeForce RTX 4090"),
        "GPU 이름이 포함되어야 한다:\n{json}"
    );
    assert!(json.contains("85.5"), "CPU 값이 포함되어야 한다:\n{json}");
    assert!(json.contains("93.5"), "VRAM 값이 포함되어야 한다:\n{json}");

    assert_contains_any(&json, &["cpu_usage_percent", "cpu_percent", "cpu"], "cpu 키");
    assert_contains_any(&json, &["vram_usage_percent", "vram"], "vram 키");
    assert_contains_any(&json, &["reasons", "reason"], "reasons 키");
    assert_contains_any(&json, &["sustained_secs", "sustained", "duration_secs"], "sustained 키");
    assert_contains_any(&json, &["snapshots", "samples", "metrics"], "스냅샷 목록 키");
}

#[test]
fn serialize_dump_to_json_handles_snapshot_without_gpu() {
    let snapshots: Vec<SystemSnapshot> = vec![
        snapshot(1_700_000_201, 45.0, 30.0, None),
        snapshot(1_700_000_202, 46.0, 31.0, None),
    ];
    let event = AnomalyEvent {
        timestamp_unix_secs: 1_700_000_202,
        reasons: vec!["gpu information unavailable".to_string()],
        cpu_usage_percent: 45.0,
        vram_usage_percent: None,
        sustained_secs: 1,
    };
    let references: Vec<&SystemSnapshot> = snapshots.iter().collect();

    let json = serialize_dump_to_json(&event, &references);

    assert!(json.trim_start().starts_with('{'), "JSON 객체여야 한다:\n{json}");
    assert!(json.trim_end().ends_with('}'), "JSON 객체여야 한다:\n{json}");
    assert!(
        json.contains("gpu information unavailable"),
        "reasons 값이 포함되어야 한다:\n{json}"
    );
    assert!(json.contains("1700000201"), "스냅샷 타임스탬프가 포함되어야 한다:\n{json}");
    assert!(
        !json.contains("RTX"),
        "GPU가 없는 스냅샷에서는 GPU 이름이 나타나면 안 된다:\n{json}"
    );
    assert_contains_any(&json, &["null", "\"gpu\""], "GPU 없음 표현(null 또는 gpu 키)");
}

// ---------------------------------------------------------------------------
// 10. monitor::write_dump_file
// ---------------------------------------------------------------------------

#[test]
fn write_dump_file_creates_directory_and_non_empty_json_file() {
    let guard = TempDirGuard::create("dump");
    let output_dir = guard.path().join("nested").join("dumps");
    assert!(!output_dir.exists(), "테스트 시작 전에는 출력 디렉터리가 없어야 한다");

    let snapshots: Vec<SystemSnapshot> = vec![
        snapshot(
            1_700_000_301,
            85.5,
            40.0,
            Some(gpu_stats("NVIDIA GeForce RTX 4090", 93.5)),
        ),
        snapshot(
            1_700_000_302,
            92.0,
            41.0,
            Some(gpu_stats("NVIDIA GeForce RTX 4090", 96.0)),
        ),
    ];
    let event = AnomalyEvent {
        timestamp_unix_secs: 1_700_000_302,
        reasons: vec!["cpu threshold exceeded".to_string()],
        cpu_usage_percent: 85.5,
        vram_usage_percent: Some(93.5),
        sustained_secs: 2,
    };
    let references: Vec<&SystemSnapshot> = snapshots.iter().collect();

    let path = write_dump_file(&output_dir, &event, &references)
        .expect("덤프 파일 기록이 성공해야 한다");

    assert!(output_dir.is_dir(), "출력 디렉터리가 자동으로 생성되어야 한다");
    assert!(path.exists(), "덤프 파일이 생성되어야 한다: {}", path.display());
    assert!(path.is_file(), "덤프 경로는 파일이어야 한다: {}", path.display());

    let contents = fs::read_to_string(&path).expect("덤프 파일을 읽을 수 없다");
    assert!(!contents.trim().is_empty(), "덤프 파일은 비어 있지 않아야 한다");
    assert!(contents.trim_start().starts_with('{'), "JSON 내용이어야 한다");
    assert!(
        contents.contains("cpu threshold exceeded"),
        "덤프 파일에 이벤트 내용이 포함되어야 한다"
    );

    // 임시 디렉터리 정리 후 삭제 확인.
    let root = guard.path().to_path_buf();
    drop(guard);
    assert!(!root.exists(), "임시 디렉터리가 정리되어야 한다: {}", root.display());
}

// ---------------------------------------------------------------------------
// 테스트 보조 함수
// ---------------------------------------------------------------------------

/// 부동소수점 값을 tolerance 이내로 비교하는 단언 헬퍼.
fn assert_close(actual: f64, expected: f64, tolerance: f64, context: &str) {
    assert!(
        (actual - expected).abs() <= tolerance,
        "{context}: 기대값 {expected}, 실제값 {actual}"
    );
}

/// 문자열에 후보 중 하나 이상 포함되는지 확인하는 단언 헬퍼.
fn assert_contains_any(haystack: &str, needles: &[&str], context: &str) {
    assert!(
        needles.iter().any(|needle| haystack.contains(needle)),
        "{context}: 다음 후보 중 하나가 포함되어 있어야 한다. 후보: {needles:?}\n전체 출력:\n{haystack}"
    );
}

/// 파서가 실제로 인식하는 플래그 이름을 찾아온다.
/// (버전에 따라 긴 이름/짧은 이름이 다를 수 있으므로, 파싱에 성공하는 후보를 사용한다.)
fn detect_flag(candidates: &[&str], value: &str) -> String {
    for candidate in candidates {
        if let Ok(ParseOutcome::Run(_)) = parse_args(["syswatch_agent", *candidate, value]) {
            return (*candidate).to_string();
        }
    }
    panic!(
        "파서가 인식하는 플래그를 찾지 못함(후보: {})",
        candidates.join(", ")
    );
}

/// 지정된 사용 비율로 메모리 통계 스냅샷을 만드는 헬퍼.
fn memory_stats(used_percent: f64) -> MemoryStats {
    let total_kib: u64 = 1_000_000;
    let used_kib = (total_kib as f64 * used_percent / 100.0).round() as u64;
    MemoryStats {
        total_kib,
        available_kib: total_kib - used_kib,
        used_kib,
        used_percent,
    }
}

/// 지정된 VRAM 사용 비율로 GPU 통계를 만드는 헬퍼.
fn gpu_stats(name: &str, memory_used_percent: f64) -> GpuStats {
    let total_mib: u64 = 24_564;
    GpuStats {
        name: name.to_string(),
        memory_used_mib: (total_mib as f64 * memory_used_percent / 100.0).round() as u64,
        memory_total_mib: total_mib,
        memory_used_percent,
        utilization_percent: 0.0,
    }
}

/// 테스트용 시스템 스냅샷을 만드는 헬퍼.
fn snapshot(
    timestamp_unix_secs: u64,
    cpu_usage_percent: f64,
    memory_used_percent: f64,
    gpu: Option<GpuStats>,
) -> SystemSnapshot {
    SystemSnapshot {
        timestamp_unix_secs,
        cpu_usage_percent,
        memory: memory_stats(memory_used_percent),
        gpu,
        gpu_error: None,
    }
}

/// 테스트용 모니터 설정을 만드는 헬퍼.
fn test_config(sustained_secs: u64, cooldown_secs: u64) -> MonitorConfig {
    MonitorConfig {
        sample_interval_secs: 1,
        buffer_capacity: 64,
        cpu_threshold_percent: 80.0,
        vram_threshold_percent: 90.0,
        sustained_secs,
        cooldown_secs,
        output_dir: std::env::temp_dir(),
        max_iterations: None,
    }
}

/// 스냅샷들을Detector에 주입하고 발생한 경고 이벤트만 모아주는 헬퍼.
fn collect_events(
    detector: &mut AnomalyDetector,
    snapshots: &[SystemSnapshot],
) -> Vec<AnomalyEvent> {
    snapshots
        .iter()
        .filter_map(|snapshot| detector.evaluate(snapshot))
        .collect()
}

/// 링 버퍼에 남은 스냅샷의 타임스탬프를 순서대로 추출하는 헬퍼.
fn timestamps_in_order(buffer: &MetricRingBuffer) -> Vec<u64> {
    buffer
        .snapshots_in_order()
        .iter()
        .map(|snapshot| snapshot.timestamp_unix_secs)
        .collect()
}

/// 테스트가 끝나면 반드시 삭제되는 임시 디렉터리 관리 헬퍼.
struct TempDirGuard(PathBuf);

impl TempDirGuard {
    fn create(tag: &str) -> Self {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("시스템 시각이 정상적이어야 한다")
            .as_nanos();
        let path = std::env::temp_dir().join(format!("syswatch_agent_{tag}_{}_{nanos}", std::process::id()));
        fs::create_dir_all(&path).expect("임시 디렉터리를 만들 수 없다");
        TempDirGuard(path)
    }

    fn path(&self) -> &Path {
        &self.0
    }
}

impl Drop for TempDirGuard {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}