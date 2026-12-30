#pragma once

#include "graph_types.hpp"

#include <cstddef>
#include <string>
#include <vector>

namespace ast_pulse {

/**
 * 지정한 디렉터리 아래의 지원 소스 파일(C++, Python) 목록을 재귀적으로 수집합니다.
 * 빌드 산출물이나 숨김 디렉터리(.git, build 등)는 자동으로 건너뜁니다.
 */
std::vector<std::string> collect_source_files(const std::string& root_directory);

/**
 * 파일 목록을 지정한 스레드 수로 나누어 병렬 파싱하고 하나의 CodeGraph로 합칩니다.
 */
CodeGraph build_code_graph(
    const std::vector<std::string>& file_paths,
    std::size_t thread_count
);

/**
 * 특정 심볼을 호출(참조)하는 모든 위치 목록을 역방향 인덱스에서 찾습니다.
 */
std::vector<ImpactHit> find_impact_references(
    const CodeGraph& graph,
    const std::string& target_symbol
);

/**
 * 분석한 CodeGraph를 읽기 쉬운 JSON 파일로 저장합니다.
 * 저장에 실패하면 false를 반환하고 error_message에 원인을 채웁니다.
 */
bool export_graph_to_json(
    const CodeGraph& graph,
    const std::string& output_path,
    std::string& error_message
);

} // namespace ast_pulse
