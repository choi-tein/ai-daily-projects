// tests/test_quant_bench.cpp
//
// 양자화 모델 벤치마크 도구의 핵심 기능을 검증하는 독립 실행형 테스트 프로그램입니다.
// 외부 테스트 프레임워크(gtest 등) 없이, 간단한 검증 헬퍼 함수만 사용해 작성했습니다.
//
// 검증 대상 헤더:
//   - include/gguf_reader.hpp      : 파일 이름과 GGUF 헤더 읽기
//   - include/cuda_timer.hpp       : CUDA 이벤트 타이머 (CPU 폴백 포함)
//   - include/nvml_monitor.hpp     : NVML VRAM 모니터링 (시뮬레이션 폴백 포함)
//   - include/benchmark_runner.hpp : 벤치마크 실행과 JSON 보고서 생성
//
// 빌드 예시:
//   g++ -std=c++17 -Wall -Wextra tests/test_quant_bench.cpp -o tests/test_quant_bench

#include <cstddef>
#include <cstdint>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <system_error>
#include <vector>

#include "../include/benchmark_runner.hpp"
#include "../include/cuda_timer.hpp"
#include "../include/gguf_reader.hpp"
#include "../include/nvml_monitor.hpp"

namespace quant_bench {
namespace {

// ---------------------------------------------------------------------------
// 1. 검증(검사) 헬퍼
// ---------------------------------------------------------------------------

// 지금 실행 중인 테스트의 실패 메시지를 모아 두는 포인터입니다.
// 테스트를 시작할 때 주소를 넣고, 끝날 때 nullptr로 되돌립니다.
std::vector<std::string>* g_failure_log = nullptr;

// 이번 실행에서 누적해서 수행한 검사 회수
int g_check_total = 0;

// 실패 메시지를 기록합니다. (기록 대상이 없으면 아무 일도 하지 않습니다)
void log_failure(const std::string& message) {
    if (g_failure_log != nullptr) {
        g_failure_log->push_back(message);
    }
}

// 누적 검사 횟수를 알려 줍니다.
int total_check_count() { return g_check_total; }

// 두 값이 서로 같은지 검사합니다. (정수, 부동소수점, 문자열 두루 사용 가능)
template <typename T>
void check_equal(const T& actual, const T& expected, const std::string& label) {
    ++g_check_total;
    if (!(actual == expected)) {
        std::ostringstream oss;
        oss << label << " : 실제값 " << actual << ", 기대값 " << expected;
        log_failure(oss.str());
    }
}

// 조건이 참인지 검사합니다.
void check_true(bool condition, const std::string& label) {
    ++g_check_total;
    if (!condition) {
        log_failure(label + " : 조건이 참이어야 합니다");
    }
}

// 조건이 거짓인지 검사합니다.
void check_false(bool condition, const std::string& label) {
    ++g_check_total;
    if (condition) {
        log_failure(label + " : 조건이 거짓이어야 합니다");
    }
}

// 실제값이 최소값 이상인지 검사합니다.
void check_at_least(double actual, double minimum, const std::string& label) {
    ++g_check_total;
    if (!(actual >= minimum)) {
        std::ostringstream oss;
        oss << label << " : 실제값 " << actual << ", 최소값 " << minimum;
        log_failure(oss.str());
    }
}

// 실제값이 기준값보다 큰지 검사합니다.
void check_greater(double actual, double base_value, const std::string& label) {
    ++g_check_total;
    if (!(actual > base_value)) {
        std::ostringstream oss;
        oss << label << " : 실제값 " << actual << ", 기준값 " << base_value;
        log_failure(oss.str());
    }
}

// 문자열 안에 원하는 조각이 들어 있는지 검사합니다.
void check_contains(const std::string& text, const std::string& needle, const std::string& label) {
    ++g_check_total;
    if (text.find(needle) == std::string::npos) {
        log_failure(label + " : 다음 문구를 찾지 못했습니다 -> " + needle);
    }
}

// action 실행이 std::runtime_error 를 던지는지 검사합니다.
template <typename Action>
void check_throws_runtime_error(Action action, const std::string& label) {
    ++g_check_total;

    bool threw_runtime_error = false;
    std::string unexpected_note;

    try {
        action();
    } catch (const std::runtime_error&) {
        threw_runtime_error = true;
    } catch (const std::exception& error) {
        unexpected_note = std::string("runtime_error 대신 다른 예외가 발생했습니다: ") + error.what();
    } catch (...) {
        unexpected_note = "runtime_error 대신 알 수 없는 예외가 발생했습니다.";
    }

    if (threw_runtime_error) {
        return;
    }
    if (!unexpected_note.empty()) {
        log_failure(label + " : " + unexpected_note);
        return;
    }
    log_failure(label + " : 예외가 발생하지 않았습니다");
}

// ---------------------------------------------------------------------------
// 2. 임시 파일 helpers
// ---------------------------------------------------------------------------

// 테스트가 끝나면 임시 파일을 자동으로 지워 주는 간단한 정리 도우미입니다.
class TempFileRemover {
 public:
    explicit TempFileRemover(const std::filesystem::path& path) : path_(path) {}

    TempFileRemover(const TempFileRemover&) = delete;
    TempFileRemover& operator=(const TempFileRemover&) = delete;

    ~TempFileRemover() {
        std::error_code ignored_error;
        std::filesystem::remove(path_, ignored_error);
    }

 private:
    std::filesystem::path path_;
};

// 32비트 정수를 리틀 엔디안(작은 바이트부터)으로 만들어 뒤에 붙입니다.
void append_uint32_le(std::vector<std::uint8_t>& bytes, std::uint32_t value) {
    for (int shift = 0; shift < 32; shift += 8) {
        const auto byte = static_cast<std::uint8_t>((value >> shift) & 0xFFU);
        bytes.push_back(byte);
    }
}

// 64비트 정수를 리틀 엔디안으로 만들어 뒤에 붙입니다.
void append_uint64_le(std::vector<std::uint8_t>& bytes, std::uint64_t value) {
    for (int shift = 0; shift < 64; shift += 8) {
        const auto byte = static_cast<std::uint8_t>((value >> shift) & 0xFFULL);
        bytes.push_back(byte);
    }
}

// 실제 모델 파일처럼 읽을 수 있는, 가장 작은 GGUF 헤더를 만듭니다.
// 구성: 매직 "GGUF"(4바이트) + 버전(4바이트) + 텐서 개수(8바이트) + 메타데이터 개수(8바이트)
std::string make_sample_gguf_header(std::uint64_t tensor_count, std::uint64_t metadata_kv_count) {
    std::vector<std::uint8_t> bytes;

    const std::string magic = "GGUF";
    for (const char character : magic) {
        bytes.push_back(static_cast<std::uint8_t>(character));
    }

    append_uint32_le(bytes, std::uint32_t{3});
    append_uint64_le(bytes, tensor_count);
    append_uint64_le(bytes, metadata_kv_count);

    return std::string(reinterpret_cast<const char*>(bytes.data()), bytes.size());
}

// 샘플 GGUF 파일을disk에 기록합니다.
void write_sample_gguf(const std::filesystem::path& path,
                       std::uint64_t tensor_count,
                       std::uint64_t metadata_kv_count) {
    const std::string header = make_sample_gguf_header(tensor_count, metadata_kv_count);

    std::ofstream output(path, std::ios::binary | std::ios::trunc);
    if (!output) {
        throw std::runtime_error("임시 GGUF 파일을 열 수 없습니다: " + path.string());
    }
    output.write(header.data(), static_cast<std::streamsize>(header.size()));
    output.close();
    if (!output) {
        throw std::runtime_error("임시 GGUF 파일 쓰기에 실패했습니다: " + path.string());
    }
}

// ---------------------------------------------------------------------------
// 3. 테스트 cases
// ---------------------------------------------------------------------------

// 테스트 1: 파일 이름에서 양자화 타입을 올바르게 추론하는지 확인합니다.
void test_infer_quant_type() {
    const std::string qwen_quant = infer_quant_type_from_filename("qwen2.5-7b-Q4_K_M.gguf");
    check_equal(qwen_quant, std::string("Q4_K_M"), "Qwen 모델 파일에서 추론한 양자화 타입");

    const std::string llama_quant = infer_quant_type_from_filename("llama-8b-q8_0.gguf");
    check_equal(llama_quant, std::string("Q8_0"), "Llama 모델 파일에서 추론한 양자화 타입");

    const std::string unknown_quant = infer_quant_type_from_filename("unknown_model.gguf");
    check_equal(unknown_quant, std::string("UNKNOWN"), "양자화 정보가 없는 파일에서 추론한 타입");
}

// 테스트 2: 샘플 GGUF 파일을 만들고 헤더를 정상적으로 읽어오는지 확인합니다.
void test_create_and_read_sample_gguf() {
    const std::filesystem::path model_path =
        std::filesystem::temp_directory_path() / "test_model_Q6_K.gguf";
    const TempFileRemover file_cleaner(model_path);

    write_sample_gguf(model_path, std::uint64_t{291}, std::uint64_t{24});

    const GgufModelInfo info = read_gguf_header(model_path.string());

    check_true(info.is_valid_gguf, "GGUF 헤더가 유효하다고 보고해야 합니다");
    check_equal(info.gguf_version, std::uint32_t{3}, "GGUF 버전");
    check_equal(info.tensor_count, std::uint64_t{291}, "텐서 개수");
    check_equal(info.metadata_kv_count, std::uint64_t{24}, "메타데이터 키-값 개수");
    check_equal(info.quant_type, std::string("Q6_K"), "파일 이름에서 추론한 양자화 타입");
    check_at_least(static_cast<double>(info.file_size_bytes), 24.0, "읽어 온 파일 크기");
}

// 테스트 3: 잘못된 GGUF 파일과 없는 파일은 예외를 던지는지 확인합니다.
void test_read_invalid_gguf_throws() {
    const std::filesystem::path bad_path =
        std::filesystem::temp_directory_path() / "test_invalid_model_Q8_0.gguf";
    const TempFileRemover bad_file_cleaner(bad_path);

    {
        std::ofstream output(bad_path, std::ios::binary | std::ios::trunc);
        output.write("BAD!", 4);
    }

    check_throws_runtime_error(
        [&bad_path]() { read_gguf_header(bad_path.string()); },
        "매직 숫자가 잘못된 파일은 예외를 던져야 합니다");

    // 애초에 존재하지 않는 파일 경로 (이전 실행의 잔여물을 정리하고 시작합니다)
    const std::filesystem::path missing_path =
        std::filesystem::temp_directory_path() / "test_missing_model_Q4_0.gguf";
    {
        std::error_code ignored_error;
        std::filesystem::remove(missing_path, ignored_error);
    }

    check_throws_runtime_error(
        [&missing_path]() { read_gguf_header(missing_path.string()); },
        "존재하지 않는 파일은 예외를 던져야 합니다");
}

// 테스트 4: GPU가 없을 때 타이머가 CPU 시계로 safely 동작하는지 확인합니다.
void test_cuda_timer_fallback() {
    CudaEventTimer timer(true);  // CPU 폴백을 강제로 켜서 생성합니다

    timer.start();

    // 짧게 시간을 소모하는 반복문입니다.
    volatile double accumulator = 0.0;
    for (int index = 0; index < 20000; ++index) {
        accumulator += 1.0;
    }

    timer.stop();

    check_false(timer.is_using_cuda_events(), "강제 폴백 모드에서는 CUDA 이벤트를 쓰지 않아야 합니다");
    check_equal(timer.backend_name(), std::string("cpu_steady_clock"), "타이머 백엔드 이름");
    check_at_least(timer.elapsed_milliseconds(), 0.0, "측정된 경과 시간");
}

// 테스트 5: NVML이 없을 때 시뮬레이션 값으로 피크 VRAM을 잘 기록하는지 확인합니다.
void test_nvml_monitor_fallback() {
    NvmlVramMonitor monitor(kDefaultGpuIndex, kDefaultPollIntervalMs, true);

    monitor.start_sampling(1000.0);
    monitor.record_simulated_vram_mb(2500.5);
    monitor.record_simulated_vram_mb(1800.0);
    const double peak_vram_mb = monitor.stop_sampling_and_get_peak_mb();

    check_at_least(peak_vram_mb, 2500.0, "피크 VRAM (기록한 최대값 이상이어야 합니다)");
    check_false(monitor.is_nvml_active(), "강제 폴백 모드에서는 NVML이 동작하지 않아야 합니다");
}

// 테스트 6: 2K / 8K 컨텍스트 벤치마크를 실행하고 JSON 보고서까지 확인합니다.
void test_benchmark_suite_2k_and_8k_json() {
    const std::filesystem::path model_path =
        std::filesystem::temp_directory_path() / "bench_test_Q4_K_M.gguf";
    const std::filesystem::path json_path =
        std::filesystem::temp_directory_path() / "test_bench_report.json";
    const TempFileRemover model_cleaner(model_path);
    const TempFileRemover json_cleaner(json_path);

    write_sample_gguf(model_path, std::uint64_t{291}, std::uint64_t{24});

    BenchmarkConfig config;
    config.model_path = model_path.string();
    config.output_json_path = json_path.string();
    config.context_lengths = {kContextLength2K, kContextLength8K};
    config.warmup_runs = 1;
    config.decode_tokens = 16;
    config.is_simulate_mode = true;

    const BenchmarkReport report = run_benchmark_suite(config);

    check_equal(report.results.size(), std::size_t{2}, "벤치마크 결과 개수");
    if (report.results.size() < 2) {
        // 결과가 부족하면 아래 검사는 진행할 수 없습니다.
        return;
    }

    const ContextBenchResult& small_result = report.results[0];
    const ContextBenchResult& large_result = report.results[1];

    check_equal(small_result.context_length, kContextLength2K, "첫 번째 결과의 컨텍스트 길이");
    check_equal(large_result.context_length, kContextLength8K, "두 번째 결과의 컨텍스트 길이");

    check_greater(small_result.prefill_tokens_per_sec, 0.0, "2K 프롬프트 처리량");
    check_greater(small_result.decode_tokens_per_sec, 0.0, "2K 디코드 처리량");
    check_greater(large_result.prefill_tokens_per_sec, 0.0, "8K 프롬프트 처리량");
    check_greater(large_result.decode_tokens_per_sec, 0.0, "8K 디코드 처리량");

    check_greater(small_result.peak_vram_mb, 0.0, "2K 피크 VRAM");
    check_greater(large_result.peak_vram_mb, 0.0, "8K 피크 VRAM");
    // 8K는 KV 캐시가 훨씬 크므로 2K보다 피크 VRAM이 커야 합니다.
    check_greater(large_result.peak_vram_mb, small_result.peak_vram_mb,
                  "8K 피크 VRAM이 2K 피크 VRAM보다 커야 합니다");

    const std::string json_text = format_report_as_json(report);
    check_contains(json_text, "prefill_tokens_per_sec", "JSON의 프롬프트 처리량 키");
    check_contains(json_text, "decode_tokens_per_sec", "JSON의 디코드 처리량 키");
    check_contains(json_text, "peak_vram_mb", "JSON의 피크 VRAM 키");
    check_contains(json_text, "2048", "JSON에 2K 컨텍스트 길이");
    check_contains(json_text, "8192", "JSON에 8K 컨텍스트 길이");

    save_json_report(json_path.string(), json_text);

    std::error_code ignored_error;
    const bool json_file_exists = std::filesystem::exists(json_path, ignored_error);
    check_true(json_file_exists, "JSON 보고서 파일이 생성되어야 합니다");

    if (json_file_exists) {
        const auto json_file_size = std::filesystem::file_size(json_path, ignored_error);
        check_greater(static_cast<double>(json_file_size), 0.0, "JSON 보고서 파일 크기");
    }
}

// ---------------------------------------------------------------------------
// 4. 테스트 실행기
// ---------------------------------------------------------------------------

// 하나의 테스트를 실행하고 결과를 한국어로 출력합니다. 모두 통과했으면 true 입니다.
bool run_test(const std::string& name, const std::string& description, void (*test_body)()) {
    std::vector<std::string> failures;

    g_failure_log = &failures;
    const int checks_before = g_check_total;

    try {
        test_body();
    } catch (const std::exception& error) {
        failures.push_back(std::string("의도하지 않은 예외가 발생했습니다: ") + error.what());
    } catch (...) {
        failures.push_back("의도하지 않은 알 수 없는 예외가 발생했습니다.");
    }

    g_failure_log = nullptr;

    const int checks_done = g_check_total - checks_before;
    const bool passed = failures.empty();

    if (passed) {
        std::cout << "[통과] " << name << " - " << description
                  << " (검사 " << checks_done << "건)" << std::endl;
    } else {
        std::cout << "[실패] " << name << " - " << description << std::endl;
        for (const std::string& message : failures) {
            std::cout << "       - " << message << std::endl;
        }
    }

    return passed;
}

}  // namespace
}  // namespace quant_bench

int main() {
    std::cout << "==============================================================" << std::endl;
    std::cout << " 양자화 벤치마크 단위 테스트를 시작합니다" << std::endl;
    std::cout << "==============================================================" << std::endl;

    bool all_passed = true;
    int passed_count = 0;

    const bool test1 = quant_bench::run_test(
        "test_infer_quant_type",
        "파일 이름에서 양자화 타입을 올바르게 추론하는지 확인",
        quant_bench::test_infer_quant_type);
    all_passed = all_passed && test1;
    passed_count += test1 ? 1 : 0;

    const bool test2 = quant_bench::run_test(
        "test_create_and_read_sample_gguf",
        "샘플 GGUF 파일을 만들고 헤더를 정상적으로 읽는지 확인",
        quant_bench::test_create_and_read_sample_gguf);
    all_passed = all_passed && test2;
    passed_count += test2 ? 1 : 0;

    const bool test3 = quant_bench::run_test(
        "test_read_invalid_gguf_throws",
        "잘못된 GGUF 파일과 없는 파일에서 예외가 나는지 확인",
        quant_bench::test_read_invalid_gguf_throws);
    all_passed = all_passed && test3;
    passed_count += test3 ? 1 : 0;

    const bool test4 = quant_bench::run_test(
        "test_cuda_timer_fallback",
        "GPU가 없을 때 타이머가 CPU 시계로 동작하는지 확인",
        quant_bench::test_cuda_timer_fallback);
    all_passed = all_passed && test4;
    passed_count += test4 ? 1 : 0;

    const bool test5 = quant_bench::run_test(
        "test_nvml_monitor_fallback",
        "NVML이 없을 때 시뮬레이션 VRAM 기록이 동작하는지 확인",
        quant_bench::test_nvml_monitor_fallback);
    all_passed = all_passed && test5;
    passed_count += test5 ? 1 : 0;

    const bool test6 = quant_bench::run_test(
        "test_benchmark_suite_2k_and_8k_json",
        "2K/8K 벤치마크 실행과 JSON 보고서 생성을 확인",
        quant_bench::test_benchmark_suite_2k_and_8k_json);
    all_passed = all_passed && test6;
    passed_count += test6 ? 1 : 0;

    std::cout << "------------------------------------------------------------" << std::endl;
    std::cout << " 수행한 검사 수: " << quant_bench::total_check_count() << "건" << std::endl;
    std::cout << " 통과한 테스트: " << passed_count << "개 / 전체 6개" << std::endl;

    if (all_passed) {
        std::cout << " 결과: 모든 테스트를 통과했습니다." << std::endl;
        return 0;
    }

    std::cout << " 결과: 실패한 테스트가 있습니다. 위 메시지를 확인해 주세요." << std::endl;
    return 1;
}
