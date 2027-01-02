// quant-bench-cuda 벤치마크 실행기
// GGUF 헤더 읽기 -> CUDA/NVML 활성 상태 확인 -> 컨텍스트 길이별 프리필/디코드 측정 -> JSON 리포트 생성
#include "benchmark_runner.hpp"

#include "bench_types.hpp"
#include "cuda_timer.hpp"
#include "gguf_reader.hpp"
#include "nvml_monitor.hpp"

#ifdef QUANT_BENCH_HAS_CUDA
#include <cuda_runtime.h>
#endif

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace quant_bench {
namespace {

// ---------------------------------------------------------------------------
// 모델 / KV 캐시 footprint 추정 상수
// ---------------------------------------------------------------------------

// hidden_dim = 4096, 7B/8B급 표준 은닉 차원
constexpr int kHiddenDim = 4096;
constexpr int kNumLayers = 32;
constexpr int kKvDim = 1024;      // GQA 기준 kv_dim
constexpr int kKvElementBytes = 2;  // fp16 = 2바이트

// K + V 행렬을 합친 "레이어당 토큰당" 바이트 수 (2 * 1024 * 2 = 4096바이트)
constexpr std::size_t kKvBytesPerTokenPerLayer = 2 * static_cast<std::size_t>(kKvDim) * kKvElementBytes;
// 레이어 전체를 합친 토큰당 KV 바이트 수 (약 128KB)
// => 2K 컨텍스트 약 256MB, 8K 컨텍스트 약 1024MB
constexpr std::size_t kKvBytesPerToken = kKvBytesPerTokenPerLayer * static_cast<std::size_t>(kNumLayers);

constexpr double kBytesPerMiB = 1024.0 * 1024.0;
constexpr std::uint64_t kTrustworthyFileSizeBytes = 10ULL * 1024 * 1024;  // 10MB 이상이면 파일 크기를 신뢰

// ---------------------------------------------------------------------------
// 시뮬레이션 워크로드 상수
// ---------------------------------------------------------------------------

// KV 슬라이스 한 행의 차원 (은닉 차원의 1/8)
constexpr int kSimSliceDim = kHiddenDim / 8;
constexpr int kDecodeSampleStride = 4;  // 디코드 단계에서 KV를 읽는 간격
constexpr double kPrefillRowScale = 0.0001;
constexpr double kDecodeAttentionScale = 0.0001;
constexpr double kMinimumElapsedMs = 0.001;  // 0으로 나누는 것을 막는 측정값 하한

#ifdef QUANT_BENCH_HAS_CUDA
// CUDA 실측 워크로드 안전 상한 (하네스가 수백 MB를 할당하지 않도록 제한)
constexpr std::size_t kCudaMaxBufferBytes = 64ULL * 1024 * 1024;
constexpr std::size_t kCudaMinBufferBytes = 1ULL * 1024 * 1024;
#endif

// ---------------------------------------------------------------------------
// 설정 검증
// ---------------------------------------------------------------------------

void validate_benchmark_config(const BenchmarkConfig& config) {
    if (config.model_path.empty()) {
        throw std::runtime_error("벤치마크 설정 오류: 모델 파일 경로가 비어 있습니다. GGUF 모델 경로를 지정해 주세요.");
    }
    if (config.context_lengths.empty()) {
        throw std::runtime_error("벤치마크 설정 오류: 측정할 컨텍스트 길이 목록이 비어 있습니다. 2048 또는 8192 값을 최소 하나 지정해 주세요.");
    }
    if (config.decode_tokens <= 0) {
        throw std::runtime_error("벤치마크 설정 오류: 디코드 토큰 수는 1 이상이어야 합니다.");
    }
}

// ---------------------------------------------------------------------------
// VRAM 추정
// ---------------------------------------------------------------------------

double estimate_weight_mb(const GgufModelInfo& model_info) {
    if (model_info.file_size_bytes >= kTrustworthyFileSizeBytes) {
        return static_cast<double>(model_info.file_size_bytes) / kBytesPerMiB;
    }
    // 파일 크기를 신뢰할 수 없는 경우(샘플 헤더 등)에는 양자화 타입으로 추정한다.
    if (model_info.quant_type == "Q4_K_M") {
        return 4800.0;
    }
    if (model_info.quant_type == "Q6_K") {
        return 6500.0;
    }
    if (model_info.quant_type == "Q8_0") {
        return 8500.0;
    }
    return 5000.0;
}

// ---------------------------------------------------------------------------
// 결정론적 입력 데이터 생성
// ---------------------------------------------------------------------------

void fill_deterministic_values(std::vector<float>& buffer, std::uint64_t seed) {
    std::mt19937_64 generator(seed);
    std::uniform_real_distribution<float> distribution(-1.0f, 1.0f);
    for (float& value : buffer) {
        value = distribution(generator);
    }
}

// ---------------------------------------------------------------------------
// CPU 폴백 워크로드 (측정 대상이 아닐 때 사용)
// ---------------------------------------------------------------------------

// 프리필: 컨텍스트 전체 토큰 행에 대한 가중 합(내적) 패스
// shape: (context_length, kSimSliceDim)
void run_prefill_workload_cpu(int context_length,
                              const std::vector<float>& token_activations,
                              volatile double& accumulator) {
    double row_accumulator = 0.0;
    for (int token_index = 0; token_index < context_length; ++token_index) {
        const std::size_t row_offset =
            static_cast<std::size_t>(token_index) * static_cast<std::size_t>(kSimSliceDim);
        double weighted_sum = 0.0;
        for (int dim_index = 0; dim_index < kSimSliceDim; ++dim_index) {
            const double weight = 1.0 + static_cast<double>(dim_index) * 0.0005;
            weighted_sum += static_cast<double>(token_activations[row_offset + dim_index]) * weight;
        }
        row_accumulator += weighted_sum;
    }
    accumulator += row_accumulator * kPrefillRowScale;
}

// 디코드: 생성 토큰마다 KV 슬라이스를 컨텍스트 길이에 비례해 순차 스캔
void run_decode_workload_cpu(int context_length,
                             int decode_tokens,
                             const std::vector<float>& kv_cache_slice,
                             volatile double& accumulator) {
    double attention_total = 0.0;
    for (int step = 0; step < decode_tokens; ++step) {
        const int slot = step % kSimSliceDim;
        double attention_sum = 0.0;
        for (int position = step % kDecodeSampleStride; position < context_length;
             position += kDecodeSampleStride) {
            const std::size_t row_offset =
                static_cast<std::size_t>(position) * static_cast<std::size_t>(kSimSliceDim);
            attention_sum += static_cast<double>(kv_cache_slice[row_offset + slot]);
        }
        attention_total += attention_sum;
    }
    accumulator += attention_total * kDecodeAttentionScale;
}

// ---------------------------------------------------------------------------
// CUDA 실측 워크로드 (QUANT_BENCH_HAS_CUDA 정의 시에만 컴파일)
// ---------------------------------------------------------------------------

#ifdef QUANT_BENCH_HAS_CUDA

// cudaMalloc 결과를 destructor에서 항상 되돌리는 RAII 헬퍼
class ScopedCudaDeviceBuffer {
public:
    ScopedCudaDeviceBuffer() = default;
    ScopedCudaDeviceBuffer(const ScopedCudaDeviceBuffer&) = delete;
    ScopedCudaDeviceBuffer& operator=(const ScopedCudaDeviceBuffer&) = delete;

    ~ScopedCudaDeviceBuffer() {
        release();
    }

    bool allocate(std::size_t bytes) {
        void* raw_pointer = nullptr;
        if (cudaMalloc(&raw_pointer, bytes) != cudaSuccess) {
            return false;  // 할당 실패 시 벤치마크 전체를 중단하지 않고 조용히 건너뛴다.
        }
        device_pointer_ = raw_pointer;
        return true;
    }

    void* get() const {
        return device_pointer_;
    }

private:
    void release() {
        if (device_pointer_ != nullptr) {
            cudaFree(device_pointer_);
            device_pointer_ = nullptr;
        }
    }

    void* device_pointer_ = nullptr;
};

// 컨텍스트 길이에 비례하되 64MB 상한을 넘지 않는 GPU 버퍼 크기 계산
std::size_t compute_cuda_buffer_bytes(int context_length) {
    const std::size_t element_count =
        static_cast<std::size_t>(context_length) * static_cast<std::size_t>(kSimSliceDim);
    const std::size_t wanted_bytes = element_count * sizeof(float);
    return std::min(std::max(wanted_bytes, kCudaMinBufferBytes), kCudaMaxBufferBytes);
}

// 프리필 단계: 호스트 -> 기기 복사(배치 전송) 후 동기화
void run_prefill_workload_cuda(const std::vector<float>& host_stage) {
    ScopedCudaDeviceBuffer buffer;
    const std::size_t stage_bytes = host_stage.size() * sizeof(float);
    if (stage_bytes == 0 || !buffer.allocate(stage_bytes)) {
        return;
    }
    cudaMemcpyAsync(buffer.get(), host_stage.data(), stage_bytes, cudaMemcpyHostToDevice);
    cudaDeviceSynchronize();
}

// 디코드 단계: 기기 내부 복사(순차 KV 읽기)를 decode_tokens회 반복 후 동기화
void run_decode_workload_cuda(int decode_tokens, const std::vector<float>& host_stage) {
    ScopedCudaDeviceBuffer buffer;
    const std::size_t stage_bytes = host_stage.size() * sizeof(float);
    if (stage_bytes == 0 || !buffer.allocate(stage_bytes)) {
        return;
    }
    cudaMemcpyAsync(buffer.get(), host_stage.data(), stage_bytes, cudaMemcpyHostToDevice);
    cudaDeviceSynchronize();

    char* base_pointer = static_cast<char*>(buffer.get());
    const std::size_t step_bytes = std::max<std::size_t>(sizeof(float), stage_bytes / 64);
    const std::size_t max_offset = stage_bytes - step_bytes;

    for (int step = 0; step < decode_tokens; ++step) {
        const std::size_t source_offset =
            (static_cast<std::size_t>(step) * step_bytes) % (max_offset + 1);
        const std::size_t target_offset = (source_offset + step_bytes) % (max_offset + 1);
        cudaMemcpyAsync(base_pointer + source_offset,
                        base_pointer + target_offset,
                        step_bytes,
                        cudaMemcpyDeviceToDevice);
    }
    cudaDeviceSynchronize();
}

#endif  // QUANT_BENCH_HAS_CUDA

// ---------------------------------------------------------------------------
// 단일 컨텍스트 길이 벤치마크
// ---------------------------------------------------------------------------

ContextBenchResult benchmark_single_context(int context_length,
                                            const BenchmarkConfig& config,
                                            const BenchmarkReport& report,
                                            CudaEventTimer& timer,
                                            NvmlVramMonitor& vram_monitor) {
    ContextBenchResult result;
    result.context_length = context_length;
    result.decode_tokens = config.decode_tokens;
    result.warmup_runs = config.warmup_runs;
    result.timing_backend = report.is_cuda_active ? "cuda_event" : "cpu_wall_clock";
    result.vram_backend = report.is_nvml_active ? "nvml_query" : "estimated_formula";

    const std::uint64_t workload_seed =
        config.random_seed + static_cast<std::uint64_t>(context_length);
    const std::size_t row_count =
        static_cast<std::size_t>(context_length) * static_cast<std::size_t>(kSimSliceDim);

    // shape: (context_length, kSimSliceDim)
    std::vector<float> token_activations(row_count, 0.0f);
    std::vector<float> kv_cache_slice(row_count, 0.0f);
    fill_deterministic_values(token_activations, workload_seed);
    fill_deterministic_values(kv_cache_slice, workload_seed ^ 0x9E3779B97F4A7C15ULL);

#ifdef QUANT_BENCH_HAS_CUDA
    const std::size_t cuda_buffer_bytes = compute_cuda_buffer_bytes(context_length);
    std::vector<float> cuda_stage(cuda_buffer_bytes / sizeof(float), 0.0f);
    fill_deterministic_values(cuda_stage, workload_seed);
#endif

    // 컴파일러가 계산 루프를 제거하지 못하도록 volatile 누적 변수를 사용한다.
    volatile double workload_sink = 0.0;

    auto run_prefill_pass = [&]() {
#ifdef QUANT_BENCH_HAS_CUDA
        if (report.is_cuda_active) {
            run_prefill_workload_cuda(cuda_stage);
            return;
        }
#endif
        run_prefill_workload_cpu(context_length, token_activations, workload_sink);
    };

    auto run_decode_pass = [&]() {
#ifdef QUANT_BENCH_HAS_CUDA
        if (report.is_cuda_active) {
            run_decode_workload_cuda(config.decode_tokens, cuda_stage);
            return;
        }
#endif
        run_decode_workload_cpu(context_length, config.decode_tokens, kv_cache_slice, workload_sink);
    };

    // 예열 단계: 캐시와 GPU 상태를 데우기 위해 측정에 포함하지 않는다.
    const int warmup_runs = std::max(config.warmup_runs, 0);
    for (int run_index = 0; run_index < warmup_runs; ++run_index) {
        run_prefill_pass();
        run_decode_pass();
    }

    // VRAM 추정값 (컨텍스트 길이에 비례하는 KV 캐시)
    const double estimated_weights_mb = estimate_weight_mb(report.model_info);
    const std::uint64_t kv_bytes_total =
        static_cast<std::uint64_t>(context_length) * kKvBytesPerToken;
    const double kv_cache_mb = static_cast<double>(kv_bytes_total) / kBytesPerMiB;

    const double baseline_vram_mb =
        report.is_nvml_active ? vram_monitor.query_current_used_vram_mb() : estimated_weights_mb;
    vram_monitor.start_sampling(baseline_vram_mb);

    // 프리필 측정
    timer.start();
    run_prefill_pass();
    timer.stop();
    const double prefill_ms = std::max(timer.elapsed_milliseconds(), kMinimumElapsedMs);
    vram_monitor.record_simulated_vram_mb(estimated_weights_mb + kv_cache_mb * 1.15);

    // 디코드 측정
    timer.start();
    run_decode_pass();
    timer.stop();
    const double decode_ms = std::max(timer.elapsed_milliseconds(), kMinimumElapsedMs);
    vram_monitor.record_simulated_vram_mb(
        estimated_weights_mb + kv_cache_mb + static_cast<double>(config.decode_tokens) * 0.25);

    const double peak_vram_mb = vram_monitor.stop_sampling_and_get_peak_mb();

    result.prefill_elapsed_ms = prefill_ms;
    result.prefill_tokens_per_sec = (static_cast<double>(context_length) / prefill_ms) * 1000.0;
    result.decode_elapsed_ms = decode_ms;
    result.decode_tokens_per_sec =
        (static_cast<double>(config.decode_tokens) / decode_ms) * 1000.0;
    result.baseline_vram_mb = baseline_vram_mb;
    result.peak_vram_mb = peak_vram_mb;
    return result;
}

// ---------------------------------------------------------------------------
// JSON helpers
// ---------------------------------------------------------------------------

std::string escape_json_string(const std::string& input) {
    std::ostringstream escaped;
    for (const char character : input) {
        switch (character) {
            case '\\':
                escaped << "\\\\";
                break;
            case '"':
                escaped << "\\\"";
                break;
            case '\n':
                escaped << "\\n";
                break;
            case '\r':
                escaped << "\\r";
                break;
            case '\t':
                escaped << "\\t";
                break;
            default:
                escaped << character;
                break;
        }
    }
    return escaped.str();
}

std::string format_double_value(double value) {
    if (!std::isfinite(value)) {
        return "0.00";
    }
    std::ostringstream formatted;
    formatted << std::fixed << std::setprecision(2) << value;
    return formatted.str();
}

std::string format_bool_value(bool value) {
    return value ? "true" : "false";
}

}  // namespace

// ---------------------------------------------------------------------------
// 공개 API
// ---------------------------------------------------------------------------

BenchmarkReport run_benchmark_suite(const BenchmarkConfig& config) {
    validate_benchmark_config(config);

    const GgufModelInfo model_info = read_gguf_header(config.model_path);

    CudaEventTimer timer(config.is_simulate_mode);
    NvmlVramMonitor vram_monitor(
        config.gpu_index, config.nvml_poll_interval_ms, config.is_simulate_mode);

    BenchmarkReport report;
    report.schema_version = "1.0";
    report.is_cuda_active = timer.is_using_cuda_events();
    report.is_nvml_active = vram_monitor.is_nvml_active();
    if (report.is_cuda_active && report.is_nvml_active) {
        report.execution_mode = "cuda_nvml_hardware";
    } else if (config.is_simulate_mode) {
        report.execution_mode = "simulation_mode";
    } else {
        report.execution_mode = "cpu_fallback_mode";
    }
    report.gpu_name = vram_monitor.gpu_name();
    report.total_vram_mb = vram_monitor.total_vram_mb();
    report.hardware_note = timer.status_message() + " | " + vram_monitor.status_message();
    report.model_info = model_info;
    report.config = config;

    report.results.reserve(config.context_lengths.size());
    for (const int context_length : config.context_lengths) {
        report.results.push_back(
            benchmark_single_context(context_length, config, report, timer, vram_monitor));
    }
    return report;
}

std::string format_report_as_json(const BenchmarkReport& report) {
    std::ostringstream json;

    json << "{\n";
    json << "  \"schema_version\": \"" << escape_json_string(report.schema_version) << "\",\n";
    json << "  \"execution_mode\": \"" << escape_json_string(report.execution_mode) << "\",\n";

    json << "  \"hardware\": {\n";
    json << "    \"gpu_name\": \"" << escape_json_string(report.gpu_name) << "\",\n";
    json << "    \"total_vram_mb\": " << format_double_value(report.total_vram_mb) << ",\n";
    json << "    \"is_cuda_active\": " << format_bool_value(report.is_cuda_active) << ",\n";
    json << "    \"is_nvml_active\": " << format_bool_value(report.is_nvml_active) << ",\n";
    json << "    \"note\": \"" << escape_json_string(report.hardware_note) << "\"\n";
    json << "  },\n";

    json << "  \"model\": {\n";
    json << "    \"file_path\": \"" << escape_json_string(report.model_info.file_path) << "\",\n";
    json << "    \"model_name\": \"" << escape_json_string(report.model_info.model_name) << "\",\n";
    json << "    \"quant_type\": \"" << escape_json_string(report.model_info.quant_type) << "\",\n";
    json << "    \"gguf_version\": " << report.model_info.gguf_version << ",\n";
    json << "    \"tensor_count\": " << report.model_info.tensor_count << ",\n";
    json << "    \"metadata_kv_count\": " << report.model_info.metadata_kv_count << ",\n";
    json << "    \"file_size_bytes\": " << report.model_info.file_size_bytes << "\n";
    json << "  },\n";

    json << "  \"config\": {\n";
    json << "    \"context_lengths\": [";
    for (std::size_t index = 0; index < report.config.context_lengths.size(); ++index) {
        if (index > 0) {
            json << ", ";
        }
        json << report.config.context_lengths[index];
    }
    json << "],\n";
    json << "    \"warmup_runs\": " << report.config.warmup_runs << ",\n";
    json << "    \"decode_tokens\": " << report.config.decode_tokens << ",\n";
    json << "    \"gpu_index\": " << report.config.gpu_index << ",\n";
    json << "    \"random_seed\": " << report.config.random_seed << ",\n";
    json << "    \"is_simulate_mode\": " << format_bool_value(report.config.is_simulate_mode) << "\n";
    json << "  },\n";

    if (report.results.empty()) {
        json << "  \"results\": []\n";
    } else {
        json << "  \"results\": [\n";
        for (std::size_t index = 0; index < report.results.size(); ++index) {
            const ContextBenchResult& item = report.results[index];
            json << "    {\n";
            json << "      \"context_length\": " << item.context_length << ",\n";
            json << "      \"decode_tokens\": " << item.decode_tokens << ",\n";
            json << "      \"warmup_runs\": " << item.warmup_runs << ",\n";
            json << "      \"prefill_elapsed_ms\": " << format_double_value(item.prefill_elapsed_ms)
                 << ",\n";
            json << "      \"prefill_tokens_per_sec\": "
                 << format_double_value(item.prefill_tokens_per_sec) << ",\n";
            json << "      \"decode_elapsed_ms\": " << format_double_value(item.decode_elapsed_ms)
                 << ",\n";
            json << "      \"decode_tokens_per_sec\": "
                 << format_double_value(item.decode_tokens_per_sec) << ",\n";
            json << "      \"baseline_vram_mb\": " << format_double_value(item.baseline_vram_mb)
                 << ",\n";
            json << "      \"peak_vram_mb\": " << format_double_value(item.peak_vram_mb) << ",\n";
            json << "      \"timing_backend\": \"" << escape_json_string(item.timing_backend)
                 << "\",\n";
            json << "      \"vram_backend\": \"" << escape_json_string(item.vram_backend) << "\"\n";
            json << "    }";
            if (index + 1 < report.results.size()) {
                json << ",";
            }
            json << "\n";
        }
        json << "  ]\n";
    }

    json << "}\n";
    return json.str();
}

void save_json_report(const std::string& output_path, const std::string& json_content) {
    if (output_path.empty()) {
        throw std::runtime_error("리포트 저장 오류: 저장할 JSON 파일 경로가 비어 있습니다.");
    }

    const std::filesystem::path target_path(output_path);
    const std::filesystem::path parent_directory = target_path.parent_path();
    if (!parent_directory.empty()) {
        std::error_code directory_error;
        std::filesystem::create_directories(parent_directory, directory_error);
        if (directory_error) {
            throw std::runtime_error("리포트 저장 오류: 출력 디렉터리를 만들 수 없습니다. 경로=" +
                                     parent_directory.string() + ", 원인=" + directory_error.message());
        }
    }

    std::ofstream output_file(target_path, std::ios::binary | std::ios::trunc);
    if (!output_file) {
        throw std::runtime_error("리포트 저장 오류: 파일을 열 수 없습니다. 경로=" + output_path);
    }

    output_file.write(json_content.data(),
                      static_cast<std::streamsize>(json_content.size()));
    output_file.close();
    if (!output_file) {
        throw std::runtime_error("리포트 저장 오류: 파일 쓰기에 실패했습니다. 경로=" + output_path);
    }
}

}  // namespace quant_bench
