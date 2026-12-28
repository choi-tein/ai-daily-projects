#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace media_digest {

// 기본 설정 상수 (매직 넘버를 코드에 직접 쓰지 않기 위해 분리)
constexpr int DEFAULT_SAMPLE_RATE_HZ = 16000;
constexpr int DEFAULT_AUDIO_CHANNELS = 1;
constexpr double DEFAULT_CHUNK_DURATION_SECONDS = 5.0;
constexpr double DEFAULT_SCENE_DIFF_THRESHOLD = 0.25;
constexpr double DEFAULT_DEMO_DURATION_SECONDS = 6.0;
constexpr int DEFAULT_DEMO_FPS = 2;
constexpr int DEFAULT_DEMO_WIDTH = 160;
constexpr int DEFAULT_DEMO_HEIGHT = 120;

// CLI 실행 설정
struct DigestConfig {
    std::string input_mp4_path;
    std::string output_dir = "output";
    double scene_diff_threshold = DEFAULT_SCENE_DIFF_THRESHOLD;
    double chunk_duration_seconds = DEFAULT_CHUNK_DURATION_SECONDS;
    int target_sample_rate_hz = DEFAULT_SAMPLE_RATE_HZ;
    bool is_demo_mode = false;
};

// 디코딩된 RGB24 프레임 한 장
struct VideoFrame {
    int width = 0;
    int height = 0;
    double timestamp_seconds = 0.0;
    // 픽셀 배열 형태: (height * width * 3), R-G-B 순서
    std::vector<std::uint8_t> rgb_pixels;
};

// 추출된 대표 키프레임 기록
struct KeyframeRecord {
    int index = 0;
    double timestamp_seconds = 0.0;
    double diff_score = 0.0;
    std::string file_name;
};

// 추출된 오디오 WAV 청크 기록
struct AudioChunkRecord {
    int index = 0;
    double start_seconds = 0.0;
    double end_seconds = 0.0;
    int sample_count = 0;
    std::string file_name;
};

// MP4 내부 트랙 요약 정보
struct Mp4TrackInfo {
    std::uint32_t track_id = 0;
    std::string handler_type;  // "vide", "soun" 등
    std::uint32_t timescale = 0;
    std::uint64_t duration_units = 0;
    double duration_seconds = 0.0;
};

// MP4 파일 메타데이터 요약
struct Mp4Summary {
    bool is_valid_mp4 = false;
    std::string major_brand;
    std::uint64_t file_size_bytes = 0;
    std::uint32_t movie_timescale = 0;
    std::uint64_t movie_duration_units = 0;
    double movie_duration_seconds = 0.0;
    std::vector<Mp4TrackInfo> tracks;
    std::string error_message;
};

}  // namespace media_digest
