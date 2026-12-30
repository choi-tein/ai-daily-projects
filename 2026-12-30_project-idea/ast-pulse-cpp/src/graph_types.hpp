#pragma once

#include <cstddef>
#include <string>
#include <unordered_map>
#include <vector>

namespace ast_pulse {

// 기본 설정 상수 (매직 넘버를 피하고 의미를 분명히 합니다.)
constexpr std::size_t DEFAULT_THREAD_COUNT = 4;
constexpr const char* DEFAULT_OUTPUT_JSON_PATH = "code_graph.json";

// 소스 파일에서 추출한 함수 또는 클래스 정의 정보
struct SymbolDefinition {
    std::string symbol_name;   // 정의된 함수/클래스 이름
    std::string symbol_kind;   // "function", "class", "struct"
    std::string language;      // "cpp" 또는 "python"
    std::string file_path;     // 파일 경로
    std::size_t line_number;   // 1부터 시작하는 줄 번호
};

// 소스 파일에서 추출한 함수 호출(참조) 정보
struct CallReference {
    std::string caller_symbol; // 호출을 감싸는 함수/클래스 이름 (없으면 "<global>")
    std::string callee_symbol; // 호출된 대상 심볼 이름
    std::string language;      // "cpp" 또는 "python"
    std::string file_path;     // 파일 경로
    std::size_t line_number;   // 1부터 시작하는 줄 번호
};

// 단일 파일 파싱 결과
struct FileParseResult {
    std::string file_path;
    std::string language;
    std::vector<SymbolDefinition> definitions;
    std::vector<CallReference> calls;
    bool has_error = false;
    std::string error_message;
};

// --impact <symbol> 질의 결과 한 건
struct ImpactHit {
    std::string symbol_name;
    std::string caller_symbol;
    std::string file_path;
    std::size_t line_number;
    std::string language;
};

// 전체 저장소에서 모은 심볼·호출 그래프
struct CodeGraph {
    std::vector<SymbolDefinition> definitions;
    std::vector<CallReference> calls;
    // 역방향 조회를 빠르게 하기 위한 인덱스: 대상 심볼 -> 참조 목록
    std::unordered_map<std::string, std::vector<ImpactHit>> reverse_index;
    std::size_t scanned_file_count = 0;
    std::size_t failed_file_count = 0;
};

} // namespace ast_pulse
