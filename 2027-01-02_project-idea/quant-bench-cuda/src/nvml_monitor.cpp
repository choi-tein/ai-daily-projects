// NVML C API를 사용해 GPU VRAM 사용량을 주기적으로 폴링하는 측정기 구현.
// NVML 헤더가 없는 환경에서도 빌드가 되도록 QUANT_BENCH_HAS_NVML 정의 여부로 분기한다.

#include "nvml_monitor.hpp"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <string>
#include <thread>

#ifdef QUANT_BENCH_HAS_NVML
#include <nvml.h>
#endif

namespace quant_bench {
namespace {

// 1 MB를 바이트로 환산할 때 나누는 상수.
constexpr double kBytesPerMegabyte = 1024.0 * 1024.0;

#ifdef QUANT_BENCH_HAS_NVML
// 디바이스 이름 문자열을 받아올 버퍼 크기. NVML 헤더가 이 상수를 정의하지 않는
// 구버전을 대비해 기본값을 준비한다.
#ifndef NVML_DEVICE_NAME_BUFFER_SIZE
constexpr std::uint32_t kDeviceNameBufferSize = 64;
#else
constexpr std::uint32_t kDeviceNameBufferSize = NVML_DEVICE_NAME_BUFFER_SIZE;
#endif
#endif

// 피크 값 갱신을 여러 스레드에서 동시에 호출해도 안전하도록 만든 원자적 비교-교체 루프.
// 갱신에 실패하면 compare_exchange_weak가 실제 최신 값을 current에 다시 써주므로,
// 루를 반복하면 경쟁 상황에서도 항상 최신 값을 기준으로 비교하게 된다.
void update_peak_atomic(std::atomic<double>& target, double candidate) {
    double current = target.load(std::memory_order_relaxed);
    // candidate가 NaN이면 아래 비교가 항상 거짓이므로 갱신하지 않고 그대로 종료한다.
    while (candidate > current) {
        if (target.compare_exchange_weak(current, candidate,
                                         std::memory_order_relaxed,
                                         std::memory_order_relaxed)) {
            return;
        }
    }
}

}  // namespace

NvmlVramMonitor::NvmlVramMonitor(int gpu_index, int poll_interval_ms, bool force_fallback)
    : gpu_index_(gpu_index), poll_interval_ms_(std::max(1, poll_interval_ms)) {
    // 호출자가 폴백을 강제하면 NVML을 전혀 초기화하지 않고 상수 정보를 사용한다.
    if (force_fallback) {
        is_nvml_ready_ = false;
        gpu_name_ = "Simulated RTX 4090 (24GB)";
        total_vram_mb_ = 24576.0;
        status_message_ = "시뮬레이션 모드로 VRAM 추정을 사용합니다.";
        return;
    }

#ifdef QUANT_BENCH_HAS_NVML
    // NVML 전역 초기화. 실패하면 라이브러리가 없는 환경이므로 폴백 모드로 남는다.
    nvmlReturn_t init_result = nvmlInit_v2();
    if (init_result != NVML_SUCCESS) {
        is_nvml_ready_ = false;
        gpu_name_ = "Unavailable GPU (Fallback)";
        status_message_ = "NVML 초기화에 실패했습니다(" +
                          std::string(nvmlErrorString(init_result)) +
                          "). VRAM 추정 폴백을 사용합니다.";
        return;
    }

    nvmlDevice_t device = nullptr;
    nvmlReturn_t handle_result =
        nvmlDeviceGetHandleByIndex_v2(static_cast<unsigned int>(gpu_index_), &device);
    if (handle_result != NVML_SUCCESS) {
        // 디바이스를 열지 못했으니 초기화한 NVML을 바로 되돌린다.
        nvmlShutdown();
        is_nvml_ready_ = false;
        status_message_ = "GPU " + std::to_string(gpu_index_) + " 핸들을 열 수 없습니다(" +
                          std::string(nvmlErrorString(handle_result)) +
                          "). VRAM 추정 폴백을 사용합니다.";
        return;
    }

    // 핸들은 생성 이후 절대 바뀌지 않으므로 폴링 스레드에서 읽어도 안전하다.
    device_handle_ = reinterpret_cast<void*>(device);

    // 디바이스 이름 조회 (NVML 9 이상의 3인자 버전을 사용한다).
    char name_buffer[kDeviceNameBufferSize]{};
    nvmlReturn_t name_result =
        nvmlDeviceGetName(device, name_buffer, static_cast<unsigned int>(kDeviceNameBufferSize));
    gpu_name_ = (name_result == NVML_SUCCESS) ? std::string(name_buffer) : std::string("Unknown GPU");

    // 전체 VRAM 조회. 실패하면 기본 참조값을 유지한다.
    nvmlMemory_t mem_info{};
    if (nvmlDeviceGetMemoryInfo(device, &mem_info) == NVML_SUCCESS) {
        total_vram_mb_ = static_cast<double>(mem_info.total) / kBytesPerMegabyte;
    }

    is_nvml_ready_ = true;
    status_message_ = "NVML VRAM 모니터링 활성화됨";
#else
    // NVML 헤더 없이 빌드된 경우를 위한 폴백 경로.
    is_nvml_ready_ = false;
    gpu_name_ = "CPU Fallback (No NVML)";
    status_message_ = "NVML 없이 빌드되어 VRAM 추정 폴백을 사용합니다.";
#endif
}

NvmlVramMonitor::~NvmlVramMonitor() {
    // 폴링 중이었다면 반드시 스레드를 종료시킨 뒤 join해야 한다.
    if (is_sampling_.load(std::memory_order_relaxed) || sampler_thread_.joinable()) {
        is_sampling_.store(false, std::memory_order_relaxed);
        if (sampler_thread_.joinable()) {
            sampler_thread_.join();
        }
    }

#ifdef QUANT_BENCH_HAS_NVML
    // 생성자에서 초기화한 NVML을 정리한다.
    if (is_nvml_ready_) {
        nvmlShutdown();
    }
#endif
}

double NvmlVramMonitor::query_current_used_vram_mb() const {
#ifdef QUANT_BENCH_HAS_NVML
    if (is_nvml_ready_ && device_handle_ != nullptr) {
        nvmlMemory_t mem_info{};
        nvmlReturn_t result =
            nvmlDeviceGetMemoryInfo(reinterpret_cast<nvmlDevice_t>(device_handle_), &mem_info);
        if (result == NVML_SUCCESS) {
            return static_cast<double>(mem_info.used) / kBytesPerMegabyte;
        }
    }
#endif
    // NVML을 쓸 수 없거나 조회가 실패하면 마지막으로 기록된 피크 값을 대용으로 반환한다.
    return peak_vram_mb_.load(std::memory_order_relaxed);
}

void NvmlVramMonitor::start_sampling(double simulated_base_mb) {
    // 이미 돌고 있는 스레드가 있으면 정리하고 시작한다.
    is_sampling_.store(false, std::memory_order_relaxed);
    if (sampler_thread_.joinable()) {
        sampler_thread_.join();
    }

    // 피크 값의 출발점을 정한다. NVML이 있으면 현재 실측값, 없으면 예상 시작값.
    double initial_mb = is_nvml_ready_ ? query_current_used_vram_mb() : simulated_base_mb;
    peak_vram_mb_.store(initial_mb, std::memory_order_relaxed);
    is_sampling_.store(true, std::memory_order_relaxed);

    if (!is_nvml_ready_) {
        // 폴백 모드에서는 외부에서 record_simulated_vram_mb()로 피크를 갱신한다.
        return;
    }

    sampler_thread_ = std::thread([this]() {
        while (is_sampling_.load(std::memory_order_relaxed)) {
            update_peak_atomic(peak_vram_mb_, query_current_used_vram_mb());
            std::this_thread::sleep_for(std::chrono::milliseconds(poll_interval_ms_));
        }
    });
}

void NvmlVramMonitor::record_simulated_vram_mb(double vram_mb) {
    update_peak_atomic(peak_vram_mb_, vram_mb);
}

double NvmlVramMonitor::stop_sampling_and_get_peak_mb() {
    is_sampling_.store(false, std::memory_order_relaxed);
    if (sampler_thread_.joinable()) {
        sampler_thread_.join();
    }

    // 종료 직전 한 번 더 실측해 마지막 사용량을 놓치지 않게 한다.
    if (is_nvml_ready_) {
        update_peak_atomic(peak_vram_mb_, query_current_used_vram_mb());
    }

    return peak_vram_mb_.load(std::memory_order_relaxed);
}

bool NvmlVramMonitor::is_nvml_active() const {
    return is_nvml_ready_;
}

std::string NvmlVramMonitor::gpu_name() const {
    return gpu_name_;
}

double NvmlVramMonitor::total_vram_mb() const {
    return total_vram_mb_;
}

std::string NvmlVramMonitor::backend_name() const {
    return is_nvml_ready_ ? "nvml_polling" : "vram_estimator_fallback";
}

std::string NvmlVramMonitor::status_message() const {
    return status_message_;
}

}  // namespace quant_bench
