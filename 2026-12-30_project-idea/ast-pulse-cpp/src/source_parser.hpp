#pragma once

#include "graph_types.hpp"

#include <string>

namespace ast_pulse {

/**
 * 파일 확장자를 보고 지원하는 언어("cpp" 또는 "python")를 판별합니다.
 * 지원하지 않는 확장자이면 빈 문자열을 반환합니다.
 */
std::string detect_language(const std::string& file_path);

/**
 * 단일 C++ 또는 Python 소스 파일을 읽어 함수/클래스 정의와 호출 관계를 추출합니다.
 * 주석과 문자열 리터럴 내부의 텍스트는 오탐을 줄이기 위해 건너뜁니다.
 */
FileParseResult parse_source_file(const std::string& file_path);

} // namespace ast_pulse
