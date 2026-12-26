"""커밋별 벤치마크 결과를 요약하고 비교하는 모듈입니다.

이 모듈은 크게 세 가지 일을 합니다.

1. ``compute_commit_stats``
   한 커밋에서 여러 번 반복 실행한 벤치마크 시간(초) 목록을 받아
   평균 / 중앙값 / 최솟값 / 최댓값을 담은 ``CommitBenchmarkStats`` 를 만듭니다.

2. ``compare_benchmarks``
   기준 커밋(base)과 비교 커밋(target)의 통계를 비교하여
   성능 회귀(regression) 여부를 판단하는 ``BenchmarkComparison`` 를 만듭니다.

3. ``comparison_to_dict`` / ``save_comparison_json``
   비교 결과를 JSON 으로 저장할 수 있게 변환하고 파일로 기록합니다.

저장된 JSON 은 사람이 읽기 편하도록 소수점 자리를 정리(round)해서 저장합니다.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "CommitBenchmarkStats",
    "BenchmarkComparison",
    "compute_commit_stats",
    "compare_benchmarks",
    "comparison_to_dict",
    "save_comparison_json",
]


# 저장하는 JSON 에서 사용할 반올림 자릿수입니다.
SECONDS_ROUND_DIGITS = 6
PERCENT_ROUND_DIGITS = 2


@dataclass(frozen=True)
class CommitBenchmarkStats:
    """특정 커밋 한 개의 벤치마크 측정 요약 정보입니다.

    Attributes:
        git_ref: 통계를 만든 기준 이름 (예: ``"main"``, ``"HEAD~1"``).
        commit_hash: 실제 커밋 해시 (식별이 가능한 긴 문자열).
        runs_seconds: 벤치마크를 반복 실행한 시간 목록 (초 단위).
        mean_seconds: 실행 시간의 평균 (초).
        median_seconds: 실행 시간의 중앙값 (초).
        min_seconds: 가장 빠른 실행 시간 (초).
        max_seconds: 가장 느린 실행 시간 (초).
    """

    git_ref: str
    commit_hash: str
    runs_seconds: list[float]
    mean_seconds: float
    median_seconds: float
    min_seconds: float
    max_seconds: float


@dataclass(frozen=True)
class BenchmarkComparison:
    """두 커밋의 벤치마크 결과를 비교한 정보입니다.

    Attributes:
        benchmark_command: 벤치마크를 실행한 명령어 (예: ``"pytest -q"``).
        base_stats: 기준 커밋의 통계.
        target_stats: 비교할 커밋의 통계.
        mean_diff_seconds: 평균 시간 차이 (target - base, 초).
        mean_change_percent: 평균 시간 변화율 (%).
        median_diff_seconds: 중앙값 시간 차이 (target - base, 초).
        median_change_percent: 중앙값 시간 변화율 (%).
        threshold_percent: 이 값 이상이면 회귀로 판단하는 기준 (%).
        is_regression: 성능이 회귀했는지 여부.
    """

    benchmark_command: str
    base_stats: CommitBenchmarkStats
    target_stats: CommitBenchmarkStats
    mean_diff_seconds: float
    mean_change_percent: float
    median_diff_seconds: float
    median_change_percent: float
    threshold_percent: float
    is_regression: bool


def compute_commit_stats(
    git_ref: str,
    commit_hash: str,
    runs_seconds: list[float],
) -> CommitBenchmarkStats:
    """반복 실행한 벤치마크 시간 목록을 요약 통계로 바꿉니다.

    평균은 ``statistics.mean``, 중앙값은 ``statistics.median`` 을 사용하며
    최솟값/최댓값은 ``min``, ``max`` 를 사용합니다.
    계산된 값은 정밀도를 잃지 않도록 그대로(원본 float) 저장합니다.
    반올림은 JSON 으로 저장할 때만 수행합니다.

    Args:
        git_ref: 통계를 만든 기준 이름 (예: ``"main"``).
        commit_hash: 실제 커밋 해시 문자열.
        runs_seconds: 벤치마크를 반복 실행한 시간 목록 (초 단위).

    Returns:
        요약 통계가 담긴 ``CommitBenchmarkStats`` 객체.

    Raises:
        ValueError: 실행 시간이 한 개도 없을 때. 평균/중앙값을 계산할 수 없습니다.
    """
    if not runs_seconds:
        raise ValueError(
            "벤치마크 실행 시간이 최소 1개 이상 필요합니다. "
            "빈 목록으로는 평균이나 중앙값을 계산할 수 없습니다."
        )

    return CommitBenchmarkStats(
        git_ref=git_ref,
        commit_hash=commit_hash,
        # 외부 목록이 바뀌어도 통계가 흔들리지 않도록 복사해서 저장합니다.
        runs_seconds=list(runs_seconds),
        mean_seconds=statistics.mean(runs_seconds),
        median_seconds=statistics.median(runs_seconds),
        min_seconds=min(runs_seconds),
        max_seconds=max(runs_seconds),
    )


def _compute_change_percent(base_value: float, target_value: float) -> float:
    """기준 값 대비 비교 값의 변화율(퍼센트)을 계산합니다.

    기준 값이 0 이면 0으로 나누는 오류가 생기므로 0.0 을 돌려줍니다.

    Args:
        base_value: 기준(어vu전) 값.
        target_value: 비교할 값.

    Returns:
        변화율 퍼센트. 양수면 slower(느려짐), 음수면 빨라짐을 의미합니다.
    """
    if base_value == 0.0:
        return 0.0

    return ((target_value - base_value) / base_value) * 100.0


def compare_benchmarks(
    benchmark_command: str,
    base_stats: CommitBenchmarkStats,
    target_stats: CommitBenchmarkStats,
    threshold_percent: float,
) -> BenchmarkComparison:
    """기준 커밋과 비교 커밋의 벤치마크 결과를 비교합니다.

    평균 시간과 중앙값 시간 두 가지 기준으로 변화율을 계산하고,
    둘 중 하나라도 ``threshold_percent`` 이상이면 성능 회귀로 판단합니다.

    Args:
        benchmark_command: 벤치마크를 실행한 명령어.
        base_stats: 기준 커밋의 통계.
        target_stats: 비교할 커밋의 통계.
        threshold_percent: 회귀 판단 기준 퍼센트 (예: 5.0 이면 5% 이상 느려지면 회귀).

    Returns:
        비교 결과가 담긴 ``BenchmarkComparison`` 객체.
    """
    mean_diff_seconds = target_stats.mean_seconds - base_stats.mean_seconds
    median_diff_seconds = target_stats.median_seconds - base_stats.median_seconds

    mean_change_percent = _compute_change_percent(base_stats.mean_seconds, target_stats.mean_seconds)
    median_change_percent = _compute_change_percent(
        base_stats.median_seconds,
        target_stats.median_seconds,
    )

    is_regression = (
        mean_change_percent >= threshold_percent
        or median_change_percent >= threshold_percent
    )

    return BenchmarkComparison(
        benchmark_command=benchmark_command,
        base_stats=base_stats,
        target_stats=target_stats,
        mean_diff_seconds=mean_diff_seconds,
        mean_change_percent=mean_change_percent,
        median_diff_seconds=median_diff_seconds,
        median_change_percent=median_change_percent,
        threshold_percent=threshold_percent,
        is_regression=is_regression,
    )


def _stats_to_dict(stats: CommitBenchmarkStats) -> dict[str, object]:
    """``CommitBenchmarkStats`` 를 JSON 으로 저장 가능한 dict 로 바꿉니다.

    시간 값은 ``SECONDS_ROUND_DIGITS`` 자릿수로 정리해서 가독성을 높입니다.

    Args:
        stats: 변환할 통계 객체.

    Returns:
        JSON 으로 바로 직렬화할 수 있는 dict.
    """
    return {
        "git_ref": stats.git_ref,
        "commit_hash": stats.commit_hash,
        "runs_seconds": [round(run_seconds, SECONDS_ROUND_DIGITS) for run_seconds in stats.runs_seconds],
        "mean_seconds": round(stats.mean_seconds, SECONDS_ROUND_DIGITS),
        "median_seconds": round(stats.median_seconds, SECONDS_ROUND_DIGITS),
        "min_seconds": round(stats.min_seconds, SECONDS_ROUND_DIGITS),
        "max_seconds": round(stats.max_seconds, SECONDS_ROUND_DIGITS),
    }


def comparison_to_dict(comparison: BenchmarkComparison) -> dict[str, object]:
    """``BenchmarkComparison`` 를 JSON 으로 저장 가능한 dict 로 바꿉니다.

    초 단위 값은 6자리, 퍼센트 값은 2자리로 반올림하여
    저장되는 JSON 이 깔끔하고 읽기 쉽게 만들습니다.

    Args:
        comparison: 변환할 비교 결과 객체.

    Returns:
        ``base`` / ``target`` 통계를 포함한 dict.
    """
    return {
        "benchmark_command": comparison.benchmark_command,
        "base": _stats_to_dict(comparison.base_stats),
        "target": _stats_to_dict(comparison.target_stats),
        "mean_diff_seconds": round(comparison.mean_diff_seconds, SECONDS_ROUND_DIGITS),
        "mean_change_percent": round(comparison.mean_change_percent, PERCENT_ROUND_DIGITS),
        "median_diff_seconds": round(comparison.median_diff_seconds, SECONDS_ROUND_DIGITS),
        "median_change_percent": round(comparison.median_change_percent, PERCENT_ROUND_DIGITS),
        "threshold_percent": round(comparison.threshold_percent, PERCENT_ROUND_DIGITS),
        "is_regression": comparison.is_regression,
    }


def save_comparison_json(comparison: BenchmarkComparison, output_path: Path) -> Path:
    """비교 결과를 UTF-8 JSON 파일로 저장합니다.

    상위 디렉터리가 없으면 자동으로 만들고,
    한글이 ``\\u`` 로 깨지지 않도록 ``ensure_ascii=False`` 를 사용합니다.

    Args:
        comparison: 저장할 비교 결과 객체.
        output_path: 저장할 파일 경로.

    Returns:
        실제로 저장한 파일 경로 (``output_path`` 와 동일).
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    payload = comparison_to_dict(comparison)
    file_text = json.dumps(payload, indent=2, ensure_ascii=False)

    output_path.write_text(file_text, encoding="utf-8")

    return output_path
