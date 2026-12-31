#include "segment_writer.hpp"

#include <chrono>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>

#include "codec.hpp"

namespace trace_vault {

namespace {

// JSON 한 줄에서 특정 문자열 키(예: "model")에 해당하는 값을 찾아 위치를 반환한다.
bool find_json_key_value_start(const std::string& line, const std::string& key, size_t& out_pos) {
    const std::string token = "\"" + key + "\":";
    const size_t key_pos = line.find(token);
    if (key_pos == std::string::npos) {
        return false;
    }

    size_t value_pos = key_pos + token.size();
    while (value_pos < line.size() && (line[value_pos] == ' ' || line[value_pos] == '\t')) {
        ++value_pos;
    }
    if (value_pos >= line.size()) {
        return false;
    }

    out_pos = value_pos;
    return true;
}

bool extract_json_string(const std::string& line, const std::string& key, std::string& out_value) {
    size_t pos = 0;
    if (!find_json_key_value_start(line, key, pos)) {
        return false;
    }
    if (line[pos] != '"') {
        return false;
    }
    const size_t end_quote = line.find('"', pos + 1);
    if (end_quote == std::string::npos) {
        return false;
    }
    out_value = line.substr(pos + 1, end_quote - pos - 1);
    return true;
}

bool extract_json_u64(const std::string& line, const std::string& key, uint64_t& out_value) {
    size_t pos = 0;
    if (!find_json_key_value_start(line, key, pos)) {
        return false;
    }
    const char* start_ptr = line.c_str() + pos;
    char* end_ptr = nullptr;
    const unsigned long long parsed = std::strtoull(start_ptr, &end_ptr, 10);
    if (end_ptr == start_ptr) {
        return false;
    }
    out_value = static_cast<uint64_t>(parsed);
    return true;
}

bool extract_json_double(const std::string& line, const std::string& key, double& out_value) {
    size_t pos = 0;
    if (!find_json_key_value_start(line, key, pos)) {
        return false;
    }
    const char* start_ptr = line.c_str() + pos;
    char* end_ptr = nullptr;
    const double parsed = std::strtod(start_ptr, &end_ptr);
    if (end_ptr == start_ptr) {
        return false;
    }
    out_value = parsed;
    return true;
}

template <typename T>
void write_scalar(std::ofstream& out, T value) {
    out.write(reinterpret_cast<const char*>(&value), sizeof(T));
}

void write_string_dict(std::ofstream& out, const std::vector<std::string>& dict) {
    const uint32_t count = static_cast<uint32_t>(dict.size());
    write_scalar(out, count);
    for (const std::string& entry : dict) {
        const uint32_t len = static_cast<uint32_t>(entry.size());
        write_scalar(out, len);
        out.write(entry.data(), static_cast<std::streamsize>(entry.size()));
    }
}

void write_chunk_meta(std::ofstream& out, const ChunkMeta& meta) {
    write_scalar(out, meta.file_offset);
    write_scalar(out, meta.compressed_size);
    write_scalar(out, meta.raw_size);
}

// 압축된 컬럼 바이트를 파일에 기록하고 파일 오프셋·압축 크기·원본 크기를 돌려준다.
ChunkMeta write_compressed_chunk(std::ofstream& out, const std::vector<uint8_t>& raw_encoded) {
    const std::vector<uint8_t> compressed = compress_block(raw_encoded);
    const uint64_t file_offset = static_cast<uint64_t>(out.tellp());
    if (!compressed.empty()) {
        out.write(reinterpret_cast<const char*>(compressed.data()),
                  static_cast<std::streamsize>(compressed.size()));
    }
    return ChunkMeta{
        file_offset,
        static_cast<uint64_t>(compressed.size()),
        static_cast<uint64_t>(raw_encoded.size()),
    };
}

// 세그먼트 하나에 해당하는 컬럼형 인메모리 버퍼 (SoA: Structure of Arrays)
struct SegmentBuffer {
    std::vector<uint64_t> timestamps;
    std::vector<uint32_t> model_ids;
    std::vector<uint32_t> skill_ids;
    std::vector<int64_t> ttft_x100;
    std::vector<int64_t> tps_x100;
    std::vector<int64_t> prompt_tokens;
    std::vector<int64_t> completion_tokens;

    std::vector<std::string> model_dict;
    std::unordered_map<std::string, uint32_t> model_to_id;
    std::vector<std::string> skill_dict;
    std::unordered_map<std::string, uint32_t> skill_to_id;

    BloomFilter model_bloom{};
    BloomFilter skill_bloom{};
    uint64_t min_timestamp_ms = 0;
    uint64_t max_timestamp_ms = 0;

    uint32_t get_or_add_id(
        const std::string& text,
        std::vector<std::string>& dict,
        std::unordered_map<std::string, uint32_t>& lookup,
        BloomFilter& bloom) {
        const auto found = lookup.find(text);
        if (found != lookup.end()) {
            return found->second;
        }
        const uint32_t next_id = static_cast<uint32_t>(dict.size());
        dict.push_back(text);
        lookup.emplace(text, next_id);
        bloom.insert(text);
        return next_id;
    }

    void append(const TraceEvent& event) {
        if (timestamps.empty()) {
            min_timestamp_ms = event.timestamp_ms;
            max_timestamp_ms = event.timestamp_ms;
        } else {
            if (event.timestamp_ms < min_timestamp_ms) {
                min_timestamp_ms = event.timestamp_ms;
            }
            if (event.timestamp_ms > max_timestamp_ms) {
                max_timestamp_ms = event.timestamp_ms;
            }
        }

        timestamps.push_back(event.timestamp_ms);
        model_ids.push_back(get_or_add_id(event.model_name, model_dict, model_to_id, model_bloom));
        skill_ids.push_back(get_or_add_id(event.skill_name, skill_dict, skill_to_id, skill_bloom));
        // 소수 둘째 자리 고정소수점 정수로 변환해 Delta+ZigZag+Varint 압축 효율을 높인다.
        ttft_x100.push_back(static_cast<int64_t>(std::llround(event.ttft_ms * 100.0)));
        tps_x100.push_back(static_cast<int64_t>(std::llround(event.tps * 100.0)));
        prompt_tokens.push_back(static_cast<int64_t>(event.prompt_tokens));
        completion_tokens.push_back(static_cast<int64_t>(event.completion_tokens));
    }

    void clear() {
        timestamps.clear();
        model_ids.clear();
        skill_ids.clear();
        ttft_x100.clear();
        tps_x100.clear();
        prompt_tokens.clear();
        completion_tokens.clear();
        model_dict.clear();
        model_to_id.clear();
        skill_dict.clear();
        skill_to_id.clear();
        model_bloom = BloomFilter{};
        skill_bloom = BloomFilter{};
        min_timestamp_ms = 0;
        max_timestamp_ms = 0;
    }

    bool empty() const {
        return timestamps.empty();
    }

    size_t size() const {
        return timestamps.size();
    }
};

SegmentMeta flush_segment(std::ofstream& out, SegmentBuffer& buffer) {
    SegmentMeta meta;
    meta.row_count = static_cast<uint64_t>(buffer.size());
    meta.min_timestamp_ms = buffer.min_timestamp_ms;
    meta.max_timestamp_ms = buffer.max_timestamp_ms;
    meta.skill_bloom = buffer.skill_bloom;
    meta.model_bloom = buffer.model_bloom;
    meta.skill_dict = buffer.skill_dict;
    meta.model_dict = buffer.model_dict;

    meta.timestamp_chunk = write_compressed_chunk(out, encode_delta_u64(buffer.timestamps));
    meta.model_id_chunk = write_compressed_chunk(out, encode_varint_u32_vec(buffer.model_ids));
    meta.skill_id_chunk = write_compressed_chunk(out, encode_varint_u32_vec(buffer.skill_ids));
    meta.ttft_chunk = write_compressed_chunk(out, encode_delta_i64(buffer.ttft_x100));
    meta.tps_chunk = write_compressed_chunk(out, encode_delta_i64(buffer.tps_x100));
    meta.prompt_tokens_chunk = write_compressed_chunk(out, encode_delta_i64(buffer.prompt_tokens));
    meta.completion_tokens_chunk = write_compressed_chunk(out, encode_delta_i64(buffer.completion_tokens));

    buffer.clear();
    return meta;
}

} // namespace

// 외부 JSON 라이브러리 없이 트레이스 JSONL 한 줄의 필수 필드를 추출한다.
bool parse_trace_json_line(const std::string& line, TraceEvent& out_event) {
    if (line.empty()) {
        return false;
    }

    uint64_t timestamp_ms = 0;
    uint64_t prompt_tokens = 0;
    uint64_t completion_tokens = 0;
    double ttft_ms = 0.0;
    double tps = 0.0;
    std::string model_name;
    std::string skill_name;

    if (!extract_json_u64(line, "timestamp_ms", timestamp_ms) ||
        !extract_json_string(line, "model", model_name) ||
        !extract_json_string(line, "skill", skill_name) ||
        !extract_json_double(line, "ttft_ms", ttft_ms) ||
        !extract_json_double(line, "tps", tps) ||
        !extract_json_u64(line, "prompt_tokens", prompt_tokens) ||
        !extract_json_u64(line, "completion_tokens", completion_tokens)) {
        return false;
    }

    out_event.timestamp_ms = timestamp_ms;
    out_event.model_name = std::move(model_name);
    out_event.skill_name = std::move(skill_name);
    out_event.ttft_ms = ttft_ms;
    out_event.tps = tps;
    out_event.prompt_tokens = static_cast<uint32_t>(prompt_tokens);
    out_event.completion_tokens = static_cast<uint32_t>(completion_tokens);
    return true;
}

// JSONL 트레이스 로그 파일을 읽어 컬럼형 압축 세그먼트 파일(.tvault)로 저장한다.
IngestReport ingest_jsonl_to_vault(
    const std::string& input_jsonl_path,
    const std::string& output_vault_path,
    uint64_t segment_rows) {
    if (segment_rows == 0) {
        throw std::runtime_error("세그먼트 행 수(segment_rows)는 1 이상이어야 합니다.");
    }

    const auto start_time = std::chrono::steady_clock::now();

    std::ifstream input(input_jsonl_path);
    if (!input.is_open()) {
        throw std::runtime_error("입력 JSONL 파일을 열 수 없습니다: " + input_jsonl_path);
    }

    const uint64_t input_bytes = static_cast<uint64_t>(std::filesystem::file_size(input_jsonl_path));

    std::ofstream output(output_vault_path, std::ios::binary | std::ios::trunc);
    if (!output.is_open()) {
        throw std::runtime_error("출력 세그먼트 파일을 만들 수 없습니다: " + output_vault_path);
    }

    // 파일 헤더 기록: 매직(8) + 버전(4) + 예약(4) = 16바이트
    output.write(kVaultMagic.data(), static_cast<std::streamsize>(kVaultMagic.size()));
    write_scalar<uint32_t>(output, kVaultVersion);
    write_scalar<uint32_t>(output, 0U);

    SegmentBuffer buffer;
    std::vector<SegmentMeta> segment_metas;
    TraceEvent event;
    std::string line;
    uint64_t total_rows = 0;

    while (std::getline(input, line)) {
        if (!parse_trace_json_line(line, event)) {
            continue;
        }
        buffer.append(event);
        ++total_rows;

        if (buffer.size() >= segment_rows) {
            segment_metas.push_back(flush_segment(output, buffer));
        }
    }

    if (!buffer.empty()) {
        segment_metas.push_back(flush_segment(output, buffer));
    }

    if (total_rows == 0) {
        throw std::runtime_error("입력 파일에서 유효한 트레이스 레코드를 찾지 못했습니다.");
    }

    // 인덱스 푸터 기록: 세그먼트 수 + 각 세그먼트 메타데이터
    const uint64_t footer_offset = static_cast<uint64_t>(output.tellp());
    write_scalar<uint64_t>(output, static_cast<uint64_t>(segment_metas.size()));

    for (const SegmentMeta& meta : segment_metas) {
        write_scalar<uint64_t>(output, meta.row_count);
        write_scalar<uint64_t>(output, meta.min_timestamp_ms);
        write_scalar<uint64_t>(output, meta.max_timestamp_ms);
        output.write(reinterpret_cast<const char*>(meta.skill_bloom.bits.data()),
                     static_cast<std::streamsize>(kBloomBytes));
        output.write(reinterpret_cast<const char*>(meta.model_bloom.bits.data()),
                     static_cast<std::streamsize>(kBloomBytes));
        write_string_dict(output, meta.skill_dict);
        write_string_dict(output, meta.model_dict);
        write_chunk_meta(output, meta.timestamp_chunk);
        write_chunk_meta(output, meta.model_id_chunk);
        write_chunk_meta(output, meta.skill_id_chunk);
        write_chunk_meta(output, meta.ttft_chunk);
        write_chunk_meta(output, meta.tps_chunk);
        write_chunk_meta(output, meta.prompt_tokens_chunk);
        write_chunk_meta(output, meta.completion_tokens_chunk);
    }

    // 파일 끝 트레일러 기록: footer_offset(8) + 매직(8) = 16바이트
    write_scalar<uint64_t>(output, footer_offset);
    output.write(kVaultMagic.data(), static_cast<std::streamsize>(kVaultMagic.size()));
    output.flush();

    if (!output.good()) {
        throw std::runtime_error("출력 세그먼트 파일 쓰기 중 오류가 발생했습니다: " + output_vault_path);
    }

    const uint64_t output_bytes = static_cast<uint64_t>(std::filesystem::file_size(output_vault_path));
    const auto end_time = std::chrono::steady_clock::now();
    const double elapsed_ms = std::chrono::duration<double, std::milli>(end_time - start_time).count();

    IngestReport report;
    report.total_rows = total_rows;
    report.segment_count = static_cast<uint64_t>(segment_metas.size());
    report.input_jsonl_bytes = input_bytes;
    report.output_vault_bytes = output_bytes;
    report.elapsed_ms = elapsed_ms;
    report.compression_ratio = (output_bytes > 0)
        ? static_cast<double>(input_bytes) / static_cast<double>(output_bytes)
        : 0.0;
    return report;
}

} // namespace trace_vault
