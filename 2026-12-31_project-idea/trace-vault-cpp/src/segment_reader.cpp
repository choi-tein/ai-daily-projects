#include "segment_reader.hpp"

#include <algorithm>
#include <chrono>
#include <cstring>
#include <fcntl.h>
#include <stdexcept>
#include <string>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

#include "codec.hpp"

namespace trace_vault {

namespace {

// POSIX mmap 자원을 안전하게 해제하기 위한 간단한 RAII 래퍼
struct MappedFile {
    int fd = -1;
    const uint8_t* data = nullptr;
    size_t size = 0;

    explicit MappedFile(const std::string& path) {
        fd = open(path.c_str(), O_RDONLY);
        if (fd < 0) {
            throw std::runtime_error("세그먼트 파일을 열 수 없습니다: " + path);
        }

        struct stat file_stat {};
        if (fstat(fd, &file_stat) != 0) {
            close(fd);
            fd = -1;
            throw std::runtime_error("세그먼트 파일 크기를 확인할 수 없습니다: " + path);
        }

        size = static_cast<size_t>(file_stat.st_size);
        if (size < 32) {
            close(fd);
            fd = -1;
            throw std::runtime_error("세그먼트 파일이 너무 작거나 손상되었습니다: " + path);
        }

        void* mapped = mmap(nullptr, size, PROT_READ, MAP_PRIVATE, fd, 0);
        if (mapped == MAP_FAILED) {
            close(fd);
            fd = -1;
            throw std::runtime_error("세그먼트 파일 mmap 매핑에 실패했습니다: " + path);
        }
        data = static_cast<const uint8_t*>(mapped);
    }

    ~MappedFile() {
        if (data != nullptr && size > 0) {
            munmap(const_cast<uint8_t*>(data), size);
        }
        if (fd >= 0) {
            close(fd);
        }
    }

    MappedFile(const MappedFile&) = delete;
    MappedFile& operator=(const MappedFile&) = delete;
};

template <typename T>
T read_scalar(const uint8_t* base, size_t total_size, size_t& offset) {
    if (offset + sizeof(T) > total_size) {
        throw std::runtime_error("인덱스 푸터 파싱 실패: 파일 경계를 벗어났습니다.");
    }
    T value{};
    std::memcpy(&value, base + offset, sizeof(T));
    offset += sizeof(T);
    return value;
}

std::vector<std::string> read_string_dict(const uint8_t* base, size_t total_size, size_t& offset) {
    const uint32_t count = read_scalar<uint32_t>(base, total_size, offset);
    std::vector<std::string> dict;
    dict.reserve(count);
    for (uint32_t index = 0; index < count; ++index) {
        const uint32_t len = read_scalar<uint32_t>(base, total_size, offset);
        if (offset + len > total_size) {
            throw std::runtime_error("사전 데이터 파싱 실패: 문자열 길이가 파일 경계를 벗어났습니다.");
        }
        dict.emplace_back(reinterpret_cast<const char*>(base + offset), len);
        offset += len;
    }
    return dict;
}

ChunkMeta read_chunk_meta(const uint8_t* base, size_t total_size, size_t& offset) {
    ChunkMeta meta;
    meta.file_offset = read_scalar<uint64_t>(base, total_size, offset);
    meta.compressed_size = read_scalar<uint64_t>(base, total_size, offset);
    meta.raw_size = read_scalar<uint64_t>(base, total_size, offset);
    return meta;
}

std::vector<uint8_t> read_decompressed_chunk(const MappedFile& file, const ChunkMeta& chunk) {
    if (chunk.file_offset + chunk.compressed_size > file.size) {
        throw std::runtime_error("컬럼 청크 위치가 파일 경계를 벗어났습니다.");
    }
    return decompress_block(
        file.data + chunk.file_offset,
        static_cast<size_t>(chunk.compressed_size),
        static_cast<size_t>(chunk.raw_size));
}

bool find_dict_id(const std::vector<std::string>& dict, const std::string& target, uint32_t& out_id) {
    for (uint32_t index = 0; index < static_cast<uint32_t>(dict.size()); ++index) {
        if (dict[index] == target) {
            out_id = index;
            return true;
        }
    }
    return false;
}

// nth_element를 이용해 전체 정렬(O(N log N)) 대신 평균 O(N)으로 백분위수를 구한다.
double compute_percentile(std::vector<double>& values, double quantile) {
    if (values.empty()) {
        return 0.0;
    }
    const size_t target_index = static_cast<size_t>(
        quantile * static_cast<double>(values.size() - 1));
    std::nth_element(values.begin(), values.begin() + static_cast<ptrdiff_t>(target_index), values.end());
    return values[target_index];
}

} // namespace

// mmap으로 세그먼트 파일을 열어 조건에 맞는 세그먼트와 필요한 컬럼만 선택적으로 집계한다.
QueryResult query_vault(const std::string& vault_path, const QueryFilter& filter) {
    const auto start_time = std::chrono::steady_clock::now();

    MappedFile file(vault_path);

    // 1. 헤더 매직과 버전 검증
    if (std::memcmp(file.data, kVaultMagic.data(), kVaultMagic.size()) != 0) {
        throw std::runtime_error("유효한 trace-vault 파일 헤더 매직이 아닙니다.");
    }
    size_t header_offset = kVaultMagic.size();
    const uint32_t version = read_scalar<uint32_t>(file.data, file.size, header_offset);
    if (version != kVaultVersion) {
        throw std::runtime_error("지원하지 않는 trace-vault 파일 버전입니다.");
    }

    // 2. 파일 끝 트레일러 매직 검증 및 footer_offset 읽기
    const size_t trailer_magic_pos = file.size - kVaultMagic.size();
    if (std::memcmp(file.data + trailer_magic_pos, kVaultMagic.data(), kVaultMagic.size()) != 0) {
        throw std::runtime_error("유효한 trace-vault 파일 트레일러 매직이 아닙니다.");
    }
    size_t trailer_offset_pos = trailer_magic_pos - sizeof(uint64_t);
    const uint64_t footer_offset = read_scalar<uint64_t>(file.data, file.size, trailer_offset_pos);
    if (footer_offset >= trailer_offset_pos) {
        throw std::runtime_error("인덱스 푸터 오프셋이 손상되었습니다.");
    }

    // 3. 인덱스 푸터 파싱
    size_t offset = static_cast<size_t>(footer_offset);
    const uint64_t segment_count = read_scalar<uint64_t>(file.data, file.size, offset);
    std::vector<SegmentMeta> segments;
    segments.reserve(static_cast<size_t>(segment_count));

    for (uint64_t index = 0; index < segment_count; ++index) {
        SegmentMeta meta;
        meta.row_count = read_scalar<uint64_t>(file.data, file.size, offset);
        meta.min_timestamp_ms = read_scalar<uint64_t>(file.data, file.size, offset);
        meta.max_timestamp_ms = read_scalar<uint64_t>(file.data, file.size, offset);

        if (offset + kBloomBytes * 2 > file.size) {
            throw std::runtime_error("블룸 필터 파싱 실패: 파일 경계를 벗어났습니다.");
        }
        std::memcpy(meta.skill_bloom.bits.data(), file.data + offset, kBloomBytes);
        offset += kBloomBytes;
        std::memcpy(meta.model_bloom.bits.data(), file.data + offset, kBloomBytes);
        offset += kBloomBytes;

        meta.skill_dict = read_string_dict(file.data, file.size, offset);
        meta.model_dict = read_string_dict(file.data, file.size, offset);

        meta.timestamp_chunk = read_chunk_meta(file.data, file.size, offset);
        meta.model_id_chunk = read_chunk_meta(file.data, file.size, offset);
        meta.skill_id_chunk = read_chunk_meta(file.data, file.size, offset);
        meta.ttft_chunk = read_chunk_meta(file.data, file.size, offset);
        meta.tps_chunk = read_chunk_meta(file.data, file.size, offset);
        meta.prompt_tokens_chunk = read_chunk_meta(file.data, file.size, offset);
        meta.completion_tokens_chunk = read_chunk_meta(file.data, file.size, offset);

        segments.push_back(std::move(meta));
    }

    QueryResult result;
    result.total_segments = segment_count;

    const bool need_time_col = filter.has_start_ms || filter.has_end_ms;
    const bool need_skill_col = !filter.skill_name.empty();
    const bool need_model_col = !filter.model_name.empty();

    std::vector<double> matched_ttfts;
    double tps_sum = 0.0;

    // 4. 세그먼트 프루닝 후 필요한 컬럼만 선택적으로 해제해 집계
    for (const SegmentMeta& seg : segments) {
        // 시간 범위 밖의 세그먼트는 즉시 건너뛴다.
        if ((filter.has_start_ms && seg.max_timestamp_ms < filter.start_ms) ||
            (filter.has_end_ms && seg.min_timestamp_ms > filter.end_ms)) {
            ++result.skipped_by_time;
            continue;
        }

        // 블룸 필터에 없으면 해당 스킬/모델은 이 세그먼트에 절대 존재하지 않는다.
        if (need_skill_col && !seg.skill_bloom.may_contain(filter.skill_name)) {
            ++result.skipped_by_bloom;
            continue;
        }
        if (need_model_col && !seg.model_bloom.may_contain(filter.model_name)) {
            ++result.skipped_by_bloom;
            continue;
        }

        // 블룸 필터 거짓 양성(False Positive)을 제거하기 위해 사전에서 정확한 ID를 찾는다.
        uint32_t target_skill_id = 0;
        if (need_skill_col && !find_dict_id(seg.skill_dict, filter.skill_name, target_skill_id)) {
            ++result.skipped_by_bloom;
            continue;
        }
        uint32_t target_model_id = 0;
        if (need_model_col && !find_dict_id(seg.model_dict, filter.model_name, target_model_id)) {
            ++result.skipped_by_bloom;
            continue;
        }

        ++result.scanned_segments;

        // 조건 평가 및 집계에 꼭 필요한 컬럼만 압축 해제한다 (토큰 수 컬럼은 읽지 않는다!).
        std::vector<uint64_t> timestamps;
        if (need_time_col) {
            timestamps = decode_delta_u64(read_decompressed_chunk(file, seg.timestamp_chunk), seg.row_count);
        }

        std::vector<uint32_t> skill_ids;
        if (need_skill_col) {
            skill_ids = decode_varint_u32_vec(read_decompressed_chunk(file, seg.skill_id_chunk), seg.row_count);
        }

        std::vector<uint32_t> model_ids;
        if (need_model_col) {
            model_ids = decode_varint_u32_vec(read_decompressed_chunk(file, seg.model_id_chunk), seg.row_count);
        }

        const std::vector<int64_t> ttft_x100 = decode_delta_i64(
            read_decompressed_chunk(file, seg.ttft_chunk), seg.row_count);
        const std::vector<int64_t> tps_x100 = decode_delta_i64(
            read_decompressed_chunk(file, seg.tps_chunk), seg.row_count);

        for (size_t row = 0; row < static_cast<size_t>(seg.row_count); ++row) {
            if (need_skill_col && skill_ids[row] != target_skill_id) {
                continue;
            }
            if (need_model_col && model_ids[row] != target_model_id) {
                continue;
            }
            if (need_time_col) {
                const uint64_t ts = timestamps[row];
                if ((filter.has_start_ms && ts < filter.start_ms) ||
                    (filter.has_end_ms && ts > filter.end_ms)) {
                    continue;
                }
            }

            matched_ttfts.push_back(static_cast<double>(ttft_x100[row]) / 100.0);
            tps_sum += static_cast<double>(tps_x100[row]) / 100.0;
        }
    }

    result.matched_rows = static_cast<uint64_t>(matched_ttfts.size());
    if (!matched_ttfts.empty()) {
        result.avg_tps = tps_sum / static_cast<double>(matched_ttfts.size());
        result.ttft_p50_ms = compute_percentile(matched_ttfts, 0.50);
        result.ttft_p95_ms = compute_percentile(matched_ttfts, 0.95);
        result.ttft_p99_ms = compute_percentile(matched_ttfts, 0.99);
    }

    const auto end_time = std::chrono::steady_clock::now();
    result.elapsed_ms = std::chrono::duration<double, std::milli>(end_time - start_time).count();
    return result;
}

} // namespace trace_vault
