#pragma once

#include "bench_types.hpp"
#include <string>

namespace quant_bench {

// 전체 컨텍스트 길이(기본 2K, 8K)에 대해 웜업 -> prefill -> decode 벤치마크를 실행한다.
BenchmarkReport run_benchmark_suite(const BenchmarkConfig& config);

// BenchmarkReport를 사람이 읽기 쉬운 JSON 문자열로 직렬화한다.
std::string format_report_as_json(const BenchmarkReport& report);

// JSON 문자열을 지정한 파일 경로에 저장한다.
void save_json_report(const std::string& output_path, const std::string& json_content);

}  // namespace quant_bench
