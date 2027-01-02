#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace quant_bench {

// 벤치마크 기본 설정 상수 (매직 넘버 방지)
constexpr int kDefaultWarmupRuns = 2;
constexpr int kDefaultDecodeTokens = 64;
constexpr int kDefaultGpuIndex = 0;
constexpr int kDefaultPollIntervalMs = 5;
constexpr uint64_t kDefaultSeed = 42;
constexpr int kContextLength2K = 2048;
constexpr int kContextLength8K = 8192;

// CLI에서 전달받는 벤치마크 실행 설정
struct BenchmarkConfig {
    std::string model_path;
    std::string output_json_path;
    std::vector<int> context_lengths = {kContextLength2K, kContextLength8K};
    int warmup_runs = kDefaultWarmupRuns;
    int decode_tokens = kDefaultDecodeTokens;
    int gpu_index = kDefaultGpuIndex;
    int nvml_poll_interval_ms = kDefaultPollIntervalMs;
    uint64_t random_seed = kDefaultSeed;
    bool is_simulate_mode = false;
    bool should_create_sample_gguf = false;
};

// GGUF 바이너리 헤더에서 읽어 들인 모델 메타정보
struct GgufModelInfo {
    std::string file_path;
    std::string model_name;
    std::string quant_type;
    uint32_t gguf_version = 0;
    uint64_t tensor_count = 0;
    uint64_t metadata_kv_count = 0;
    uint64_t file_size_bytes = 0;
    bool is_valid_gguf = false;
};

// 단일 컨텍스트 길이(예: 2K 또는 8K)의 측정 결과
struct ContextBenchResult {
    int context_length = 0;
    int decode_tokens = 0;
    int warmup_runs = 0;
    double prefill_elapsed_ms = 0.0;
    double prefill_tokens_per_sec = 0.0;
    double decode_elapsed_ms = 0.0;
    double decode_tokens_per_sec = 0.0;
    double baseline_vram_mb = 0.0;
    double peak_vram_mb = 0.0;
    std::string timing_backend;
    std::string vram_backend;
};

// 전체 벤치마크 리포트
struct BenchmarkReport {
    std::string schema_version = "1.0";
    std::string execution_mode;
    std::string gpu_name;
    double total_vram_mb = 0.0;
    bool is_cuda_active = false;
    bool is_nvml_active = false;
    std::string hardware_note;
    GgufModelInfo model_info;
    BenchmarkConfig config;
    std::vector<ContextBenchResult> results;
};

}  // namespace quant_bench
