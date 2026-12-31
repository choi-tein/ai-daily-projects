#pragma once

#include <cstdint>
#include <string>

namespace trace_vault {

// 재현 가능한 샘플 LLM 추론 트레이스 JSONL 파일을 생성한다.
// 반환값은 생성된 파일의 바이트 크기다.
uint64_t generate_sample_jsonl(
    const std::string& output_jsonl_path,
    uint64_t row_count,
    uint64_t base_timestamp_ms = 1735600000000ULL);

} // namespace trace_vault
