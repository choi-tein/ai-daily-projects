// simulation_types.hpp
// 시뮬레이션 전체에서 공유하는 자료 구조와 기본 상수를 모아둔 헤더입니다.
// 이 파일은 CUDA 커널 코드와 호스트 코드 양쪽에서 함께 사용할 수 있도록
// 무거운 의존성(입출력, 알고리즘 등)을 넣지 않고 데이터 정의만 담습니다.

#pragma once

#include <cstdint>
#include <string>
#include <vector>

// ---------------------------------------------------------------------------
// 기본 상수
// ---------------------------------------------------------------------------

// 기본으로 실행할 시나리오 개수
constexpr int DEFAULT_NUM_SCENARIOS = 1024;

// 시나리오 하나당 생성(시뮬레이션)할 작업 개수
constexpr int DEFAULT_JOBS_PER_SCENARIO = 1024;

// 허용하는 서버 개수의 최대값 (M/M/c 큐에서 c의 상한)
constexpr int MAX_SERVERS = 8;

// 지연 시간 히스토그램의 칸(bin) 개수
constexpr int DELAY_HISTOGRAM_BINS = 256;

// 히스토그램이 표현하는 최대 지연 시간(초). 이 값 이상은 마지막 칸에 모입니다.
constexpr float MAX_HISTOGRAM_DELAY = 20.0f;

// 난수 생성기의 기본 씨앗 값
constexpr uint32_t DEFAULT_RANDOM_SEED = 20261228u;

// 커널 실행 시 블록 하나에 들어갈 스레드 수
constexpr int CUDA_THREADS_PER_BLOCK = 256;

// ---------------------------------------------------------------------------
// 호스트 측 입력 데이터 (SoA 방식)
// ---------------------------------------------------------------------------

// 시나리오 파라미터를 배열 단위로 모아두는 호스트 구조체입니다.
// SoA(Structure of Arrays) 형태라 메모리가 연속 배치되어
// 복사나 GPU 전송, 벡터 연산이 모두 쉬워집니다.
struct ScenarioParamsHost {
    std::vector<float> arrival_rates;  // 시나리오별 작업 도착률 (lambda)
    std::vector<float> service_rates;  // 시나리오별 서버 서비스율 (mu)
    std::vector<int> num_servers;      // 시나리오별 서버 개수 (c, 1..MAX_SERVERS)

    // 모든 배열을 같은 길이로 만들고, 필요한 크기의 공간을 확보합니다.
    // 세 벡터의 길이가 항상 동일하도록 맞춰주는 유일한 생성 통로입니다.
    void resize(int count) {
        if (count < 0) {
            count = 0;
        }
        arrival_rates.resize(static_cast<std::size_t>(count));
        service_rates.resize(static_cast<std::size_t>(count));
        num_servers.resize(static_cast<std::size_t>(count));
    }
};

// ---------------------------------------------------------------------------
// 기기(GPU) 측 입력 데이터
// ---------------------------------------------------------------------------

// 호스트 메모리에서 디바이스로 옮긴 뒤 커널이 참조하는 포인터 묶음입니다.
// Own(소유) 개념이 아니라 가리키기만 하는 구조이므로,
// 실제 배열은 이 구조체보다 오래 살아남아야 합니다.
struct ScenarioParamsDevice {
    const float* arrival_rates;  // device 포인터: 도착률 배열
    const float* service_rates;  // device 포인터: 서비스율 배열
    const int* num_servers;      // device 포인터: 서버 개수 배열
};

// ---------------------------------------------------------------------------
// 시나리오 하나의 결과
// ---------------------------------------------------------------------------

// 시나리오 하나를 돌린 뒤 요약해서 저장하는 값입니다.
// 입력 파라미터를 함께 저장해두면 결과 파일을 볼 때 파라미터를 다시 찾을 필요가 없습니다.
struct ScenarioResult {
    float arrival_rate;   // 사용된 도착률 (lambda)
    float service_rate;   // 사용된 서비스율 (mu)
    int num_servers;      // 사용된 서버 개수 (c)
    float utilization;    // 서버 이용률: lambda / (c * mu)
    float mean_delay;     // 평균 대기 시간
    float p95_delay;      // 95번째 백분위 대기 시간
    float max_delay;      // 관측된 최대 대기 시간
};

// ---------------------------------------------------------------------------
// 실행 설정
// ---------------------------------------------------------------------------

// 프로그램 동작을 결정하는 설정 값 모음입니다.
// 명령행 인자를 읽은 뒤 이 구조체에 채워 넣는 용도로 사용합니다.
struct SimulationConfig {
    int num_scenarios = DEFAULT_NUM_SCENARIOS;   // 만들 시나리오 개수
    int jobs_per_scenario = DEFAULT_JOBS_PER_SCENARIO;  // 시나리오당 작업 개수
    uint32_t random_seed = DEFAULT_RANDOM_SEED;  // 난수 씨앗 값

    std::string output_format = "csv";  // 출력 형식: "csv" 또는 "json"
    std::string output_path = "";       // 결과를 쓸 파일 경로. 비어 있으면 표준 출력에만 요약
    bool show_help = false;             // --help / -h 요청 여부
};
