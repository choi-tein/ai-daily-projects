#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <string>
#include <vector>

#include "codec.hpp"
#include "sample_generator.hpp"
#include "segment_reader.hpp"
#include "segment_writer.hpp"
#include "types.hpp"

namespace {

int g_failed_checks = 0;

void check(bool condition, const std::string& label) {
    if (!condition) {
        std::cerr << "[실패] " << label << "\n";
        ++g_failed_checks;
    }
}

void check_near(double actual, double expected, double tolerance, const std::string& label) {
    if (std::fabs(actual - expected) > tolerance) {
        std::cerr << "[실패] " << label << " (실제=" << actual << ", 기대=" << expected << ")\n";
        ++g_failed_checks;
    }
}

void test_zigzag_and_varint_roundtrip() {
    const std::vector<int64_t> values = {
        0,
        1,
        -1,
        123456,
        -987654,
        std::numeric_limits<int64_t>::max(),
        std::numeric_limits<int64_t>::min(),
    };

    for (int64_t value : values) {
        const uint64_t zigzag = trace_vault::zigzag_encode_i64(value);
        std::vector<uint8_t> bytes;
        trace_vault::append_varint_u64(bytes, zigzag);

        size_t offset = 0;
        const uint64_t decoded_zigzag = trace_vault::read_varint_u64(bytes.data(), bytes.size(), offset);
        const int64_t decoded = trace_vault::zigzag_decode_i64(decoded_zigzag);

        check(offset == bytes.size(), "Varint 바이트 전체 소비 확인");
        check(decoded == value, "ZigZag + Varint 왕복 값 일치");
    }

    std::cout << "[통과] test_zigzag_and_varint_roundtrip\n";
}

void test_delta_and_zlib_roundtrip() {
    const std::vector<uint64_t> timestamps = {
        1735600000000ULL,
        1735600000015ULL,
        1735600000040ULL,
        1735600000050ULL,
        1735600000100ULL,
    };
    const std::vector<uint8_t> raw_ts = trace_vault::encode_delta_u64(timestamps);
    const std::vector<uint8_t> packed_ts = trace_vault::compress_block(raw_ts);
    const std::vector<uint8_t> unpacked_ts =
        trace_vault::decompress_block(packed_ts.data(), packed_ts.size(), raw_ts.size());
    const std::vector<uint64_t> decoded_ts =
        trace_vault::decode_delta_u64(unpacked_ts, timestamps.size());
    check(decoded_ts == timestamps, "타임스탬프 Delta + zlib 왕복 일치");

    const std::vector<int64_t> metrics = {12050, 11800, 15025, 9000, 20480};
    const std::vector<uint8_t> raw_metrics = trace_vault::encode_delta_i64(metrics);
    const std::vector<uint8_t> packed_metrics = trace_vault::compress_block(raw_metrics);
    const std::vector<uint8_t> unpacked_metrics =
        trace_vault::decompress_block(packed_metrics.data(), packed_metrics.size(), raw_metrics.size());
    const std::vector<int64_t> decoded_metrics =
        trace_vault::decode_delta_i64(unpacked_metrics, metrics.size());
    check(decoded_metrics == metrics, "정수 지표 Delta + zlib 왕복 일치");

    std::cout << "[통과] test_delta_and_zlib_roundtrip\n";
}

void test_bloom_filter() {
    trace_vault::BloomFilter filter;
    const std::vector<std::string> inserted = {"code-gen", "refactor", "test-writer", "rare-audit"};
    for (const std::string& item : inserted) {
        filter.insert(item);
    }
    for (const std::string& item : inserted) {
        check(filter.may_contain(item), "삽입한 스킬명은 항상 블룸 필터에서 발견되어야 함");
    }
    check(!filter.may_contain("unknown-skill-xyz"), "삽입하지 않은 스킬명은 블룸 필터에서 제외되어야 함");

    std::cout << "[통과] test_bloom_filter\n";
}

void test_parse_json_line() {
    const std::string valid_line =
        "{\"timestamp_ms\":1735600000123,\"model\":\"qwen4-35b\",\"skill\":\"code-gen\","
        "\"ttft_ms\":142.5,\"tps\":78.3,\"prompt_tokens\":512,\"completion_tokens\":256}";

    trace_vault::TraceEvent event;
    const bool is_valid = trace_vault::parse_trace_json_line(valid_line, event);
    check(is_valid, "정상 JSONL 라인 파싱 성공");
    check(event.timestamp_ms == 1735600000123ULL, "timestamp_ms 일치");
    check(event.model_name == "qwen4-35b", "model 일치");
    check(event.skill_name == "code-gen", "skill 일치");
    check_near(event.ttft_ms, 142.5, 0.001, "ttft_ms 일치");
    check_near(event.tps, 78.3, 0.001, "tps 일치");
    check(event.prompt_tokens == 512U, "prompt_tokens 일치");
    check(event.completion_tokens == 256U, "completion_tokens 일치");

    check(!trace_vault::parse_trace_json_line("", event), "빈 줄은 파싱 실패해야 함");
    check(!trace_vault::parse_trace_json_line("{\"model\":\"only\"}", event), "필드 누락 줄은 파싱 실패해야 함");

    std::cout << "[통과] test_parse_json_line\n";
}

void test_end_to_end_ingest_and_query() {
    const std::filesystem::path temp_dir = std::filesystem::temp_directory_path() / "trace_vault_unit_e2e";
    std::filesystem::create_directories(temp_dir);
    const std::filesystem::path jsonl_path = temp_dir / "tiny.jsonl";
    const std::filesystem::path vault_path = temp_dir / "tiny.tvault";

    {
        std::ofstream out(jsonl_path);
        // 세그먼트 1 (ts 1000..1050): skill=alpha만 존재
        for (int i = 0; i < 6; ++i) {
            out << "{\"timestamp_ms\":" << (1000 + i * 10)
                << ",\"model\":\"m1\",\"skill\":\"alpha\",\"ttft_ms\":" << (200 + i * 10)
                << ",\"tps\":50.0,\"prompt_tokens\":100,\"completion_tokens\":50}\n";
        }
        // 세그먼트 2 (ts 2000..2050): skill=beta만 존재
        const std::vector<double> beta_ttfts = {10.0, 20.0, 30.0, 40.0, 50.0, 100.0};
        for (size_t i = 0; i < beta_ttfts.size(); ++i) {
            out << "{\"timestamp_ms\":" << (2000 + i * 10)
                << ",\"model\":\"m2\",\"skill\":\"beta\",\"ttft_ms\":" << beta_ttfts[i]
                << ",\"tps\":80.0,\"prompt_tokens\":200,\"completion_tokens\":100}\n";
        }
    }

    const trace_vault::IngestReport report =
        trace_vault::ingest_jsonl_to_vault(jsonl_path.string(), vault_path.string(), 6);
    check(report.total_rows == 12, "총 행 수 12건 일치");
    check(report.segment_count == 2, "세그먼트 수 2개 일치");

    trace_vault::QueryFilter skill_filter;
    skill_filter.skill_name = "beta";
    const trace_vault::QueryResult beta_result =
        trace_vault::query_vault(vault_path.string(), skill_filter);
    check(beta_result.skipped_by_bloom == 1, "블룸 필터로 세그먼트 1개 스킵");
    check(beta_result.scanned_segments == 1, "세그먼트 1개만 스캔");
    check(beta_result.matched_rows == 6, "beta 매칭 건수 6건");
    check_near(beta_result.ttft_p50_ms, 30.0, 0.01, "beta p50 TTFT 확인");
    check_near(beta_result.ttft_p95_ms, 50.0, 0.01, "beta p95 TTFT 확인");
    check_near(beta_result.avg_tps, 80.0, 0.01, "beta 평균 TPS 확인");

    trace_vault::QueryFilter time_filter;
    time_filter.has_start_ms = true;
    time_filter.start_ms = 1900;
    time_filter.has_end_ms = true;
    time_filter.end_ms = 2100;
    const trace_vault::QueryResult time_result =
        trace_vault::query_vault(vault_path.string(), time_filter);
    check(time_result.skipped_by_time == 1, "시간 범위 필터로 세그먼트 1개 스킵");
    check(time_result.scanned_segments == 1, "시간 범위 필터 스캔 세그먼트 1개");
    check(time_result.matched_rows == 6, "시간 범위 필터 매칭 6건");

    std::filesystem::remove_all(temp_dir);
    std::cout << "[통과] test_end_to_end_ingest_and_query\n";
}

void test_sample_generator_small() {
    const std::filesystem::path temp_dir = std::filesystem::temp_directory_path() / "trace_vault_unit_gen";
    std::filesystem::create_directories(temp_dir);
    const std::filesystem::path jsonl_path = temp_dir / "sample.jsonl";
    const std::filesystem::path vault_path = temp_dir / "sample.tvault";

    const uint64_t written_bytes = trace_vault::generate_sample_jsonl(jsonl_path.string(), 500);
    check(written_bytes > 0, "샘플 JSONL 생성 바이트 수 > 0");

    const trace_vault::IngestReport report =
        trace_vault::ingest_jsonl_to_vault(jsonl_path.string(), vault_path.string(), 100);
    check(report.total_rows == 500, "샘플 적재 행 수 500건");

    trace_vault::QueryFilter filter;
    filter.skill_name = "rare-audit";
    const trace_vault::QueryResult result = trace_vault::query_vault(vault_path.string(), filter);
    check(result.matched_rows > 0, "희소 스킬 rare-audit 1건 이상 검색됨");
    check(result.skipped_by_bloom > 0, "희소 스킬 검색 시 블룸 필터 스킵 발생");
    check(result.elapsed_ms < 50.0, "소규모 조회 50ms 이내 완료");

    std::filesystem::remove_all(temp_dir);
    std::cout << "[통과] test_sample_generator_small\n";
}

} // namespace

int main() {
    test_zigzag_and_varint_roundtrip();
    test_delta_and_zlib_roundtrip();
    test_bloom_filter();
    test_parse_json_line();
    test_end_to_end_ingest_and_query();
    test_sample_generator_small();

    if (g_failed_checks != 0) {
        std::cerr << "총 " << g_failed_checks << "개의 검증이 실패했습니다.\n";
        return 1;
    }

    std::cout << "모든 trace-vault-cpp 유닛 테스트가 통과했습니다.\n";
    return 0;
}
