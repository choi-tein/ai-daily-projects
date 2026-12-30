// src/main.cpp
// ast-pulse-cpp 의 명령행 실행 파일입니다.
// 소스 디렉터리를 훑어 코드 그래프를 만들고, 필요하면 JSON 으로 저장하며,
// 원하면 특정 심볼의 영향 범위(호출 지점)까지 찾아 줍니다.

#include "code_indexer.hpp"
#include "graph_types.hpp"

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

// 명령행에서 읽은 값을 담아 둘 그릇입니다.
struct CliOptions {
    std::string root_directory;                              // 스캔할 디렉터리
    std::string output_path = ast_pulse::DEFAULT_OUTPUT_JSON_PATH;  // 결과 JSON 경로
    std::string impact_symbol;                               // 조회할 심볼 이름
    bool has_impact_symbol = false;                          // 조회 요청이 있었는지
    std::size_t thread_count = ast_pulse::DEFAULT_THREAD_COUNT;     // 작업 스레드 개수
    bool show_help = false;                                  // 도움말을 보여 줄지
};

// 스레드 개수로Accepted할 수 있는 최대값입니다.
constexpr std::size_t kMaxThreadCount = 1024U;

// 사용법을 화면에 출력합니다.
void print_usage(std::ostream& out) {
    out << "ast-pulse-cpp 사용법\n"
        << "  ast-pulse-cpp --dir <경로> [옵션]\n\n"
        << "옵션\n"
        << "  --dir <경로>       스캔할 디렉터리 경로 (도움말을 요하지 않으면 필수)\n"
        << "  --out <경로>       저장할 JSON 파일 경로 (기본값: "
        << ast_pulse::DEFAULT_OUTPUT_JSON_PATH << ")\n"
        << "  --impact <이름>    특정 심볼에 영향을 주는 호출 지점을 찾습니다\n"
        << "  --threads <개수>   사용할 작업 스레드 개수 (기본값: "
        << ast_pulse::DEFAULT_THREAD_COUNT << ", 범위: 1 ~ " << kMaxThreadCount << ")\n"
        << "  --help, -h         이 도움말을 보여 주고 종료합니다\n\n"
        << "예시\n"
        << "  ast-pulse-cpp --dir ./src\n"
        << "  ast-pulse-cpp --dir ./src --out graph.json --threads 8\n"
        << "  ast-pulse-cpp --dir ./src --impact build_code_graph\n";
}

// 숫자만 담긴 문자열인지 먼저 확인한 뒤 양수인지 봅니다.
bool parse_thread_count(const std::string& text, std::size_t& result, std::string& error_message) {
    if (text.empty()) {
        error_message = "--threads 옵션에는 숫자를 입력해야 합니다. 예: --threads 4";
        return false;
    }

    for (char character : text) {
        if (character < '0' || character > '9') {
            error_message = "--threads 옵션에는 0 이상의 정수만 사용할 수 있습니다. 입력값: " + text;
            return false;
        }
    }

    unsigned long long converted = 0;
    try {
        converted = std::stoull(text);
    } catch (const std::exception&) {
        error_message = "--threads 옵션 값을 숫자로 바꾸지 못했습니다. 입력값: " + text;
        return false;
    }

    if (converted == 0ULL) {
        error_message = "--threads 옵션은 1 이상의 값이어야 합니다. 예: --threads 4";
        return false;
    }

    if (converted > static_cast<unsigned long long>(kMaxThreadCount)) {
        error_message = "--threads 옵션 값이 너무 큽니다. 1 ~ " + std::to_string(kMaxThreadCount)
                        + " 사이의 값을 입력하세요. 입력값: " + text;
        return false;
    }

    result = static_cast<std::size_t>(converted);
    return true;
}

// 명령행 인자를 하나씩 읽어 CliOptions 에 채웁니다.
bool parse_command_line(int argument_count, char* argument_values[], CliOptions& options,
                        std::string& error_message) {
    for (int index = 1; index < argument_count; ++index) {
        const std::string argument = argument_values[index];

        if (argument == "--help" || argument == "-h") {
            options.show_help = true;
            return true;
        }

        if (argument == "--dir") {
            if (index + 1 >= argument_count) {
                error_message = "--dir 옵션 뒤에 스캔할 디렉터리 경로가 필요합니다. 예: --dir ./src";
                return false;
            }
            options.root_directory = argument_values[++index];
            continue;
        }

        if (argument == "--out") {
            if (index + 1 >= argument_count) {
                error_message = "--out 옵션 뒤에 저장할 JSON 파일 경로가 필요합니다. 예: --out graph.json";
                return false;
            }
            options.output_path = argument_values[++index];
            continue;
        }

        if (argument == "--impact") {
            if (index + 1 >= argument_count) {
                error_message = "--impact 옵션 뒤에 조회할 심볼 이름이 필요합니다. 예: --impact build_code_graph";
                return false;
            }
            options.impact_symbol = argument_values[++index];
            options.has_impact_symbol = true;
            continue;
        }

        if (argument == "--threads") {
            if (index + 1 >= argument_count) {
                error_message = "--threads 옵션 뒤에 사용할 스레드 개수가 필요합니다. 예: --threads 4";
                return false;
            }
            std::size_t parsed_count = 0;
            if (!parse_thread_count(argument_values[++index], parsed_count, error_message)) {
                return false;
            }
            options.thread_count = parsed_count;
            continue;
        }

        error_message = "알 수 없는 옵션입니다: " + argument
                        + "\n사용할 수 있는 옵션은 --dir, --out, --impact, --threads, --help 입니다.";
        return false;
    }

    if (options.root_directory.empty()) {
        error_message = "--dir 옵션이 비어 있습니다. 스캔할 디렉터리 경로를 알려주세요. 예: --dir ./src";
        return false;
    }

    if (options.output_path.empty()) {
        error_message = "--out 옵션에 파일 이름을 비워 둘 수 없습니다. 예: --out graph.json";
        return false;
    }

    if (options.has_impact_symbol) {
        bool only_space = true;
        for (char character : options.impact_symbol) {
            if (character != ' ' && character != '\t') {
                only_space = false;
                break;
            }
        }
        if (options.impact_symbol.empty() || only_space) {
            error_message = "--impact 옵션에는 찾을 심볼 이름을 입력해야 합니다. 예: --impact build_code_graph";
            return false;
        }
    }

    return true;
}

// 흐른 시간을 밀리초 숫자 문자열로 바꿉니다.
template <typename DurationType>
std::string to_millisecond_text(const DurationType& elapsed) {
    const auto milliseconds = std::chrono::duration_cast<std::chrono::milliseconds>(elapsed).count();
    return std::to_string(static_cast<long long>(milliseconds));
}

// 흐른 시간을 마이크로초 숫자 문자열로 바꿉니다.
template <typename DurationType>
std::string to_microsecond_text(const DurationType& elapsed) {
    const auto microseconds = std::chrono::duration_cast<std::chrono::microseconds>(elapsed).count();
    return std::to_string(static_cast<long long>(microseconds));
}

// 디렉터리가 실제로 있고 폴더인지 확인합니다.
bool check_directory(const std::string& path, std::string& error_message) {
    std::error_code error_code;
    const bool exists = std::filesystem::exists(path, error_code);
    if (error_code) {
        error_message = "디렉터리 정보를 읽지 못했습니다: " + path + " (" + error_code.message() + ")";
        return false;
    }
    if (!exists) {
        error_message = "경로가 존재하지 않습니다: " + path + " (경로를 다시 확인해 주세요)";
        return false;
    }

    const bool is_directory = std::filesystem::is_directory(path, error_code);
    if (error_code) {
        error_message = "디렉터리 여부를 확인하지 못했습니다: " + path + " (" + error_code.message() + ")";
        return false;
    }
    if (!is_directory) {
        error_message = "폴더가 아닌 항목입니다: " + path + " (--dir 에는 폴더 경로를 주세요)";
        return false;
    }

    return true;
}

// 영향 범위 조회 결과를 읽기 좋은 형태로 출력합니다.
void print_impact_hits(const std::vector<ast_pulse::ImpactHit>& hits, const std::string& symbol_name) {
    std::cout << "\n[영향 범위 조회] 심볼: " << symbol_name << "\n";

    if (hits.empty()) {
        std::cout << "  '" << symbol_name << "' 을(를) 호출하는 코드를 찾지 못했습니다.\n"
                  << "  심볼 이름의 철자나 스캔 범위를 다시 확인해 보세요.\n";
        return;
    }

    std::cout << "  총 " << hits.size() << "개의 호출 지점을 찾았습니다.\n";
    for (const ast_pulse::ImpactHit& hit : hits) {
        std::cout << "  - " << hit.file_path << ":" << hit.line_number
                  << " (호출자: " << hit.caller_symbol << ", 언어: " << hit.language << ")\n";
    }
}

}  // namespace

int main(int argument_count, char* argument_values[]) {
    // 1. 명령행 인자를 정리하고 검증합니다.
    CliOptions options;
    std::string parse_error;
    if (!parse_command_line(argument_count, argument_values, options, parse_error)) {
        std::cerr << "오류: " << parse_error << "\n";
        std::cerr << "도움말을 보려면 --help 를 입력하세요.\n";
        return 1;
    }

    if (options.show_help) {
        print_usage(std::cout);
        return 0;
    }

    // 2. 스캔 대상 폴더가 제대로 되었는지 확인합니다.
    std::string directory_error;
    if (!check_directory(options.root_directory, directory_error)) {
        std::cerr << "오류: " << directory_error << "\n";
        return 1;
    }

    const auto program_start = std::chrono::steady_clock::now();

    // 3. 소스 파일 목록을 모읍니다.
    const std::vector<std::string> file_paths = ast_pulse::collect_source_files(options.root_directory);
    std::cout << "소스 파일 " << file_paths.size() << "개를 찾았습니다.\n";
    std::cout << "작업 스레드 개수: " << options.thread_count << "\n";

    // 4. 코드 그래프를 만듭니다.
    const auto graph_start = std::chrono::steady_clock::now();
    const ast_pulse::CodeGraph graph = ast_pulse::build_code_graph(file_paths, options.thread_count);
    const auto graph_end = std::chrono::steady_clock::now();

    std::cout << "스캔한 파일 수: " << graph.scanned_file_count << "\n";
    std::cout << "읽기에 실패한 파일 수: " << graph.failed_file_count << "\n";
    std::cout << "심볼 정의 수: " << graph.definitions.size() << "\n";
    std::cout << "호출 참조 수: " << graph.calls.size() << "\n";
    std::cout << "그래프 생성 시간: " << to_millisecond_text(graph_end - graph_start) << " 밀리초\n";

    // 5. 그래프를 JSON 으로 저장합니다.
    const auto export_start = std::chrono::steady_clock::now();
    std::string export_error;
    if (!ast_pulse::export_graph_to_json(graph, options.output_path, export_error)) {
        std::cerr << "오류: JSON 저장에 실패했습니다.\n";
        if (!export_error.empty()) {
            std::cerr << "  상세 내용: " << export_error << "\n";
        }
        std::cerr << "경로나 쓰기 권한을 확인한 뒤 다시 실행해 보세요.\n";
        return 1;
    }
    const auto export_end = std::chrono::steady_clock::now();

    std::cout << "결과 JSON 저장 위치: " << options.output_path << "\n";
    std::cout << "JSON 저장 시간: " << to_millisecond_text(export_end - export_start) << " 밀리초\n";

    // 6. 요청이 있으면 영향 범위를 조회합니다.
    if (options.has_impact_symbol) {
        const auto impact_start = std::chrono::steady_clock::now();
        const std::vector<ast_pulse::ImpactHit> hits =
            ast_pulse::find_impact_references(graph, options.impact_symbol);
        const auto impact_end = std::chrono::steady_clock::now();

        print_impact_hits(hits, options.impact_symbol);
        std::cout << "조회 시간: " << to_microsecond_text(impact_end - impact_start) << " 마이크로초 ("
                  << to_millisecond_text(impact_end - impact_start) << " 밀리초)\n";
    }

    const auto program_end = std::chrono::steady_clock::now();
    std::cout << "\n전체 실행 시간: " << to_millisecond_text(program_end - program_start) << " 밀리초\n";
    return 0;
}
