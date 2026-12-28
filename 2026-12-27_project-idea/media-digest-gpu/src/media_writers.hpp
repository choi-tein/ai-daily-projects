#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "config.hpp"

namespace media_digest {

// RGB24 프레임을 PNG 파일로 저장합니다. (zlib deflate 압축 사용)
// 성공 시 true, 실패 시 false를 반환하며 error_message에 원인을 기록합니다.
bool write_png_file(
    const std::string& output_path,
    const VideoFrame& frame,
    std::string& error_message
);

// 16비트 모노 PCM 오디오 샘플을 RIFF/WAVE 파일로 저장합니다.
bool write_wav_file(
    const std::string& output_path,
    const std::vector<std::int16_t>& samples,
    int sample_rate_hz,
    std::string& error_message
);

// 전체 오디오 샘플을 지정한 초 단위(chunk_duration_seconds) WAV 청크들로 분할 저장합니다.
bool write_wav_chunks(
    const std::string& output_dir,
    const std::vector<std::int16_t>& all_samples,
    int sample_rate_hz,
    double chunk_duration_seconds,
    std::vector<AudioChunkRecord>& out_records,
    std::string& error_message
);

// 추출된 키프레임 목록, 오디오 청크 목록, MP4 요약 정보를 manifest.json으로 저장합니다.
bool write_manifest_json(
    const std::string& output_path,
    const DigestConfig& config,
    const Mp4Summary& mp4_summary,
    const std::string& decoder_backend,
    const std::vector<KeyframeRecord>& keyframes,
    const std::vector<AudioChunkRecord>& audio_chunks,
    std::string& error_message
);

}  // namespace media_digest
