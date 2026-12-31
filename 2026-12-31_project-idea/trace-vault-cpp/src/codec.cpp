#include "codec.hpp"

#include <stdexcept>
#include <string>

#include <zlib.h>

namespace trace_vault {

namespace {

constexpr uint64_t kLowBitMask = 0x1ULL;
constexpr uint64_t kSevenBitMask = 0x7FULL;
constexpr uint8_t kContinuationBit = 0x80U;
constexpr unsigned kMaxVarintShift = 70U;
// 실시간 수집 속도와 압축률의 균형을 위해 zlib 빠른 압축 레벨(1)을 사용한다.
constexpr int kDefaultZlibLevel = 1;

} // namespace

// 부호 있는 64비트 정수를 절대값 크기에 비례하는 작은 부호 없는 정수로 바꾼다.
uint64_t zigzag_encode_i64(int64_t value) {
    return (static_cast<uint64_t>(value) << 1) ^ static_cast<uint64_t>(value >> 63);
}

// ZigZag로 인코딩된 값을 원래의 부호 있는 64비트 정수로 되돌린다.
int64_t zigzag_decode_i64(uint64_t encoded) {
    const uint64_t sign_mask = 0ULL - (encoded & kLowBitMask);
    return static_cast<int64_t>((encoded >> 1) ^ sign_mask);
}

// LEB128 가변 길이 정수(Varint)로 1~10바이트에 나누어 기록한다.
void append_varint_u64(std::vector<uint8_t>& output, uint64_t value) {
    while (value >= kContinuationBit) {
        output.push_back(static_cast<uint8_t>((value & kSevenBitMask) | kContinuationBit));
        value >>= 7;
    }
    output.push_back(static_cast<uint8_t>(value));
}

// 버퍼의 offset 위치에서 LEB128 Varint 하나를 읽고 offset을 다음 위치로 이동시킨다.
uint64_t read_varint_u64(const uint8_t* data, size_t size, size_t& offset) {
    uint64_t result = 0;
    unsigned shift = 0;

    while (true) {
        if (offset >= size) {
            throw std::runtime_error("Varint 디코딩 실패: 입력 데이터가 중간에 잘렸습니다.");
        }
        if (shift >= kMaxVarintShift) {
            throw std::runtime_error("Varint 디코딩 실패: 64비트 범위를 초과하는 손상된 데이터입니다.");
        }

        const uint8_t byte_value = data[offset++];
        result |= static_cast<uint64_t>(byte_value & kSevenBitMask) << shift;

        if ((byte_value & kContinuationBit) == 0) {
            return result;
        }
        shift += 7;
    }
}

// 타임스탬프 배열을 이전 값과의 차이(Delta) + ZigZag + Varint로 압축 인코딩한다.
std::vector<uint8_t> encode_delta_u64(const std::vector<uint64_t>& values) {
    std::vector<uint8_t> encoded;
    encoded.reserve(values.size() * 2);

    uint64_t previous = 0;
    for (uint64_t current : values) {
        const int64_t delta = static_cast<int64_t>(current - previous);
        append_varint_u64(encoded, zigzag_encode_i64(delta));
        previous = current;
    }
    return encoded;
}

std::vector<uint64_t> decode_delta_u64(const std::vector<uint8_t>& encoded, uint64_t row_count) {
    std::vector<uint64_t> values;
    values.reserve(static_cast<size_t>(row_count));

    size_t offset = 0;
    uint64_t previous = 0;
    for (uint64_t index = 0; index < row_count; ++index) {
        const uint64_t zigzag = read_varint_u64(encoded.data(), encoded.size(), offset);
        const int64_t delta = zigzag_decode_i64(zigzag);
        const uint64_t current = previous + static_cast<uint64_t>(delta);
        values.push_back(current);
        previous = current;
    }
    return values;
}

// 정수 지표 배열(TTFT*100, TPS*100, 토큰 수 등)을 Delta + ZigZag + Varint로 인코딩한다.
std::vector<uint8_t> encode_delta_i64(const std::vector<int64_t>& values) {
    std::vector<uint8_t> encoded;
    encoded.reserve(values.size() * 2);

    int64_t previous = 0;
    for (int64_t current : values) {
        const int64_t delta = static_cast<int64_t>(
            static_cast<uint64_t>(current) - static_cast<uint64_t>(previous));
        append_varint_u64(encoded, zigzag_encode_i64(delta));
        previous = current;
    }
    return encoded;
}

std::vector<int64_t> decode_delta_i64(const std::vector<uint8_t>& encoded, uint64_t row_count) {
    std::vector<int64_t> values;
    values.reserve(static_cast<size_t>(row_count));

    size_t offset = 0;
    int64_t previous = 0;
    for (uint64_t index = 0; index < row_count; ++index) {
        const uint64_t zigzag = read_varint_u64(encoded.data(), encoded.size(), offset);
        const int64_t delta = zigzag_decode_i64(zigzag);
        const int64_t current = static_cast<int64_t>(
            static_cast<uint64_t>(previous) + static_cast<uint64_t>(delta));
        values.push_back(current);
        previous = current;
    }
    return values;
}

// 사전 ID(모델명/스킬명 인덱스)처럼 작은 양수 배열을 Varint로 인코딩한다.
std::vector<uint8_t> encode_varint_u32_vec(const std::vector<uint32_t>& values) {
    std::vector<uint8_t> encoded;
    encoded.reserve(values.size());
    for (uint32_t value : values) {
        append_varint_u64(encoded, static_cast<uint64_t>(value));
    }
    return encoded;
}

std::vector<uint32_t> decode_varint_u32_vec(const std::vector<uint8_t>& encoded, uint64_t row_count) {
    std::vector<uint32_t> values;
    values.reserve(static_cast<size_t>(row_count));

    size_t offset = 0;
    for (uint64_t index = 0; index < row_count; ++index) {
        values.push_back(static_cast<uint32_t>(
            read_varint_u64(encoded.data(), encoded.size(), offset)));
    }
    return values;
}

// zlib 블록 압축 (추후 Zstd/LZ4로 교체하기 쉽도록 단일 함수로 분리).
std::vector<uint8_t> compress_block(const std::vector<uint8_t>& raw_data) {
    if (raw_data.empty()) {
        return {};
    }

    uLongf compressed_capacity = compressBound(static_cast<uLong>(raw_data.size()));
    std::vector<uint8_t> compressed(static_cast<size_t>(compressed_capacity));

    const int status = compress2(
        compressed.data(),
        &compressed_capacity,
        raw_data.data(),
        static_cast<uLong>(raw_data.size()),
        kDefaultZlibLevel);

    if (status != Z_OK) {
        throw std::runtime_error(
            "zlib 블록 압축 실패 (오류 코드: " + std::to_string(status) + ")");
    }

    compressed.resize(static_cast<size_t>(compressed_capacity));
    return compressed;
}

// zlib 블록 해제 및 기대 원본 크기 검증.
std::vector<uint8_t> decompress_block(
    const uint8_t* compressed_data,
    size_t compressed_size,
    size_t expected_raw_size) {
    if (expected_raw_size == 0) {
        return {};
    }

    std::vector<uint8_t> raw_data(expected_raw_size);
    uLongf actual_size = static_cast<uLongf>(expected_raw_size);

    const int status = uncompress(
        raw_data.data(),
        &actual_size,
        compressed_data,
        static_cast<uLong>(compressed_size));

    if (status != Z_OK) {
        throw std::runtime_error(
            "zlib 블록 해제 실패 (오류 코드: " + std::to_string(status) + ")");
    }
    if (static_cast<size_t>(actual_size) != expected_raw_size) {
        throw std::runtime_error(
            "zlib 블록 해제 후 크기가 메타데이터와 일치하지 않습니다.");
    }

    return raw_data;
}

} // namespace trace_vault
