#pragma once

#include <chrono>
#include <string>

namespace quant_bench {

// CUDA Event(cudaEvent_t)를 RAII 패턴으로 감싼 정밀 타이머.
// GPU/CUDA 초기화가 불가능하거나 시뮬레이션 모드일 때는
// std::chrono::steady_clock으로 안전하게 폴백한다.
class CudaEventTimer {
public:
    explicit CudaEventTimer(bool force_cpu_fallback = false);
    ~CudaEventTimer();

    // 복사 금지 (GPU 핸들 이중 해제 방지)
    CudaEventTimer(const CudaEventTimer&) = delete;
    CudaEventTimer& operator=(const CudaEventTimer&) = delete;

    void start();
    void stop();
    double elapsed_milliseconds() const;

    bool is_using_cuda_events() const;
    std::string backend_name() const;
    std::string status_message() const;

private:
    bool is_cuda_ready_ = false;
    std::string status_message_;
    void* start_event_ = nullptr;  // cudaEvent_t 핸들 (헤더 의존성 격리)
    void* stop_event_ = nullptr;   // cudaEvent_t 핸들
    std::chrono::steady_clock::time_point cpu_start_{};
    std::chrono::steady_clock::time_point cpu_stop_{};
};

}  // namespace quant_bench
