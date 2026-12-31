#pragma once

#include <cstdint>
#include <vector>

namespace trace_vault {

// 부호 있는 정수를 작은 양수로 매핑하는 ZigZag 인코딩/디코딩
uint64_t zigzag_encode_i64(int64_t value);
int64_t zigzag_decode_i64(uint64_t encoded);

// 가변 길이 정수(Varint) 인코딩/디코딩
void append_varint_u64(std::vector<uint8_t>& output, uint64_t value);
uint64_t read_varint_u64(const uint8_t* data, size_t size, size_t& offset);

// 타임스탬프 등 단조 증가에 가까운 값에 유리한 Delta + ZigZag + Varint 인코딩/디코딩
std::vector<uint8_t> encode_delta_u64(const std::vector<uint64_t>& values);
std::vector<uint64_t> decode_delta_u64(const std::vector<uint8_t>& encoded, uint64_t row_count);

// 정수 지표(TTFT*100, TPS*100, 토큰 수 등)용 Delta + ZigZag + Varint 인코딩/디코딩
std::vector<uint8_t> encode_delta_i64(const std::vector<int64_t>& values);
std::vector<int64_t> decode_delta_i64(const std::vector<uint8_t>& encoded, uint64_t row_count);

// 사전 ID(모델/스킬)용 Varint 인코딩/디코딩
std::vector<uint8_t> encode_varint_u32_vec(const std::vector<uint32_t>& values);
std::vector<uint32_t> decode_varint_u32_vec(const std::vector<uint8_t>& encoded, uint64_t row_count);

// 블록 압축 인터페이스 (현재 zlib 사용, 추후 Zstd/LZ4로 교체 가능)
std::vector<uint8_t> compress_block(const std::vector<uint8_t>& raw_data);
std::vector<uint8_t> decompress_block(const uint8_t* compressed_data, size_t compressed_size, size_t expected_raw_size);

} // namespace trace_vault
