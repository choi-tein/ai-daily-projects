#pragma once

#include <array>
#include <vector>

#include "config.hpp"

namespace media_digest {

constexpr int HISTOGRAM_BIN_COUNT = 256;

// 밝기(Luminance) 256-bin 정규화 히스토그램을 계산합니다.
// 각 원소는 전체 픽셀 대비 해당 밝기 구간 비율(0.0 ~ 1.0)입니다.
std::array<double, HISTOGRAM_BIN_COUNT> compute_luminance_histogram(const VideoFrame& frame);

// 두 히스토그램 사이의 정규화된 L1 차이를 계산합니다. (0.0: 동일, 1.0: 완전 다름)
double compute_histogram_difference(
    const std::array<double, HISTOGRAM_BIN_COUNT>& previous_hist,
    const std::array<double, HISTOGRAM_BIN_COUNT>& current_hist
);

// 프레임 목록에서 첫 프레임과 밝기 히스토그램 차이가 threshold 이상인 대표 키프레임을 선택합니다.
// 반환값은 (원본 프레임 인덱스, 차이 점수) 쌍의 목록입니다.
std::vector<std::pair<int, double>> select_keyframe_indices(
    const std::vector<VideoFrame>& frames,
    double diff_threshold
);

}  // namespace media_digest
