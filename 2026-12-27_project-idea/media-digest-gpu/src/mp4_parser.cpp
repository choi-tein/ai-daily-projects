#include "mp4_parser.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

namespace media_digest {

namespace {

// 픽셀 고정 소수 점 표현에서 정수 1에 해당하는 값
constexpr uint32_t kFixedPointOne = 0x00010000u;
// ISO639 코드 "und" 를 2바이트 언어 코드 형태로 인코딩한 값
constexpr uint32_t kLanguageUnd = 0x55C4u;
// 합성 파일에 넣을 더미 미디어 데이터 크기
constexpr size_t kPlaceholderMediaBytes = 64;

// 빅엔디안 4바이트 정수 읽기
uint32_t read_u32_be(const uint8_t* data) {
    return (static_cast<uint32_t>(data[0]) << 24) |
           (static_cast<uint32_t>(data[1]) << 16) |
           (static_cast<uint32_t>(data[2]) << 8) |
           (static_cast<uint32_t>(data[3]));
}

// 빅엔디안 8바이트 정수 읽기
uint64_t read_u64_be(const uint8_t* data) {
    uint64_t value = 0;
    for (int index = 0; index < 8; ++index) {
        value = (value << 8) | static_cast<uint64_t>(data[index]);
    }
    return value;
}

void append_u32_be(std::vector<uint8_t>& out, uint32_t value) {
    out.push_back(static_cast<uint8_t>((value >> 24) & 0xFFu));
    out.push_back(static_cast<uint8_t>((value >> 16) & 0xFFu));
    out.push_back(static_cast<uint8_t>((value >> 8) & 0xFFu));
    out.push_back(static_cast<uint8_t>(value & 0xFFu));
}

void append_u16_be(std::vector<uint8_t>& out, uint16_t value) {
    out.push_back(static_cast<uint8_t>((value >> 8) & 0xFFu));
    out.push_back(static_cast<uint8_t>(value & 0xFFu));
}

void append_u64_be(std::vector<uint8_t>& out, uint64_t value) {
    for (int index = 7; index >= 0; --index) {
        out.push_back(static_cast<uint8_t>((value >> (index * 8)) & 0xFFu));
    }
}

// 4바이트 박스 식별자를 문자열로 변환
std::string read_fourcc(const uint8_t* data) {
    return std::string(reinterpret_cast<const char*>(data), 4);
}

// 식별자를 정확히 4바이트로 맞추거나 잘라냄
std::string normalize_fourcc(const std::string& type) {
    std::string result = type;
    if (result.size() > 4) {
        result.resize(4);
    }
    while (result.size() < 4) {
        result.push_back(' ');
    }
    return result;
}

// 일반 박스 생성
std::vector<uint8_t> wrap_box(const std::string& type, const std::vector<uint8_t>& payload) {
    std::vector<uint8_t> box;
    append_u32_be(box, static_cast<uint32_t>(payload.size() + 8));
    const std::string fourcc = normalize_fourcc(type);
    box.insert(box.end(), fourcc.begin(), fourcc.end());
    box.insert(box.end(), payload.begin(), payload.end());
    return box;
}

// 버전과 플래그를 포함하는 전체 박스 생성
std::vector<uint8_t> wrap_full_box(const std::string& type, uint8_t version, uint32_t flags,
                                   const std::vector<uint8_t>& payload) {
    std::vector<uint8_t> body;
    body.push_back(version);
    body.push_back(static_cast<uint8_t>((flags >> 16) & 0xFFu));
    body.push_back(static_cast<uint8_t>((flags >> 8) & 0xFFu));
    body.push_back(static_cast<uint8_t>(flags & 0xFFu));
    body.insert(body.end(), payload.begin(), payload.end());
    return wrap_box(type, body);
}

// 파싱된 박스의 위치 정보
struct RawBox {
    std::string type;
    uint64_t body_offset = 0;
    uint64_t body_size = 0;
};

// 주어진 구간에서 자식 박스들을 순차적으로 읽음
std::vector<RawBox> list_child_boxes(const std::vector<uint8_t>& data, uint64_t start, uint64_t end) {
    std::vector<RawBox> boxes;
    uint64_t position = start;
    while (position + 8 <= end) {
        const uint32_t raw_size = read_u32_be(&data[position]);
        uint64_t header_size = 8;
        uint64_t box_size = raw_size;
        if (raw_size == 1) {
            if (position + 16 > end) {
                break;
            }
            box_size = read_u64_be(&data[position + 8]);
            header_size = 16;
        } else if (raw_size == 0) {
            box_size = end - position;
        }
        if (box_size < header_size) {
            break;
        }
        if (position + box_size > end) {
            box_size = end - position;
        }
        RawBox box;
        box.type = read_fourcc(&data[position + 4]);
        box.body_offset = position + header_size;
        box.body_size = box_size - header_size;
        boxes.push_back(box);

        const uint64_t next_position = position + box_size;
        if (next_position <= position) {
            break;
        }
        position = next_position;
    }
    return boxes;
}

// mvhd 본문에서 타임스케일과 전체 재생 시간을 추출
bool parse_mvhd_body(const std::vector<uint8_t>& body, uint32_t* timescale, double* duration_seconds) {
    if (timescale == nullptr || duration_seconds == nullptr) {
        return false;
    }
    *timescale = 0;
    *duration_seconds = 0.0;
    if (body.size() < 4) {
        return false;
    }
    const uint8_t version = body[0];
    if (version == 0) {
        if (body.size() < 20) {
            return false;
        }
        *timescale = read_u32_be(&body[12]);
        const uint32_t duration_units = read_u32_be(&body[16]);
        if (*timescale > 0) {
            *duration_seconds = static_cast<double>(duration_units) / static_cast<double>(*timescale);
        }
        return true;
    }
    if (version == 1) {
        if (body.size() < 32) {
            return false;
        }
        *timescale = read_u32_be(&body[20]);
        const uint64_t duration_units = read_u64_be(&body[24]);
        if (*timescale > 0) {
            *duration_seconds = static_cast<double>(duration_units) / static_cast<double>(*timescale);
        }
        return true;
    }
    return false;
}

// tkhd 본문에서 트랙 식별자를 추출
bool parse_tkhd_body(const std::vector<uint8_t>& body, uint32_t* track_id) {
    if (track_id == nullptr || body.size() < 4) {
        return false;
    }
    const uint8_t version = body[0];
    if (version == 0) {
        if (body.size() < 16) {
            return false;
        }
        *track_id = read_u32_be(&body[12]);
        return true;
    }
    if (version == 1) {
        if (body.size() < 24) {
            return false;
        }
        *track_id = read_u32_be(&body[20]);
        return true;
    }
    return false;
}

// mdhd 본문에서 타임스케일과 재생 시간 단위를 추출
bool parse_mdhd_body(const std::vector<uint8_t>& body, uint32_t* timescale, double* duration_seconds) {
    if (timescale == nullptr || duration_seconds == nullptr) {
        return false;
    }
    *timescale = 0;
    *duration_seconds = 0.0;
    if (body.size() < 4) {
        return false;
    }
    const uint8_t version = body[0];
    if (version == 0) {
        if (body.size() < 20) {
            return false;
        }
        *timescale = read_u32_be(&body[12]);
        const uint32_t duration_units = read_u32_be(&body[16]);
        if (*timescale > 0) {
            *duration_seconds = static_cast<double>(duration_units) / static_cast<double>(*timescale);
        }
        return true;
    }
    if (version == 1) {
        if (body.size() < 32) {
            return false;
        }
        *timescale = read_u32_be(&body[20]);
        const uint64_t duration_units = read_u64_be(&body[24]);
        if (*timescale > 0) {
            *duration_seconds = static_cast<double>(duration_units) / static_cast<double>(*timescale);
        }
        return true;
    }
    return false;
}

// hdlr 본문에서 핸들러 종류를 추출
bool parse_hdlr_body(const std::vector<uint8_t>& body, std::string* handler_type) {
    if (handler_type == nullptr || body.size() < 12) {
        return false;
    }
    *handler_type = read_fourcc(&body[8]);
    return true;
}

// 장면별 대표 색상표
struct ScenePalette {
    uint8_t r;
    uint8_t g;
    uint8_t b;
};

ScenePalette scene_palette(int scene_index) {
    switch (scene_index) {
        case 0:
            return ScenePalette{12, 22, 64};
        case 1:
            return ScenePalette{255, 226, 20};
        case 2:
            return ScenePalette{16, 150, 160};
        default:
            return ScenePalette{238, 238, 240};
    }
}

// 데모 프레임 하나를 생성
VideoFrame build_demo_frame(int frame_index, int total_frames, double fps, uint32_t width, uint32_t height) {
    VideoFrame frame;
    frame.width = static_cast<int>(width);
    frame.height = static_cast<int>(height);
    frame.rgb_pixels.assign(static_cast<size_t>(width) * static_cast<size_t>(height) * 3u, 0);
    if (fps > 0.0) {
        frame.timestamp_seconds = static_cast<double>(frame_index) / fps;
    } else {
        frame.timestamp_seconds = 0.0;
    }

    int scene_index = 0;
    if (total_frames > 0) {
        scene_index = (frame_index * 4) / total_frames;
    }
    scene_index = std::min(std::max(scene_index, 0), 3);
    const ScenePalette palette = scene_palette(scene_index);

    // 위로 이동하는 가로 막대 위치
    const int travel = (total_frames > 1) ? (frame_index * 16) / total_frames : 0;
    const uint32_t band_height = std::max<uint32_t>(1u, height / 12u);
    const uint32_t band_top = static_cast<uint32_t>((std::max(travel, 0) * height) / 16u);
    const uint32_t band_bottom = std::min(height, band_top + band_height);

    for (uint32_t y = 0; y < height; ++y) {
        const bool inside_band = (y >= band_top && y < band_bottom);
        for (uint32_t x = 0; x < width; ++x) {
            // 가로 방향으로 완만한 명도 기울기를 더해 movimiento 느낌을 준다
            const double gradient = (width > 1u)
                                        ? (static_cast<double>(x) / static_cast<double>(width - 1u))
                                        : 0.0;
            double scale = 0.65 + 0.5 * gradient;
            uint8_t r;
            uint8_t g;
            uint8_t b;
            if (inside_band) {
                // 막대는 배경과 가장 다른 색으로 채운다
                r = static_cast<uint8_t>(255u - palette.r);
                g = static_cast<uint8_t>(255u - palette.g);
                b = static_cast<uint8_t>(255u - palette.b);
                scale = 1.0;
            } else {
                r = palette.r;
                g = palette.g;
                b = palette.b;
            }
            const size_t offset = (static_cast<size_t>(y) * width + x) * 3u;
            frame.rgb_pixels[offset + 0] = static_cast<uint8_t>(std::min(255.0, std::max(0.0, r * scale)));
            frame.rgb_pixels[offset + 1] = static_cast<uint8_t>(std::min(255.0, std::max(0.0, g * scale)));
            frame.rgb_pixels[offset + 2] = static_cast<uint8_t>(std::min(255.0, std::max(0.0, b * scale)));
        }
    }
    return frame;
}

// 쉘 인자를 작은따옴표로 감싸 안전하게 전달
std::string shell_quote(const std::string& value) {
    std::string quoted = "'";
    for (char character : value) {
        if (character == '\'') {
            quoted += "'\\''";
        } else {
            quoted += character;
        }
    }
    quoted += "'";
    return quoted;
}

// 명령 실행 결과를 통째로 읽음
bool run_command_to_buffer(const std::string& command, std::vector<uint8_t>& out_bytes) {
    out_bytes.clear();
    FILE* pipe = popen(command.c_str(), "rb");
    if (pipe == nullptr) {
        return false;
    }
    char buffer[8192];
    size_t read_count = 0;
    while ((read_count = std::fread(buffer, 1, sizeof(buffer), pipe)) > 0) {
        out_bytes.insert(out_bytes.end(), buffer, buffer + read_count);
    }
    (void)pclose(pipe);
    return !out_bytes.empty();
}

// 오디오 트랙을 모노 16비트pcm으로 디코딩
bool decode_audio_channel(const std::string& mp4_path, uint32_t target_sample_rate_hz,
                          std::vector<int16_t>& out_audio_samples, std::string& error_message) {
    const std::string command = "ffmpeg -v error -i " + shell_quote(mp4_path) +
                                " -vn -map 0:a:0 -ac 1 -ar " + std::to_string(target_sample_rate_hz) +
                                " -f s16le -acodec pcm_s16le -";
    std::vector<uint8_t> raw;
    if (!run_command_to_buffer(command, raw) || raw.size() < 2u) {
        error_message = "ffmpeg 오디오 디코딩에 실패했습니다.";
        return false;
    }
    const size_t sample_count = raw.size() / 2u;
    out_audio_samples.assign(sample_count, 0);
    std::memcpy(out_audio_samples.data(), raw.data(), sample_count * sizeof(int16_t));
    return true;
}

// 비디오 트랙을 낮은 해상도와 초당 한 장 기준으로 디코딩
void decode_video_channel(const std::string& mp4_path, std::vector<VideoFrame>& out_frames) {
    constexpr uint32_t kProbeWidth = 160;
    constexpr uint32_t kProbeHeight = 120;
    constexpr double kProbeFps = 1.0;

    const std::string command = "ffmpeg -v error -i " + shell_quote(mp4_path) +
                                " -vf scale=" + std::to_string(kProbeWidth) + ":" +
                                std::to_string(kProbeHeight) + ",fps=" +
                                std::to_string(static_cast<int>(kProbeFps)) +
                                " -f rawvideo -pix_fmt rgb24 -";
    std::vector<uint8_t> raw;
    if (!run_command_to_buffer(command, raw)) {
        out_frames.clear();
        return;
    }
    const size_t frame_bytes = static_cast<size_t>(kProbeWidth) * kProbeHeight * 3u;
    if (frame_bytes == 0u || raw.size() < frame_bytes) {
        out_frames.clear();
        return;
    }
    const size_t frame_count = raw.size() / frame_bytes;
    out_frames.clear();
    out_frames.reserve(frame_count);
    for (size_t index = 0; index < frame_count; ++index) {
        VideoFrame frame;
        frame.timestamp_seconds = static_cast<double>(index) / kProbeFps;
        frame.rgb_pixels.assign(raw.begin() + static_cast<std::ptrdiff_t>(index * frame_bytes),
                         raw.begin() + static_cast<std::ptrdiff_t>((index + 1) * frame_bytes));
        out_frames.push_back(frame);
    }
}

// mvhd 본문 생성
std::vector<uint8_t> build_mvhd_body(double duration_seconds) {
    const uint32_t timescale = 1000u;
    const uint32_t duration_units = static_cast<uint32_t>(
        std::max<long>(0L, std::lround(duration_seconds * 1000.0)));

    std::vector<uint8_t> body;
    append_u32_be(body, 0u);            // 생성 시각
    append_u32_be(body, 0u);            // 수정 시각
    append_u32_be(body, timescale);     // 타임스케일
    append_u32_be(body, duration_units); // 전체 길이
    append_u32_be(body, kFixedPointOne); // 재생 속도
    append_u16_be(body, 0x0100);        // 음량
    append_u16_be(body, 0u);            // 예약
    append_u32_be(body, 0u);            // 예약
    append_u32_be(body, kFixedPointOne);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, kFixedPointOne);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, 0x40000000u);
    for (int index = 0; index < 6; ++index) {
        append_u32_be(body, 0u);        // 예약 영역
    }
    append_u32_be(body, 3u);            // 다음 트랙 식별자
    return body;
}

// tkhd 본문 생성
std::vector<uint8_t> build_tkhd_body(uint32_t track_id, double duration_seconds,
                                     uint32_t width, uint32_t height) {
    const uint32_t duration_units = static_cast<uint32_t>(
        std::max<long>(0L, std::lround(duration_seconds * 1000.0)));
    const uint32_t fixed_width = static_cast<uint32_t>(std::lround(static_cast<double>(width) * 65536.0));
    const uint32_t fixed_height = static_cast<uint32_t>(std::lround(static_cast<double>(height) * 65536.0));

    std::vector<uint8_t> body;
    append_u32_be(body, 0u);            // 생성 시각
    append_u32_be(body, 0u);            // 수정 시각
    append_u32_be(body, track_id);      // 트랙 식별자
    append_u32_be(body, 0u);            // 예약
    append_u32_be(body, duration_units); // 트랙 길이
    append_u16_be(body, 0u);            // 예약
    append_u16_be(body, 0u);            // 예약
    append_u32_be(body, 0u);            // 예약
    append_u16_be(body, 0u);            // 레이어
    append_u16_be(body, 0u);            // 대체 그룹
    append_u16_be(body, 0u);            // 음량
    append_u16_be(body, 0u);            // 예약
    append_u32_be(body, kFixedPointOne);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, kFixedPointOne);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, 0x40000000u);
    append_u32_be(body, fixed_width);   // 가로 길이
    append_u32_be(body, fixed_height);  // 세로 길이
    return body;
}

// mdhd 본문 생성
std::vector<uint8_t> build_mdhd_body(uint32_t timescale, double duration_seconds) {
    const uint32_t duration_units = static_cast<uint32_t>(
        std::max<long>(0L, std::lround(duration_seconds * static_cast<double>(timescale))));

    std::vector<uint8_t> body;
    append_u32_be(body, 0u);            // 생성 시각
    append_u32_be(body, 0u);            // 수정 시각
    append_u32_be(body, timescale);     // 타임스케일
    append_u32_be(body, duration_units); // 트랙 시간 단위
    append_u16_be(body, static_cast<uint16_t>(kLanguageUnd)); // 언어
    append_u16_be(body, 0u);            // 예약
    return body;
}

// hdlr 본문 생성
std::vector<uint8_t> build_hdlr_body(const std::string& handler_type, const std::string& name) {
    std::vector<uint8_t> body;
    append_u32_be(body, 0u);            // 예약
    const std::string fourcc = normalize_fourcc(handler_type);
    body.insert(body.end(), fourcc.begin(), fourcc.end());
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    append_u32_be(body, 0u);
    body.insert(body.end(), name.begin(), name.end());
    body.push_back(0u);                 // 이름 끝 표시
    return body;
}

}  // namespace

Mp4Summary inspect_mp4_file(const std::string& mp4_path) {
    Mp4Summary summary;

    std::uintmax_t file_size = 0;
    std::error_code size_error;
    file_size = std::filesystem::file_size(mp4_path, size_error);
    if (size_error) {
        summary.is_valid_mp4 = false;
        summary.error_message = "MP4 파일을 찾을 수 없거나 읽을 수 없습니다: " + mp4_path;
        return summary;
    }
    if (file_size == 0u) {
        summary.is_valid_mp4 = false;
        summary.error_message = "MP4 파일이 비어 있습니다: " + mp4_path;
        return summary;
    }
    summary.file_size_bytes = static_cast<std::uint64_t>(file_size);

    std::ifstream input(mp4_path, std::ios::binary);
    if (!input) {
        summary.is_valid_mp4 = false;
        summary.error_message = "MP4 파일을 열 수 없습니다: " + mp4_path;
        return summary;
    }

    std::vector<uint8_t> data(static_cast<size_t>(file_size), 0);
    input.read(reinterpret_cast<char*>(data.data()), static_cast<std::streamsize>(data.size()));
    if (input.bad()) {
        summary.is_valid_mp4 = false;
        summary.error_message = "MP4 파일 읽기 중 오류가 발생했습니다: " + mp4_path;
        return summary;
    }
    const size_t usable_size = static_cast<size_t>(
        std::min<std::streamsize>(static_cast<std::streamsize>(data.size()), input.gcount()));
    data.resize(usable_size);
    if (usable_size < 8u) {
        summary.is_valid_mp4 = false;
        summary.error_message = "MP4 파일이 너무 짧아 박스를 해석할 수 없습니다.";
        return summary;
    }

    const uint64_t data_end = static_cast<uint64_t>(data.size());
    bool found_ftyp = false;
    std::string major_brand;

    for (const RawBox& box : list_child_boxes(data, 0u, data_end)) {
        const std::vector<uint8_t> body(data.begin() + static_cast<std::ptrdiff_t>(box.body_offset),
                                        data.begin() + static_cast<std::ptrdiff_t>(box.body_offset + box.body_size));

        if (box.type == "ftyp") {
            if (body.size() >= 4u) {
                major_brand = read_fourcc(&body[0]);
                found_ftyp = true;
                summary.is_valid_mp4 = true;
            }
            continue;
        }

        if (box.type != "moov") {
            continue;
        }

        for (const RawBox& moov_child : list_child_boxes(data, box.body_offset, box.body_offset + box.body_size)) {
            if (moov_child.type == "mvhd") {
                const std::vector<uint8_t> mvhd_body(
                    data.begin() + static_cast<std::ptrdiff_t>(moov_child.body_offset),
                    data.begin() + static_cast<std::ptrdiff_t>(moov_child.body_offset + moov_child.body_size));
                uint32_t timescale = 0;
                double duration_seconds = 0.0;
                if (parse_mvhd_body(mvhd_body, &timescale, &duration_seconds)) {
                    summary.movie_duration_seconds = duration_seconds;
                }
                continue;
            }

            if (moov_child.type != "trak") {
                continue;
            }

            Mp4TrackInfo track;
            const uint64_t trak_end = moov_child.body_offset + moov_child.body_size;
            for (const RawBox& trak_child : list_child_boxes(data, moov_child.body_offset, trak_end)) {
                if (trak_child.type == "tkhd") {
                    const std::vector<uint8_t> tkhd_body(
                        data.begin() + static_cast<std::ptrdiff_t>(trak_child.body_offset),
                        data.begin() + static_cast<std::ptrdiff_t>(trak_child.body_offset + trak_child.body_size));
                    uint32_t track_id = 0;
                    if (parse_tkhd_body(tkhd_body, &track_id)) {
                        track.track_id = track_id;
                    }
                    continue;
                }

                if (trak_child.type != "mdia") {
                    continue;
                }

                const uint64_t mdia_end = trak_child.body_offset + trak_child.body_size;
                for (const RawBox& mdia_child : list_child_boxes(data, trak_child.body_offset, mdia_end)) {
                    const std::vector<uint8_t> child_body(
                        data.begin() + static_cast<std::ptrdiff_t>(mdia_child.body_offset),
                        data.begin() + static_cast<std::ptrdiff_t>(mdia_child.body_offset + mdia_child.body_size));

                    if (mdia_child.type == "mdhd") {
                        uint32_t timescale = 0;
                        double duration_seconds = 0.0;
                        if (parse_mdhd_body(child_body, &timescale, &duration_seconds)) {
                            track.timescale = timescale;
                            track.duration_seconds = duration_seconds;
                        }
                    } else if (mdia_child.type == "hdlr") {
                        std::string handler_type;
                        if (parse_hdlr_body(child_body, &handler_type)) {
                            track.handler_type = handler_type;
                        }
                    }
                }
            }

            summary.tracks.push_back(track);
        }
    }

    if (!found_ftyp) {
        summary.is_valid_mp4 = false;
        summary.tracks.clear();
        summary.movie_duration_seconds = 0.0;
        summary.error_message = "유효한 MP4 파일이 아닙니다: ftyp 박스를 찾지 못했습니다.";
        return summary;
    }

    if (!major_brand.empty()) {
        summary.major_brand = major_brand;
    }
    return summary;
}

bool create_synthetic_mp4_file(const std::string& output_path, double duration_seconds,
                               int width, int height, std::string& error_message) {
    error_message.clear();
    if (duration_seconds <= 0.0) {
        error_message = "합성 MP4를 만들려면 재생 길이가 0보다 커야 합니다.";
        return false;
    }
    if (width == 0u || height == 0u) {
        error_message = "합성 MP4를 만들려면 가로와 세로 크기가 0보다 커야 합니다.";
        return false;
    }

    // 파일 종류 표기 박스
    std::vector<uint8_t> ftyp_payload;
    ftyp_payload.insert(ftyp_payload.end(), {'i', 's', 'o', 'm'});
    append_u32_be(ftyp_payload, 512u);
    ftyp_payload.insert(ftyp_payload.end(), {'i', 's', 'o', 'm'});
    ftyp_payload.insert(ftyp_payload.end(), {'m', 'p', '4', '1'});
    const std::vector<uint8_t> ftyp_box = wrap_box("ftyp", ftyp_payload);

    // 무비 헤더
    const std::vector<uint8_t> mvhd_box = wrap_full_box("mvhd", 0u, 0u, build_mvhd_body(duration_seconds));

    // 비디오 트랙
    const std::vector<uint8_t> video_tkhd = wrap_full_box("tkhd", 0u, 3u, build_tkhd_body(1u, duration_seconds, width, height));
    std::vector<uint8_t> video_mdia;
    {
        std::vector<uint8_t> mdia_payload;
        const std::vector<uint8_t> mdhd_full = wrap_full_box("mdhd", 0u, 0u, build_mdhd_body(1000u, duration_seconds));
        const std::vector<uint8_t> hdlr_full = wrap_full_box("hdlr", 0u, 0u, build_hdlr_body("vide", "VideoHandler"));
        mdia_payload.insert(mdia_payload.end(), mdhd_full.begin(), mdhd_full.end());
        mdia_payload.insert(mdia_payload.end(), hdlr_full.begin(), hdlr_full.end());
        video_mdia = wrap_box("mdia", mdia_payload);
    }
    std::vector<uint8_t> video_trak_payload;
    video_trak_payload.insert(video_trak_payload.end(), video_tkhd.begin(), video_tkhd.end());
    video_trak_payload.insert(video_trak_payload.end(), video_mdia.begin(), video_mdia.end());
    const std::vector<uint8_t> video_trak = wrap_box("trak", video_trak_payload);

    // 오디오 트랙
    const std::vector<uint8_t> audio_tkhd = wrap_full_box("tkhd", 0u, 3u, build_tkhd_body(2u, duration_seconds, 0u, 0u));
    std::vector<uint8_t> audio_mdia_payload;
    {
        const std::vector<uint8_t> mdhd_full = wrap_full_box("mdhd", 0u, 0u, build_mdhd_body(16000u, duration_seconds));
        const std::vector<uint8_t> hdlr_full = wrap_full_box("hdlr", 0u, 0u, build_hdlr_body("soun", "SoundHandler"));
        audio_mdia_payload.insert(audio_mdia_payload.end(), mdhd_full.begin(), mdhd_full.end());
        audio_mdia_payload.insert(audio_mdia_payload.end(), hdlr_full.begin(), hdlr_full.end());
    }
    const std::vector<uint8_t> audio_mdia = wrap_box("mdia", audio_mdia_payload);
    std::vector<uint8_t> audio_trak_payload;
    audio_trak_payload.insert(audio_trak_payload.end(), audio_tkhd.begin(), audio_tkhd.end());
    audio_trak_payload.insert(audio_trak_payload.end(), audio_mdia.begin(), audio_mdia.end());
    const std::vector<uint8_t> audio_trak = wrap_box("trak", audio_trak_payload);

    std::vector<uint8_t> moov_payload;
    moov_payload.insert(moov_payload.end(), mvhd_box.begin(), mvhd_box.end());
    moov_payload.insert(moov_payload.end(), video_trak.begin(), video_trak.end());
    moov_payload.insert(moov_payload.end(), audio_trak.begin(), audio_trak.end());
    const std::vector<uint8_t> moov_box = wrap_box("moov", moov_payload);

    // 실제 데이터 자리표시자
    std::vector<uint8_t> mdat_payload(kPlaceholderMediaBytes, 0x00);
    const std::vector<uint8_t> mdat_box = wrap_box("mdat", mdat_payload);

    std::vector<uint8_t> file_bytes;
    file_bytes.insert(file_bytes.end(), ftyp_box.begin(), ftyp_box.end());
    file_bytes.insert(file_bytes.end(), moov_box.begin(), moov_box.end());
    file_bytes.insert(file_bytes.end(), mdat_box.begin(), mdat_box.end());

    {
        std::error_code directory_error;
        const std::filesystem::path target(output_path);
        if (target.has_parent_path()) {
            std::filesystem::create_directories(target.parent_path(), directory_error);
        }
    }

    std::ofstream output(output_path, std::ios::binary | std::ios::trunc);
    if (!output) {
        error_message = "합성 MP4 파일을 쓸 수 없습니다: " + output_path;
        return false;
    }
    output.write(reinterpret_cast<const char*>(file_bytes.data()), static_cast<std::streamsize>(file_bytes.size()));
    output.flush();
    if (!output) {
        error_message = "합성 MP4 파일 기록 중 오류가 발생했습니다: " + output_path;
        return false;
    }
    return true;
}

std::vector<VideoFrame> generate_demo_frames(double duration_seconds, int fps,
                                             int width, int height) {
    const double safe_fps = (fps > 0.0) ? fps : 25.0;
    const int total_frames = std::max<int>(1, static_cast<int>(std::lround(duration_seconds * safe_fps)));
    const uint32_t safe_width = (width > 0u) ? width : 160u;
    const uint32_t safe_height = (height > 0u) ? height : 120u;

    std::vector<VideoFrame> frames;
    frames.reserve(static_cast<size_t>(total_frames));
    for (int index = 0; index < total_frames; ++index) {
        frames.push_back(build_demo_frame(index, total_frames, safe_fps, safe_width, safe_height));
    }
    return frames;
}

std::vector<int16_t> generate_demo_audio_samples(double duration_seconds, int sample_rate_hz) {
    const uint32_t rate = (sample_rate_hz > 0u) ? sample_rate_hz : 16000u;
    const int sample_count = std::max<int>(1, static_cast<int>(std::lround(duration_seconds * static_cast<double>(rate))));
    const double frequencies[4] = {220.0, 330.0, 440.0, 550.0};
    constexpr double kAmplitude = 12000.0;

    std::vector<int16_t> samples;
    samples.reserve(static_cast<size_t>(sample_count));

    double phase = 0.0;
    const double two_pi = 6.283185307179586476925286766559;
    for (int index = 0; index < sample_count; ++index) {
        int scene_index = (index * 4) / sample_count;
        scene_index = std::min(std::max(scene_index, 0), 3);
        const double frequency = frequencies[scene_index];
        const double value = kAmplitude * std::sin(phase);
        samples.push_back(static_cast<int16_t>(std::lround(value)));

        phase += two_pi * frequency / static_cast<double>(rate);
        if (phase > two_pi) {
            phase -= two_pi;
        }
    }
    return samples;
}

bool is_ffmpeg_available() {
    return std::system("command -v ffmpeg > /dev/null 2>&1") == 0;
}

bool decode_mp4_with_ffmpeg(const std::string& mp4_path, int target_sample_rate_hz,
                            std::vector<VideoFrame>& out_frames,
                            std::vector<int16_t>& out_audio_samples,
                            std::string& error_message) {
    out_frames.clear();
    out_audio_samples.clear();
    error_message.clear();

    if (!is_ffmpeg_available()) {
        error_message = "ffmpeg 명령을 찾을 수 없습니다. 운영체제에 ffmpeg를 설치한 뒤 다시 시도해 주세요.";
        return false;
    }

    const uint32_t rate = (target_sample_rate_hz > 0u) ? target_sample_rate_hz : 16000u;
    const bool audio_ok = decode_audio_channel(mp4_path, rate, out_audio_samples, error_message);

    // 비디오 디코딩은 실패해도 전체 결과는 무효화하지 않는다
    decode_video_channel(mp4_path, out_frames);

    return audio_ok;
}

}  // namespace media_digest
