#include "gguf_reader.hpp"

#include <algorithm>
#include <array>
#include <cctype>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace quant_bench {

namespace {

// GGUF 파일의 가장 앞에 있는 매직 바이트. 이 4바이트가 아니면 GGUF 파일이 아니다.
constexpr std::array<char, 4> kGgufMagic = {'G', 'G', 'U', 'F'};

// 헤더를 읽기 위해 필요한 최소 크기(바이트).
// 매직(4) + 버전(4) + 텐서 개수(8) + 메타데이터 항목 개수(8) = 24바이트.
constexpr std::uint64_t kGgufHeaderMinSize = 24;

// 우리가 suport하는(지원하는) GGUF 버전 범위. v2와 v3가 현재 표준이다.
constexpr std::uint32_t kSupportedGgufVersionLowest = 2;
constexpr std::uint32_t kSupportedGgufVersionHighest = 3;

// 샘플 파일을 만들 때 사용하는 버전.
constexpr std::uint32_t kSampleGgufVersion = 3;

// 샘플 파일의 헤더 뒤에 채워 넣는 자리 공간 크기.
// 파일이 너무 작으면 도구 테스트가 어색하므로 1KB짜리 0으로 채운 몸통을 붙인다.
constexpr std::uint64_t kSampleBodySize = 1024;

// 파일명에서 양자화 형식을 찾을 때 쓰는 목록.
// 순서가 곧 우선순위다. 먼저 적힌 토큰을 우선으로 인식한다.
const std::vector<std::string>& quant_type_tokens() {
    static const std::vector<std::string> tokens = {
        "Q4_K_M", "Q4_K_S", "Q5_K_M", "Q5_K_S", "Q6_K", "Q8_0",
        "Q3_K_XL", "Q3_K_M", "Q2_K", "IQ4_XS", "AWQ",
        "FP16", "BF16", "F16",
    };
    return tokens;
}

// 영문 문자를 대문자로 바꾼 복사본을 돌려준다.
// toupper는 음수 문자 입력이 위험하므로 unsigned char로 바꿔서 호출한다.
std::string to_uppercase_copy(const std::string& text) {
    std::string upper = text;
    std::transform(upper.begin(), upper.end(), upper.begin(), [](unsigned char ch) {
        return static_cast<char>(std::toupper(ch));
    });
    return upper;
}

// ifstream에서 리틀 엔디안 방식의 32비트 정수 4바이트를 읽어 정수값으로 돌려준다.
std::uint32_t read_u32_le(std::ifstream& file) {
    std::array<std::uint8_t, 4> raw_bytes{};
    file.read(
        reinterpret_cast<char*>(raw_bytes.data()),
        static_cast<std::streamsize>(raw_bytes.size()));
    if (!file) {
        throw std::runtime_error("GGUF 헤더에서 32비트 정수를 다 읽지 못했습니다. 파일이 중간에 잘렸을 수 있습니다.");
    }

    std::uint32_t value = 0;
    for (std::size_t index = 0; index < raw_bytes.size(); ++index) {
        const auto shift = static_cast<unsigned>(8u * index);
        value |= static_cast<std::uint32_t>(raw_bytes[index]) << shift;
    }
    return value;
}

// ifstream에서 리틀 엔디안 방식의 64비트 정수 8바이트를 읽어 정수값으로 돌려준다.
std::uint64_t read_u64_le(std::ifstream& file) {
    std::array<std::uint8_t, 8> raw_bytes{};
    file.read(
        reinterpret_cast<char*>(raw_bytes.data()),
        static_cast<std::streamsize>(raw_bytes.size()));
    if (!file) {
        throw std::runtime_error("GGUF 헤더에서 64비트 정수를 다 읽지 못했습니다. 파일이 중간에 잘렸을 수 있습니다.");
    }

    std::uint64_t value = 0;
    for (std::size_t index = 0; index < raw_bytes.size(); ++index) {
        const auto shift = static_cast<unsigned>(8u * index);
        value |= static_cast<std::uint64_t>(raw_bytes[index]) << shift;
    }
    return value;
}

// 버퍼에 리틀 엔디안 방식의 32비트 정수를 appended(붙여) 넣는다.
void append_u32_le(std::vector<std::uint8_t>& buffer, std::uint32_t value) {
    for (std::size_t index = 0; index < 4; ++index) {
        const auto shift = static_cast<unsigned>(8u * index);
        const auto byte = static_cast<std::uint8_t>((value >> shift) & 0xFFu);
        buffer.push_back(byte);
    }
}

// 버퍼에 리틀 엔디안 방식의 64비트 정수를 붙여 넣는다.
void append_u64_le(std::vector<std::uint8_t>& buffer, std::uint64_t value) {
    for (std::size_t index = 0; index < 8; ++index) {
        const auto shift = static_cast<unsigned>(8u * index);
        const auto byte = static_cast<std::uint8_t>((value >> shift) & 0xFFu);
        buffer.push_back(byte);
    }
}

}  // namespace

std::string infer_quant_type_from_filename(const std::string& file_path) {
    // 경로 전체가 아니라 파일 이름 부분(확장자 제외)만 본다.
    // 그래서 "Q4_K_M" 폴더 안의 다른 이름 파일을 보고 잘못 판단하는 일을 막을 수 있다.
    const std::string file_stem = std::filesystem::path(file_path).stem().string();
    const std::string upper_stem = to_uppercase_copy(file_stem);

    for (const std::string& token : quant_type_tokens()) {
        if (upper_stem.find(token) != std::string::npos) {
            return token;
        }
    }
    return "UNKNOWN";
}

GgufModelInfo read_gguf_header(const std::string& file_path) {
    if (!std::filesystem::exists(file_path)) {
        throw std::runtime_error("GGUF 파일을 찾을 수 없습니다. 경로를 다시 확인해 주세요: " + file_path);
    }

    std::ifstream file(file_path, std::ios::binary);
    if (!file) {
        throw std::runtime_error("GGUF 파일을 열 수 없습니다. 권한이나 파일 상태를 확인해 주세요: " + file_path);
    }

    // 파일 끝으로 옮겨서 전체 크기를 구한 뒤, 다시 맨 앞으로 돌아온다.
    file.seekg(0, std::ios::end);
    const std::intmax_t file_size_signed = file.tellg();
    file.seekg(0, std::ios::beg);
    if (file_size_signed < 0) {
        throw std::runtime_error("GGUF 파일의 크기를 확인할 수 없습니다: " + file_path);
    }
    const std::uint64_t file_size_bytes = static_cast<std::uint64_t>(file_size_signed);

    if (file_size_bytes < kGgufHeaderMinSize) {
        throw std::runtime_error(
            "GGUF 헤더가 너무 짧습니다. 필요한 최소 크기는 " +
            std::to_string(kGgufHeaderMinSize) + "바이트이고, 실제 크기는 " +
            std::to_string(file_size_bytes) + "바이트입니다: " + file_path);
    }

    // 1단계: 매직 바이트 확인.
    std::array<char, 4> magic{};
    file.read(magic.data(), static_cast<std::streamsize>(magic.size()));
    if (!file) {
        throw std::runtime_error("GGUF 매직 바이트를 읽는 중 오류가 발생했습니다: " + file_path);
    }
    if (magic != kGgufMagic) {
        throw std::runtime_error(
            "GGUF 매직 바이트가 일치하지 않습니다. 'GGUF' 대신 다른 값이 들어 있습니다. "
            "GGUF 형식이 아닌 파일일 수 있습니다: " + file_path);
    }

    // 2단계: 버전, 텐서 개수, 메타데이터 항목 개수를 순서대로 읽는다.
    const std::uint32_t gguf_version = read_u32_le(file);
    const std::uint64_t tensor_count = read_u64_le(file);
    const std::uint64_t metadata_kv_count = read_u64_le(file);

    if (gguf_version < kSupportedGgufVersionLowest || gguf_version > kSupportedGgufVersionHighest) {
        throw std::runtime_error(
            "지원하지 않는 GGUF 버전입니다. 버전 " + std::to_string(gguf_version) +
            " 은(는) 읽을 수 없고, " + std::to_string(kSupportedGgufVersionLowest) + " 이상 " +
            std::to_string(kSupportedGgufVersionHighest) + " 이하만 지원합니다: " + file_path);
    }

    GgufModelInfo info{};
    info.file_path = file_path;
    info.model_name = std::filesystem::path(file_path).stem().string();
    info.quant_type = infer_quant_type_from_filename(file_path);
    info.gguf_version = gguf_version;
    info.tensor_count = tensor_count;
    info.metadata_kv_count = metadata_kv_count;
    info.file_size_bytes = file_size_bytes;
    info.is_valid_gguf = true;
    return info;
}

void create_sample_gguf_file(
    const std::string& output_path,
    std::uint64_t tensor_count,
    std::uint64_t metadata_kv_count) {
    const std::filesystem::path destination(output_path);

    // 저장할 폴더가 이미 없으면 만들어 준다. 폴더 이름이 비어 있으면 현재 폴더이므로 생략한다.
    const std::filesystem::path parent_directory = destination.parent_path();
    if (!parent_directory.empty()) {
        std::error_code error;
        std::filesystem::create_directories(parent_directory, error);
        if (error) {
            throw std::runtime_error(
                "샘플 GGUF 파일을 저장할 폴더를 만들 수 없습니다: " +
                parent_directory.string() + " (사유: " + error.message() + ")");
        }
    }

    // 헤더를 바이트 배열로 먼저 조립한 뒤 한 번에 쓴다.
    // 이렇게 하면 쓰기 도중에 크기가 어긋나는 일을 피할 수 있다.
    std::vector<std::uint8_t> header;
    header.reserve(24);
    for (const char magic_byte : kGgufMagic) {
        header.push_back(static_cast<std::uint8_t>(magic_byte));
    }
    append_u32_le(header, kSampleGgufVersion);
    append_u64_le(header, tensor_count);
    append_u64_le(header, metadata_kv_count);

    std::ofstream file(output_path, std::ios::binary | std::ios::trunc);
    if (!file) {
        throw std::runtime_error("샘플 GGUF 파일을 열 수 없습니다. 경로나 권한을 확인해 주세요: " + output_path);
    }

    file.write(
        reinterpret_cast<const char*>(header.data()),
        static_cast<std::streamsize>(header.size()));

    // 실제 텐서 데이터 자리는 대신 0으로 채운 자리 공간을 붙인다.
    const std::vector<std::uint8_t> placeholder_body(
        static_cast<std::size_t>(kSampleBodySize), 0);
    file.write(
        reinterpret_cast<const char*>(placeholder_body.data()),
        static_cast<std::streamsize>(placeholder_body.size()));

    file.flush();
    if (!file) {
        throw std::runtime_error("샘플 GGUF 파일을 쓰는 중 오류가 발생했습니다: " + output_path);
    }
}

}  // namespace quant_bench
