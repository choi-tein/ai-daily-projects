// =============================================================================
//  queuing_kernel.cu
//
//  다중 서버 대기행렬(M/M/c 큐) 시뮬레이션용 CUDA 커널과,
//  호스트(CPU) 쪽에서 GPU를 호출하는 래퍼 함수를 모아 둔 파일입니다.
//
//  이 파일이 기대하는 simulation_types.hpp의 내용(요약):
//    - 상수   : MAX_SERVERS, MAX_HISTOGRAM_DELAY,
//               DELAY_HISTOGRAM_BINS, CUDA_THREADS_PER_BLOCK
//    - 구조체 : ScenarioParamsHost   (CPU용 입력 벡터들)
//               ScenarioParamsDevice (GPU용 입력 포인터 묶음, SoA 방식)
//               ScenarioResult       (시나리오 한 개에 대한 계산 결과)
//
//  설계 메모(왜 이렇게 나눴는가):
//    - 입력은 "배열 구조(SoA)"로 나누어 저장합니다.
//      즉 도착률 배열, 서비스율 배열, 서버 개수 배열이 각각 따로 존재합니다.
//      이유: GPU는 같은 타입의 데이터가 연속으로 모여 있을 때 메모리 대역폭을
//      효율적으로 사용하므로, 시나리오 개수가 많아질수록 이 방식이 유리합니다.
//    - 커널 하나는 "시나리오 하나"를 담당합니다(스레드 1개 = 시나리오 1개).
//      시나리오들이 서로 다른 난수 흐름과 독립적인 서버 상태를 가지기 때문에
//      스레드 간 동기화가 전혀 필요 없어 구현이 단순해집니다.
// =============================================================================

#include "simulation_types.hpp"

#include <cuda_runtime.h>
#include <cmath>
#include <cstdio>
#include <cstdlib>

// -----------------------------------------------------------------------------
// CUDA 호출 결과를 검사하는 매크로
//
// 왜 필요한가:
//   cudaMalloc, cudaMemcpy, 커널 실행 등 모든 CUDA 호출은 실패할 수 있습니다.
//   실패한 이유를 모른 채로 계속 계산하면 "이상한 숫자"만 나오게 되므로,
//   오류가 즉시 발생하면 바로 잡아서 원인과 파일 위치를 출력하고 종료합니다.
//   이런 식으로 오류가 생기면 즉각 종료합니다.
// -----------------------------------------------------------------------------
#define CHECK_CUDA(call)                                                        \
    do {                                                                       \
        cudaError_t check_error__ = (call);                                    \
        if (check_error__ != cudaSuccess) {                                    \
            std::fprintf(stderr,                                               \
                         "[CUDA 오류] %s\n"                                    \
                         "  파일 위치 : %s\n"                                  \
                         "  줄 번호   : %d\n"                                  \
                         "  오류 내용 : %s\n",                                 \
                         #call,                                                \
                         __FILE__,                                             \
                         __LINE__,                                             \
                         cudaGetErrorString(check_error__));                   \
            std::exit(EXIT_FAILURE);                                           \
        }                                                                      \
    } while (0)

// =============================================================================
// 1) GPU 전용 난수 생성 함수
// =============================================================================

// xorshift32 방식의 난수 생성기입니다.
//
// 왜 xorshift32 인가:
//   - 상태가 32비트 하나뿐이라 레지스터에 넣어 두기 쉽고, 연산도 shift/xor
//     세 번뿐이라 매우 빠릅니다.
//   - 시뮬레이션은 수백만 건의 지수분포 샘플을 뽑아야 하므로,
//     "엄밀한 통계 품질"보다 "속도"가 중요한 상황에서 적합합니다.
//   - 같은 초기 시드(시작값)에서 같은 결과를 만들므로 실험 재현이 됩니다.
//
// 주의: 상태값이 0이면 계속 0만 나오므로, 호출하는 쪽에서 0이 되지 않게
//       시작값을 정해야 합니다(아래 커널에서 처리합니다).
__device__ uint32_t next_xorshift32(uint32_t* state)
{
    uint32_t value = *state;

    value ^= (value << 13);
    value ^= (value >> 17);
    value ^= (value << 5);

    *state = value;  // 다음 호출을 위해 상태를 갱신합니다.
    return value;
}

// =============================================================================
// 2) 지수분포 샘플링 함수 (역변환법 사용)
// =============================================================================

// 지수분포(도착 간격, 서비스 시간 모두 이 분포를 씁니다)에서 하나 뽑습니다.
//
// 역변환법 설명:
//   지수분포의 누적분포함수는 F(x) = 1 - exp(-rate * x) 이고,
//   이를 x에 대해 뒤집으면 x = -log(1 - u) / rate 가 됩니다.
//   u 는 0과 1 사이의 균등분포 난수입니다.
//
// 왜 u 를 0.0f 와 1.0f 에서 멀리 떨어뜨리는가:
//   - u 가 1.0f 에 가까우면 logf(1.0f - u) 의 인자가 0에 가까워져
//     결과가 폭발적으로 커지거나(무한대) 수치적으로 불안정해집니다.
//   - u 가 정확히 1.0f 이면 logf(0.0f) = -inf 가 되어 시뮬레이션 전체가
//     망가집니다. 그래서 아주 작은 값으로 잘라(clamp) 사용합니다.
__device__ float sample_exponential(uint32_t* state, float rate)
{
    const uint32_t raw = next_xorshift32(state);

    // 32비트 정수를 (0, 1) 구간의 실수 확률로 바꿉니다.
    // 분모 4294967296.0f = 2^32 이고, 분자는 raw + 1 이라 0이 되지 않습니다.
    float u = (static_cast<float>(raw) + 1.0f) / 4294967296.0f;

    // 값이 구간 밖으로 튀지 않도록 안전하게 잘라냅니다.
    const float epsilon = 1.0e-7f;
    if (u < epsilon) {
        u = epsilon;
    }
    if (u > (1.0f - epsilon)) {
        u = 1.0f - epsilon;
    }

    // 도착률이나 서비스율이 0 이하로 들어오면 나누기가 이상해지므로
    // 매우 작은 양수로 대체해 "거의 정지한 서버" 상황을 안정적으로 표현합니다.
    const float safe_rate = (rate > 1.0e-6f) ? rate : 1.0e-6f;

    return -logf(1.0f - u) / safe_rate;
}

// =============================================================================
// 3) 메인 시뮬레이션 커널
// =============================================================================

// 스레드 하나당 시나리오 하나를 독립적으로 시뮬레이션합니다.
//
// 인자 설명:
//   params             : 시나리오별 입력값(도착률, 서비스율, 서버 개수) 포인터 묶음
//   num_scenarios      : 전체 시나리오 개수
//   jobs_per_scenario  : 시나리오당 처리할 작업(요청) 개수
//   base_seed          : 난수 시작값 (시나리오 번호와 섞어서 사용합니다)
//   out_mean_delays    : 시나리오별 평균 대기시간 출력 배열
//   out_p95_delays     : 시나리오별 95퍼센트 대기시간 출력 배열
//   out_max_delays     : 시나리오별 최대 대기시간 출력 배열
__global__ void simulate_mmc_queuing_kernel(
    ScenarioParamsDevice params,
    int num_scenarios,
    int jobs_per_scenario,
    uint32_t base_seed,
    float* out_mean_delays,
    float* out_p95_delays,
    float* out_max_delays)
{
    // 이 스레드가 담당할 시나리오 번호를 계산합니다.
    const int scenario_idx = blockIdx.x * blockDim.x + threadIdx.x;

    // 전체 스레드 수는 시나리오 개수의 배수로 올리기 때문에
    // 남는 스레드가 생깁니다. 그 스레드는 할 일이 없으므로 그냥 종료합니다.
    if (scenario_idx >= num_scenarios) {
        return;
    }

    // ---------------------------------------------------------------
    // 3-1) 시나리오 입력값 읽기 및 범위 제한
    // ---------------------------------------------------------------
    const float arrival_rate = params.arrival_rates[scenario_idx];
    const float service_rate = params.service_rates[scenario_idx];

    // 서버 개수는 물리적으로 1대 이상이어야 하고, 버퍼 크기도 넘을 수 없으므로
    // 계산 전에 범위를 잘라냅니다. 안 자르면 배열 밖을 읽게 되어 결과가 깨집니다.
    int server_count = params.num_servers[scenario_idx];
    if (server_count < 1) {
        server_count = 1;
    }
    if (server_count > static_cast<int>(MAX_SERVERS)) {
        server_count = static_cast<int>(MAX_SERVERS);
    }

    // ---------------------------------------------------------------
    // 3-2) 스레드 로컬 상태 준비
    // ---------------------------------------------------------------
    // 각 서버의 "언제 다음 일을 끝낼 수 있는가" 시각을 저장합니다.
    // 0으로 모두 초기화해야 합니다. 안 비우면 이전 스택 값이 남아
    // 실행할 때마다 결과가 달라집니다.
    // (이 배열은 스레드마다 독립이므로 GPU의 로컬 메모리에 올라갑니다.)
    float server_free_time[MAX_SERVERS];
    for (int server_index = 0; server_index < static_cast<int>(MAX_SERVERS); ++server_index) {
        server_free_time[server_index] = 0.0f;
    }

    // 대기시간 분포를 세는 히스토그램입니다.
    // 구간 개수가 유한하므로 백분위(p95)를 근사값으로 계산할 수 있습니다.
    uint16_t delay_histogram[DELAY_HISTOGRAM_BINS];
    for (int bin_index = 0; bin_index < static_cast<int>(DELAY_HISTOGRAM_BINS); ++bin_index) {
        delay_histogram[bin_index] = 0;
    }

    // 히스토그램 한 칸의 너비(초). 예: 10초 / 100칸 = 0.1초
    const float bin_width =
        MAX_HISTOGRAM_DELAY / static_cast<float>(DELAY_HISTOGRAM_BINS);

    // 시나리오마다 서로 다른 난수 흐름을 만들기 위해 시작값을 섞습니다.
    // 큰 소수를 곱해 줄마다 값이 빠르게 흩어지게 합니다.
    uint32_t rng_state = base_seed * 1973u
                       + (static_cast<uint32_t>(scenario_idx + 1) * 92821u)
                       + 1u;
    if (rng_state == 0u) {
        rng_state = 1u;  // xorshift는 0에서 절대 움직이지 않으므로 방지합니다.
    }
    // 처음 몇 개는 분포가 고르지 않을 수 있어 버립니다.
    for (int warmup = 0; warmup < 4; ++warmup) {
        next_xorshift32(&rng_state);
    }

    float current_time = 0.0f;  // 시뮬레이션 시계
    float total_delay = 0.0f;   // 대기시간 합계(평균 계산용)
    float max_delay = 0.0f;     // 가장 긴 대기시간

    // ---------------------------------------------------------------
    // 3-3) 작업 하나씩 처리
    // ---------------------------------------------------------------
    for (int job = 0; job < jobs_per_scenario; ++job) {
        // (1) 다음 작업이 도착할 때까지 시계를 진행시킵니다.
        //     도착 간격은 지수분포(포아손 도착 과정의 특징)를 따릅니다.
        const float inter_arrival = sample_exponential(&rng_state, arrival_rate);
        current_time += inter_arrival;

        // (2) 가장 한가한 서버(다음 이용 가능 시각이 가장 빠른 서버)를 찾습니다.
        //     서버가 여러 개라도 "가장 일찍 비는 서버"를 고르면
        //     대기시간이 가장 짧아지는 배정 방식이 됩니다.
        int earliest_server = 0;
        float earliest_free_time = server_free_time[0];
        for (int server_index = 1; server_index < server_count; ++server_index) {
            if (server_free_time[server_index] < earliest_free_time) {
                earliest_free_time = server_free_time[server_index];
                earliest_server = server_index;
            }
        }

        // (3) 실제 작업 시작 시각 = max(도착 시각, 서버가 비는 시각)
        //     서버가 한산하면 도착 즉시, 바쁘면 순서대로 대기 후 시작됩니다.
        const float start_time = fmaxf(current_time, server_free_time[earliest_server]);

        // (4) 대기시간 = 시작 시각 - 도착 시각 (항상 0 이상)
        const float wait_delay = start_time - current_time;

        // (5) 서비스 시간을 뽑고, 이 서버는 언제 다시 비는지 기록합니다.
        const float service_time = sample_exponential(&rng_state, service_rate);
        server_free_time[earliest_server] = start_time + service_time;

        // (6) 통계 누적
        total_delay += wait_delay;
        if (wait_delay > max_delay) {
            max_delay = wait_delay;
        }

        // (7) 히스토그램에 한 표 추가합니다.
        //     구간 밖(오른쪽)으로 튀는 값은 마지막 칸으로 몰아넣습니다.
        int bin = static_cast<int>(wait_delay / bin_width);
        if (bin < 0) {
            bin = 0;
        }
        if (bin >= static_cast<int>(DELAY_HISTOGRAM_BINS)) {
            bin = static_cast<int>(DELAY_HISTOGRAM_BINS) - 1;
        }
        // uint16_t 는 65535를 넘으면 다시 0으로 돌아버립니다(오버플로).
        // 그래서 최대값에서 멈추게 막아, 결과 왜곡을 방지합니다.
        if (delay_histogram[bin] < 65535u) {
            delay_histogram[bin] += 1;
        }
    }

    // ---------------------------------------------------------------
    // 3-4) 요약 통계 계산
    // ---------------------------------------------------------------
    if (jobs_per_scenario <= 0) {
        // 작업이 하나도 없으면 정의된 평균이 없으므로 0으로 채우고 종료합니다.
        out_mean_delays[scenario_idx] = 0.0f;
        out_p95_delays[scenario_idx] = 0.0f;
        out_max_delays[scenario_idx] = 0.0f;
        return;
    }

    const float mean_delay =
        total_delay / static_cast<float>(jobs_per_scenario);

    // 95퍼센트 지점 구하기:
    //   전체 작업의 95퍼센트 개수를 세기 시작할 때의 구간 값을 꺼냅니다.
    //   히스토그램은 구간 단위이므로 "정확한 값"이 아니라 "구간 중앙 값"을
    //   근사값으로 씁니다. 이 방식이 메모리를 크게 아껴 줍니다.
    const float target_count = 0.95f * static_cast<float>(jobs_per_scenario);
    float p95_delay = MAX_HISTOGRAM_DELAY;  // 어디에도 못 닿으면 최댓값으로 취급
    int running_count = 0;
    for (int bin = 0; bin < static_cast<int>(DELAY_HISTOGRAM_BINS); ++bin) {
        running_count += static_cast<int>(delay_histogram[bin]);
        if (static_cast<float>(running_count) >= target_count) {
            p95_delay = (static_cast<float>(bin) + 0.5f) * bin_width;
            break;
        }
    }
    // 관측된 최댓값보다 길게 나올 수는 없으므로 consistency 를 맞춥니다.
    if (p95_delay > max_delay) {
        p95_delay = max_delay;
    }

    out_mean_delays[scenario_idx] = mean_delay;
    out_p95_delays[scenario_idx] = p95_delay;
    out_max_delays[scenario_idx] = max_delay;
}

// =============================================================================
// 4) 호스트(CPU)에서 부르는 실행 함수
// =============================================================================

// simulation_types.hpp 에 선언이 빠져 있어도 이 파일 안에서 컴파일이 되도록
// 원형을 한 번 더 적어 둡니다. (완전히 같은 함수 선언의 중복은 문법상 허용됩니다)
float run_queuing_simulation_on_gpu(
    const ScenarioParamsHost& host_params,
    int jobs_per_scenario,
    uint32_t random_seed,
    std::vector<ScenarioResult>& out_results);

// GPU에서 시뮬레이션을 돌리고 결과를 호스트로 가져옵니다.
// 반환값은 커널 실행에 걸린 시간(밀리초)이며, 데이터 전송 시간은 포함하지
// 않습니다. 튜너 비교는 "계산 속도"를 봐야 하므로 커널 시간만 재는 것이
// 목적에 맞기 때문입니다.
float run_queuing_simulation_on_gpu(
    const ScenarioParamsHost& host_params,
    int jobs_per_scenario,
    uint32_t random_seed,
    std::vector<ScenarioResult>& out_results)
{
    out_results.clear();  // 재사용 시 이전 결과가 남지 않도록 비웁니다.

    const std::size_t scenario_count = host_params.arrival_rates.size();
    if (scenario_count == 0u || jobs_per_scenario <= 0) {
        // 비교할 시나리오가 없거나 처리할 작업이 없으면 측정이 meaningless 하므로
        // 아무것도 하지 않고 0을 돌려줍니다.
        return 0.0f;
    }

    const int num_scenarios = static_cast<int>(scenario_count);
    const std::size_t bytes_per_array = scenario_count * sizeof(float);

    // ---------------------------------------------------------------
    // 4-1) GPU 메모리 할당 (입력 SoA 3개 + 출력 3개)
    // ---------------------------------------------------------------
    float* dev_arrival_rates = nullptr;
    float* dev_service_rates = nullptr;
    int*   dev_server_counts = nullptr;
    float* dev_mean_delays   = nullptr;
    float* dev_p95_delays    = nullptr;
    float* dev_max_delays    = nullptr;

    CHECK_CUDA(cudaMalloc(reinterpret_cast<void**>(&dev_arrival_rates), bytes_per_array));
    CHECK_CUDA(cudaMalloc(reinterpret_cast<void**>(&dev_service_rates), bytes_per_array));
    CHECK_CUDA(cudaMalloc(reinterpret_cast<void**>(&dev_server_counts), scenario_count * sizeof(int)));
    CHECK_CUDA(cudaMalloc(reinterpret_cast<void**>(&dev_mean_delays),   bytes_per_array));
    CHECK_CUDA(cudaMalloc(reinterpret_cast<void**>(&dev_p95_delays),    bytes_per_array));
    CHECK_CUDA(cudaMalloc(reinterpret_cast<void**>(&dev_max_delays),    bytes_per_array));

    // ---------------------------------------------------------------
    // 4-2) 입력 데이터를host에서 device로 복사
    // ---------------------------------------------------------------
    CHECK_CUDA(cudaMemcpy(dev_arrival_rates,
                          host_params.arrival_rates.data(),
                          bytes_per_array,
                          cudaMemcpyHostToDevice));
    CHECK_CUDA(cudaMemcpy(dev_service_rates,
                          host_params.service_rates.data(),
                          bytes_per_array,
                          cudaMemcpyHostToDevice));
    CHECK_CUDA(cudaMemcpy(dev_server_counts,
                          host_params.num_servers.data(),
                          scenario_count * sizeof(int),
                          cudaMemcpyHostToDevice));

    // 커널에 넘길 입력 구조체입니다. 포인터만 담는 작은 구조체이므로
    // 값으로 전달해도 오버헤드가 거의 없습니다.
    ScenarioParamsDevice device_params{};
    device_params.arrival_rates = dev_arrival_rates;
    device_params.service_rates = dev_service_rates;
    device_params.num_servers = dev_server_counts;

    // ---------------------------------------------------------------
    // 4-3) 커널 실행과 시간 측정
    // ---------------------------------------------------------------
    // 시나리오 개수만큼 스레드를 만들기 위해 필요한 블록 개수를 올림 나눗셈으로
    // 계산합니다. (예: 시나리오 10개, 블록당 128개면 블록 1개)
    const int threads_per_block = CUDA_THREADS_PER_BLOCK;
    const int grid_size =
        (num_scenarios + threads_per_block - 1) / threads_per_block;

    cudaEvent_t start_event = nullptr;
    cudaEvent_t stop_event  = nullptr;
    CHECK_CUDA(cudaEventCreate(&start_event));
    CHECK_CUDA(cudaEventCreate(&stop_event));

    // GPU 타이머 이벤트로 커널 실행 구간만 정확히 재습니다.
    CHECK_CUDA(cudaEventRecord(start_event));

    simulate_mmc_queuing_kernel<<<grid_size, threads_per_block>>>(
        device_params,
        num_scenarios,
        jobs_per_scenario,
        random_seed,
        dev_mean_delays,
        dev_p95_delays,
        dev_max_delays);

    // 커널 설정 오류(예: 블록 크기 문제)를 여기서 즉시 잡습니다.
    CHECK_CUDA(cudaGetLastError());

    CHECK_CUDA(cudaEventRecord(stop_event));
    CHECK_CUDA(cudaEventSynchronize(stop_event));  // GPU 일이 끝날 때까지 기다림

    float elapsed_gpu_ms = 0.0f;
    CHECK_CUDA(cudaEventElapsedTime(&elapsed_gpu_ms, start_event, stop_event));

    // ---------------------------------------------------------------
    // 4-4) 결과를 device에서 host로 복사
    // ---------------------------------------------------------------
    std::vector<float> host_mean_delays(scenario_count, 0.0f);
    std::vector<float> host_p95_delays(scenario_count, 0.0f);
    std::vector<float> host_max_delays(scenario_count, 0.0f);

    CHECK_CUDA(cudaMemcpy(host_mean_delays.data(),
                          dev_mean_delays,
                          bytes_per_array,
                          cudaMemcpyDeviceToHost));
    CHECK_CUDA(cudaMemcpy(host_p95_delays.data(),
                          dev_p95_delays,
                          bytes_per_array,
                          cudaMemcpyDeviceToHost));
    CHECK_CUDA(cudaMemcpy(host_max_delays.data(),
                          dev_max_delays,
                          bytes_per_array,
                          cudaMemcpyDeviceToHost));

    // ---------------------------------------------------------------
    // 4-5) 결과 구조체 채우기
    // ---------------------------------------------------------------
    out_results.reserve(scenario_count);
    for (int scenario_idx = 0; scenario_idx < num_scenarios; ++scenario_idx) {
        ScenarioResult result;

        // 커널과 같은 규칙으로 서버 개수를 잘라내야
        // "이용률" 계산과 커널 내부 계산이 어긋나지 않습니다.
        int server_count = host_params.num_servers[static_cast<std::size_t>(scenario_idx)];
        if (server_count < 1) {
            server_count = 1;
        }
        if (server_count > static_cast<int>(MAX_SERVERS)) {
            server_count = static_cast<int>(MAX_SERVERS);
        }

        const float arrival_rate = host_params.arrival_rates[static_cast<std::size_t>(scenario_idx)];
        const float service_rate = host_params.service_rates[static_cast<std::size_t>(scenario_idx)];

        // 이용률 = 도착률 / (서버 대수 * 서버 처리율)
        // 처리율이 0이면 나누기가 불가능하므로 0으로 두고 안전 처리합니다.
        const float capacity = static_cast<float>(server_count) * service_rate;
        const float utilization = (capacity > 0.0f) ? (arrival_rate / capacity) : 0.0f;

        result.num_servers = server_count;
        result.arrival_rate = arrival_rate;
        result.service_rate = service_rate;
        result.utilization  = utilization;
        result.mean_delay   = host_mean_delays[static_cast<std::size_t>(scenario_idx)];
        result.p95_delay    = host_p95_delays[static_cast<std::size_t>(scenario_idx)];
        result.max_delay    = host_max_delays[static_cast<std::size_t>(scenario_idx)];

        out_results.push_back(result);
    }

    // ---------------------------------------------------------------
    // 4-6) 자원 정리 (메모리 누수 방지)
    // ---------------------------------------------------------------
    CHECK_CUDA(cudaFree(dev_arrival_rates));
    CHECK_CUDA(cudaFree(dev_service_rates));
    CHECK_CUDA(cudaFree(dev_server_counts));
    CHECK_CUDA(cudaFree(dev_mean_delays));
    CHECK_CUDA(cudaFree(dev_p95_delays));
    CHECK_CUDA(cudaFree(dev_max_delays));

    CHECK_CUDA(cudaEventDestroy(start_event));
    CHECK_CUDA(cudaEventDestroy(stop_event));

    return elapsed_gpu_ms;
}
