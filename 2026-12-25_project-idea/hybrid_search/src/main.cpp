// hybrid_search/src/main.cpp
// bm25_cli 의 진입점(엔트리 포인트) 파일입니다.
//
// 전체 흐름은 아래 순서로 단순하게 유지합니다.
//   1) 명령행 인자 파싱  (target_directory, --top-k N)
//   2) BM25 색인 생성    (index.index_directory)
//   3) 요약 정보 출력    (stderr 로 출력 -> stdout 은 순수 JSON 만 유지)
//   4) stdin 에서 질의 한 줄씩 읽기
//   5) 검색 결과를 JSON 한 줄로 stdout 에 출력
//
// 주의: stdout 은 "JSON 한 줄 = 결과 한 건" 규칙만 지킵니다.
//       로그, 안내 문구, 프롬프트는 전부 stderr 로 보냅니다.

#include "bm25_index.hpp"

#include <cstddef>
#include <exception>
#include <iostream>
#include <limits>
#include <string>
#include <vector>

namespace {

// ---------------------------------------------------------------------------
// 사용법 안내
// ---------------------------------------------------------------------------
// 왜ostream 을 인자로 받을까요?
//  正常使用(정상 사용) 안내는 stdout 으로, 오류 안내는 stderr 로 보내야 하기 때문입니다.
//   그래서 출력 대상만 바꿔서 이 함수 하나를 재사용할 수 있습니다.
void print_usage(std::ostream& out)
{
    out << "사용법: bm25_cli <target_directory> [--top-k N]\n"
        << "  <target_directory>  색인할 디렉터리 경로 (필수 인자)\n"
        << "  --top-k N           검색 결과 최대 개수 (선택 인자, 기본값 "
        << hybrid_search::kDefaultTopK << ")\n"
        << "예시: bm25_cli ./corpus --top-k 3\n"
        << "종료: stdin 에서 \":quit\" 또는 \":exit\" 한 줄을 입력하면 종료합니다.\n";
}

// ---------------------------------------------------------------------------
// 문자열 양쪽 공백 제거(trim)
// ---------------------------------------------------------------------------
// 사용자가 " Queries  " 처럼 공백을 섞어 입력해도
// BM25 검색어가 깔끔해지도록 정리하는 역할을 합니다.
std::string trim_whitespace(const std::string& text)
{
    static const char* kWhitespace = " \t\n\r\f\v";

    const std::size_t first = text.find_first_not_of(kWhitespace);
    if (first == std::string::npos) {
        // 모든 문자가 공백(또는 빈 문자열)이면 빈 문자열을 돌려줍니다.
        return std::string();
    }

    const std::size_t last = text.find_last_not_of(kWhitespace);
    return text.substr(first, last - first + 1);
}

// ---------------------------------------------------------------------------
// 양의 정수 parsing
// ---------------------------------------------------------------------------
// --top-k 뒤에는 "1 이상인 정수"만 허용합니다.
//   - 빈 문자열       -> 거부
//   - 숫자 이외 문자  -> 거부 ("abc", "3.5", "-1" 등)
//   - 0               -> 거부 (0건 요청은 의미 없음)
//   - 표현 가능한 범위를 넘는 값 -> 오버플로우 방지를 위해 거부
bool parse_positive_integer(const std::string& text, std::size_t& out_value)
{
    if (text.empty()) {
        return false;
    }

    unsigned long long parsed = 0ULL;
    for (char current : text) {
        if (current < '0' || current > '9') {
            // 숫자가 아닌 문자가 하나라도 있으면 양의 정수가 아닙니다.
            return false;
        }

        const unsigned long long digit =
            static_cast<unsigned long long>(static_cast<unsigned char>(current) - static_cast<unsigned char>('0'));

        // 곱셈/덧셈이 unsigned long long 범위를 넘어서면 계산할 수 없습니다.
        const unsigned long long limit = std::numeric_limits<unsigned long long>::max();
        if (parsed > (limit - digit) / 10ULL) {
            return false;
        }

        parsed = parsed * 10ULL + digit;
    }

    if (parsed == 0ULL) {
        // 0 は 허용하지 않음: "0개를 달라"는 요청은 오류로 취급합니다.
        return false;
    }

    if (parsed > std::numeric_limits<std::size_t>::max()) {
        // size_t 로 저장할 수 없는 거대한 값입니다.
        return false;
    }

    out_value = static_cast<std::size_t>(parsed);
    return true;
}

}  // namespace

int main(int argc, char* argv[])
{
    // -----------------------------------------------------------------------
    // 1) 명령행 인자 파싱
    // -----------------------------------------------------------------------
    // argv 는 C 스타일 문자열 배열입니다.
    // argv[0] 은 프로그램 이름이므로 1번 인자부터 사용합니다.
    std::vector<std::string> arguments;
    arguments.reserve(static_cast<std::size_t>(argc > 0 ? argc - 1 : 0));
    for (int i = 1; i < argc; ++i) {
        arguments.emplace_back(argv[i]);
    }

    std::string target_directory;
    std::size_t top_k = hybrid_search::kDefaultTopK;  // 기본값: 5
    bool target_given = false;
    bool top_k_given = false;

    for (std::size_t i = 0; i < arguments.size(); ++i) {
        const std::string& current = arguments[i];

        if (current == "-h" || current == "--help") {
            //-help 는 정상 요청이므로 stdout 으로 안내를 보내고 종료합니다.
            print_usage(std::cout);
            return 0;
        }

        if (current == "--top-k") {
            // 옵션이 한 번 더 오면 어떤 값을 쓸지 애매해지므로 명확히 거부합니다.
            if (top_k_given) {
                std::cerr << "[bm25_cli] 오류: --top-k 옵션이 중복되었습니다.\n"
                          << "원인: --top-k 는 한 번만 지정할 수 있습니다.\n"
                          << "해결: 숫자를 하나로 정해서 \"--top-k N\" 형태로 한 번만 전달하세요.\n";
                return 1;
            }

            // "--top-k" 뒤에는 반드시 숫자가 하나 있어야 합니다.
            if (i + 1 >= arguments.size()) {
                std::cerr << "[bm25_cli] 오류: --top-k 옵션에 값이 없습니다.\n"
                          << "원인: 옵션 이름 뒤에 숫자가 빠졌습니다.\n"
                          << "해결: \"--top-k 10\" 처럼 값(양의 정수)을 함께 전달하세요.\n";
                print_usage(std::cerr);
                return 1;
            }

            std::size_t parsed_top_k = 0;
            if (!parse_positive_integer(arguments[i + 1], parsed_top_k)) {
                std::cerr << "[bm25_cli] 오류: --top-k 값 \"" << arguments[i + 1]
                          << "\" 은 올바른 양의 정수가 아닙니다.\n"
                          << "원인: 숫자 이외의 문자, 0, 음수, 또는 너무 큰 값이 입력되었습니다.\n"
                          << "해결: 1 이상의 정수를 전달하세요. 예) \"--top-k 3\"\n";
                print_usage(std::cerr);
                return 1;
            }

            top_k = parsed_top_k;
            top_k_given = true;
            ++i;  // 방금 소비한 값 인자도 함께 건너뜁니다.
            continue;
        }

        if (target_given) {
            // 위치 인자(디렉터리)는 하나만 의미를 가집니다.
            std::cerr << "[bm25_cli] 오류: 인자가 많습니다. \"" << current << "\" 은 설명할 수 없는 입력입니다.\n"
                      << "원인: 색인 대상 디렉터리는 하나만 지정할 수 있습니다.\n"
                      << "해결: \"bm25_cli <target_directory> [--top-k N]\" 형서에 맞춰 다시 실행하세요.\n";
            print_usage(std::cerr);
            return 1;
        }

        target_directory = current;
        target_given = true;
    }

    if (!target_given) {
        std::cerr << "[bm25_cli] 오류: 색인할 디렉터리 인자가 없습니다.\n"
                  << "원인: 첫 번째 인자(<target_directory>)가 비어 있습니다.\n"
                  << "해결: \"bm25_cli ./corpus\" 처럼 색인할 디렉터리 경로를 전달하세요.\n";
        print_usage(std::cerr);
        return 1;
    }

    // -----------------------------------------------------------------------
    // 2) BM25 색인 생성
    // -----------------------------------------------------------------------
    // 디렉터리가 없거나, 권한이 없거나, 파일 읽기에 실패하면 예외가 발생합니다.
    // 잡아두지 않으면 프로그램이 비정상 종료하므로 try/catch 로 안내 후 종료합니다.
    hybrid_search::Bm25Index index;
    try {
        index.index_directory(target_directory);
    } catch (const std::exception& error) {
        std::cerr << "[bm25_cli] 오류: 색인 실패 - " << error.what() << "\n"
                  << "원인: \"" << target_directory
                  << "\" 경로를 색인하지 못했습니다. (디렉터리 없음, 권한 부족, 읽기 실패 등)\n"
                  << "해결: 경로가 실제로 존재하는지 확인하고, 읽기 권한이 있는지 점검한 뒤 다시 실행하세요.\n";
        return 1;
    }

    // -----------------------------------------------------------------------
    // 3) 요약 정보를 stderr 로 출력
    // -----------------------------------------------------------------------
    // stdout 은 JSON 만 담기 위해 이 정보는 모두 stderr 로 보냅니다.
    std::cerr << "[bm25_cli] Indexed " << index.get_file_count() << " files (" << index.get_document_count()
              << " lines). Ready for queries on stdin." << "\n"
              << "[bm25_cli] top_k = " << top_k << ", 종료: \":quit\" 또는 \":exit\"\n";

    // -----------------------------------------------------------------------
    // 4) stdin 에서 질의를 한 줄씩 읽기
    // -----------------------------------------------------------------------
    std::string raw_line;
    while (true) {
        if (!std::getline(std::cin, raw_line)) {
            // EOF(Ctrl+D) 또는 파이프 끝: 더 이상 읽을 줄이 없습니다.
            break;
        }

        const std::string query_line = trim_whitespace(raw_line);

        if (query_line.empty()) {
            // 빈 줄은 질의가 아니므로 그냥 넘깁니다.
            continue;
        }

        if (query_line == ":quit" || query_line == ":exit") {
            // 사용자가 정한 종료 명령입니다.
            break;
        }

        // ---------------------------------------------------------------------
        // 5) 검색 후 JSON 한 줄 출력
        // ---------------------------------------------------------------------
        // 검색 중 예외가 나면 stderr 로만 알리고 다음 줄을 계속 처리합니다.
        // 그래야 stdout 의 "한 줄 = 한 JSON" 규칙이 깨지지 않습니다.
        try {
            auto response = index.search(query_line, top_k);
            std::cout << hybrid_search::format_search_response_json(response) << std::endl;
        } catch (const std::exception& error) {
            std::cerr << "[bm25_cli] 오류: 질의 처리 실패 - " << error.what() << "\n"
                      << "원인: \"" << query_line << "\" 질의를 처리하지 못했습니다.\n"
                      << "해결: 질의에 사용할 수 없는 문자가 있는지 확인하고 다른 질의로 다시 시도하세요.\n";
        }
    }

    //stdout 버퍼를 확실히 비워 파이프 환경에서도 결과가 바로 보이게 합니다.
    std::cout.flush();
    return 0;
}
