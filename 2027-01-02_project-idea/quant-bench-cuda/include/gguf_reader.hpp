#pragma once

#include "bench_types.hpp"
#include <string>

namespace quant_bench {

// 로컬 GGUF 바이너리 파일의 헤더를 읽어 모델 정보를 반환한다.
// 파일이 없거나 GGUF 매직 바이트("GGUF")가 아니면 std::runtime_error를 던진다.
GgufModelInfo read_gguf_header(const std::string& file_path);

// 테스트 및 초심자 데모용으로 유효한 최소 GGUF v3 샘플 파일을 생성한다.
void create_sample_gguf_file(
    const std::string& output_path,
    uint64_t tensor_count = 291,
    uint64_t metadata_kv_count = 24);

// 파일명에서 양자화 형식(예: Q4_K_M, Q6_K, Q8_0, AWQ)을 추정한다.
std::string infer_quant_type_from_filename(const std::string& file_path);

}  // namespace quant_bench
