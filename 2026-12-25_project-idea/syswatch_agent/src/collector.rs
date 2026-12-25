//! 시스템 상태 수집 모듈입니다.
//!
//! 이 모듈은 리눅스의 `/proc` 파일을 읽고, GPU 가 있는 경우에만 `nvidia-smi` 명령을
//! 실행해서 CPU / 메모리 / GPU 정보를 [`SystemSnapshot`] 하나로 모아줍니다.
//!
//! 외부 크레이트(서드파티 라이브러리)를 쓰지 않기 때문에 `std::fs`, `std::process`,
//! `std::time` 같은 표준 라이브러리만 사용합니다.
//!
//! CPU 사용률은 "순간값"이 아니라 "어제 측정한 값과 지금 측정된 값의 차이"로 계산합니다.
//! 그래서 [`collect_snapshot`] 에上一次(이전) 결과를 넘겨주고 다시 받아서 저장하는
//! 방식을 사용합니다.

use std::fs;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

/// `/proc/stat` 에서 읽은 CPU 시간 누적값입니다.
///
/// 값의 단위는 리눅스가 시간을 세는 최소 단위(jiffy, 보통 10ms)이며,
/// 부팅 이후 누적된 값이라서 그대로 쓰면 Become Become… 즉 절대값이므로
/// 두 시점의 "차이"를 계산해줘야 실제 사용률이 나옵니다.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CpuTimes {
    /// 모든 CPU 컬럼(user, nice, system, idle, iowait, ...)의 합계.
    pub total: u64,
    /// 놀던 시간의 합계. `idle` + `iowait` 을 함께 더한 값입니다.
    ///
    /// WHY: iowait 는 "디스크 입출력 때문에 놀고 있는 시간"이라서
    /// CPU 를 쓰지 않은 시간으로 보기 때문에 idle 에 같이 묶습니다.
    pub idle: u64,
}

/// 메모리 사용 현황입니다. 모든 메모리 값은 KiB 단위입니다.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct MemoryStats {
    /// 물리 메모리 전체 용량(KiB).
    pub total_kib: u64,
    /// 지금 바로 새 프로그램에 줄 수 있는 메모리(KiB).
    pub available_kib: u64,
    /// 전체에서 사용 중인 메모리(KiB).
    pub used_kib: u64,
    /// 사용률(0.0 ~ 100.0).
    pub used_percent: f64,
}

/// GPU 상태입니다. 메모리 값은 MiB 단위입니다.
#[derive(Debug, Clone, PartialEq)]
pub struct GpuStats {
    /// GPU 이름(예: `NVIDIA GeForce RTX 4090`).
    pub name: String,
    /// 사용 중인 GPU 메모리(MiB).
    pub memory_used_mib: u64,
    /// 전체 GPU 메모리(MiB).
    pub memory_total_mib: u64,
    /// GPU 메모리 사용률(0.0 ~ 100.0).
    pub memory_used_percent: f64,
    /// GPU 연산 유량 사용률(0.0 ~ 100.0).
    pub utilization_percent: f64,
}

/// 한 시점의 시스템 상태 전체 모음입니다.
#[derive(Debug, Clone, PartialEq)]
pub struct SystemSnapshot {
    /// 스냅샷을 만든 시각(1970-01-01 00:00:00 UTC 기준 초).
    pub timestamp_unix_secs: u64,
    /// 이전 CPU 측정값과 비교해서 계산한 CPU 사용률(0.0 ~ 100.0).
    pub cpu_usage_percent: f64,
    /// 메모리 정보.
    pub memory: MemoryStats,
    /// GPU 정보가 있으면 `Some`, 없거나 읽기에 실패하면 `None`.
    pub gpu: Option<GpuStats>,
    /// GPU 를 읽다 실패한 이유. 성공했으면 `None`.
    ///
    /// WHY: GPU 가 없는 서버에서도 모니터링이 계속 동작해야 하므로
    /// 실패를 `Err` 로 올리지 않고 이 필드에 담아 둡니다.
    pub gpu_error: Option<String>,
}

/// `/proc/stat` 내용에서 첫 번째 `cpu ` 라인을 파싱합니다.
///
/// `/proc/stat` 의 첫 줄 형식 예시:
/// `cpu  1000 0 500 8000 200 10 20 0 0 0`
///
/// 파싱 규칙:
/// - `cpu ` 로 시작하는 첫 줄만 사용합니다. (`cpu0`, `cpu1` 은 코어별 값이라 제외)
/// - 라벨(`cpu`) 다음부터 숫자로 변환되는 컬럼만 읽습니다.
/// - 숫자 컬럼이 4개 미만이면 에러를 돌려줍니다(user, nice, system, idle 필요).
/// - `total` 은 읽은 모든 숫자 컬럼의 합계, `idle` 은 `idle` + `iowait` 입니다.
pub fn parse_proc_stat(content: &str) -> Result<CpuTimes, String> {
    for line in content.lines() {
        // 전체 CPU 합계 라인은 정확히 "cpu " 로 시작합니다. ("cpu0" 은 개별 코어)
        if !line.starts_with("cpu ") {
            continue;
        }

        let mut numbers: Vec<u64> = Vec::new();
        for token in line.split_whitespace().skip(1) {
            match token.parse::<u64>() {
                Ok(value) => numbers.push(value),
                // WHY: 커널 버전따라 컬럼이 추가/생략될 수 있으므로,
                // 숫자가 아닌 토큰을 만나면 그 지점에서 읽기를 멈추고 지금까지 모은 값만 씁니다.
                Err(_) => break,
            }
        }

        if numbers.len() < 4 {
            return Err(format!(
                "/proc/stat 의 cpu 라인을 해석할 수 없습니다. 숫자 컬럼이 4개 이상 필요한데 {}개만 찾았습니다.",
                numbers.len()
            ));
        }

        // 컬럼 순서: 0 user, 1 nice, 2 system, 3 idle, 4 iowait
        let idle = numbers[3];
        let iowait = numbers.get(4).copied().unwrap_or(0);

        return Ok(CpuTimes {
            total: numbers.iter().sum(),
            idle: idle + iowait,
        });
    }

    Err("/proc/stat 에서 'cpu ' 로 시작하는 라인(전체 CPU 라인)을 찾지 못했습니다.".to_string())
}

/// 이전/현재 CPU 누적값을 비교해서 CPU 사용률(%)을 계산합니다.
///
/// WHY `saturating_sub` 를 쓰는가:
/// 카운터가 리셋되거나(재부팅, 값 역류) 계산 순서가 뒤바뀌면 음수가 됩니다.
/// `u64` 는 음수가 없으므로 포화减法(0으로clamp)로 안전하게 막습니다.
pub fn calculate_cpu_usage_percent(previous: CpuTimes, current: CpuTimes) -> f64 {
    let total_delta = current.total.saturating_sub(previous.total);
    let idle_delta = current.idle.saturating_sub(previous.idle);

    // 두 측정 사이 시간 간격이 0이면 사용률을 계산할 수 없으므로 0% 로 봅니다.
    if total_delta == 0 {
        return 0.0;
    }

    let busy_delta = total_delta.saturating_sub(idle_delta);
    let percent = (busy_delta as f64 / total_delta as f64) * 100.0;

    // 반올림 오차나 카운터 이상값으로 0~100 밖으로 나가지 않게 방어합니다.
    percent.clamp(0.0, 100.0)
}

/// `/proc/meminfo` 내용을 파싱해서 [`MemoryStats`] 를 만듭니다.
///
/// 파일 형식 예시:
/// `MemTotal:       16346240 kB`
///
/// 주의: `MemAvailable` 이 없는 오래된 커널에서는 `MemFree` 로 대신합니다.
/// WHY: `MemFree` 만 쓰면 "캐시로 잡혀 있는 메모리"까지 전부 사용 중으로 계산되어
/// 실제보다 사용률이 hugely 높게(negative 아님, 매우 높게) 나오기 때문입니다.
pub fn parse_proc_meminfo(content: &str) -> Result<MemoryStats, String> {
    let mut total_kib: Option<u64> = None;
    let mut available_kib: Option<u64> = None;
    let mut free_kib: Option<u64> = None;

    for line in content.lines() {
        // `키: 값 kB` 형태이므로 ':' 로 한 번만 나눕니다.
        let mut columns = line.splitn(2, ':');
        let key = columns.next().unwrap_or_default().trim();
        let value = columns.next().unwrap_or_default().trim();

        // 값의 첫 덩어리(숫자 부분)만 씁니다. 단위(kB)는 무시합니다.
        let kib = match value.split_whitespace().next().and_then(|first| first.parse::<u64>().ok()) {
            Some(number) => number,
            None => continue,
        };

        match key {
            "MemTotal" => total_kib = Some(kib),
            "MemAvailable" => available_kib = Some(kib),
            "MemFree" => free_kib = Some(kib),
            _ => {}
        }
    }

    let total_kib = total_kib.ok_or_else(|| {
        "/proc/meminfo 에서 MemTotal 라인을 찾지 못했습니다. 리눅스가 아닌 환경일 수 있습니다."
            .to_string()
    })?;

    let available_kib = match available_kib {
        Some(value) => value,
        None => free_kib.ok_or_else(|| {
            "/proc/meminfo 에서 MemAvailable 와 MemFree 라인을 모두 찾지 못했습니다.".to_string()
        })?,
    };

    let used_kib = total_kib.saturating_sub(available_kib);
    let used_percent = if total_kib == 0 {
        0.0
    } else {
        (used_kib as f64 / total_kib as f64) * 100.0
    };

    Ok(MemoryStats {
        total_kib,
        available_kib,
        used_kib,
        used_percent,
    })
}

/// `nvidia-smi` 의 CSV 한 줄을 파싱해서 [`GpuStats`] 를 만듭니다.
///
/// 기대하는 형식(쉼표로 구분, 단위는 MiB / %):
/// `NVIDIA GeForce RTX 4090, 21113, 24564, 0`
///
/// 첫 번째 공백이 아닌 라인을 사용하며, 쉼표로 나눈 뒤 각 칸의 공백을 제거합니다.
pub fn parse_nvidia_smi_output(output: &str) -> Result<GpuStats, String> {
    let line = output
        .lines()
        .map(str::trim)
        .find(|candidate| !candidate.is_empty())
        .ok_or_else(|| "nvidia-smi 출력이 비어 있어서 GPU 정보를 읽을 수 없습니다.".to_string())?;

    let parts: Vec<&str> = line.split(',').map(str::trim).collect();
    if parts.len() < 4 {
        return Err(format!(
            "nvidia-smi 출력 형식이 올바르지 않습니다. 쉼표로 나눈 컬럼이 4개 필요한데 {}개입니다. 원본: {}",
            parts.len(),
            line
        ));
    }

    // WHY: GPU 이름 안에 쉼표가 섞여 있을 수 있으므로,
    // 숫자 세 개(사용 메모리, 전체 메모리, 사용률)는 "마지막 세 칸"으로Fixed 위치를 잡습니다.
    let number_start = parts.len() - 3;
    let name = parts[0].to_string();

    let memory_used_mib = parts[number_start].parse::<u64>().map_err(|error| {
        format!("GPU 사용 메모리 값 '{}' 을(를) 숫자로 변환할 수 없습니다: {}", parts[number_start], error)
    })?;
    let memory_total_mib = parts[number_start + 1].parse::<u64>().map_err(|error| {
        format!("GPU 전체 메모리 값 '{}' 을(를) 숫자로 변환할 수 없습니다: {}", parts[number_start + 1], error)
    })?;
    let utilization_percent =
        parts[number_start + 2].parse::<f64>().map_err(|error| {
            format!("GPU 사용률 값 '{}' 을(를) 숫자로 변환할 수 없습니다: {}", parts[number_start + 2], error)
        })?;

    // WHY: 전체 메모리가 0으로 reported 되는异常情况이 있어 0으로 나누는 연산을 피합니다.
    let memory_used_percent = if memory_total_mib == 0 {
        0.0
    } else {
        (memory_used_mib as f64 / memory_total_mib as f64) * 100.0
    };

    Ok(GpuStats {
        name,
        memory_used_mib,
        memory_total_mib,
        memory_used_percent: memory_used_percent.clamp(0.0, 100.0),
        utilization_percent: utilization_percent.clamp(0.0, 100.0),
    })
}

/// `/proc/stat` 파일을 읽어 [`CpuTimes`] 를 반환합니다.
pub fn read_cpu_times() -> Result<CpuTimes, String> {
    let content = fs::read_to_string("/proc/stat")
        .map_err(|error| format!("/proc/stat 파일을 읽을 수 없습니다: {}", error))?;
    parse_proc_stat(&content)
}

/// `/proc/meminfo` 파일을 읽어 [`MemoryStats`] 를 반환합니다.
pub fn read_memory_stats() -> Result<MemoryStats, String> {
    let content = fs::read_to_string("/proc/meminfo")
        .map_err(|error| format!("/proc/meminfo 파일을 읽을 수 없습니다: {}", error))?;
    parse_proc_meminfo(&content)
}

/// `nvidia-smi` 명령을 실행해서 [`GpuStats`] 를 반환합니다.
///
/// GPU 드라이버가 없거나 명령이 없으면 실행 자체가 실패하므로,
/// 그 경우에도 이해할 수 있는 한국어 에러 메시지를 돌려줍니다.
pub fn read_gpu_stats() -> Result<GpuStats, String> {
    let output = Command::new("nvidia-smi")
        .args([
            "--query-gpu=name,memory.used,memory.total,utilization.gpu",
            "--format=csv,noheader,nounits",
        ])
        .output()
        .map_err(|error| {
            format!(
                "nvidia-smi 명령을 실행할 수 없습니다(NVIDIA 드라이버 미설치 또는 PATH 에 없음): {}",
                error
            )
        })?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!(
            "nvidia-smi 가 실패로 종료했습니다: {}",
            stderr.trim()
        ));
    }

    // stdout 이 잘못된 바이트를 포함해도 전체 모니터링이 깨지지 않게 손실 변환을 사용합니다.
    let stdout = String::from_utf8_lossy(&output.stdout);
    parse_nvidia_smi_output(&stdout)
}

/// 현재 시각을 유닉스 타임스탬프(1970-01-01 기준 초)로 반환합니다.
///
/// WHY `u64` 로 감싼가: 시스템 시계가 1970년 이전으로 어긋난 경우에도
/// `Err` 를 던지지 않도록 0을 돌려주기 위함입니다.
pub fn current_unix_timestamp_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|duration| duration.as_secs())
        .unwrap_or(0)
}

/// 현재 시스템 상태를 한 번 수집해서 [`SystemSnapshot`] 을 만듭니다.
///
/// 반환값이 `(스냅샷, 이번 CPU 누적값)` 인 이유는,
/// 다음 호출 때 CPU 사용률을 계산하려면 "이번 측정값"을 저장해 두어야 하기 때문입니다.
///
/// CPU 나 메모리를 읽는 데 실패하면 `Err` 를 돌려주지만,
/// GPU 는 실패해도 `gpu: None` 과 `gpu_error: Some(사유)` 로 채워 계속 동작합니다.
pub fn collect_snapshot(previous_cpu: CpuTimes) -> Result<(SystemSnapshot, CpuTimes), String> {
    let timestamp_unix_secs = current_unix_timestamp_secs();

    let current_cpu = read_cpu_times()?;
    let cpu_usage_percent = calculate_cpu_usage_percent(previous_cpu, current_cpu);
    let memory = read_memory_stats()?;

    let (gpu, gpu_error) = match read_gpu_stats() {
        Ok(stats) => (Some(stats), None),
        Err(error) => (None, Some(error)),
    };

    let snapshot = SystemSnapshot {
        timestamp_unix_secs,
        cpu_usage_percent,
        memory,
        gpu,
        gpu_error,
    };

    Ok((snapshot, current_cpu))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_aggregate_cpu_line() {
        let content = "cpu  10 0 5 80 5 0 0 0 0 0\n";
        let times = parse_proc_stat(content).expect("cpu 라인을 파싱해야 합니다");
        // total = 10+0+5+80+5 = 100, idle = 80 + iowait 5 = 85
        assert_eq!(times, CpuTimes { total: 100, idle: 85 });
    }

    #[test]
    fn ignores_per_core_lines() {
        let content = "cpu0 100 100 100 100 0 0 0 0 0 0\nintr 1 2 3\n";
        assert!(parse_proc_stat(content).is_err());
    }

    #[test]
    fn cpu_usage_between_two_samples() {
        let previous = CpuTimes { total: 100, idle: 80 };
        let current = CpuTimes { total: 200, idle: 170 };
        // 전체 증가 100 중 놀던 시간 90 이므로 사용률은 10%
        assert!((calculate_cpu_usage_percent(previous, current) - 10.0).abs() < 0.0001);
    }

    #[test]
    fn cpu_usage_is_zero_when_no_time_passed() {
        let same = CpuTimes { total: 50, idle: 40 };
        assert_eq!(calculate_cpu_usage_percent(same, same), 0.0);
    }

    #[test]
    fn parses_meminfo_with_available() {
        let content = "MemTotal:       16000 kB\nMemFree:         2000 kB\nMemAvailable:     6000 kB\n";
        let stats = parse_meminfo_for_test(content);
        assert_eq!(stats.total_kib, 16000);
        assert_eq!(stats.available_kib, 6000);
        assert_eq!(stats.used_kib, 10000);
        assert!((stats.used_percent - 62.5).abs() < 0.0001);
    }

    // 테스트 편의를 위해 바로 감싸서 쓰는 도우미입니다.
    fn parse_meminfo_for_test(content: &str) -> MemoryStats {
        parse_proc_meminfo(content).expect("meminfo 를 파싱해야 합니다")
    }

    #[test]
    fn meminfo_falls_back_to_mem_free() {
        let content = "MemTotal: 1000 kB\nMemFree: 400 kB\n";
        let stats = parse_meminfo_for_test(content);
        assert_eq!(stats.available_kib, 400);
        assert_eq!(stats.used_kib, 600);
    }

    #[test]
    fn parses_nvidia_smi_line() {
        let stats = parse_nvidia_smi_output("NVIDIA GeForce RTX 4090, 21113, 24564, 55\n")
            .expect("nvidia-smi 출력을 파싱해야 합니다");
        assert_eq!(stats.name, "NVIDIA GeForce RTX 4090");
        assert_eq!(stats.memory_used_mib, 21113);
        assert_eq!(stats.memory_total_mib, 24564);
        assert!((stats.memory_used_percent - 85.948).abs() < 0.01);
        assert_eq!(stats.utilization_percent, 55.0);
    }

    #[test]
    fn nvidia_smi_total_zero_does_not_panic() {
        let stats = parse_nvidia_smi_output("Some GPU, 0, 0, 0\n").expect("0 나눗셈 방어 확인");
        assert_eq!(stats.memory_used_percent, 0.0);
    }
}
