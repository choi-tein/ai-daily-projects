#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "config.hpp"
#include "media_writers.hpp"
#include "mp4_parser.hpp"
#include "scene_detector.hpp"

namespace {

using namespace media_digest;

// 명령줄 사용법을 초심자 눈높이의 한국어로 안내합니다.
void print_usage(const char* program_name) {
    std::cout
        << "사용법: " << program_name << " [옵션]\n"
        << "\n"
        << "로컬 MP4 파일에서 16kHz 모노 WAV 오디오 청크와 장면 변화 키프레임 PNG,\n"
        << "타임스탬프 목록(manifest.json)을 추출하는 최소 전처리기입니다.\n"
        << "\n"
        << "옵션:\n"
        << "  --input <path>    입력 MP4 파일 경로\n"
        << "  --output <dir>    출력 디렉터리 경로 (기본값: output)\n"
        << "  --threshold <v>   장면 변화 히스토그램 차이 임계치 (기본값: "
        << DEFAULT_SCENE_DIFF_THRESHOLD << ")\n"
        << "  --chunk-sec <v>   오디오 WAV 청크 길이(초) (기본값: "
        << DEFAULT_CHUNK_DURATION_SECONDS << ")\n"
        << "  --sample-rate <n> 출력 WAV 샘플레이트(Hz, 기본값: "
        << DEFAULT_SAMPLE_RATE_HZ << ")\n"
        << "  --demo            합성 MP4/프레임/오디오로 전체 파이프라인 시연 실행\n"
        << "  --help            이 도움말 출력\n";
}

// 키프레임 파일 이름(예: keyframe_000.png)을 생성합니다.
std::string make_keyframe_file_name(int index) {
    std::ostringstream oss;
    oss << "keyframe_" << std::setw(3) << std::setfill('0') << index << ".png";
    return oss.str();
}

// 명령줄 인자를 순차적으로 읽어 실행 설정(DigestConfig)을 채웁니다.
bool parse_args(
    int argc,
    char** argv,
    DigestConfig& config,
    bool& show_help,
    std::string& error_message
) {
    show_help = false;

    for (int i = 1; i < argc; ++i) {
        const std::string arg = argv[i];

        if (arg == "--help" || arg == "-h") {
            show_help = true;
            return true;
        }
        if (arg == "--demo") {
            config.is_demo_mode = true;
            continue;
        }
        if (arg == "--input" && i + 1 < argc) {
            config.input_mp4_path = argv[++i];
            continue;
        }
        if (arg == "--output" && i + 1 < argc) {
            config.output_dir = argv[++i];
            continue;
        }
        if (arg == "--threshold" && i + 1 < argc) {
            try {
                config.scene_diff_threshold = std::stod(argv[++i]);
            } catch (...) {
                error_message = "--threshold 값은 0.0 초과 1.0 이하의 숫자여야 합니다.";
                return false;
            }
            continue;
        }
        if (arg == "--chunk-sec" && i + 1 < argc) {
            try {
                config.chunk_duration_seconds = std::stod(argv[++i]);
            } catch (...) {
                error_message = "--chunk-sec 값은 0보다 큰 숫자여야 합니다.";
                return false;
            }
            continue;
        }
        if (arg == "--sample-rate" && i + 1 < argc) {
            try {
                config.target_sample_rate_hz = std::stoi(argv[++i]);
            } catch (...) {
                error_message = "--sample-rate 값은 0보다 큰 정수여야 합니다.";
                return false;
            }
            continue;
        }

        error_message = "알 수 없거나 값이 누락된 옵션입니다: " + arg;
        return false;
    }

    if (config.scene_diff_threshold <= 0.0 || config.scene_diff_threshold > 1.0) {
        error_message = "--threshold 값은 0.0 초과 1.0 이하이어야 합니다.";
        return false;
    }
    if (config.chunk_duration_seconds <= 0.0) {
        error_message = "--chunk-sec 값은 0보다 커야 합니다.";
        return false;
    }
    if (config.target_sample_rate_hz <= 0) {
        error_message = "--sample-rate 값은 0보다 커야 합니다.";
        return false;
    }
    if (!config.is_demo_mode && config.input_mp4_path.empty()) {
        error_message = "--input <MP4경로> 또는 --demo 옵션 중 하나를 지정해야 합니다.";
        return false;
    }

    return true;
}

}  // namespace

int main(int argc, char** argv) {
    using namespace media_digest;

    DigestConfig config;
    bool show_help = false;
    std::string error_message;

    // 1단계: 명령줄 인자 파싱
    if (!parse_args(argc, argv, config, show_help, error_message)) {
        std::cerr << "[오류] " << error_message << "\n";
        print_usage(argv[0]);
        return 1;
    }
    if (show_help) {
        print_usage(argv[0]);
        return 0;
    }

    // 2단계: 출력 디렉터리 준비
    std::error_code fs_error;
    std::filesystem::create_directories(config.output_dir, fs_error);
    if (fs_error) {
        std::cerr << "[오류] 출력 디렉터리를 만들 수 없습니다: " << fs_error.message() << "\n";
        return 1;
    }

    // 3단계: 시연 모드면 합성 MP4를 먼저 생성하고, 일반 모드면 입력 MP4 메타데이터를 검사합니다.
    std::string active_mp4_path = config.input_mp4_path;
    if (config.is_demo_mode) {
        active_mp4_path = (std::filesystem::path(config.output_dir) / "demo_input.mp4").string();
        if (!create_synthetic_mp4_file(
                active_mp4_path,
                DEFAULT_DEMO_DURATION_SECONDS,
                DEFAULT_DEMO_WIDTH,
                DEFAULT_DEMO_HEIGHT,
                error_message
            )) {
            std::cerr << "[오류] 합성 MP4 생성 실패: " << error_message << "\n";
            return 1;
        }
        config.input_mp4_path = active_mp4_path;
    }

    const Mp4Summary mp4_summary = inspect_mp4_file(active_mp4_path);
    std::cout << "[1/5] MP4 검사 완료: brand="
              << (mp4_summary.major_brand.empty() ? "unknown" : mp4_summary.major_brand)
              << ", size=" << mp4_summary.file_size_bytes << " bytes"
              << ", duration=" << std::fixed << std::setprecision(2)
              << mp4_summary.movie_duration_seconds << "s"
              << ", tracks=" << mp4_summary.tracks.size() << "\n";
    if (!mp4_summary.is_valid_mp4 && !config.is_demo_mode) {
        std::cerr << "[오류] 유효한 MP4 파일이 아닙니다: " << mp4_summary.error_message << "\n";
        return 1;
    }

    // 4단계: 미디어 디코딩 (시연 모드 / ffmpeg 파이프 / ffmpeg 미설치 대체 시뮬레이션)
    std::vector<VideoFrame> frames;
    std::vector<std::int16_t> audio_samples;
    std::string decoder_backend;

    if (config.is_demo_mode) {
        decoder_backend = "synthetic-demo";
        frames = generate_demo_frames(
            DEFAULT_DEMO_DURATION_SECONDS,
            DEFAULT_DEMO_FPS,
            DEFAULT_DEMO_WIDTH,
            DEFAULT_DEMO_HEIGHT
        );
        audio_samples = generate_demo_audio_samples(
            DEFAULT_DEMO_DURATION_SECONDS,
            config.target_sample_rate_hz
        );
    } else if (is_ffmpeg_available()) {
        decoder_backend = "ffmpeg-pipe";
        if (!decode_mp4_with_ffmpeg(
                active_mp4_path,
                config.target_sample_rate_hz,
                frames,
                audio_samples,
                error_message
            )) {
            std::cerr << "[오류] ffmpeg 디코딩 실패: " << error_message << "\n";
            return 1;
        }
    } else {
        decoder_backend = "synthetic-fallback-no-ffmpeg";
        const double fallback_duration = std::clamp(
            mp4_summary.movie_duration_seconds > 0.0
                ? mp4_summary.movie_duration_seconds
                : DEFAULT_DEMO_DURATION_SECONDS,
            2.0,
            12.0
        );
        std::cout << "[안내] 시스템에 ffmpeg가 없어 합성 프레임/오디오("
                  << fallback_duration << "초)로 파이프라인을 검증합니다.\n";
        frames = generate_demo_frames(
            fallback_duration,
            DEFAULT_DEMO_FPS,
            DEFAULT_DEMO_WIDTH,
            DEFAULT_DEMO_HEIGHT
        );
        audio_samples = generate_demo_audio_samples(
            fallback_duration,
            config.target_sample_rate_hz
        );
    }

    std::cout << "[2/5] 디코딩 완료 (" << decoder_backend << "): 프레임 "
              << frames.size() << "장, 오디오 샘플 " << audio_samples.size() << "개\n";

    // 5단계: 밝기 히스토그램 차이로 장면 변화 대표 키프레임 선택 및 PNG 저장
    const std::vector<std::pair<int, double>> selected =
        select_keyframe_indices(frames, config.scene_diff_threshold);
    std::vector<KeyframeRecord> keyframes;
    keyframes.reserve(selected.size());

    for (std::size_t idx = 0; idx < selected.size(); ++idx) {
        const int frame_index = selected[idx].first;
        const double diff_score = selected[idx].second;
        const VideoFrame& frame = frames[static_cast<std::size_t>(frame_index)];
        const std::string file_name = make_keyframe_file_name(static_cast<int>(idx));
        const std::filesystem::path png_path = std::filesystem::path(config.output_dir) / file_name;

        if (!write_png_file(png_path.string(), frame, error_message)) {
            std::cerr << "[오류] PNG 저장 실패(" << png_path << "): " << error_message << "\n";
            return 1;
        }

        KeyframeRecord record;
        record.index = static_cast<int>(idx);
        record.timestamp_seconds = frame.timestamp_seconds;
        record.diff_score = diff_score;
        record.file_name = file_name;
        keyframes.push_back(record);
    }
    std::cout << "[3/5] 대표 키프레임 PNG 저장 완료: " << keyframes.size() << "장\n";

    // 6단계: 16kHz 모노 WAV 청크 저장
    std::vector<AudioChunkRecord> audio_chunks;
    if (!write_wav_chunks(
            config.output_dir,
            audio_samples,
            config.target_sample_rate_hz,
            config.chunk_duration_seconds,
            audio_chunks,
            error_message
        )) {
        std::cerr << "[오류] WAV 청크 저장 실패: " << error_message << "\n";
        return 1;
    }
    std::cout << "[4/5] 오디오 WAV 청크 저장 완료: " << audio_chunks.size() << "개\n";

    // 7단계: 타임스탬프 목록(manifest.json) 저장
    const std::filesystem::path manifest_path =
        std::filesystem::path(config.output_dir) / "manifest.json";
    if (!write_manifest_json(
            manifest_path.string(),
            config,
            mp4_summary,
            decoder_backend,
            keyframes,
            audio_chunks,
            error_message
        )) {
        std::cerr << "[오류] manifest.json 저장 실패: " << error_message << "\n";
        return 1;
    }
    std::cout << "[5/5] manifest.json 저장 완료: " << manifest_path.string() << "\n";

    return 0;
}
