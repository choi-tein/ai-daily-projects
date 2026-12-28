#include <cassert>
#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

#include "config.hpp"
#include "media_writers.hpp"
#include "mp4_parser.hpp"
#include "scene_detector.hpp"

namespace {

using namespace media_digest;

// 모든 픽셀이 같은 밝기인 테스트용 RGB24 프레임을 만듭니다.
VideoFrame make_solid_frame(int width, int height, std::uint8_t value, double timestamp_sec) {
    VideoFrame frame;
    frame.width = width;
    frame.height = height;
    frame.timestamp_seconds = timestamp_sec;
    frame.rgb_pixels.assign(static_cast<std::size_t>(width) * static_cast<std::size_t>(height) * 3U, value);
    return frame;
}

// 파일 전체를 바이너리로 읽어 반환합니다.
std::vector<std::uint8_t> read_binary_file(const std::filesystem::path& path) {
    std::ifstream file(path, std::ios::binary);
    assert(file.is_open());
    return std::vector<std::uint8_t>(
        std::istreambuf_iterator<char>(file),
        std::istreambuf_iterator<char>()
    );
}

void test_histogram_difference_and_keyframes() {
    const VideoFrame black = make_solid_frame(16, 12, 0, 0.0);
    const VideoFrame black_repeat = make_solid_frame(16, 12, 0, 0.5);
    const VideoFrame white = make_solid_frame(16, 12, 255, 1.0);
    const VideoFrame white_repeat = make_solid_frame(16, 12, 255, 1.5);
    const VideoFrame gray = make_solid_frame(16, 12, 128, 2.0);

    const auto hist_black = compute_luminance_histogram(black);
    const auto hist_black_repeat = compute_luminance_histogram(black_repeat);
    const auto hist_white = compute_luminance_histogram(white);

    assert(compute_histogram_difference(hist_black, hist_black_repeat) < 1e-9);
    assert(std::fabs(compute_histogram_difference(hist_black, hist_white) - 1.0) < 1e-9);

    const std::vector<VideoFrame> frames = {black, black_repeat, white, white_repeat, gray};
    const auto keyframes = select_keyframe_indices(frames, 0.25);

    assert(keyframes.size() == 3);
    assert(keyframes[0].first == 0);
    assert(keyframes[1].first == 2);
    assert(keyframes[2].first == 4);
    std::cout << "[통과] test_histogram_difference_and_keyframes\n";
}

void test_write_png_file(const std::filesystem::path& temp_dir) {
    const VideoFrame frame = make_solid_frame(8, 6, 180, 0.0);
    const std::filesystem::path png_path = temp_dir / "test_frame.png";
    std::string error_message;

    assert(write_png_file(png_path.string(), frame, error_message));
    assert(std::filesystem::exists(png_path));

    const auto bytes = read_binary_file(png_path);
    const std::vector<std::uint8_t> expected_signature = {137, 80, 78, 71, 13, 10, 26, 10};
    assert(bytes.size() > 30);
    for (std::size_t i = 0; i < expected_signature.size(); ++i) {
        assert(bytes[i] == expected_signature[i]);
    }
    std::cout << "[통과] test_write_png_file\n";
}

void test_write_wav_chunks(const std::filesystem::path& temp_dir) {
    const auto samples = generate_demo_audio_samples(2.5, 16000);
    std::vector<AudioChunkRecord> records;
    std::string error_message;

    assert(write_wav_chunks(temp_dir.string(), samples, 16000, 1.0, records, error_message));
    assert(records.size() == 3);
    assert(records[0].sample_count == 16000);
    assert(records[1].sample_count == 16000);
    assert(records[2].sample_count == 8000);

    const auto wav_bytes = read_binary_file(temp_dir / records[0].file_name);
    assert(wav_bytes.size() > 44);
    assert(wav_bytes[0] == 'R' && wav_bytes[1] == 'I' && wav_bytes[2] == 'F' && wav_bytes[3] == 'F');
    assert(wav_bytes[8] == 'W' && wav_bytes[9] == 'A' && wav_bytes[10] == 'V' && wav_bytes[11] == 'E');
    std::cout << "[통과] test_write_wav_chunks\n";
}

void test_mp4_roundtrip_and_manifest(const std::filesystem::path& temp_dir) {
    const std::filesystem::path mp4_path = temp_dir / "sample.mp4";
    std::string error_message;

    assert(create_synthetic_mp4_file(mp4_path.string(), 4.0, 160, 120, error_message));
    const Mp4Summary summary = inspect_mp4_file(mp4_path.string());

    assert(summary.is_valid_mp4);
    assert(summary.major_brand == "isom");
    assert(std::fabs(summary.movie_duration_seconds - 4.0) < 0.05);
    assert(summary.tracks.size() == 2);

    DigestConfig config;
    config.input_mp4_path = mp4_path.string();
    config.output_dir = temp_dir.string();
    config.is_demo_mode = true;

    const std::filesystem::path manifest_path = temp_dir / "manifest.json";
    assert(write_manifest_json(
        manifest_path.string(),
        config,
        summary,
        "synthetic-demo",
        {},
        {},
        error_message
    ));

    std::ifstream ifs(manifest_path);
    const std::string content(
        (std::istreambuf_iterator<char>(ifs)),
        std::istreambuf_iterator<char>()
    );
    assert(content.find("\"keyframes\"") != std::string::npos);
    assert(content.find("\"audio_chunks\"") != std::string::npos);
    std::cout << "[통과] test_mp4_roundtrip_and_manifest\n";
}

}  // namespace

int main() {
    const std::filesystem::path temp_dir =
        std::filesystem::temp_directory_path() / "media_digest_unit_tests";
    std::error_code ec;
    std::filesystem::remove_all(temp_dir, ec);
    std::filesystem::create_directories(temp_dir, ec);

    test_histogram_difference_and_keyframes();
    test_write_png_file(temp_dir);
    test_write_wav_chunks(temp_dir);
    test_mp4_roundtrip_and_manifest(temp_dir);

    std::filesystem::remove_all(temp_dir, ec);
    std::cout << "모든 media-digest-gpu 단위 테스트를 통과했습니다.\n";
    return 0;
}
