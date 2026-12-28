#include "media_writers.hpp"

#include <zlib.h>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <sstream>
#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

namespace media_digest {

namespace {

//.big-endian 4바이트 정수를 출력한다.
void write_u32_be(std::ostream& os, std::uint32_t value) {
    unsigned char bytes[4];
    bytes[0] = static_cast<unsigned char>((value >> 24) & 0xFFU);
    bytes[1] = static_cast<unsigned char>((value >> 16) & 0xFFU);
    bytes[2] = static_cast<unsigned char>((value >> 8) & 0xFFU);
    bytes[3] = static_cast<unsigned char>(value & 0xFFU);
    os.write(reinterpret_cast<const char*>(bytes), 4);
}

//.little-endian 2바이트 정수를 출력한다.
void write_u16_le(std::ostream& os, std::uint16_t value) {
    unsigned char bytes[2];
    bytes[0] = static_cast<unsigned char>(value & 0xFFU);
    bytes[1] = static_cast<unsigned char>((value >> 8) & 0xFFU);
    os.write(reinterpret_cast<const char*>(bytes), 2);
}

//.little-endian 4바이트 정수를 출력한다.
void write_u32_le(std::ostream& os, std::uint32_t value) {
    unsigned char bytes[4];
    bytes[0] = static_cast<unsigned char>(value & 0xFFU);
    bytes[1] = static_cast<unsigned char>((value >> 8) & 0xFFU);
    bytes[2] = static_cast<unsigned char>((value >> 16) & 0xFFU);
    bytes[3] = static_cast<unsigned char>((value >> 24) & 0xFFU);
    os.write(reinterpret_cast<const char*>(bytes), 4);
}

//.PNG 청크를 길이, 청크 종류, 데이터, crc 순서로 출력한다.
void write_png_chunk(std::ostream& os, const char* type, const std::vector<unsigned char>& data) {
    write_u32_be(os, static_cast<std::uint32_t>(data.size()));

    std::vector<unsigned char> crc_source;
    crc_source.reserve(4 + data.size());
    for (int i = 0; i < 4; ++i) {
        crc_source.push_back(static_cast<unsigned char>(type[i]));
    }
    crc_source.insert(crc_source.end(), data.begin(), data.end());

    std::uint32_t crc = crc32(0L, Z_NULL, 0);
    crc = crc32(crc, crc_source.data(), static_cast<uInt>(crc_source.size()));

    os.write(type, 4);
    if (!data.empty()) {
        os.write(reinterpret_cast<const char*>(data.data()),
                 static_cast<std::streamsize>(data.size()));
    }
    write_u32_be(os, crc);
}

//.json 문자열 specials를 이스케이프한다.
std::string escape_json(const std::string& input) {
    std::ostringstream out;
    for (char ch : input) {
        switch (ch) {
            case '"':  out << "\\\""; break;
            case '\\': out << "\\\\"; break;
            case '\b': out << "\\b";  break;
            case '\f': out << "\\f";  break;
            case '\n': out << "\\n";  break;
            case '\r': out << "\\r";  break;
            case '\t': out << "\\t";  break;
            default:
                if (static_cast<unsigned char>(ch) < 0x20U) {
                    out << "\\u" << std::hex << std::setw(4) << std::setfill('0')
                        << static_cast<int>(static_cast<unsigned char>(ch)) << std::dec;
                } else {
                    out << ch;
                }
        }
    }
    return out.str();
}

//.실수를 고정 소수점 문자열로 변환한다.
std::string format_double(double value) {
    std::ostringstream ss;
    ss << std::setprecision(6) << std::fixed << value;
    return ss.str();
}

}  // namespace

bool write_png_file(const std::string& output_path, const VideoFrame& frame, std::string& error_message) {
    if (frame.width <= 0 || frame.height <= 0) {
        error_message = "png frame size is invalid";
        return false;
    }

    const std::size_t expected_size =
        static_cast<std::size_t>(frame.width) * static_cast<std::size_t>(frame.height) * 3U;
    if (frame.rgb_pixels.size() != expected_size) {
        error_message = "png pixel data size does not match frame dimensions";
        return false;
    }

    std::ofstream os(output_path, std::ios::binary);
    if (!os) {
        error_message = "failed to open png output file";
        return false;
    }

    const unsigned char signature[8] = {137, 80, 78, 71, 13, 10, 26, 10};
    os.write(reinterpret_cast<const char*>(signature), 8);

    std::vector<unsigned char> ihdr;
    ihdr.reserve(13);
    const std::uint32_t width_u32 = static_cast<std::uint32_t>(frame.width);
    const std::uint32_t height_u32 = static_cast<std::uint32_t>(frame.height);
    ihdr.push_back(static_cast<unsigned char>((width_u32 >> 24) & 0xFFU));
    ihdr.push_back(static_cast<unsigned char>((width_u32 >> 16) & 0xFFU));
    ihdr.push_back(static_cast<unsigned char>((width_u32 >> 8) & 0xFFU));
    ihdr.push_back(static_cast<unsigned char>(width_u32 & 0xFFU));
    ihdr.push_back(static_cast<unsigned char>((height_u32 >> 24) & 0xFFU));
    ihdr.push_back(static_cast<unsigned char>((height_u32 >> 16) & 0xFFU));
    ihdr.push_back(static_cast<unsigned char>((height_u32 >> 8) & 0xFFU));
    ihdr.push_back(static_cast<unsigned char>(height_u32 & 0xFFU));
    ihdr.push_back(8U);   // bit depth
    ihdr.push_back(2U);   // color type: rgb
    ihdr.push_back(0U);   // compression
    ihdr.push_back(0U);   // filter
    ihdr.push_back(0U);   // interlace
    write_png_chunk(os, "IHDR", ihdr);

    const std::size_t row_bytes = static_cast<std::size_t>(frame.width) * 3U;
    std::vector<unsigned char> scanlines;
    scanlines.reserve(static_cast<std::size_t>(frame.height) * (row_bytes + 1U));
    for (int y = 0; y < frame.height; ++y) {
        scanlines.push_back(0x00);  // filter byte
        const std::size_t row_offset = static_cast<std::size_t>(y) * row_bytes;
        scanlines.insert(scanlines.end(),
                         frame.rgb_pixels.begin() + static_cast<std::ptrdiff_t>(row_offset),
                         frame.rgb_pixels.begin() + static_cast<std::ptrdiff_t>(row_offset + row_bytes));
    }

    uLongf compressed_size = compressBound(static_cast<uLong>(scanlines.size()));
    std::vector<unsigned char> compressed(static_cast<std::size_t>(compressed_size));
    if (compress(compressed.data(), &compressed_size, scanlines.data(),
                 static_cast<uLong>(scanlines.size())) != Z_OK) {
        error_message = "png data compression failed";
        return false;
    }
    compressed.resize(static_cast<std::size_t>(compressed_size));
    write_png_chunk(os, "IDAT", compressed);

    write_png_chunk(os, "IEND", std::vector<unsigned char>{});

    return os.good();
}

bool write_wav_file(const std::string& output_path, const std::vector<std::int16_t>& samples,
                    int sample_rate_hz, std::string& error_message) {
    if (sample_rate_hz <= 0) {
        error_message = "WAV 샘플레이트는 0보다 커야 합니다.";
        return false;
    }

    std::ofstream os(output_path, std::ios::binary);
    if (!os) {
        error_message = "WAV 출력 파일을 열 수 없습니다.";
        return false;
    }

    const std::uint32_t data_size = static_cast<std::uint32_t>(samples.size()) * 2U;
    const std::uint32_t byte_rate = static_cast<std::uint32_t>(sample_rate_hz) * 2U;

    os.write("RIFF", 4);
    write_u32_le(os, 36U + data_size);
    os.write("WAVE", 4);

    os.write("fmt ", 4);
    write_u32_le(os, 16U);                 // fmt 청크 크기
    write_u16_le(os, 1U);                  // 오디오 포맷: 비압축 PCM
    write_u16_le(os, 1U);                  // 채널 수: 모노(1)
    write_u32_le(os, static_cast<std::uint32_t>(sample_rate_hz));
    write_u32_le(os, byte_rate);
    write_u16_le(os, 2U);                  // 블록 정렬(바이트)
    write_u16_le(os, 16U);                 // 샘플 비트 수

    os.write("data", 4);
    write_u32_le(os, data_size);

    for (std::int16_t sample : samples) {
        write_u16_le(os, static_cast<std::uint16_t>(sample));
    }

    return os.good();
}

bool write_wav_chunks(const std::string& output_dir, const std::vector<std::int16_t>& all_samples,
                      int sample_rate_hz, double chunk_duration_seconds,
                      std::vector<AudioChunkRecord>& out_records, std::string& error_message) {
    out_records.clear();

    if (sample_rate_hz <= 0) {
        error_message = "wav chunk sample rate must be positive";
        return false;
    }
    if (chunk_duration_seconds <= 0.0) {
        error_message = "chunk duration must be positive";
        return false;
    }
    if (all_samples.empty()) {
        return true;
    }

    std::error_code ec;
    std::filesystem::create_directories(output_dir, ec);
    if (ec) {
        error_message = "failed to create output directory";
        return false;
    }

    std::size_t chunk_size =
        static_cast<std::size_t>(std::floor(static_cast<double>(sample_rate_hz) * chunk_duration_seconds));
    if (chunk_size < 1) {
        chunk_size = 1;
    }

    const std::size_t total = all_samples.size();
    int index = 0;
    for (std::size_t start = 0; start < total; start += chunk_size) {
        const std::size_t end = (start + chunk_size < total) ? (start + chunk_size) : total;

        const std::vector<std::int16_t> chunk(all_samples.begin() + static_cast<std::ptrdiff_t>(start),
                                              all_samples.begin() + static_cast<std::ptrdiff_t>(end));

        std::ostringstream name_stream;
        name_stream << "audio_chunk_" << std::setfill('0') << std::setw(3) << index << ".wav";
        const std::string file_name = name_stream.str();
        const std::string file_path = (std::filesystem::path(output_dir) / file_name).string();

        std::string chunk_error;
        if (!write_wav_file(file_path, chunk, sample_rate_hz, chunk_error)) {
            error_message = chunk_error;
            return false;
        }

        AudioChunkRecord record;
        record.index = index;
        record.start_seconds = static_cast<double>(start) / static_cast<double>(sample_rate_hz);
        record.end_seconds = static_cast<double>(end) / static_cast<double>(sample_rate_hz);
        record.sample_count = static_cast<std::size_t>(end - start);
        record.file_name = file_name;
        out_records.push_back(record);

        ++index;
    }

    return true;
}

bool write_manifest_json(const std::string& output_path, const DigestConfig& config,
                         const Mp4Summary& mp4_summary, const std::string& decoder_backend,
                         const std::vector<KeyframeRecord>& keyframes,
                         const std::vector<AudioChunkRecord>& audio_chunks,
                         std::string& error_message) {
    std::ofstream os(output_path, std::ios::binary);
    if (!os) {
        error_message = "failed to open manifest output file";
        return false;
    }

    os << "{\n";
    os << "  \"input_mp4_path\": \"" << escape_json(config.input_mp4_path) << "\",\n";
    os << "  \"output_dir\": \"" << escape_json(config.output_dir) << "\",\n";
    os << "  \"is_demo_mode\": " << (config.is_demo_mode ? "true" : "false") << ",\n";
    os << "  \"decoder_backend\": \"" << escape_json(decoder_backend) << "\",\n";
    os << "  \"scene_diff_threshold\": " << format_double(config.scene_diff_threshold) << ",\n";
    os << "  \"chunk_duration_seconds\": " << format_double(config.chunk_duration_seconds) << ",\n";
    os << "  \"target_sample_rate_hz\": " << config.target_sample_rate_hz << ",\n";

    os << "  \"mp4_summary\": {\n";
    os << "    \"is_valid_mp4\": " << (mp4_summary.is_valid_mp4 ? "true" : "false") << ",\n";
    os << "    \"major_brand\": \"" << escape_json(mp4_summary.major_brand) << "\",\n";
    os << "    \"file_size_bytes\": " << mp4_summary.file_size_bytes << ",\n";
    os << "    \"movie_duration_seconds\": " << format_double(mp4_summary.movie_duration_seconds) << ",\n";
    os << "    \"tracks\": [";
    for (std::size_t i = 0; i < mp4_summary.tracks.size(); ++i) {
        const auto& track = mp4_summary.tracks[i];
        if (i != 0) {
            os << ",";
        }
        os << "\n      {\n";
        os << "        \"track_id\": " << track.track_id << ",\n";
        os << "        \"timescale\": " << track.timescale << ",\n";
        os << "        \"duration_units\": " << track.duration_units << ",\n";
        os << "        \"duration_seconds\": " << format_double(track.duration_seconds) << "\n";
        os << "      }";
    }
    if (!mp4_summary.tracks.empty()) {
        os << "\n    ";
    }
    os << "]\n";
    os << "  },\n";

    os << "  \"keyframes\": [";
    for (std::size_t i = 0; i < keyframes.size(); ++i) {
        const auto& kf = keyframes[i];
        if (i != 0) {
            os << ",";
        }
        os << "\n    {\n";
        os << "      \"index\": " << kf.index << ",\n";
        os << "      \"timestamp_seconds\": " << format_double(kf.timestamp_seconds) << ",\n";
        os << "      \"diff_score\": " << format_double(kf.diff_score) << ",\n";
        os << "      \"file_name\": \"" << escape_json(kf.file_name) << "\"\n";
        os << "    }";
    }
    if (!keyframes.empty()) {
        os << "\n  ";
    }
    os << "],\n";

    os << "  \"audio_chunks\": [";
    for (std::size_t i = 0; i < audio_chunks.size(); ++i) {
        const auto& chunk = audio_chunks[i];
        if (i != 0) {
            os << ",";
        }
        os << "\n    {\n";
        os << "      \"index\": " << chunk.index << ",\n";
        os << "      \"start_seconds\": " << format_double(chunk.start_seconds) << ",\n";
        os << "      \"end_seconds\": " << format_double(chunk.end_seconds) << ",\n";
        os << "      \"sample_count\": " << chunk.sample_count << ",\n";
        os << "      \"file_name\": \"" << escape_json(chunk.file_name) << "\"\n";
        os << "    }";
    }
    if (!audio_chunks.empty()) {
        os << "\n  ";
    }
    os << "]\n";

    os << "}\n";

    return os.good();
}

}  // namespace media_digest
