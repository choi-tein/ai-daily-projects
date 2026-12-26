//! 시스템 상태 수집 결과를ring buffer에 보관하고, 이상 징후를 찾아 JSON 덤프로 남기는 모듈입니다.
//!
//! 이 모듈은 크게 세 가지 역할을 나눕니다.
//! 1. [`MetricRingBuffer`] : 최신 스냅샷만 정해진 개수만큼 보관하는 원형 버퍼
//! 2. [`AnomalyDetector`]  : "몇 초 동안 임계값을 넘었다"를 판단해 [`AnomalyEvent`]를 만드는 탐지기
//! 3. [`serialize_dump_to_json`] / [`write_dump_file`] : 사후에 보기 위한 JSON 덤프 작성
//!
//! 외부 크레이트 없이 표준 라이브러리(std)만 사용했습니다.

use std::collections::VecDeque;
use std::fs;
use std::path::{Path, PathBuf};

use crate::collector::SystemSnapshot;
use crate::config::MonitorConfig;

/// 고정 개수만 보관하는 원형 버퍼(ring buffer)입니다.
///
/// WHY: 모니터링 에이전트는 오래된 데이터를 계속 메모리에 쌓아두면 결국 메모리를 계속 소비합니다.
/// 개수를 정해두면 메모리 사용량이 항상 일정하게 유지되므로 장기 실행 서버에서도 안전합니다.
#[derive(Debug, Clone)]
pub struct MetricRingBuffer {
    /// 실제 보관 가능한 최대 개수. 항상 1 이상입니다.
    capacity: usize,
    /// 앞에서가 가장 오래된 스냅샷, 뒤가 가장 최신 스냅샷입니다.
    entries: VecDeque<SystemSnapshot>,
}

impl MetricRingBuffer {
    /// 주어진 개수(`capacity`)만큼 보관할 버퍼를 만듭니다.
    ///
    /// WHY: `capacity`가 0이면push할 때마다 즉시 사라져버리므로, 최소 1개로 보정합니다.
    pub fn new(capacity: usize) -> Self {
        let effective_capacity = capacity.max(1);
        Self {
            capacity: effective_capacity,
            entries: VecDeque::with_capacity(effective_capacity),
        }
    }

    /// 새 스냅샷을 뒤에 붙입니다. 버퍼가 가득 찼으면 가장 오래된 것을 먼저 버립니다.
    pub fn push(&mut self, snapshot: SystemSnapshot) {
        if self.entries.len() == self.capacity {
            self.entries.pop_front();
        }
        self.entries.push_back(snapshot);
    }

    /// 현재 보관 중인 스냅샷 개수입니다.
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    /// 보관 중인 스냅샷이 하나도 없으면 `true`입니다.
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// 이 버퍼가 보관할 수 있는 최대 개수입니다.
    pub fn capacity(&self) -> usize {
        self.capacity
    }

    /// 오래된 것부터 최신 것 순서로 스냅샷 참조를 돌려줍니다.
    ///
    /// WHY: 복사하지 않고 빌려오기 때문에, 스냅샷이 커도 복사 비용이 들지 않습니다.
    pub fn snapshots_in_order(&self) -> Vec<&SystemSnapshot> {
        self.entries.iter().collect()
    }
}

/// 임계값 초과가 일정 시간 지속되었을 때 만드는 이상 이벤트 한 건입니다.
#[derive(Debug, Clone, PartialEq)]
pub struct AnomalyEvent {
    /// 이벤트가 발생한 시각(유닉스 초).
    pub timestamp_unix_secs: u64,
    /// why(왜 이상으로 판단했는지)를 사람이 읽을 수 있는 문장으로 정리한 목록.
    pub reasons: Vec<String>,
    /// 이벤트 발생 시점의 CPU 사용률(%).
    pub cpu_usage_percent: f64,
    /// GPU 메모리 사용률(%). GPU 정보를 못 구했을 때는 `None`입니다.
    pub vram_usage_percent: Option<f64>,
    /// 임계값을 넘긴 채로 지나간 시간(초).
    pub sustained_secs: u64,
}

/// "임계값을 넘긴 상태가 몇 초 지속되었는지"를 기억하고 추적하는 탐지기입니다.
///
/// WHY: 순간적인 스파이크는 오탐(거짓 경보)이기 쉽습니다.
/// 시작 시각을 따로 저장해두면, 매번 히스토리를 보관하지 않고도 지속 시간을 계산할 수 있습니다.
#[derive(Debug, Clone)]
pub struct AnomalyDetector {
    /// CPU 사용률 임계값(%).
    cpu_threshold_percent: f64,
    /// GPU 메모리 사용률 임계값(%).
    vram_threshold_percent: f64,
    /// 이 시간(초) 이상 넘겨야 이상으로 인정합니다.
    sustained_secs: u64,
    /// 경보를 띄운 뒤, 이 시간(초) 동안에는 같은 경보를 다시 만들지 않습니다.
    cooldown_secs: u64,
    /// CPU가 임계값을 넘르기 "시작한" 시각. 정상으로 돌아오면 `None`으로 되돌립니다.
    cpu_above_since_secs: Option<u64>,
    /// GPU 메모리가 임계값을 넘르기 "시작한" 시각.
    vram_above_since_secs: Option<u64>,
    /// 마지막으로 경보를 만든 시각. 재발 경보(cooldown)를 막는 데 쓰입니다.
    last_trigger_secs: Option<u64>,
}

impl AnomalyDetector {
    /// 설정(`config`)을 받아 탐지기를 만듭니다.
    pub fn new(config: &MonitorConfig) -> Self {
        Self {
            cpu_threshold_percent: config.cpu_threshold_percent,
            vram_threshold_percent: config.vram_threshold_percent,
            sustained_secs: config.sustained_secs,
            cooldown_secs: config.cooldown_secs,
            cpu_above_since_secs: None,
            vram_above_since_secs: None,
            last_trigger_secs: None,
        }
    }

    /// 스냅샷 하나를 평가해서, 이상이라면 [`AnomalyEvent`]를 반환합니다.
    pub fn evaluate(&mut self, snapshot: &SystemSnapshot) -> Option<AnomalyEvent> {
        let now = snapshot.timestamp_unix_secs;

        // --- CPU 상태 갱신 ---
        if snapshot.cpu_usage_percent >= self.cpu_threshold_percent {
            // 이미 기록이 있으면 "처음 넘긴 시각"을 유지해야 지속 시간이 계산됩니다.
            if self.cpu_above_since_secs.is_none() {
                self.cpu_above_since_secs = Some(now);
            }
        } else {
            // 기준 아래로 내려갔으니 새 사이클을 위해 초기화합니다.
            self.cpu_above_since_secs = None;
        }

        // --- GPU 메모리 상태 갱신 ---
        if let Some(gpu) = &snapshot.gpu {
            if gpu.memory_used_percent >= self.vram_threshold_percent {
                if self.vram_above_since_secs.is_none() {
                    self.vram_above_since_secs = Some(now);
                }
            } else {
                self.vram_above_since_secs = None;
            }
        } else {
            // GPU 정보를 못 얻은 상태에서는 임계값 판단을 할 수 없으므로 초기화합니다.
            self.vram_above_since_secs = None;
        }

        // --- 지속 시간 판단 ---
        // saturating_sub를 쓰는 이유는, 시각이 되돌아가는 경우(음수)가 만들어지지 않게 하기 위함입니다.
        let is_cpu_sustained = self
            .cpu_above_since_secs
            .map_or(false, |start| now.saturating_sub(start) >= self.sustained_secs);
        let is_vram_sustained = self
            .vram_above_since_secs
            .map_or(false, |start| now.saturating_sub(start) >= self.sustained_secs);

        if !is_cpu_sustained && !is_vram_sustained {
            return None;
        }

        // --- 쿨다운(재발 방지) 판단 ---
        if let Some(last) = self.last_trigger_secs {
            if now.saturating_sub(last) < self.cooldown_secs {
                return None;
            }
        }

        // --- 원인 문장 만들기 ---
        let mut reasons: Vec<String> = Vec::new();
        if is_cpu_sustained {
            reasons.push(format!(
                "CPU 사용률이 {:.2}%로 기준치 {:.2}%를 {}초 이상 지속했습니다.",
                snapshot.cpu_usage_percent, self.cpu_threshold_percent, self.sustained_secs
            ));
        }
        if is_vram_sustained {
            reasons.push(format!(
                "GPU 메모리 사용률이 {:.2}%로 기준치 {:.2}%를 {}초 이상 지속했습니다.",
                snapshot.gpu.as_ref().map_or(0.0, |gpu| gpu.memory_used_percent),
                self.vram_threshold_percent,
                self.sustained_secs
            ));
        }

        self.last_trigger_secs = Some(now);

        Some(AnomalyEvent {
            timestamp_unix_secs: now,
            reasons,
            cpu_usage_percent: snapshot.cpu_usage_percent,
            vram_usage_percent: snapshot.gpu.as_ref().map(|gpu| gpu.memory_used_percent),
            sustained_secs: self.sustained_secs.max(
                self.cpu_above_since_secs
                    .map_or(0, |start| now.saturating_sub(start))
                    .max(self.vram_above_since_secs.map_or(0, |start| now.saturating_sub(start))),
            ),
        })
    }
}

/// JSON 문자열에 넣을 수 있도록 위험한 문자를 이스케이프 처리합니다.
///
/// WHY: GPU 이름이나 에러 메시지에는 따옴표나 줄바꿈이 들어올 수 있고,
/// 그대로 넣으면 JSON이 깨져서 다른 도구에서 읽을 수 없습니다.
pub fn escape_json_string(raw: &str) -> String {
    let mut escaped = String::with_capacity(raw.len());

    for character in raw.chars() {
        match character {
            '\\' => escaped.push_str("\\\\"),
            '"' => escaped.push_str("\\\""),
            '\n' => escaped.push_str("\\n"),
            '\r' => escaped.push_str("\\r"),
            '\t' => escaped.push_str("\\t"),
            // 0x20보다 작은 제어 문자는 그대로 넣으면 안 되므로 \uXXXX 형태로 씁니다.
            other if (other as u32) < 0x20 => {
                escaped.push_str(&format!("\\u{:04x}", other as u32));
            }
            other => escaped.push(other),
        }
    }

    escaped
}

/// `Option<f64>`를 JSON 숫자 또는 `null` 문자열로 바꿉니다.
fn optional_f64_to_json(value: Option<f64>) -> String {
    match value {
        Some(number) => format!("{:.2}", number),
        None => "null".to_string(),
    }
}

/// 스냅샷 하나를 들여쓰기된 JSON 객체 문자열로 바꿉니다.
fn snapshot_to_json(snapshot: &SystemSnapshot) -> String {
    let mut block = String::new();

    block.push_str("    {\n");
    block.push_str(&format!(
        "      \"timestamp_unix_secs\": {},\n",
        snapshot.timestamp_unix_secs
    ));
    block.push_str(&format!(
        "      \"cpu_usage_percent\": {:.2},\n",
        snapshot.cpu_usage_percent
    ));

    block.push_str("      \"memory\": {\n");
    block.push_str(&format!("        \"total_kib\": {},\n", snapshot.memory.total_kib));
    block.push_str(&format!(
        "        \"available_kib\": {},\n",
        snapshot.memory.available_kib
    ));
    block.push_str(&format!("        \"used_kib\": {},\n", snapshot.memory.used_kib));
    block.push_str(&format!(
        "        \"used_percent\": {:.2}\n",
        snapshot.memory.used_percent
    ));
    block.push_str("      },\n");

    match &snapshot.gpu {
        Some(gpu) => {
            block.push_str("      \"gpu\": {\n");
            block.push_str(&format!(
                "        \"name\": \"{}\",\n",
                escape_json_string(&gpu.name)
            ));
            block.push_str(&format!(
                "        \"memory_used_mib\": {:.2},\n",
                gpu.memory_used_mib
            ));
            block.push_str(&format!(
                "        \"memory_total_mib\": {:.2},\n",
                gpu.memory_total_mib
            ));
            block.push_str(&format!(
                "        \"memory_used_percent\": {:.2},\n",
                gpu.memory_used_percent
            ));
            block.push_str(&format!(
                "        \"utilization_percent\": {:.2}\n",
                gpu.utilization_percent
            ));
            block.push_str("      },\n");
        }
        None => block.push_str("      \"gpu\": null,\n"),
    }

    match &snapshot.gpu_error {
        Some(message) => block.push_str(&format!(
            "      \"gpu_error\": \"{}\"\n",
            escape_json_string(message)
        )),
        None => block.push_str("      \"gpu_error\": null\n"),
    }

    block.push_str("    }");
    block
}

/// 이벤트와 함께 보관했던 스냅샷들을 예쁜(pretty-printed) JSON 문자열로 만듭니다.
pub fn serialize_dump_to_json(event: &AnomalyEvent, snapshots: &[&SystemSnapshot]) -> String {
    let mut json = String::new();

    json.push_str("{\n");
    json.push_str("  \"event\": {\n");
    json.push_str(&format!(
        "    \"timestamp_unix_secs\": {},\n",
        event.timestamp_unix_secs
    ));
    json.push_str(&format!("    \"sustained_secs\": {},\n", event.sustained_secs));
    json.push_str(&format!(
        "    \"cpu_usage_percent\": {:.2},\n",
        event.cpu_usage_percent
    ));
    json.push_str(&format!(
        "    \"vram_usage_percent\": {},\n",
        optional_f64_to_json(event.vram_usage_percent)
    ));

    json.push_str("    \"reasons\": [");
    if event.reasons.is_empty() {
        json.push_str("]\n");
    } else {
        json.push('\n');
        for (index, reason) in event.reasons.iter().enumerate() {
            json.push_str(&format!("      \"{}\"", escape_json_string(reason)));
            if index + 1 < event.reasons.len() {
                json.push(',');
            }
            json.push('\n');
        }
        json.push_str("    ]\n");
    }
    json.push_str("  },\n");

    json.push_str(&format!("  \"snapshot_count\": {},\n", snapshots.len()));

    json.push_str("  \"snapshots\": [");
    if snapshots.is_empty() {
        json.push_str("]\n");
    } else {
        let blocks: Vec<String> = snapshots.iter().map(|item| snapshot_to_json(item)).collect();
        json.push('\n');
        json.push_str(&blocks.join(",\n"));
        json.push_str("\n  ]\n");
    }

    json.push_str("}\n");
    json
}

/// JSON 덤프를 `output_dir`에 파일로 저장하고, 저장한 경로를 돌려줍니다.
///
/// WHY: 경보를 파일로 남기면 로그가 남지 않는 환경에서도 사후 분석이 가능합니다.
pub fn write_dump_file(
    output_dir: &Path,
    event: &AnomalyEvent,
    snapshots: &[&SystemSnapshot],
) -> Result<PathBuf, String> {
    // 폴더가 아직 없으면 만들어줍니다. (없으면 write가 실패하기 때문)
    fs::create_dir_all(output_dir)
        .map_err(|error| format!("덤프 폴더를 만들 수 없습니다: {error}"))?;

    let json = serialize_dump_to_json(event, snapshots);
    let file_name = format!("syswatch_dump_{}.json", event.timestamp_unix_secs);
    let file_path = output_dir.join(file_name);

    fs::write(&file_path, json).map_err(|error| format!("덤프 파일을 쓸 수 없습니다: {error}"))?;

    Ok(file_path)
}
