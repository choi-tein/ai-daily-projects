//! vram-router 관측성 메트릭 및 GPU VRAM 상태 수집 모듈.
//!
//! 마일스톤 2에서 추가된 모듈로, 프록시 처리량과 우선순위별 요청 수,
//! 누적 토큰 수, 평균 지연 시간, 그리고 현재 GPU VRAM 사용량을
//! `GET /metrics` 엔드포인트에서 JSON으로 노출할 수 있게 합니다.

use std::process::Command;
use std::sync::{
    atomic::{AtomicU64, Ordering},
    Arc,
};

use serde::Serialize;

use crate::priority::RequestPriority;

/// `nvidia-smi` 호출로 읽은 단일 GPU VRAM 스냅샷.
#[derive(Debug, Clone, Serialize)]
pub struct GpuVramSnapshot {
    /// GPU 모델명.
    pub name: String,
    /// 사용 중인 VRAM (MiB).
    pub memory_used_mib: f64,
    /// 전체 VRAM (MiB).
    pub memory_total_mib: f64,
    /// VRAM 사용률 (%).
    pub memory_used_percent: f64,
    /// GPU 연산 사용률 (%).
    pub utilization_percent: f64,
}

/// `/metrics` 응답에 담기는 누적 통계 스냅샷.
#[derive(Debug, Clone, Serialize)]
pub struct MetricsSnapshot {
    /// 누적 전체 요청 수.
    pub total_requests: u64,
    /// 2xx 성공 응답 수.
    pub success_requests: u64,
    /// 실패(4xx/5xx/네트워크 오류) 응답 수.
    pub error_requests: u64,
    /// `high` 우선순위로 처리된 요청 수.
    pub high_priority_requests: u64,
    /// `low` 우선순위로 처리된 요청 수.
    pub low_priority_requests: u64,
    /// 누적 프롬프트 토큰 수.
    pub total_prompt_tokens: u64,
    /// 누적 생성 토큰 수.
    pub total_completion_tokens: u64,
    /// 누적 전체 토큰 수.
    pub total_tokens: u64,
    /// 누적 처리 시간(밀리초).
    pub total_elapsed_ms: u64,
    /// 요청당 평균 처리 시간(밀리초).
    pub avg_elapsed_ms: f64,
}

#[derive(Default)]
struct MetricsCounters {
    total_requests: AtomicU64,
    success_requests: AtomicU64,
    error_requests: AtomicU64,
    high_priority_requests: AtomicU64,
    low_priority_requests: AtomicU64,
    total_prompt_tokens: AtomicU64,
    total_completion_tokens: AtomicU64,
    total_tokens: AtomicU64,
    total_elapsed_ms: AtomicU64,
}

/// 여러 비동기 핸들러에서 lock 없이 안전하게 공유하는 메트릭 집계기.
#[derive(Clone, Default)]
pub struct RouterMetrics {
    counters: Arc<MetricsCounters>,
}

impl RouterMetrics {
    /// 새 메트릭 집계기를 생성합니다.
    pub fn new() -> Self {
        Self::default()
    }

    /// 완료된 요청 1건의 결과를 원자적으로 누적합니다.
    pub fn record_request(
        &self,
        priority: RequestPriority,
        is_success: bool,
        elapsed_ms: u128,
        prompt_tokens: Option<u64>,
        completion_tokens: Option<u64>,
        total_tokens: Option<u64>,
    ) {
        self.counters.total_requests.fetch_add(1, Ordering::Relaxed);
        if is_success {
            self.counters.success_requests.fetch_add(1, Ordering::Relaxed);
        } else {
            self.counters.error_requests.fetch_add(1, Ordering::Relaxed);
        }

        match priority {
            RequestPriority::High => {
                self.counters
                    .high_priority_requests
                    .fetch_add(1, Ordering::Relaxed);
            }
            RequestPriority::Low => {
                self.counters
                    .low_priority_requests
                    .fetch_add(1, Ordering::Relaxed);
            }
        }

        if let Some(value) = prompt_tokens {
            self.counters
                .total_prompt_tokens
                .fetch_add(value, Ordering::Relaxed);
        }
        if let Some(value) = completion_tokens {
            self.counters
                .total_completion_tokens
                .fetch_add(value, Ordering::Relaxed);
        }
        if let Some(value) = total_tokens {
            self.counters.total_tokens.fetch_add(value, Ordering::Relaxed);
        }

        let clamped_ms = u64::try_from(elapsed_ms).unwrap_or(u64::MAX);
        self.counters
            .total_elapsed_ms
            .fetch_add(clamped_ms, Ordering::Relaxed);
    }

    /// 현재까지의 누적 통계 스냅샷을 반환합니다.
    pub fn snapshot(&self) -> MetricsSnapshot {
        let total_requests = self.counters.total_requests.load(Ordering::Relaxed);
        let total_elapsed_ms = self.counters.total_elapsed_ms.load(Ordering::Relaxed);
        let avg_elapsed_ms = if total_requests == 0 {
            0.0
        } else {
            (total_elapsed_ms as f64 / total_requests as f64 * 100.0).round() / 100.0
        };

        MetricsSnapshot {
            total_requests,
            success_requests: self.counters.success_requests.load(Ordering::Relaxed),
            error_requests: self.counters.error_requests.load(Ordering::Relaxed),
            high_priority_requests: self
                .counters
                .high_priority_requests
                .load(Ordering::Relaxed),
            low_priority_requests: self.counters.low_priority_requests.load(Ordering::Relaxed),
            total_prompt_tokens: self.counters.total_prompt_tokens.load(Ordering::Relaxed),
            total_completion_tokens: self
                .counters
                .total_completion_tokens
                .load(Ordering::Relaxed),
            total_tokens: self.counters.total_tokens.load(Ordering::Relaxed),
            total_elapsed_ms,
            avg_elapsed_ms,
        }
    }
}

/// `nvidia-smi` 한 줄 CSV 출력을 파싱합니다.
pub fn parse_nvidia_smi_csv(line: &str) -> Option<GpuVramSnapshot> {
    let parts: Vec<&str> = line.split(',').map(str::trim).collect();
    if parts.len() < 4 {
        return None;
    }

    let name = parts[0].to_string();
    let memory_used_mib = parts[1].parse::<f64>().ok()?;
    let memory_total_mib = parts[2].parse::<f64>().ok()?;
    let utilization_percent = parts[3].parse::<f64>().ok()?;
    let memory_used_percent = if memory_total_mib > 0.0 {
        (memory_used_mib / memory_total_mib * 10000.0).round() / 100.0
    } else {
        0.0
    };

    Some(GpuVramSnapshot {
        name,
        memory_used_mib,
        memory_total_mib,
        memory_used_percent,
        utilization_percent,
    })
}

/// 현재 서버의 첫 번째 NVIDIA GPU VRAM 상태를 조회합니다.
///
/// `nvidia-smi`가 없거나 실패해도 프록시를 멈추지 않도록 `None`을 반환합니다.
pub fn query_gpu_vram() -> Option<GpuVramSnapshot> {
    let output = Command::new("nvidia-smi")
        .args([
            "--query-gpu=name,memory.used,memory.total,utilization.gpu",
            "--format=csv,noheader,nounits",
        ])
        .output()
        .ok()?;

    if !output.status.success() {
        return None;
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    let first_line = stdout.lines().next()?.trim();
    parse_nvidia_smi_csv(first_line)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_nvidia_smi_csv_valid() {
        let parsed = parse_nvidia_smi_csv("NVIDIA GeForce RTX 4090, 21000, 24564, 15")
            .expect("유효한 CSV 라인은 파싱되어야 합니다.");
        assert_eq!(parsed.name, "NVIDIA GeForce RTX 4090");
        assert!((parsed.memory_used_mib - 21000.0).abs() < f64::EPSILON);
        assert!((parsed.memory_total_mib - 24564.0).abs() < f64::EPSILON);
        assert!((parsed.memory_used_percent - 85.49).abs() < 0.01);
        assert!((parsed.utilization_percent - 15.0).abs() < f64::EPSILON);
    }

    #[test]
    fn router_metrics_accumulates_counts_and_tokens() {
        let metrics = RouterMetrics::new();
        metrics.record_request(RequestPriority::High, true, 100, Some(10), Some(20), Some(30));
        metrics.record_request(RequestPriority::Low, false, 300, None, None, None);

        let snap = metrics.snapshot();
        assert_eq!(snap.total_requests, 2);
        assert_eq!(snap.success_requests, 1);
        assert_eq!(snap.error_requests, 1);
        assert_eq!(snap.high_priority_requests, 1);
        assert_eq!(snap.low_priority_requests, 1);
        assert_eq!(snap.total_prompt_tokens, 10);
        assert_eq!(snap.total_completion_tokens, 20);
        assert_eq!(snap.total_tokens, 30);
        assert_eq!(snap.total_elapsed_ms, 400);
        assert!((snap.avg_elapsed_ms - 200.0).abs() < f64::EPSILON);
    }
}
