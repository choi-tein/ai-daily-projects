#pragma once

#include <array>
#include <cstdint>
#include <string>
#include <vector>

namespace trace_vault {

// 파일 포맷 식별용 매직 바이트와 버전
inline constexpr std::array<char, 8> kVaultMagic = {'T', 'R', 'V', 'A', 'U', 'L', 'T', '1'};
inline constexpr uint32_t kVaultVersion = 1;
inline constexpr uint64_t kDefaultSegmentRows = 100000;
inline constexpr size_t kBloomBits = 256;
inline constexpr size_t kBloomBytes = kBloomBits / 8;

// 256비트 경량 블룸 필터: 세그먼트 안에 특정 스킬명/모델명이 있는지 빠르게 사전 판별한다.
struct BloomFilter {
    std::array<uint8_t, kBloomBytes> bits{};

    // FNV-1a 변형 해시 두 개를 사용해 더블 해싱 위치를 계산한다.
    static uint64_t hash_bytes(const std::string& text, uint64_t seed) {
        uint64_t hash_value = 14695981039346656037ULL ^ seed;
        for (unsigned char ch : text) {
            hash_value ^= static_cast<uint64_t>(ch);
            hash_value *= 1099511628211ULL;
        }
        return hash_value;
    }

    void insert(const std::string& text) {
        const uint64_t first_hash = hash_bytes(text, 0x9e3779b97f4a7c15ULL);
        const uint64_t second_hash = hash_bytes(text, 0xc2b2ae3d27d4eb4fULL) | 1ULL;
        for (uint64_t index = 0; index < 3; ++index) {
            const size_t bit_pos = static_cast<size_t>((first_hash + index * second_hash) % kBloomBits);
            bits[bit_pos / 8] |= static_cast<uint8_t>(1U << (bit_pos % 8));
        }
    }

    bool may_contain(const std::string& text) const {
        const uint64_t first_hash = hash_bytes(text, 0x9e3779b97f4a7c15ULL);
        const uint64_t second_hash = hash_bytes(text, 0xc2b2ae3d27d4eb4fULL) | 1ULL;
        for (uint64_t index = 0; index < 3; ++index) {
            const size_t bit_pos = static_cast<size_t>((first_hash + index * second_hash) % kBloomBits);
            if ((bits[bit_pos / 8] & static_cast<uint8_t>(1U << (bit_pos % 8))) == 0) {
                return false;
            }
        }
        return true;
    }
};

// JSONL 한 줄에서 파싱한 단일 LLM 추론 트레이스 레코드
struct TraceEvent {
    uint64_t timestamp_ms = 0;
    std::string model_name;
    std::string skill_name;
    double ttft_ms = 0.0;
    double tps = 0.0;
    uint32_t prompt_tokens = 0;
    uint32_t completion_tokens = 0;
};

// 컬럼 청크 하나가 파일 안에서 어디에 위치하고 얼마나 압축되었는지 설명하는 메타데이터
struct ChunkMeta {
    uint64_t file_offset = 0;
    uint64_t compressed_size = 0;
    uint64_t raw_size = 0;
};

// 세그먼트별 인덱스 정보: 시간 범위 프루닝과 블룸 필터 스킵에 사용된다.
struct SegmentMeta {
    uint64_t row_count = 0;
    uint64_t min_timestamp_ms = 0;
    uint64_t max_timestamp_ms = 0;
    BloomFilter skill_bloom{};
    BloomFilter model_bloom{};
    std::vector<std::string> skill_dict;
    std::vector<std::string> model_dict;
    ChunkMeta timestamp_chunk{};
    ChunkMeta model_id_chunk{};
    ChunkMeta skill_id_chunk{};
    ChunkMeta ttft_chunk{};
    ChunkMeta tps_chunk{};
    ChunkMeta prompt_tokens_chunk{};
    ChunkMeta completion_tokens_chunk{};
};

// 수집(ingest) 결과 요약
struct IngestReport {
    uint64_t total_rows = 0;
    uint64_t segment_count = 0;
    uint64_t input_jsonl_bytes = 0;
    uint64_t output_vault_bytes = 0;
    double elapsed_ms = 0.0;
    double compression_ratio = 0.0;
};

// 조회 필터 조건
struct QueryFilter {
    bool has_start_ms = false;
    uint64_t start_ms = 0;
    bool has_end_ms = false;
    uint64_t end_ms = 0;
    std::string skill_name;
    std::string model_name;
};

// 조회 집계 결과
struct QueryResult {
    uint64_t matched_rows = 0;
    uint64_t total_segments = 0;
    uint64_t scanned_segments = 0;
    uint64_t skipped_by_time = 0;
    uint64_t skipped_by_bloom = 0;
    double ttft_p50_ms = 0.0;
    double ttft_p95_ms = 0.0;
    double ttft_p99_ms = 0.0;
    double avg_tps = 0.0;
    double elapsed_ms = 0.0;
};

} // namespace trace_vault
