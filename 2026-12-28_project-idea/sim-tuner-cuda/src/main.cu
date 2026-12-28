// src/main.cu
// 시뮬레이션 튜너의 진입점(엔트리 포인트) 파일입니다.
// 전체 흐름: 명령행 인자 파싱 -> 파라미터 그리드 생성 -> GPU 병렬 시뮬레이션 -> 결과 저장 -> 요약 및 이론값 검증

#include "simulation_types.hpp"

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <string>
#include <vector>

// queuing_kernel.cu 에서 구현되어 있는 호스트 래퍼 함수 선언입니다.
// 이 함수는 서버.graphics에서 모든 시나리오를 병렬로 돌리고, 걸린 시간(밀리초)을 반환합니다.
float run_queuing_simulation_on_gpu(
    const ScenarioParamsHost& host_params,
    int jobs_per_scenario,
    uint32_t random_seed,
    std::vector<ScenarioResult>& out_results);

namespace {

// ---------------------------------------------------------------------------
// 기본값과 출력 형식 관련 상수
// ---------------------------------------------------------------------------
constexpr int kDefaultNumScenarios = 1024;
constexpr int kDefaultJobsPerScenario = 1024;
constexpr uint32_t kDefaultRandomSeed = 20261228u;
constexpr const char* kDefaultOutputFormat = "csv";

// 파라미터 그리드에서 사용하는 고정값들
constexpr int kServerChoiceList[] = {1, 2, 4, 8};
constexpr int kServerChoiceCount = 4;
constexpr float kMinimumUtilization = 0.15f;   // 최소 이용률
constexpr float kMaximumUtilization = 0.90f;   // 최대 이용률 (반드시 1.0 미만이어야 안정 상태)
constexpr float kMinimumServiceRate = 1.0f;    // 최소 서비스율
constexpr float kMaximumServiceRate = 2.0f;    // 최대 서비스율
constexpr int kServiceRateStepCount = 5;       // 서비스율을 나누는 단계 개수

// 옵션에 값을 붙여 전달할 때 쓰는 보조 함수입니다. (예: --jobs 2048)
bool read_option_value(int argc, char* argv[], int& current_index,
                       const std::string& option_name, std::string& value) {
    if (current_index + 1 >= argc) {
        std::cerr << "[오류] " << option_name << " 옵션에는 반드시 값이 하나 필요합니다.\n";
        return false;
    }
    value = argv[current_index + 1];
    ++current_index;
    return true;
}

// 양수 정수를 해석하는 보조 함수입니다.
bool parse_positive_integer(const std::string& text, const std::string& option_name,
                            long long& parsed_value) {
    if (text.empty()) {
        std::cerr << "[오류] " << option_name << " 옵션의 값이 비어 있습니다.\n";
        return false;
    }

    char* end_pointer = nullptr;
    const long long converted = std::strtoll(text.c_str(), &end_pointer, 10);

    if (end_pointer == text.c_str() || *end_pointer != '\0') {
        std::cerr << "[오류] " << option_name << " 옵션 값 '" << text << "' 는 정수가 아닙니다.\n";
        return false;
    }
    if (converted <= 0) {
        std::cerr << "[오류] " << option_name << " 옵션 값은 0보다 커야 합니다. (입력값: "
                  << text << ")\n";
        return false;
    }

    parsed_value = converted;
    return true;
}

// 32비트 부호 없는 난수 씨앗 값을 해석하는 보조 함수입니다.
bool parse_random_seed(const std::string& text, const std::string& option_name,
                       uint32_t& parsed_seed) {
    if (text.empty()) {
        std::cerr << "[오류] " << option_name << " 옵션의 값이 비어 있습니다.\n";
        return false;
    }

    char* end_pointer = nullptr;
    const unsigned long long converted = std::strtoull(text.c_str(), &end_pointer, 10);

    if (end_pointer == text.c_str() || *end_pointer != '\0') {
        std::cerr << "[오류] " << option_name << " 옵션 값 '" << text << "' 는 정수가 아닙니다.\n";
        return false;
    }
    if (converted > 4294967295ULL) {
        std::cerr << "[오류] " << option_name
                  << " 옵션 값이 32비트 범위를 벗어났습니다. (입력값: " << text << ")\n";
        return false;
    }

    parsed_seed = static_cast<uint32_t>(converted);
    return true;
}

// 출력 형식 문자열을 검사하고 소문자로 정리하는 보조 함수입니다.
bool normalize_output_format(std::string& format) {
    std::string lower_case_format = format;
    std::transform(lower_case_format.begin(), lower_case_format.end(), lower_case_format.begin(),
                   [](unsigned char character) {
                       return static_cast<char>(std::tolower(character));
                   });

    if (lower_case_format == "csv" || lower_case_format == "json") {
        format = lower_case_format;
        return true;
    }

    std::cerr << "[오류] " << "형식은 csv 또는 json 중에서 골라야 합니다. (입력값: " << format << ")\n";
    return false;
}

// 사용법을 화면에 출력하는 함수입니다.
void print_usage(const std::string& program_name) {
    std::cout << "사용법: " << program_name << " [옵션]\n\n";
    std::cout << "대기열 시뮬레이션 튜너 설명:\n";
    std::cout << "  여러 시나리오(서버 대수, 서비스율, 이용률 조합)를 그래픽 처리기로 한 번에 돌립니다.\n\n";
    std::cout << "옵션:\n";
    std::cout << "  --scenarios <N>   시뮬레이션할 시나리오 개수 (기본값: " << kDefaultNumScenarios
              << ", 0보다 커야 합니다)\n";
    std::cout << "  --jobs <N>        시나리오당 시뮬레이션할 작업 개수 (기본값: " << kDefaultJobsPerScenario
              << ", 0보다 커야 합니다)\n";
    std::cout << "  --seed <U>        난수 씨앗 값 (기본값: " << kDefaultRandomSeed << ")\n";
    std::cout << "  --format csv|json 결과 저장 형식 (기본값: " << kDefaultOutputFormat << ")\n";
    std::cout << "  --output <경로>   결과 파일 경로 (직접 주지 않으면 형성에 맞는 기본 이름 사용)\n";
    std::cout << "  --help, -h        이 도우미 화면을 보여주고 종료합니다\n";
    std::cout << "\n예시: " << program_name << " --scenarios 512 --jobs 4096 --seed 7 --format json --output 결과.json\n";
}

}  // namespace

// ---------------------------------------------------------------------------
// 명령행 인자를 해석하여 설정 구조체를 채웁니다.
// 반환값: 성공하면 true, 인자가 잘못되면 false
// ---------------------------------------------------------------------------
bool parse_cli_args(int argc, char* argv[], SimulationConfig& config) {
    config.num_scenarios = kDefaultNumScenarios;
    config.jobs_per_scenario = kDefaultJobsPerScenario;
    config.random_seed = kDefaultRandomSeed;
    config.output_format = kDefaultOutputFormat;
    config.show_help = false;

    for (int current_index = 1; current_index < argc; ++current_index) {
        const std::string argument = argv[current_index];

        if (argument == "--help" || argument == "-h") {
            config.show_help = true;
            return true;
        }

        if (argument == "--scenarios") {
            std::string raw_value;
            long long converted_value = 0;
            if (!read_option_value(argc, argv, current_index, "--scenarios", raw_value)) {
                return false;
            }
            if (!parse_positive_integer(raw_value, "--scenarios", converted_value)) {
                return false;
            }
            config.num_scenarios = static_cast<int>(converted_value);
            continue;
        }

        if (argument == "--jobs") {
            std::string raw_value;
            long long converted_value = 0;
            if (!read_option_value(argc, argv, current_index, "--jobs", raw_value)) {
                return false;
            }
            if (!parse_positive_integer(raw_value, "--jobs", converted_value)) {
                return false;
            }
            config.jobs_per_scenario = static_cast<int>(converted_value);
            continue;
        }

        if (argument == "--seed") {
            std::string raw_value;
            uint32_t converted_value = 0;
            if (!read_option_value(argc, argv, current_index, "--seed", raw_value)) {
                return false;
            }
            if (!parse_random_seed(raw_value, "--seed", converted_value)) {
                return false;
            }
            config.random_seed = converted_value;
            continue;
        }

        if (argument == "--format") {
            std::string raw_value;
            if (!read_option_value(argc, argv, current_index, "--format", raw_value)) {
                return false;
            }
            if (!normalize_output_format(raw_value)) {
                return false;
            }
            config.output_format = raw_value;
            continue;
        }

        if (argument == "--output") {
            std::string raw_value;
            if (!read_option_value(argc, argv, current_index, "--output", raw_value)) {
                return false;
            }
            if (raw_value.empty()) {
                std::cerr << "[오류] --output 옵션에는 저장할 파일 이름을 적어야 합니다.\n";
                return false;
            }
            config.output_path = raw_value;
            continue;
        }

        std::cerr << "[오류] 알 수 없는 인자 '" << argument
                  << "' 입니다. --help 로 사용법을 확인해 주세요.\n";
        return false;
    }

    // 최종 방어 검사: 설정값이 항상 실행 가능한 범위인지 확인합니다.
    if (config.num_scenarios <= 0) {
        std::cerr << "[오류] 시나리오 개수는 0보다 커야 합니다. (현재값: " << config.num_scenarios << ")\n";
        return false;
    }
    if (config.jobs_per_scenario <= 0) {
        std::cerr << "[오류] 시나리오당 작업 개수는 0보다 커야 합니다. (현재값: "
                  << config.jobs_per_scenario << ")\n";
        return false;
    }

    return true;
}

// ---------------------------------------------------------------------------
// 결정론적 파라미터 그리드를 만듭니다.
// 서버 대수는 1, 2, 4, 8 을 반복하고,
// 서비스율은 1.0 부터 2.0 까지 다섯 단계로 나누어 정하고,
// 이용률은 0.15 부터 0.90 까지 균등하게 늘립니다.
// 도착률은 이용률 공식(도착률 = 이용률 * 서버 대수 * 서비스율)을 뒤집어 계산합니다.
// ---------------------------------------------------------------------------
ScenarioParamsHost generate_parameter_grid(int num_scenarios) {
    ScenarioParamsHost parameters;

    parameters.resize(num_scenarios);

    const int scenario_span = (num_scenarios > 1) ? (num_scenarios - 1) : 1;

    for (int scenario_index = 0; scenario_index < num_scenarios; ++scenario_index) {
        // 서버 대수는 시나리오 번호에 따라 1, 2, 4, 8 로 반복 배정합니다.
        const int server_count = kServerChoiceList[scenario_index % kServerChoiceCount];

        // 서비스율은 1.0, 1.25, 1.5, 1.75, 2.0 다섯 값 중 하나를 정합니다.
        const int rate_step = scenario_index % kServiceRateStepCount;
        const float service_rate =
            kMinimumServiceRate
            + (kMaximumServiceRate - kMinimumServiceRate)
                  * static_cast<float>(rate_step) / static_cast<float>(kServiceRateStepCount - 1);

        // 이용률은 0.15 에서 0.90 까지 시나리오 번호에 비례해 커집니다.
        float utilization =
            kMinimumUtilization
            + (kMaximumUtilization - kMinimumUtilization)
                  * static_cast<float>(scenario_index) / static_cast<float>(scenario_span);

        // 안정 상태 조건(이용률 1.0 미만)을 항상 만족하도록 범위를 한 번 더 확인합니다.
        utilization = std::min(std::max(utilization, 0.01f), 0.99f);

        const float arrival_rate = utilization * static_cast<float>(server_count) * service_rate;

        parameters.arrival_rates[scenario_index] = arrival_rate;
        parameters.service_rates[scenario_index] = service_rate;
        parameters.num_servers[scenario_index] = server_count;
    }

    return parameters;
}

// ---------------------------------------------------------------------------
// 결과를 쉼표로 구분된 텍스트 파일로 저장합니다.
// ---------------------------------------------------------------------------
bool write_results_csv(const std::vector<ScenarioResult>& results, float gpu_ms,
                       const std::string& path) {
    std::ofstream output_file(path);
    if (!output_file.is_open()) {
        std::cerr << "[오류] 결과 파일 '" << path << "' 을(를) 열 수 없습니다. 경로 권한을 확인해 주세요.\n";
        return false;
    }

    output_file << "scenario_id,arrival_rate,service_rate,num_servers,utilization,mean_delay,"
                << "p95_delay,max_delay\n";
    output_file << std::fixed << std::setprecision(6);

    for (std::size_t result_index = 0; result_index < results.size(); ++result_index) {
        const ScenarioResult& result = results[result_index];
        output_file << result_index << ','
                    << result.arrival_rate << ','
                    << result.service_rate << ','
                    << result.num_servers << ','
                    << result.utilization << ','
                    << result.mean_delay << ','
                    << result.p95_delay << ','
                    << result.max_delay << '\n';
    }

    (void)gpu_ms;
    output_file.flush();

    if (!output_file) {
        std::cerr << "[오류] 결과 파일 '" << path << "'쓰기에 실패했습니다. 디스크 용량을 확인해 주세요.\n";
        return false;
    }

    return true;
}

// ---------------------------------------------------------------------------
// 결과를 보기 편한 형식의 텍스트 자료로 저장합니다.
// ---------------------------------------------------------------------------
bool write_results_json(const std::vector<ScenarioResult>& results, float gpu_ms,
                        int jobs_per_scenario, const std::string& path) {
    std::ofstream output_file(path);
    if (!output_file.is_open()) {
        std::cerr << "[오류] 결과 파일 '" << path << "' 을(를) 열 수 없습니다. 경로 권한을 확인해 주세요.\n";
        return false;
    }

    output_file << std::fixed << std::setprecision(6);
    output_file << "{\n";
    output_file << "  \"num_scenarios\": " << results.size() << ",\n";
    output_file << "  \"jobs_per_scenario\": " << jobs_per_scenario << ",\n";
    output_file << "  \"gpu_time_ms\": " << std::setprecision(3) << gpu_ms << ",\n";
    output_file << std::setprecision(6);
    output_file << "  \"results\": [\n";

    for (std::size_t result_index = 0; result_index < results.size(); ++result_index) {
        const ScenarioResult& result = results[result_index];

        output_file << "    {\n";
        output_file << "      \"scenario_id\": " << result_index << ",\n";
        output_file << "      \"arrival_rate\": " << result.arrival_rate << ",\n";
        output_file << "      \"service_rate\": " << result.service_rate << ",\n";
        output_file << "      \"num_servers\": " << result.num_servers << ",\n";
        output_file << "      \"utilization\": " << result.utilization << ",\n";
        output_file << "      \"mean_delay\": " << result.mean_delay << ",\n";
        output_file << "      \"p95_delay\": " << result.p95_delay << ",\n";
        output_file << "      \"max_delay\": " << result.max_delay << "\n";
        output_file << "    }" << ((result_index + 1 < results.size()) ? ",\n" : "\n");
    }

    output_file << "  ]\n";
    output_file << "}\n";
    output_file.flush();

    if (!output_file) {
        std::cerr << "[오류] 결과 파일 '" << path << "'쓰기에 실패했습니다. 디스크 용량을 확인해 주세요.\n";
        return false;
    }

    return true;
}

// ---------------------------------------------------------------------------
// 서버 한 대인 시나리오를 이론식과 비교해 봅니다.
// 서버 한 대 대기 체계의 평균 지연 시간은 다음 식을 씁니다.
//   이론 평균 지연 = 이용률 / (서비스율 * (1 - 이용률))
// ---------------------------------------------------------------------------
void compute_mm1_sanity_check(const std::vector<ScenarioResult>& results) {
    constexpr double kMinimumModerateUtilization = 0.30;
    constexpr double kMaximumModerateUtilization = 0.70;

    int checked_scenario_count = 0;
    double total_relative_error = 0.0;

    for (const ScenarioResult& result : results) {
        if (result.num_servers != 1) {
            continue;  // 서버가 한 대인 시나리오만 비교합니다.
        }

        const double service_rate = static_cast<double>(result.service_rate);
        if (service_rate <= 0.0) {
            continue;  // 서비스율이 0 이하이면 비교할 수 없습니다.
        }

        // 서버가 한 대이므로 이용률은 도착률 나누기 서비스율과 같습니다.
        const double utilization = static_cast<double>(result.arrival_rate) / service_rate;
        if (utilization < kMinimumModerateUtilization || utilization > kMaximumModerateUtilization) {
            continue;  // 중간 이용률 구간만 검증 대상으로 삼습니다.
        }

        const double theoretical_mean_delay =
            utilization / (service_rate * (1.0 - utilization));
        if (theoretical_mean_delay <= 0.0) {
            continue;
        }

        const double simulated_mean_delay = static_cast<double>(result.mean_delay);
        const double relative_error =
            std::fabs(simulated_mean_delay - theoretical_mean_delay) / theoretical_mean_delay;

        total_relative_error += relative_error;
        ++checked_scenario_count;
    }

    std::cout << "\n[이론값 검증] 서버 한 대 대기 체계 비교 결과\n";
    if (checked_scenario_count == 0) {
        std::cout << "  비교할 대상 시나리오가 없습니다. (중간 이용률 구간 0.3 ~ 0.7 에 해당하는 서버 한 대 시나리오 없음)\n";
        return;
    }

    const double average_relative_error_percent =
        (total_relative_error / static_cast<double>(checked_scenario_count)) * 100.0;

    std::cout << "  검증에 사용한 시나리오 수: " << checked_scenario_count << "개\n";
    std::cout << "  평균 상대 오차: " << std::fixed << std::setprecision(2)
              << average_relative_error_percent << "퍼센트\n";
    std::cout << "  설명: 시뮬레이션 평균 지연과 이론식(이용률 나누기 서비스율 곱하기 1 빼기 이용률)의 차이를 평균한 값입니다.\n";
    std::cout << "        값이 작을수록 시뮬레이션 결과가 이론과 잘 맞습니다.\n";
}

// ---------------------------------------------------------------------------
// 프로그램 시작점
// ---------------------------------------------------------------------------
int main(int argc, char* argv[]) {
    // 1단계: 명령행 인자 파싱
    SimulationConfig config;
    if (!parse_cli_args(argc, argv, config)) {
        std::cerr << "[오류] 인자 해석 중 문제가 발생하여 프로그램을 종료합니다.\n";
        return EXIT_FAILURE;
    }

    const std::string program_name = (argc > 0) ? std::string(argv[0]) : std::string("sim-tuner-cuda");
    if (config.show_help) {
        print_usage(program_name);
        return EXIT_SUCCESS;
    }

    // 출력 경로를 직접 주지 않으면 형식에 맞는 기본 이름을 사용합니다.
    if (config.output_path.empty()) {
        config.output_path =
            (config.output_format == "json") ? "simulation_results.json"
                                             : "simulation_results.csv";
    }

    std::cout << "============================================================\n";
    std::cout << " 시뮬레이션 튜너 설정\n";
    std::cout << "============================================================\n";
    std::cout << " 시나리오 수        : " << config.num_scenarios << "\n";
    std::cout << " 시나리오당 작업 수 : " << config.jobs_per_scenario << "\n";
    std::cout << " 난수 씨앗 값       : " << config.random_seed << "\n";
    std::cout << " 출력 형식          : " << config.output_format << "\n";
    std::cout << " 출력 파일          : " << config.output_path << "\n";
    std::cout << "============================================================\n";

    // 2단계: 파라미터 그리드 생성
    ScenarioParamsHost scenario_parameters = generate_parameter_grid(config.num_scenarios);

    // 3단계: 그래픽 처리기로 모든 시나리오를 병렬 실행
    std::vector<ScenarioResult> scenario_results;
    scenario_results.reserve(config.num_scenarios);

    const float gpu_time_ms = run_queuing_simulation_on_gpu(
        scenario_parameters, config.jobs_per_scenario, config.random_seed, scenario_results);

    if (scenario_results.empty()) {
        std::cerr << "[오류] 시뮬레이션 결과를 하나도 받지 못했습니다. 장치 메모리 상태를 확인해 주세요.\n";
        return EXIT_FAILURE;
    }

    std::cout << "\n GPU 실행 시간 : " << std::fixed << std::setprecision(3) << gpu_time_ms << " 밀리초\n";
    std::cout << " 완료된 시나리오 수 : " << scenario_results.size() << "개\n";

    // 4단계: 결과 저장
    bool save_succeeded = false;
    if (config.output_format == "json") {
        save_succeeded = write_results_json(scenario_results, gpu_time_ms,
                                            config.jobs_per_scenario, config.output_path);
    } else {
        save_succeeded = write_results_csv(scenario_results, gpu_time_ms, config.output_path);
    }

    if (!save_succeeded) {
        std::cerr << "[오류] 결과 저장에 실패하여 프로그램을 종료합니다.\n";
        return EXIT_FAILURE;
    }
    std::cout << " 결과 저장 완료 : " << config.output_path << "\n";

    // 5단계: 요약 및 이론값 검증 출력
    compute_mm1_sanity_check(scenario_results);

    return EXIT_SUCCESS;
}
