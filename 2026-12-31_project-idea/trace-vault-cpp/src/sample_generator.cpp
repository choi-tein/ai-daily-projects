// trace-vault-cpp/src/sample_generator.cpp
//
// "sample_generator.hpp" 에 선언된 함수를 구현하는 파일입니다.
//
// 이 파일이 하는 일(전체 흐름 요약):
//   1) 출력 파일(JSONL)을 연다.
//   2) 고정 시드를 사용하는 난수 생성기(std::mt19937_64)로 가상의 요청 데이터를 만든다.
//   3) 한 줄씩 문자열로 조립해서 메모리 버퍼에 모은 뒤, 버퍼가 커질 때마다 파일로 내보낸다.
//   4) 파일에 실제로 쓴 바이트 수를 돌려준다.
//
// JSONL 이란? 한 줄에 하나의 JSON 객체를 기록하는 형식입니다.
//   {"timestamp_ms":1,"model":"qwen4-35b-a3b","skill":"code-gen", ...}
// 와 같은 형태로, 파일 끝까지 한 줄씩 이어 붙이면 됩니다.

#include "sample_generator.hpp"

#include <cmath>
#include <cstdint>
#include <fstream>
#include <random>
#include <stdexcept>
#include <string>
#include <string_view>

namespace trace_vault {

// ---------------------------------------------------------------------------
// 파일 안에서만 쓰는(외부에 노출되지 않는) 도우미들을 익명 네임스페이스에 모았습니다.
// 익명 네임스페이스(anonymous namespace) 안의 이름은 이 파일 밖에서 절대 보이지 않습니다.
// ---------------------------------------------------------------------------
namespace {

// 재실행해도 항상 같은 데이터가 나오도록 고정하는 시드 값입니다.
constexpr std::uint64_t kSeed = 20261231ULL;

// 메모리에 모았다가 한 번에 기록할 버퍼의 설정 값입니다.
// 줄마다 바로 바로 파일에 쓰면 시스템 호출이 너무 많이 발생해서 느려집니다.
// 그래서 64KB 단위로 모아서 한 번에 쓰는 방식을 사용합니다.
constexpr std::size_t kReserveSize = 64ULL * 1024ULL;        // 미리 확보할 용량(64KB)
constexpr std::size_t kFlushThreshold = 64ULL * 1024ULL;     // 이 크기를 넘으면 파일로 내보냄

// 사용할 모델 이름 목록
constexpr std::string_view kModels[] = {
    "qwen4-35b-a3b",
    "llama3-70b-q4",
    "deepseek-coder-33b",
    "gemma3-27b",
};
constexpr std::size_t kModelCount = sizeof(kModels) / sizeof(kModels[0]);

// 스킬별 TTFT(Time To First Token, 첫 글자가 나오까지 걸린 시간) 범위입니다.
// 스킬마다 작업 난이도가 다르므로 범위도 다르게 주어서 현실적인 값을 만듭니다.
struct SkillProfile {
    std::string_view name;   // 스킬 이름
    double ttft_min_ms;      // TTFT 최소값(밀리초)
    double ttft_max_ms;      // TTFT 최대값(밀리초)
};

// 주의: 마지막 원소 "rare-audit" 는 아래 설명처럼 특별한 규칙으로만 사용됩니다.
constexpr SkillProfile kSkillProfiles[] = {
    {"code-gen",      80.0,  350.0},
    {"refactor",     120.0,  500.0},
    {"test-writer",   90.0,  400.0},
    {"summarizer",    60.0,  250.0},
    {"sql-analyst",  100.0,  380.0},
    {"rare-audit",   300.0,  900.0},  // 무거운 감사 작업이므로 TTFT 가 가장 길게 설정됨
};
constexpr std::size_t kSkillCount = sizeof(kSkillProfiles) / sizeof(kSkillProfiles[0]);

// "rare-audit" 을 제외한 스킬의 개수입니다.
// 인덱스 0 ~ 4 번까지만 앞에서 사용되고, 인덱스 5 번(rare-audit) 은 파일의 마지막 10% 에서만 나옵니다.
// 이렇게 하면 버loom 필터(bloom filter)나 스킬 컬럼을 조회했을 때
// "이 구간에는 rare-audit 가 아예 없다" 는 것이 눈에 보이는 형태로 드러납니다.
constexpr std::size_t kCommonSkillCount = kSkillCount - 1;

// 부호 없는 정수를 문자열 버퍼 뒤에 붙입니다.
// std::to_string 은 매번 임시 문자열을 만들기 때문에, 백만 줄을 만들 때는 직접 변환하는 편이 빠릅니다.
void append_unsigned(std::string& out, std::uint64_t value) {
    char digits[24];
    char* end = digits + sizeof(digits);
    char* cursor = end;

    do {
        *--cursor = static_cast<char>('0' + (value % 10));  // 일의 자리부터 뒤에서부터 채운다
        value /= 10;
    } while (value != 0);

    out.append(cursor, static_cast<std::size_t>(end - cursor));
}

// 문자열(std::string_view)을 버퍼 뒤에 그대로 붙입니다.
void append_text(std::string& out, std::string_view text) {
    out.append(text.data(), text.size());
}

// 실수(부동소수점)를 소수점 이하 2자리로 반올림해서 붙입니다.
// 예: 123.45678 -> "123.46", 80.0 -> "80.00"
void append_fixed2(std::string& out, double value) {
    if (value < 0.0) {
        out.push_back('-');
        value = -value;
    }

    // 100 을 곱해서 반올림하면 "센tiny 단위" 정수로 바꾸는 것과 같은 효과가 됩니다.
    const std::int64_t scaled = static_cast<std::int64_t>(std::llround(value * 100.0));
    const std::int64_t whole = scaled / 100;   // 정수 부분
    const int fraction = static_cast<int>(scaled % 100);  // 소수 부분(0 ~ 99)

    append_unsigned(out, static_cast<std::uint64_t>(whole));
    out.push_back('.');
    out.push_back(static_cast<char>('0' + (fraction / 10)));  // 소수 첫째 자리
    out.push_back(static_cast<char>('0' + (fraction % 10)));  // 소수 둘째 자리
}

}  // namespace

// ---------------------------------------------------------------------------
// 실제로 요구된 함수
// ---------------------------------------------------------------------------
// output_jsonl_path : 결과 JSONL 파일을 저장할 경로
// row_count         : 만들 줄(요청 레코드)의 개수
// base_timestamp_ms : 첫 줄의 타임스탬프 기준 값(밀리초)
// 반환값            : 파일에 기록한 총 바이트 수
std::uint64_t generate_sample_jsonl(const std::string& output_jsonl_path,
                                    std::uint64_t row_count,
                                    std::uint64_t base_timestamp_ms) {
    // 이진(binary) 모드로 엽니다.
    // 기본 텍스트 모드에서는 Windows 에서 개행 문자가 바꿔치기 될 수 있기 때문에
    // JSONL 을 안전하게 다루려면 이진 모드가 좋습니다.
    std::ofstream file(output_jsonl_path, std::ios::binary | std::ios::trunc);
    if (!file) {
        throw std::runtime_error("샘플 JSONL 파일을 열 수 없습니다: " + output_jsonl_path);
    }

    // 시드를 고정했으므로, 같은 입력이면 항상 완전히 동일한 파일이 나옵니다.
    std::mt19937_64 rng(kSeed);

    // 난수 분포(distribution) 객체는 루프 안에서 매번 만들면 낭비가 큽니다.
    // 한 번 밖에서 만들어 두고 재사용합니다.
    std::uniform_int_distribution<std::uint64_t> model_index_dist(0, kModelCount - 1);
    std::uniform_int_distribution<std::uint64_t> common_skill_dist(0, kCommonSkillCount - 1);
    std::uniform_int_distribution<std::uint64_t> all_skill_dist(0, kSkillCount - 1);
    std::uniform_int_distribution<std::uint64_t> step_ms_dist(10, 40);      // 줄마다 증가하는 시간
    std::uniform_int_distribution<std::uint64_t> prompt_tokens_dist(128, 4096);
    std::uniform_int_distribution<std::uint64_t> completion_tokens_dist(64, 1536);
    std::uniform_real_distribution<double> tps_dist(45.0, 110.0);           // 토큰 생성 속도
    std::uniform_real_distribution<double> ratio_dist(0.0, 1.0);            // 스킬별 TTFT 계산에 사용

    // 줄마다 10 ~ 40ms 씩 증가하므로, 마지막 10% 구간의 시작 인덱스를 미리 계산해 둡니다.
    // (row_count 가 10 미만이면 작은 테스트 파일에서도 rare-audit 이 섞이도록 0 으로 둡니다)
    const std::uint64_t rare_start =
        (row_count >= 10ULL) ? (row_count - (row_count / 10ULL)) : 0ULL;

    std::string buffer;
    buffer.reserve(kReserveSize);

    std::uint64_t total_bytes = 0;          // 파일에 실제로 기록한 바이트 누적값
    std::uint64_t timestamp_ms = base_timestamp_ms;

    for (std::uint64_t row = 0; row < row_count; ++row) {
        // 첫 줄은 기준 값 그대로, 그 이후 줄부터 10 ~ 40ms 씘 앞당겨진 값을 사용합니다.
        if (row > 0) {
            timestamp_ms += step_ms_dist(rng);
        }

        const std::uint64_t model_index = model_index_dist(rng);

        // 마지막 10% 구간에서만 전체 스킬 목록을 사용하고,
        // 그 앞의 90% 구간에서는 "rare-audit" 을 제외한 스킬만 사용합니다.
        const std::uint64_t skill_index =
            (row >= rare_start) ? all_skill_dist(rng) : common_skill_dist(rng);

        const SkillProfile& profile = kSkillProfiles[static_cast<std::size_t>(skill_index)];

        // 0.0 ~ 1.0 사이의 값으로 스킬별 TTFT 범위를 보간합니다.
        const double ttft_ms =
            profile.ttft_min_ms + ratio_dist(rng) * (profile.ttft_max_ms - profile.ttft_min_ms);
        const double tps = tps_dist(rng);

        const std::uint64_t prompt_tokens = prompt_tokens_dist(rng);
        const std::uint64_t completion_tokens = completion_tokens_dist(rng);

        // 한 줄을 조립합니다. 형식은 다음 것과Exactly 일치해야 합니다.
        // {"timestamp_ms":...,"model":"...","skill":"...","ttft_ms":...,"tps":...,
        //  "prompt_tokens":...,"completion_tokens":...}\n
        buffer.append("{\"timestamp_ms\":");
        append_unsigned(buffer, timestamp_ms);
        buffer.append(",\"model\":\"");
        append_text(buffer, kModels[static_cast<std::size_t>(model_index)]);
        buffer.append("\",\"skill\":\"");
        append_text(buffer, profile.name);
        buffer.append("\",\"ttft_ms\":");
        append_fixed2(buffer, ttft_ms);
        buffer.append(",\"tps\":");
        append_fixed2(buffer, tps);
        buffer.append(",\"prompt_tokens\":");
        append_unsigned(buffer, prompt_tokens);
        buffer.append(",\"completion_tokens\":");
        append_unsigned(buffer, completion_tokens);
        buffer.push_back('}');
        buffer.push_back('\n');

        // 버퍼가 정해진 크기 이상 쌓였을 때만 파일로 내보냅니다.
        // 이렇게 하면 파일 쓰기 횟수가 크게 줄어서 백만 줄도 몇 초 안에 생성됩니다.
        if (buffer.size() >= kFlushThreshold) {
            file.write(buffer.data(), static_cast<std::streamsize>(buffer.size()));
            total_bytes += buffer.size();
            if (!file) {
                throw std::runtime_error("샘플 JSONL 파일 기록에 실패했습니다: " + output_jsonl_path);
            }
            buffer.clear();  // 내용은 이미 파일로 보냈으므로 버퍼는 비운다
        }
    }

    // 반복문이 끝난 뒤 남아 있는 마지막 조각도 반드시 기록해야 합니다.
    if (!buffer.empty()) {
        file.write(buffer.data(), static_cast<std::streamsize>(buffer.size()));
        total_bytes += buffer.size();
        if (!file) {
            throw std::runtime_error("샘플 JSONL 파일 기록에 실패했습니다: " + output_jsonl_path);
        }
    }

    // 스트림 안쪽에 남아 있을 수 있는 데이터를 모두 디스크로 밀어냅니다.
    file.flush();
    if (!file) {
        throw std::runtime_error("샘플 JSONL 파일 종료 처리에 실패했습니다: " + output_jsonl_path);
    }

    return total_bytes;
}

} // namespace trace_vault
