// =============================================================================
//  trace-vault-cpp  |  src/main.cpp
//
//  트레이스 저장소(Vault) CLI 벤치마크 프로그램의 진입점입니다.
//
//  이 파일은 라이브러리 내부 구현을 알 필요가 없도록,
//    1) generate : 샘플 JSONL 생성
//    2) ingest   : JSONL -> 컬럼나형 압축 Vault 적재
//    3) query    : Vault 질의 (스킬/모델/시간 필터)
//  세 가지 작업만 호출해서 결과를 보기 좋게 출력합니다.
//
//  [ assumed 라이브러리 인터페이스 ]
//  아래 세 함수와 질의 필터 구조체는 각 헤더에 있다고 가정합니다.
//    trace_vault::GenerateStats generate_sample_jsonl(const std::string& path,
//                                                     std::size_t count);
//    trace_vault::IngestStats   ingest_jsonl_to_vault(const std::string& input,
//                                                     const std::string& output,
//                                                     std::size_t segment_rows);
//    trace_vault::QueryStats    query_vault(const std::string& vault_path,
//                                           const trace_vault::QueryFilter& filter);
//
//  실제 이름이나 반환형이 조금 달라도, 아래 "라이브러리 어댑터" 영역의
//  세 함수(call_generate / call_ingest / call_query)만 수정하면
//  인자 파싱, 출력 포맷, 벤치마크 흐름 코드는 그대로 사용할 수 있습니다.
// =============================================================================

#include "types.hpp"
#include "sample_generator.hpp"
#include "segment_writer.hpp"
#include "segment_reader.hpp"

#include <charconv>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <exception>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

namespace {

// -----------------------------------------------------------------------------
// 0. 상수
// -----------------------------------------------------------------------------

// TTFT(Time To First Token) 목표 값. 이 값(ms)을 p95 이하로 달성해야 합니다.
constexpr double kTtftTargetMs = 50.0;

// 벤치마크 시간 창을 계산할 때 쓰는 가정치입니다.
// 생성된 샘플이 0ms 기준이고 행당 1ms 간격으로 타임스탬프를 가진다고 가정합니다.
// (sample_generator.hpp의 생성 규칙이 바뀌면 이 두 값만 고치면 됩니다.)
constexpr std::int64_t kBenchBaseMs = 1735600000000LL;
constexpr std::int64_t kBenchRowIntervalMs = 25LL;

// 벤치마크 시간 창의 길이: 전체 구간의 마지막 30%를 사용합니다.
constexpr int kBenchWindowPercent = 30;

// 시연용 희귀 스킬 이름은 아래처럼 고정합니다.
constexpr std::string_view kBenchRareSkill = "rare-audit";

// -----------------------------------------------------------------------------
// 1. 시간 측정 헬퍼
// -----------------------------------------------------------------------------

using SteadyClock = std::chrono::steady_clock;

// 두 시점 사이의 차이를 밀리초(소수점 포함)로 변환합니다.
double elapsed_millis(const SteadyClock::time_point& begin,
                      const SteadyClock::time_point& end) {
  return std::chrono::duration<double, std::milli>(end - begin).count();
}

// -----------------------------------------------------------------------------
// 2. 파일 크기 / 단위 변환 헬퍼
// -----------------------------------------------------------------------------

std::uintmax_t file_size_bytes(const std::filesystem::path& path) {
  std::error_code ec;
  const auto size = std::filesystem::file_size(path, ec);
  if (ec) {
    return 0;  // 파일이 없거나 읽을 수 없으면 0바이트로 취급합니다.
  }
  return static_cast<std::uintmax_t>(size);
}

double bytes_to_megabytes(std::uintmax_t bytes) {
  return static_cast<double>(bytes) / (1024.0 * 1024.0);
}

// 소수점 자릿수를 지정해 숫자를 문자열로 바꿉니다. (예: 128.43)
std::string format_number(double value, int precision = 2) {
  std::ostringstream oss;
  oss << std::fixed << std::setprecision(precision) << value;
  return oss.str();
}

// 바이트 -> "128.43 MB" 형태의 문자열
std::string format_megabytes(std::uintmax_t bytes) {
  return format_number(bytes_to_megabytes(bytes)) + " MB";
}

// 압축률 문자열 (예: "12.4x")
std::string format_ratio(std::uintmax_t input_bytes, std::uintmax_t output_bytes) {
  if (output_bytes == 0) {
    return "0.0x";  // 0으로 나누는 상황을 막기 위한 방어 코드입니다.
  }
  const double ratio =
      static_cast<double>(input_bytes) / static_cast<double>(output_bytes);
  return format_number(ratio, 1) + "x";
}

// -----------------------------------------------------------------------------
// 3. 콘솔 정렬 헬퍼 (한글은 2칸 폭으로 계산)
// -----------------------------------------------------------------------------

// UTF-8 문자를 하나씩 세어 대략적인 화면 폭을 계산합니다.
// 한글(3바이트 문자)은 콘솔에서 보통 2칸을 차지하므로 2로 계산합니다.
std::size_t display_width(std::string_view text) {
  std::size_t width = 0;
  std::size_t index = 0;
  while (index < text.size()) {
    const unsigned char lead = static_cast<unsigned char>(text[index]);
    std::size_t bytes = 1;
    if ((lead & 0xE0) == 0xC0) {
      bytes = 2;      // 2바이트 문자
    } else if ((lead & 0xF0) == 0xE0) {
      bytes = 3;      // 3바이트 문자 (한글, 한글 자모)
    } else if ((lead & 0xF8) == 0xF0) {
      bytes = 4;      // 4바이트 문자
    }
    width += (bytes == 1) ? 1 : 2;
    index += bytes;
  }
  return width;
}

std::string pad_right(std::string_view text, std::size_t width) {
  std::string result{text};
  const std::size_t padding = (display_width(text) < width) ? width - display_width(text) : 0;
  result.append(padding, ' ');
  return result;
}

std::string pad_left(std::string_view text, std::size_t width) {
  std::string result{text};
  const std::size_t padding = (display_width(text) < width) ? width - display_width(text) : 0;
  result.insert(result.begin(), padding, ' ');
  return result;
}

// "  key                 : value" 한 줄을 출력하는 간단한 헬퍼
void print_stat(std::string_view key, const std::string& value) {
  std::cout << "  " << std::left << std::setw(24) << key << ": " << value << '\n';
}

// 벤치마크 마지막에 찍는 2단 요약 표
void print_bench_table(const std::vector<std::pair<std::string, std::string>>& rows,
                       std::size_t label_width) {
  constexpr std::size_t kValueWidth = 28;
  const std::size_t line_width = label_width + kValueWidth + 3;

  std::cout << '\n';
  std::cout << std::string(line_width, '=') << '\n';
  std::cout << " trace-vault-cpp 마일스톤 벤치마크 요약\n";
  std::cout << std::string(line_width, '=') << '\n';
  std::cout << pad_right("항목", label_width) << " | " << pad_left("값", kValueWidth) << '\n';
  std::cout << std::string(line_width, '-') << '\n';
  for (const auto& [label, value] : rows) {
    std::cout << pad_right(label, label_width) << " | " << pad_left(value, kValueWidth) << '\n';
  }
  std::cout << std::string(line_width, '=') << '\n';
}

// -----------------------------------------------------------------------------
// 4. 라이브러리 어댑터
//    헤더의 실제 이름이 달라도 여기서만 수정하면 나머지 코드는 그대로입니다.
// -----------------------------------------------------------------------------

struct GenerateOutcome {
  std::size_t rows = 0;
};

struct IngestOutcome {
  std::size_t total_rows = 0;
  std::size_t segment_count = 0;
};

struct QueryOutcome {
  std::size_t matched_rows = 0;
  std::size_t scanned_segments = 0;
  std::size_t total_segments = 0;
  std::size_t skipped_by_time = 0;
  std::size_t skipped_by_bloom = 0;
  double ttft_p50_ms = 0.0;
  double ttft_p95_ms = 0.0;
  double ttft_p99_ms = 0.0;
  double avg_tps = 0.0;
  double elapsed_ms = 0.0;
};

GenerateOutcome call_generate(const std::string& jsonl_path, std::size_t count) {
  (void)trace_vault::generate_sample_jsonl(jsonl_path, count);
  return GenerateOutcome{count};
}

IngestOutcome call_ingest(const std::string& input_path,
                          const std::string& output_path,
                          std::size_t segment_rows) {
  const auto stats =
      trace_vault::ingest_jsonl_to_vault(input_path, output_path, segment_rows);
  return IngestOutcome{static_cast<std::size_t>(stats.total_rows),
                       static_cast<std::size_t>(stats.segment_count)};
}

QueryOutcome call_query(const std::string& vault_path,
                        const std::optional<std::string>& skill,
                        const std::optional<std::string>& model,
                        const std::optional<std::int64_t>& start_ms,
                        const std::optional<std::int64_t>& end_ms) {
  // 질의 조건을 라이브러리가 사용하는 필터 구조체에 채웁니다.
  // 값이 없는(필터 없는) 항목은 그냥 두어 "전체 대상" 의미로 처리합니다.
  trace_vault::QueryFilter filter;
  if (skill) filter.skill_name = *skill;
  if (model) filter.model_name = *model;
  if (start_ms) {
    filter.has_start_ms = true;
    filter.start_ms = static_cast<uint64_t>(*start_ms);
  }
  if (end_ms) {
    filter.has_end_ms = true;
    filter.end_ms = static_cast<uint64_t>(*end_ms);
  }

  const auto stats = trace_vault::query_vault(vault_path, filter);

  QueryOutcome out;
  out.matched_rows = static_cast<std::size_t>(stats.matched_rows);
  out.scanned_segments = static_cast<std::size_t>(stats.scanned_segments);
  out.total_segments = static_cast<std::size_t>(stats.total_segments);
  out.skipped_by_time = static_cast<std::size_t>(stats.skipped_by_time);
  out.skipped_by_bloom = static_cast<std::size_t>(stats.skipped_by_bloom);
  out.ttft_p50_ms = stats.ttft_p50_ms;
  out.ttft_p95_ms = stats.ttft_p95_ms;
  out.ttft_p99_ms = stats.ttft_p99_ms;
  out.avg_tps = stats.avg_tps;
  out.elapsed_ms = stats.elapsed_ms;
  return out;
}

// -----------------------------------------------------------------------------
// 5. 명령행 인자 (argv) 파싱
// -----------------------------------------------------------------------------

struct CliArgs {
  std::string output;                            // --output
  std::string input;                             // --input
  std::string vault;                             // --vault
  std::optional<std::string> skill;              // --skill
  std::optional<std::string> model;              // --model
  std::string dir = "/tmp/trace_vault_bench";    // --dir
  std::size_t count = 1000000;                   // --count
  std::size_t segment_rows = 100000;             // --segment-rows
  std::optional<std::int64_t> start_ms;          // --start-ms
  std::optional<std::int64_t> end_ms;            // --end-ms
};

// 문자열을 양의 정수(size_t)로 변환합니다. 실패하면 false + 오류 메시지.
bool parse_size_t(std::string_view text, std::size_t& out, std::string& error) {
  unsigned long long raw = 0;
  const auto result = std::from_chars(text.data(), text.data() + text.size(), raw);
  if (result.ec != std::errc{} || result.ptr != text.data() + text.size()) {
    error = "숫자만 입력할 수 있습니다: " + std::string(text);
    return false;
  }
  out = static_cast<std::size_t>(raw);
  return true;
}

// 문자열을 정수(int64_t)로 변환합니다. 음수도 허용합니다.
bool parse_int64(std::string_view text, std::int64_t& out, std::string& error) {
  long long raw = 0;
  const auto result = std::from_chars(text.data(), text.data() + text.size(), raw);
  if (result.ec != std::errc{} || result.ptr != text.data() + text.size()) {
    error = "숫자만 입력할 수 있습니다: " + std::string(text);
    return false;
  }
  out = static_cast<std::int64_t>(raw);
  return true;
}

// "--flag value" 쌍을 하나씩 훑으면서 CliArgs를 채웁니다.
// argv[0] = 프로그램 이름, argv[1] = 서브커맨드 이므로 index 2부터 읽습니다.
bool parse_options(int argc, char** argv, CliArgs& args, std::string& error) {
  for (int i = 2; i < argc; ++i) {
    const std::string_view flag = argv[i];
    const bool has_value = (i + 1 < argc);
    const std::string_view value = has_value ? std::string_view(argv[i + 1]) : std::string_view{};

    // 값이 필요한 옵션들
    if (flag == "--output" || flag == "--input" || flag == "--vault" ||
        flag == "--skill" || flag == "--model" || flag == "--dir" ||
        flag == "--count" || flag == "--segment-rows" ||
        flag == "--start-ms" || flag == "--end-ms") {
      if (!has_value) {
        error = std::string(flag) + " 옵션에는 값이 필요합니다.";
        return false;
      }
      ++i;  // 다음 인자(옵션 값)까지 함께 소비합니다.
    } else {
      error = "알 수 없는 옵션입니다: " + std::string(flag);
      return false;
    }

    // 문자열 옵션
    if (flag == "--output") {
      args.output = std::string(value);
    } else if (flag == "--input") {
      args.input = std::string(value);
    } else if (flag == "--vault") {
      args.vault = std::string(value);
    } else if (flag == "--skill") {
      args.skill = std::string(value);
    } else if (flag == "--model") {
      args.model = std::string(value);
    } else if (flag == "--dir") {
      args.dir = std::string(value);
    } else if (flag == "--count") {
      std::size_t parsed = 0;
      if (!parse_size_t(value, parsed, error)) return false;
      args.count = parsed;
    } else if (flag == "--segment-rows") {
      std::size_t parsed = 0;
      if (!parse_size_t(value, parsed, error)) return false;
      args.segment_rows = parsed;
    } else if (flag == "--start-ms") {
      std::int64_t parsed = 0;
      if (!parse_int64(value, parsed, error)) return false;
      args.start_ms = parsed;
    } else if (flag == "--end-ms") {
      std::int64_t parsed = 0;
      if (!parse_int64(value, parsed, error)) return false;
      args.end_ms = parsed;
    }
  }
  return true;
}

// -----------------------------------------------------------------------------
// 6. 출력 헬퍼 (공통)
// -----------------------------------------------------------------------------

std::string format_window(const std::optional<std::int64_t>& start_ms,
                          const std::optional<std::int64_t>& end_ms) {
  if (!start_ms && !end_ms) {
    return "(전체 구간)";
  }
  const std::string start_text = start_ms ? std::to_string(*start_ms) : "-무한";
  const std::string end_text = end_ms ? std::to_string(*end_ms) : "+무한";
  return "[" + start_text + " ~ " + end_text + "]";
}

// 질의 결과를 고정 형식으로 출력합니다.
void print_query_result(const QueryOutcome& query) {
  print_stat("matched_rows", std::to_string(query.matched_rows));
  print_stat("scanned_segments",
             std::to_string(query.scanned_segments) + " / " + std::to_string(query.total_segments));
  print_stat("skipped_by_time", std::to_string(query.skipped_by_time));
  print_stat("skipped_by_bloom", std::to_string(query.skipped_by_bloom));
  print_stat("ttft_p50_ms", format_number(query.ttft_p50_ms));
  print_stat("ttft_p95_ms", format_number(query.ttft_p95_ms));
  print_stat("ttft_p99_ms", format_number(query.ttft_p99_ms));
  print_stat("avg_tps", format_number(query.avg_tps));
  print_stat("elapsed_ms", format_number(query.elapsed_ms));

  // 쿼리 응답 속도 목표(50ms 이내 집계) 달성 여부를 함께 알려줍니다.
  const bool target_met = query.elapsed_ms <= kTtftTargetMs;
  print_stat("query_target_50ms",
             std::string(target_met ? "달성" : "미달성") +
                 " (elapsed = " + format_number(query.elapsed_ms) + "ms)");
}

// -----------------------------------------------------------------------------
// 7. 서브커맨드 구현
// -----------------------------------------------------------------------------

// 1) generate --output <path.jsonl> [--count 1000000]
int run_generate(const CliArgs& args) {
  if (args.output.empty()) {
    std::cerr << "오류: generate 명령에는 --output <경로.jsonl> 이 필요합니다.\n";
    return 1;
  }
  if (args.count == 0) {
    std::cerr << "오류: --count 는 1 이상이어야 합니다.\n";
    return 1;
  }

  std::cout << "=== generate : 샘플 JSONL 생성 ===\n";

  const auto begin = SteadyClock::now();
  const GenerateOutcome outcome = call_generate(args.output, args.count);
  const double millis = elapsed_millis(begin, SteadyClock::now());
  const std::uintmax_t bytes = file_size_bytes(args.output);

  print_stat("rows", std::to_string(outcome.rows));
  print_stat("file", args.output);
  print_stat("file_size_mb", format_number(bytes_to_megabytes(bytes)));
  print_stat("elapsed_ms", format_number(millis));

  std::cout << '\n';
  return 0;
}

// 2) ingest --input <path.jsonl> --output <path.tvault> [--segment-rows 100000]
int run_ingest(const CliArgs& args) {
  if (args.input.empty() || args.output.empty()) {
    std::cerr << "오류: ingest 명령에는 --input 과 --output 이 모두 필요합니다.\n";
    return 1;
  }
  if (args.segment_rows == 0) {
    std::cerr << "오류: --segment-rows 는 1 이상이어야 합니다.\n";
    return 1;
  }

  std::error_code ec;
  if (!std::filesystem::exists(args.input, ec)) {
    std::cerr << "오류: 입력 파일을 찾을 수 없습니다: " << args.input << '\n';
    return 1;
  }

  std::cout << "=== ingest : JSONL -> 컬럼나형 압축 Vault 적재 ===\n";

  const auto begin = SteadyClock::now();
  const IngestOutcome outcome = call_ingest(args.input, args.output, args.segment_rows);
  const double millis = elapsed_millis(begin, SteadyClock::now());

  const std::uintmax_t input_bytes = file_size_bytes(args.input);
  const std::uintmax_t output_bytes = file_size_bytes(args.output);
  const double rows_per_second =
      (millis > 0.0) ? static_cast<double>(outcome.total_rows) / (millis / 1000.0) : 0.0;

  print_stat("total_rows", std::to_string(outcome.total_rows));
  print_stat("segment_count", std::to_string(outcome.segment_count));
  print_stat("segment_rows", std::to_string(args.segment_rows));
  print_stat("input_size_mb", format_number(bytes_to_megabytes(input_bytes)));
  print_stat("output_size_mb", format_number(bytes_to_megabytes(output_bytes)));
  print_stat("compression_ratio", format_ratio(input_bytes, output_bytes));
  print_stat("throughput_rows_per_sec", format_number(rows_per_second));
  print_stat("elapsed_ms", format_number(millis));

  std::cout << '\n';
  return 0;
}

// 3) query --vault <path.tvault> [--skill] [--model] [--start-ms] [--end-ms]
int run_query(const CliArgs& args) {
  if (args.vault.empty()) {
    std::cerr << "오류: query 명령에는 --vault <경로.tvault> 이 필요합니다.\n";
    return 1;
  }

  std::cout << "=== query : Vault 질의 ===\n";
  print_stat("vault", args.vault);
  print_stat("skill", args.skill.value_or("(전체)"));
  print_stat("model", args.model.value_or("(전체)"));
  print_stat("time_window_ms", format_window(args.start_ms, args.end_ms));

  const QueryOutcome query = call_query(args.vault, args.skill, args.model,
                                        args.start_ms, args.end_ms);
  print_query_result(query);

  std::cout << '\n';
  return 0;
}

// 4) bench [--count 1000000] [--skill code-gen] [--dir /tmp/trace_vault_bench]
int run_bench(const CliArgs& args) {
  namespace fs = std::filesystem;

  // 벤치마크 작업 디렉터리가 없으면 만들어 줍니다. (이미 있으면 아무 일도 안 함)
  const fs::path directory(args.dir);
  std::error_code ec;
  fs::create_directories(directory, ec);
  if (ec) {
    throw std::runtime_error("벤치마크 디렉터리를 만들 수 없습니다: " + directory.string() +
                             " (" + ec.message() + ")");
  }

  const fs::path jsonl_path = directory / "sample_traces.jsonl";
  const fs::path vault_path = directory / "sample_traces.tvault";

  if (args.count == 0) {
    std::cerr << "오류: --count 는 1 이상이어야 합니다.\n";
    return 1;
  }
  if (args.segment_rows == 0) {
    std::cerr << "오류: --segment-rows 는 1 이상이어야 합니다.\n";
    return 1;
  }

  std::cout << "=== bench : 엔드투엔드 마일스톤 벤치마크 ===\n";
  std::cout << "  작업 디렉터리 : " << directory.string() << '\n';

  // ---- 단계 1 : 샘플 JSONL 생성 -------------------------------------------
  std::cout << "\n[단계 1/4] 샘플 JSONL 생성\n";
  const auto generate_begin = SteadyClock::now();
  const GenerateOutcome generate = call_generate(jsonl_path.string(), args.count);
  const double generate_ms = elapsed_millis(generate_begin, SteadyClock::now());
  const std::uintmax_t jsonl_bytes = file_size_bytes(jsonl_path);

  print_stat("rows", std::to_string(generate.rows));
  print_stat("file_size_mb", format_number(bytes_to_megabytes(jsonl_bytes)));
  print_stat("elapsed_ms", format_number(generate_ms));

  // ---- 단계 2 : 압축 컬럼나형 Vault 적재 ----------------------------------
  std::cout << "\n[단계 2/4] 컬럼나형 압축 Vault 적재\n";
  const auto ingest_begin = SteadyClock::now();
  const IngestOutcome ingest =
      call_ingest(jsonl_path.string(), vault_path.string(), args.segment_rows);
  const double ingest_ms = elapsed_millis(ingest_begin, SteadyClock::now());
  const std::uintmax_t vault_bytes = file_size_bytes(vault_path);
  const double ingest_rows_per_second =
      (ingest_ms > 0.0) ? static_cast<double>(ingest.total_rows) / (ingest_ms / 1000.0) : 0.0;

  print_stat("total_rows", std::to_string(ingest.total_rows));
  print_stat("segment_count", std::to_string(ingest.segment_count));
  print_stat("output_size_mb", format_number(bytes_to_megabytes(vault_bytes)));
  print_stat("compression_ratio", format_ratio(jsonl_bytes, vault_bytes));
  print_stat("throughput_rows_per_sec", format_number(ingest_rows_per_second));
  print_stat("elapsed_ms", format_number(ingest_ms));

  // ---- 단계 3 : 시간 창 + 스킬 필터 질의 ----------------------------------
  // "마지막 30%" 구간을 계산합니다. (앞의 가정치 kBenchBaseMs/kBenchRowIntervalMs 사용)
  const std::string bench_skill = args.skill.value_or("code-gen");
  const std::int64_t total_span_ms =
      static_cast<std::int64_t>(args.count) * kBenchRowIntervalMs;
  const std::int64_t window_end_ms = kBenchBaseMs + total_span_ms;
  const std::int64_t window_start_ms =
      kBenchBaseMs + (total_span_ms * (100 - kBenchWindowPercent)) / 100;

  std::cout << "\n[단계 3/4] 시간 창 질의 (마지막 " << kBenchWindowPercent
            << "%, skill=" << bench_skill << ")\n";
  print_stat("time_window_ms",
             "[" + std::to_string(window_start_ms) + " ~ " + std::to_string(window_end_ms) + "]");

  const QueryOutcome window_query =
      call_query(vault_path.string(), bench_skill, args.model,
                 window_start_ms, window_end_ms);
  print_query_result(window_query);

  // ---- 단계 4 : 희귀 스킬 질의 (블룸 필터 스킵 시연) ----------------------
  // 실제로는 거의 없는 스킬이므로, 블룸 필터 덕분에 세그먼트를 거의 다 스킵합니다.
  std::cout << "\n[단계 4/4] 희귀 스킬 질의 (" << kBenchRareSkill
            << ") : 블룸 필터 세그먼트 스킵 시연\n";

  const QueryOutcome rare_query =
      call_query(vault_path.string(), std::string(kBenchRareSkill),
                 std::nullopt, std::nullopt, std::nullopt);
  print_query_result(rare_query);

  // ---- 마지막 요약 표 ------------------------------------------------------
  const std::vector<std::pair<std::string, std::string>> summary = {
      {"생성 행 수", std::to_string(generate.rows)},
      {"JSONL 파일 크기", format_megabytes(jsonl_bytes)},
      {"생성 소요 시간", format_number(generate_ms) + " ms"},
      {"적재 행 수", std::to_string(ingest.total_rows)},
      {"세그먼트 수", std::to_string(ingest.segment_count)},
      {"Vault 파일 크기", format_megabytes(vault_bytes)},
      {"압축률", format_ratio(jsonl_bytes, vault_bytes)},
      {"적재 소요 시간", format_number(ingest_ms) + " ms"},
      {"적재 처리량", format_number(ingest_rows_per_second) + " rows/sec"},
      {"쿼리 스킬 / 모델", bench_skill + " / " + args.model.value_or("(전체)")},
      {"쿼리 시간 창(ms)", std::to_string(window_start_ms) + " ~ " + std::to_string(window_end_ms)},
      {"매칭 행 수", std::to_string(window_query.matched_rows)},
      {"스캔 세그먼트", std::to_string(window_query.scanned_segments) + " / " +
                             std::to_string(window_query.total_segments)},
      {"시간 스킵 세그먼트", std::to_string(window_query.skipped_by_time)},
      {"블룸 스킵 세그먼트", std::to_string(window_query.skipped_by_bloom)},
      {"TTFT p50 (ms)", format_number(window_query.ttft_p50_ms)},
      {"TTFT p95 (ms)", format_number(window_query.ttft_p95_ms)},
      {"TTFT p99 (ms)", format_number(window_query.ttft_p99_ms)},
      {"평균 TPS", format_number(window_query.avg_tps)},
      {"쿼리 소요 시간(ms)", format_number(window_query.elapsed_ms)},
      {"50ms TTFT 목표",
       window_query.ttft_p95_ms <= kTtftTargetMs ? "달성" : "미달성"},
      {"rare-audit 매칭 행", std::to_string(rare_query.matched_rows)},
      {"rare-audit 블룸 스킵", std::to_string(rare_query.skipped_by_bloom)},
      {"rare-audit 소요 시간(ms)", format_number(rare_query.elapsed_ms)},
  };
  print_bench_table(summary, 26);

  return 0;
}

// -----------------------------------------------------------------------------
// 8. 사용법 출력
// -----------------------------------------------------------------------------

void print_usage() {
  std::cout << R"(
trace-vault-cpp - 트레이스 저장소(Vault) CLI 벤치마크

사용법:
  trace-vault generate --output <경로.jsonl> [--count 1000000]
  trace-vault ingest   --input  <경로.jsonl> --output <경로.tvault> [--segment-rows 100000]
  trace-vault query    --vault  <경로.tvault> [--skill <이름>] [--model <이름>]
                       [--start-ms <ms>] [--end-ms <ms>]
  trace-vault bench    [--count 1000000] [--skill code-gen] [--dir /tmp/trace_vault_bench]

옵션 설명:
  --output        생성하거나 저장할 파일 경로
  --input         읽을 입력 JSONL 경로
  --vault         읽을 .tvault 경로
  --count         생성할 샘플 행 수 (기본값 1000000)
  --segment-rows  세그먼트 하나에 담을 행 수 (기본값 100000)
  --skill         스킬 필터 (예: code-gen)
  --model         모델 필터
  --start-ms      조회 시작 시각(ms)
  --end-ms        조회 종료 시각(ms)
  --dir           벤치마크 작업 디렉터리 (기본값 /tmp/trace_vault_bench)

실행 예시:
  ./trace_vault generate --output /tmp/traces.jsonl --count 100000
  ./trace_vault ingest   --input  /tmp/traces.jsonl --output /tmp/traces.tvault
  ./trace_vault query    --vault  /tmp/traces.tvault --skill code-gen --start-ms 70000
  ./trace_vault bench    --count 1000000 --skill code-gen

도움말:
  ./trace_vault --help
)";
}

// -----------------------------------------------------------------------------
// 9. 명령 분배
// -----------------------------------------------------------------------------

int dispatch(int argc, char** argv) {
  if (argc < 2) {
    std::cerr << "오류: 서브커맨드가 없습니다.\n\n";
    print_usage();
    return 1;
  }

  const std::string command = argv[1];

  if (command == "-h" || command == "--help" || command == "help") {
    print_usage();
    return 0;
  }

  CliArgs args;
  std::string error;
  if (!parse_options(argc, argv, args, error)) {
    std::cerr << "오류: " << error << "\n\n";
    print_usage();
    return 1;
  }

  if (command == "generate") return run_generate(args);
  if (command == "ingest")   return run_ingest(args);
  if (command == "query")    return run_query(args);
  if (command == "bench")    return run_bench(args);

  std::cerr << "오류: 알 수 없는 서브커맨드입니다: " << command << "\n\n";
  print_usage();
  return 1;
}

}  // namespace

// -----------------------------------------------------------------------------
// 10. 프로그램 진입점
//     예상치 못한 예외(파일 권한, 디스크 문제 등)는 여기서 한 번에 잡습니다.
// -----------------------------------------------------------------------------

int main(int argc, char** argv) {
  try {
    return dispatch(argc, argv);
  } catch (const std::exception& ex) {
    std::cerr << "[오류] 프로그램 실행 중 문제가 발생했습니다: " << ex.what() << '\n';
    return 1;
  } catch (...) {
    std::cerr << "[오류] 알 수 없는 예외가 발생했습니다.\n";
    return 1;
  }
}
