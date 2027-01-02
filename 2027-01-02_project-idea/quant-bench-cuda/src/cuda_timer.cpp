// quant-bench-cuda/src/cuda_timer.cpp
// CUDA Event 기반 정밀 타이머 구현. CUDA가 없거나 초기화 실패 시
// std::chrono::steady_clock 으로 자동으로 폴백한다.

#include "cuda_timer.hpp"

#ifdef QUANT_BENCH_HAS_CUDA
#include <cuda_runtime.h>
#endif

namespace quant_bench {
namespace {

#ifdef QUANT_BENCH_HAS_CUDA
// void* 로 보관된 핸들을 cudaEvent_t 로 되돌리는 좁은 범용 헬퍼.
// 타입 무관 포인터 연산 실수를 막기 위해 변환은 이 함수 한 곳에서만 한다.
cudaEvent_t to_cuda_event(const void* handle) {
    return static_cast<cudaEvent_t>(const_cast<void*>(handle));
}

// 생성된 이벤트 핸들을 안전하게 해제한다.
void destroy_event_if_created(cudaEvent_t* handle) {
    if (handle == nullptr) {
        return;
    }
    if (*handle != nullptr) {
        cudaEventDestroy(*handle);
        *handle = nullptr;
    }
}
#endif  // QUANT_BENCH_HAS_CUDA

}  // namespace

CudaEventTimer::CudaEventTimer(bool force_cpu_fallback)
    : is_cuda_ready_(false), status_message_("CPU 폴백 타이머로 동작 중") {
    // 1) 사용자가 명시적으로 CPU/시뮬레이션 모드를 선택한 경우.
    if (force_cpu_fallback) {
        status_message_ = "사용자가 CPU/시뮬레이션 폴백을 선택했습니다.";
        return;
    }

#ifdef QUANT_BENCH_HAS_CUDA
    // 2) CUDA 런타임이 컴파일된 경우 장치를 먼저 확인한다.
    int device_count = 0;
    const cudaError_t count_status = cudaGetDeviceCount(&device_count);
    if (count_status != cudaSuccess) {
        status_message_ =
            std::string("CUDA 장치를 조회하지 못했습니다: ") +
            cudaGetErrorString(count_status);
        return;
    }
    if (device_count <= 0) {
        status_message_ = "CUDA 장치가 0개입니다. CPU 타이머로 동작합니다.";
        return;
    }

    // 3) 측정용 이벤트 두 개를 생성한다. 하나라도 실패하면 정리 후 폴백.
    cudaEvent_t start_handle = nullptr;
    cudaEvent_t stop_handle = nullptr;

    const cudaError_t start_status = cudaEventCreate(&start_handle);
    const cudaError_t stop_status = cudaEventCreate(&stop_handle);

    if (start_status != cudaSuccess || stop_status != cudaSuccess) {
        destroy_event_if_created(&start_handle);
        destroy_event_if_created(&stop_handle);

        const cudaError_t failed_status =
            (start_status != cudaSuccess) ? start_status : stop_status;
        status_message_ =
            std::string("CUDA Event 생성에 실패했습니다: ") +
            cudaGetErrorString(failed_status);
        return;
    }

    start_event_ = static_cast<void*>(start_handle);
    stop_event_ = static_cast<void*>(stop_handle);
    is_cuda_ready_ = true;
    status_message_ = "CUDA Event 타이머 활성화됨";
#else
    // 4) CUDA 헤더 없이 빌드된 경우: 항상 CPU 타이머를 사용한다.
    status_message_ = "CUDA 헤더 없이 빌드되어 CPU 타이머로 동작";
#endif  // QUANT_BENCH_HAS_CUDA
}

CudaEventTimer::~CudaEventTimer() {
#ifdef QUANT_BENCH_HAS_CUDA
    // RAII: 생성에 성공한 이벤트만 해제하고 핸들을 비운다.
    cudaEvent_t start_handle = to_cuda_event(start_event_);
    cudaEvent_t stop_handle = to_cuda_event(stop_event_);

    if (start_handle != nullptr) {
        cudaEventDestroy(start_handle);
        start_event_ = nullptr;
    }
    if (stop_handle != nullptr) {
        cudaEventDestroy(stop_handle);
        stop_event_ = nullptr;
    }
#endif  // QUANT_BENCH_HAS_CUDA
}

void CudaEventTimer::start() {
#ifdef QUANT_BENCH_HAS_CUDA
    if (is_cuda_ready_) {
        cudaEventRecord(to_cuda_event(start_event_), 0);
    }
#endif  // QUANT_BENCH_HAS_CUDA

    // 폴백용 기준 시각은 항상 남긴다.
    cpu_start_ = std::chrono::steady_clock::now();
}

void CudaEventTimer::stop() {
#ifdef QUANT_BENCH_HAS_CUDA
    if (is_cuda_ready_) {
        cudaEvent_t stop_handle = to_cuda_event(stop_event_);
        cudaEventRecord(stop_handle, 0);
        cudaEventSynchronize(stop_handle);
    }
#endif  // QUANT_BENCH_HAS_CUDA

    cpu_stop_ = std::chrono::steady_clock::now();
}

double CudaEventTimer::elapsed_milliseconds() const {
#ifdef QUANT_BENCH_HAS_CUDA
    if (is_cuda_ready_) {
        float elapsed_ms = 0.0f;
        const cudaError_t status = cudaEventElapsedTime(
            &elapsed_ms, to_cuda_event(start_event_), to_cuda_event(stop_event_));
        if (status == cudaSuccess) {
            return static_cast<double>(elapsed_ms);
        }
        // 이벤트 측정에 실패하면 아래 CPU 시간 차이 계산으로 넘어간다.
    }
#endif  // QUANT_BENCH_HAS_CUDA

    const std::chrono::duration<double, std::milli> elapsed = cpu_stop_ - cpu_start_;
    return elapsed.count();
}

bool CudaEventTimer::is_using_cuda_events() const {
    return is_cuda_ready_;
}

std::string CudaEventTimer::backend_name() const {
    return is_cuda_ready_ ? "cuda_event" : "cpu_steady_clock";
}

std::string CudaEventTimer::status_message() const {
    return status_message_;
}

}  // namespace quant_bench
