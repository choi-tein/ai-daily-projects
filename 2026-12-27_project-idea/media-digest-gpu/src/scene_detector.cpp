#include "scene_detector.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <utility>
#include <vector>

namespace media_digest {

namespace {

// Rec.601 명암 가중치 값
constexpr double kRedWeight = 0.299;
constexpr double kGreenWeight = 0.587;
constexpr double kBlueWeight = 0.114;

// 밝기 값의 허용 범위
constexpr double kLuminanceMin = 0.0;
constexpr double kLuminanceMax = 255.0;

// 히스토그램 구분자의 개수를 인덱스 형태로 사용하기 위한 값
constexpr std::size_t kBinCount = static_cast<std::size_t>(HISTOGRAM_BIN_COUNT);

// 픽셀 값에서 밝기 값을 계산하는 함수
double luminance_of_pixel(double red, double green, double blue)
{
    const double luminance =
        kRedWeight * red + kGreenWeight * green + kBlueWeight * blue;
    return std::clamp(luminance, kLuminanceMin, kLuminanceMax);
}

// 밝기 값을 히스토그램 구분자 인덱스로 환산하는 함수
std::size_t bin_index_of_luminance(double luminance)
{
    const double clamped = std::clamp(luminance, kLuminanceMin, kLuminanceMax);
    const std::size_t index = static_cast<std::size_t>(std::floor(clamped));
    if (index >= kBinCount) {
        return kBinCount - 1;
    }
    return index;
}

}  // namespace

std::array<double, HISTOGRAM_BIN_COUNT> compute_luminance_histogram(
    const VideoFrame& frame)
{
    // 모든 구분자를 0.0 으로 초기화한 결과물
    std::array<double, HISTOGRAM_BIN_COUNT> histogram{};

    // 입력이 잘못된 경우에는 빈 히스토그램을 반환한다
    if (frame.width <= 0 || frame.height <= 0) {
        return histogram;
    }

    const std::size_t pixel_count =
        static_cast<std::size_t>(frame.width) * static_cast<std::size_t>(frame.height);

    if (frame.rgb_pixels.size() < pixel_count * 3) {
        return histogram;
    }

    // 픽셀을 순회하면서 밝기 값별 개수를 누적한다
    for (std::size_t pixel = 0; pixel < pixel_count; ++pixel) {
        const std::size_t base = pixel * 3;
        const double red = static_cast<double>(frame.rgb_pixels[base]);
        const double green = static_cast<double>(frame.rgb_pixels[base + 1]);
        const double blue = static_cast<double>(frame.rgb_pixels[base + 2]);
        const double luminance = luminance_of_pixel(red, green, blue);
        ++histogram[bin_index_of_luminance(luminance)];
    }

    // 전체 픽셀 개수로 나누어 합이 1.0 이 되도록 정규화한다
    const double total = static_cast<double>(pixel_count);
    if (total > 0.0) {
        for (std::size_t bin = 0; bin < kBinCount; ++bin) {
            histogram[bin] /= total;
        }
    }

    return histogram;
}

double compute_histogram_difference(
    const std::array<double, HISTOGRAM_BIN_COUNT>& previous_hist,
    const std::array<double, HISTOGRAM_BIN_COUNT>& current_hist)
{
    // 각 구분자의 차이 절댓값을 모두 더한다
    double accumulated = 0.0;
    for (std::size_t bin = 0; bin < kBinCount; ++bin) {
        accumulated += std::fabs(previous_hist[bin] - current_hist[bin]);
    }

    // 절반으로 나누어 0.0 에서 1.0 사이의 값으로 만든다
    const double difference = accumulated / 2.0;
    return std::clamp(difference, 0.0, 1.0);
}

std::vector<std::pair<int, double>> select_keyframe_indices(
    const std::vector<VideoFrame>& frames, double diff_threshold)
{
    std::vector<std::pair<int, double>> keyframes;

    // 프레임이 하나도 없으면 아무것도 반환하지 않는다
    if (frames.empty()) {
        return keyframes;
    }

    // 첫 프레임은 항상 기준 키프레임으로 포함한다
    keyframes.emplace_back(static_cast<std::size_t>(0), 1.0);
    std::array<double, HISTOGRAM_BIN_COUNT> reference =
        compute_luminance_histogram(frames[0]);

    // 마지막에 선택된 키프레임의 히스토그램과 비교한다
    for (std::size_t index = 1; index < frames.size(); ++index) {
        const std::array<double, HISTOGRAM_BIN_COUNT> current =
            compute_luminance_histogram(frames[index]);
        const double diff_score = compute_histogram_difference(reference, current);
        if (diff_score >= diff_threshold) {
            keyframes.emplace_back(index, diff_score);
            reference = current;
        }
    }

    return keyframes;
}
}  // namespace media_digest
