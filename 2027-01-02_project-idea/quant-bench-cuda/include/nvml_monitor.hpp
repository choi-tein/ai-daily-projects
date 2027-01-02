#pragma once

#include <atomic>
#include <string>
#include <thread>

namespace quant_bench {

// NVML C API를 RAII 패턴으로 감싼 VRAM 피크 측정기.
// 측정 구간 동안 백그라운드 스레드가 주기적으로 VRAM 사용량을 폴링해 피크 값을 기록한다.
class NvmlVramMonitor {
public:
    NvmlVramMonitor(int gpu_index, int poll_interval_ms, bool force_fallback = false);
    ~NvmlVramMonitor();

    NvmlVramMonitor(const NvmlVramMonitor&) = delete;
    NvmlVramMonitor& operator=(const NvmlVramMonitor&) = delete;

    // 현재 시점의 GPU 메모리 사용량(MB)을 1회 조회한다.
    double query_current_used_vram_mb() const;

    // 폴링 스레드를 시작해 피크 VRAM 추적을 개시한다.
    void start_sampling(double simulated_base_mb = 0.0);

    // 폴링 스레드를 종료하고 그동안 기록된 피크 VRAM(MB)을 반환한다.
    double stop_sampling_and_get_peak_mb();

    // 시뮬레이션/폴백 모드에서 작업량에 따른 예상 피크 VRAM(MB)을 갱신한다.
    void record_simulated_vram_mb(double vram_mb);

    bool is_nvml_active() const;
    std::string gpu_name() const;
    double total_vram_mb() const;
    std::string backend_name() const;
    std::string status_message() const;

private:
    int gpu_index_ = 0;
    int poll_interval_ms_ = 5;
    bool is_nvml_ready_ = false;
    std::string gpu_name_ = "Unknown GPU";
    double total_vram_mb_ = 24576.0;  // RTX 4090 기본 참조값 (24GB)
    std::string status_message_;
    void* device_handle_ = nullptr;   // nvmlDevice_t 핸들

    std::atomic<bool> is_sampling_{false};
    std::atomic<double> peak_vram_mb_{0.0};
    std::thread sampler_thread_;
};

}  // namespace quant_bench
