#pragma once

#include <cstdint>
#include <string>
#include <vector>

#include "config.hpp"

namespace media_digest {

// 로컬 MP4 파일의 ISOBMFF 박스(ftyp, moov, mvhd, trak, mdia, mdhd, hdlr)를 파싱해
// 기본 메타데이터와 트랙 정보를 요약합니다.
Mp4Summary inspect_mp4_file(const std::string& mp4_path);

// 테스트 및 오프라인 시연을 위해 최소 규격의 유효한 MP4 파일(ftyp/moov/mvhd/trak/mdat)을 생성합니다.
bool create_synthetic_mp4_file(
    const std::string& output_path,
    double duration_seconds,
    int width,
    int height,
    std::string& error_message
);

// 장면 전환(밝기 변화)이 뚜렷한 합성 RGB24 프레임 목록을 생성합니다.
std::vector<VideoFrame> generate_demo_frames(
    double duration_seconds,
    int fps,
    int width,
    int height
);

// 16kHz 모노 16비트 PCM 합성 오디오(구간별 주파수가 다른 사인파)를 생성합니다.
std::vector<std::int16_t> generate_demo_audio_samples(
    double duration_seconds,
    int sample_rate_hz
);

// 시스템 PATH에 ffmpeg 실행 파일이 있는지 확인합니다.
bool is_ffmpeg_available();

// ffmpeg 파이프로 실제 MP4 파일에서 RGB24 프레임과 16kHz 모노 PCM 오디오를 디코딩합니다.
// ffmpeg가 없거나 디코딩에 실패하면 false를 반환하고 error_message에 원인을 기록합니다.
bool decode_mp4_with_ffmpeg(
    const std::string& mp4_path,
    int target_sample_rate_hz,
    std::vector<VideoFrame>& out_frames,
    std::vector<std::int16_t>& out_audio_samples,
    std::string& error_message
);

}  // namespace media_digest
