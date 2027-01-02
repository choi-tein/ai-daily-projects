// quant-bench-cuda/src/main.cpp
//
// CUDA 양자화 모델 벤치마크 도구의 진입점 파일입니다.
// 전체 흐름은 아래 네 단계로 정리되어 있습니다.
//   1단계: 명령행 인자 파싱
//   2단계: (선택) 샘플 GGUF 파일 생성
//   3단계: 벤치마크 실행
//   4단계: JSON 직렬화 출력 및 파일 저장

#include "bench_types.hpp"
#include "benchmark_runner.hpp"
#include "gguf_reader.hpp"

#include <cctype>
#include <cerrno>
#include <cstdlib>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace quant_bench {
namespace {

// --create-sample-gguf 옵션만 쓰고 모델 경로를 적지 않았을 때 쓰는 기본 파일 이름
constexpr const char* kDefaultSampleGgufPath = "sample_qwen_7b_Q4_K_M.gguf";

// 옵션 값의 범위를 정할 때 쓰는 upper 한계 (int 로 담을 수 있는 최대 값)
constexpr int kMaximumAllowedInt = std::numeric_limits<int>::max();

// 문자열 앞뒤의 공백 문자를 모두 제거합니다.
std::string trim_spaces(const std::string& text) {
    const char* blank_characters = " \t\n\r";
    const std::size_t first_position = text.find_first_not_of(blank_characters);
    if (first_position == std::string::npos) {
        return std::string();
    }
    const std::size_t last_position = text.find_last_not_of(blank_characters);
    return text.substr(first_position, last_position - first_position + 1);
}

// 0 이상의 정수 문자열만 받아들입니다. 형식이 이상하거나 값이 너무 크면 false 를 돌려줍니다.
bool parse_unsigned_integer(const std::string& text, uint64_t& out_value) {
    if (text.empty()) {
        return false;
    }
    for (char character : text) {
        if (std::isdigit(static_cast<unsigned char>(character)) == 0) {
            return false;
        }
    }

    errno = 0;
    const unsigned long long parsed_value = std::strtoull(text.c_str(), nullptr, 10);
    if (errno == ERANGE) {
        return false;
    }
    out_value = static_cast<uint64_t>(parsed_value);
    return true;
}

// "--contexts 2048,8192" 같은 쉼표 구분 문자열을 정수 목록으로 바꿉니다.
// 형식이 잘못되거나 0 이하 값이 섞여 있으면 한국어 메시지와 함께 예외를 던집니다.
std::vector<int> parse_context_lengths(const std::string& csv_text) {
    std::vector<int> parsed_values;
    std::istringstream stream(csv_text);
    std::string item;

    while (std::getline(stream, item, ',')) {
        const std::string trimmed_item = trim_spaces(item);
        if (trimmed_item.empty()) {
            throw std::runtime_error(
                "--contexts 옵션에 빈 값이 있습니다. 예: \"2048,8192\"");
        }

        uint64_t numeric_value = 0;
        if (!parse_unsigned_integer(trimmed_item, numeric_value)) {
            throw std::runtime_error(
                "--contexts 옵션 값은 0보다 큰 정수만 사용할 수 있습니다. (입력값: \"" + item + "\")");
        }
        if (numeric_value == 0) {
            throw std::runtime_error(
                "--contexts 옵션 값은 0이 될 수 없습니다. (입력값: \"" + item + "\")");
        }
        if (numeric_value > static_cast<uint64_t>(kMaximumAllowedInt)) {
            throw std::runtime_error(
                "--contexts 옵션 값이 너무 큽니다. (입력값: \"" + item + "\")");
        }
        parsed_values.push_back(static_cast<int>(numeric_value));
    }

    if (parsed_values.empty()) {
        throw std::runtime_error(
            "--contexts 옵션에 값이 없습니다. 예: \"2048,8192\"");
    }
    return parsed_values;
}

// 범위를 제한하는 정수 옵션을 해석합니다. 범위를 벗어나면 한국어 오류를 출력하고 false 를 돌려줍니다.
bool parse_int_option(const std::string& text, const std::string& option_name,
                      int minimum_value, int maximum_value, int& out_value) {
    if (text.empty() || text[0] == '-' || text[0] == '+') {
        std::cerr << "옵션 오류: " << option_name
                  << " 에 부호가 없는 정수를 입력해야 합니다. (입력값: \"" << text << "\")\n";
        return false;
    }

    uint64_t raw_value = 0;
    if (!parse_unsigned_integer(text, raw_value) ||
        raw_value > static_cast<uint64_t>(kMaximumAllowedInt)) {
        std::cerr << "옵션 오류: " << option_name
                  << " 값을 정수로 읽을 수 없습니다. (입력값: \"" << text << "\")\n";
        return false;
    }

    const int parsed_value = static_cast<int>(raw_value);
    if (parsed_value < minimum_value || parsed_value > maximum_value) {
        std::cerr << "옵션 오류: " << option_name << " 값은 " << minimum_value << " 이상 "
                  << maximum_value << " 이어야 합니다. (입력값: " << parsed_value << ")\n";
        return false;
    }

    out_value = parsed_value;
    return true;
}

// 명령행 사용법을 한국어로 출력합니다.
void print_usage(const std::string& program_name) {
    std::cout
        << "양자화 모델 CUDA 벤치마크 도구 (quant-bench-cuda)\n"
        << "GGUF 모델 파일을 읽어 prefill/decode 속도와 GPU 메모리 사용량을 측정합니다.\n"
        << "\n"
        << "사용법:\n"
        << "  " << program_name << " [옵션]\n"
        << "\n"
        << "옵션:\n"
        << "  -h, --help                  이 도움을 출력하고 프로그램을 종료합니다.\n"
        << "  --model <경로>              벤치마크할 GGUF 모델 파일 경로입니다. (필수)\n"
        << "  --create-sample-gguf        테스트용 샘플 GGUF 파일을 먼저 만들어 사용합니다.\n"
        << "                              --model 과 함께 쓰면 그 경로에 샘플 파일이 생성됩니다.\n"
        << "                              --model 을 생략하면 \"" << kDefaultSampleGgufPath
        << "\" 파일을 사용합니다.\n"
        << "  --contexts <목록>           측정할 컨텍스트 길이 목록입니다. (쉼표 구분, 기본값 "
        << kContextLength2K << "," << kContextLength8K << ")\n"
        << "  --warmup <횟수>             사전 측정 반복 횟수입니다. (0 이상, 기본값 "
        << kDefaultWarmupRuns << ")\n"
        << "  --decode-tokens <개수>      디코드 단계에서 생성할 토큰 수입니다. (1 이상, 기본값 "
        << kDefaultDecodeTokens << ")\n"
        << "  --gpu <번호>                사용할 GPU 번호입니다. (0 이상, 기본값 "
        << kDefaultGpuIndex << ")\n"
        << "  --poll-ms <밀리초>          GPU 정보 조회 주기입니다. (1 이상, 기본값 "
        << kDefaultPollIntervalMs << ")\n"
        << "  --seed <정수>               난수를 고정하는 값입니다. (0 이상, 기본값 "
        << kDefaultSeed << ")\n"
        << "  --output <경로>             결과 JSON 리포트를 저장할 파일 경로입니다.\n"
        << "  --simulate                  실제 GPU 대신 계산량만 추정하는 시뮬레이션 모드로 실행합니다.\n"
        << "\n"
        << "예시:\n"
        << "  " << program_name << " --model models/qwen_7b_Q4_K_M.gguf --contexts 2048,8192\n"
        << "  " << program_name << " --create-sample-gguf --decode-tokens 32 --output report.json\n";
}

// 옵션 뒤에 오는 실제 값을 하나 꺼냅니다. 값이 없으면 한국어 오류를 출력하고 nullptr 을 돌려줍니다.
const char* take_option_value(int argc, char* argv[], int& current_index, const std::string& option_name) {
    if (current_index + 1 >= argc) {
        std::cerr << "옵션 오류: " << option_name << " 옵션 뒤에 값이 하나 필요합니다.\n";
        return nullptr;
    }
    ++current_index;
    return argv[current_index];
}

// 명령행 인자를 BenchmarkConfig 로 채웁니다.
// 인자에 문제가 있으면 한국어 오류를 출력하고 false 를 돌려줍니다.
// --help 인자를 만나면 도움을 출력하고 true 와 함께 out_should_exit_ok 를 true 로 만듭니다.
bool parse_cli_arguments(int argc, char* argv[], BenchmarkConfig& out_config, bool& out_should_exit_ok) {
    out_should_exit_ok = false;

    if (argv == nullptr || argc <= 0) {
        return true;
    }
    const std::string program_name =
        (argv[0] != nullptr) ? std::string(argv[0]) : std::string("quant-bench-cuda");

    for (int index = 1; index < argc; ++index) {
        const std::string option_name = argv[index];

        if (option_name == "--help" || option_name == "-h") {
            print_usage(program_name);
            out_should_exit_ok = true;
            return true;
        }

        if (option_name == "--model") {
            const char* value = take_option_value(argc, argv, index, option_name);
            if (value == nullptr) {
                return false;
            }
            out_config.model_path = value;
            continue;
        }

        if (option_name == "--create-sample-gguf") {
            out_config.should_create_sample_gguf = true;
            continue;
        }

        if (option_name == "--contexts") {
            const char* value = take_option_value(argc, argv, index, option_name);
            if (value == nullptr) {
                return false;
            }
            try {
                out_config.context_lengths = parse_context_lengths(value);
            } catch (const std::exception& error) {
                std::cerr << "옵션 오류: " << error.what() << "\n";
                return false;
            }
            continue;
        }

        if (option_name == "--warmup") {
            const char* value = take_option_value(argc, argv, index, option_name);
            if (value == nullptr) {
                return false;
            }
            if (!parse_int_option(value, option_name, 0, kMaximumAllowedInt, out_config.warmup_runs)) {
                return false;
            }
            continue;
        }

        if (option_name == "--decode-tokens") {
            const char* value = take_option_value(argc, argv, index, option_name);
            if (value == nullptr) {
                return false;
            }
            if (!parse_int_option(value, option_name, 1, kMaximumAllowedInt, out_config.decode_tokens)) {
                return false;
            }
            continue;
        }

        if (option_name == "--gpu") {
            const char* value = take_option_value(argc, argv, index, option_name);
            if (value == nullptr) {
                return false;
            }
            if (!parse_int_option(value, option_name, 0, kMaximumAllowedInt, out_config.gpu_index)) {
                return false;
            }
            continue;
        }

        if (option_name == "--poll-ms") {
            const char* value = take_option_value(argc, argv, index, option_name);
            if (value == nullptr) {
                return false;
            }
            if (!parse_int_option(value, option_name, 1, kMaximumAllowedInt, out_config.nvml_poll_interval_ms)) {
                return false;
            }
            continue;
        }

        if (option_name == "--seed") {
            const char* value = take_option_value(argc, argv, index, option_name);
            if (value == nullptr) {
                return false;
            }
            uint64_t seed_value = 0;
            if (!parse_unsigned_integer(value, seed_value)) {
                std::cerr << "옵션 오류: --seed 에 0 이상의 정수를 입력해야 합니다. (입력값: \""
                          << value << "\")\n";
                return false;
            }
            out_config.random_seed = seed_value;
            continue;
        }

        if (option_name == "--output") {
            const char* value = take_option_value(argc, argv, index, option_name);
            if (value == nullptr) {
                return false;
            }
            out_config.output_json_path = value;
            continue;
        }

        if (option_name == "--simulate") {
            out_config.is_simulate_mode = true;
            continue;
        }

        std::cerr << "옵션 오류: 알 수 없는 옵션입니다. (\"" << option_name << "\")\n";
        print_usage(program_name);
        return false;
    }

    // 모델 경로나 샘플 생성 여부를 마지막에 함께 검사합니다.
    if (out_config.model_path.empty() && !out_config.should_create_sample_gguf) {
        std::cerr << "옵션 오류: --model <경로> 값이 필요합니다.\n"
                  << "샘플 파일을 먼저 만들고 사용하려면 --create-sample-gguf 옵션을 함께 사용해 주세요.\n";
        return false;
    }
    if (out_config.model_path.empty() && out_config.should_create_sample_gguf) {
        out_config.model_path = kDefaultSampleGgufPath;
    }

    return true;
}

}  // namespace
}  // namespace quant_bench

int main(int argc, char* argv[]) {
    using namespace quant_bench;

    BenchmarkConfig config;
    bool should_exit_ok = false;

    try {
        // 1단계: 명령행 인자를 해석해서 실행 설정을 채웁니다.
        if (!parse_cli_arguments(argc, argv, config, should_exit_ok)) {
            std::cerr << "명령행 인자를 해석하지 못했습니다. --help 로 사용법을 확인해 주세요.\n";
            return 1;
        }
        if (should_exit_ok) {
            return 0;
        }

        std::cout << "[1/4] 명령행 인자 파싱 완료\n";
        std::cout << "      모델 파일: " << config.model_path << "\n";
        std::cout << "      실행 방식: "
                  << (config.is_simulate_mode ? "시뮬레이션 모드" : "실측 모드") << "\n";

        // 2단계: 요청한 경우 테스트용 샘플 GGUF 파일을 먼저 만듭니다.
        if (config.should_create_sample_gguf) {
            std::cout << "[2/4] 샘플 GGUF 파일 생성: " << config.model_path << "\n";
            create_sample_gguf_file(config.model_path);
        } else {
            std::cout << "[2/4] 샘플 GGUF 파일 생성은 건너뜁니다.\n";
        }

        // 3단계: 벤치마크를 실행해서 측정 결과를 모읍니다.
        std::cout << "[3/4] 벤치마크 실행 중\n";
        const BenchmarkReport report = run_benchmark_suite(config);

        // 4단계: 결과를 JSON 으로 바꾸어 화면에 출력하고, 필요하면 파일로도 저장합니다.
        std::cout << "[4/4] 결과 JSON 출력\n";
        const std::string json_output = format_report_as_json(report);
        std::cout << json_output << "\n";
        if (!config.output_json_path.empty()) {
            save_json_report(config.output_json_path, json_output);
            std::cout << "리포트를 " << config.output_json_path << " 파일에 저장했습니다.\n";
        }
    } catch (const std::exception& error) {
        std::cerr << "작업 중 문제가 발생했습니다: " << error.what() << "\n";
        return 1;
    }

    return 0;
}
