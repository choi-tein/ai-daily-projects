#pragma once

#include <cstdint>
#include <string>

#include "types.hpp"

namespace trace_vault {

// JSONL 한 줄을 파싱해 TraceEvent로 채운다.
// 빈 줄이거나 필수 필드가 누락된 경우 false를 반환한다.
bool parse_trace_json_line(const std::string& line, TraceEvent& out_event);

// JSONL 트레이스 로그 파일을 컬럼형 압축 세그먼트 파일(.tvault)로 변환한다.
IngestReport ingest_jsonl_to_vault(
    const std::string& input_jsonl_path,
    const std::string& output_vault_path,
    uint64_t segment_rows = kDefaultSegmentRows);

} // namespace trace_vault
