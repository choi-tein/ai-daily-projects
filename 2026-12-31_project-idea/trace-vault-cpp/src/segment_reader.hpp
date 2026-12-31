#pragma once

#include <string>

#include "types.hpp"

namespace trace_vault {

// mmap 기반 읽기 엔진으로 세그먼트 파일을 조회해 p50/p95/p99 TTFT와 평균 TPS를 집계한다.
QueryResult query_vault(const std::string& vault_path, const QueryFilter& filter);

} // namespace trace_vault
