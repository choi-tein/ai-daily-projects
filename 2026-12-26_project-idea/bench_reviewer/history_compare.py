"""bench_reviewer 마일스톤 2: 누적 벤치마크 결과 JSON들의 추세를 비교해 회귀 구간을 찾습니다."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_benchmark_history(history_dir: Path) -> list[dict[str, Any]]:
    """지정 폴더의 JSON 결과 파일들을 파일명 순서로 읽어옵니다."""
    if not history_dir.exists():
        return []
    entries: list[dict[str, Any]] = []
    for path in sorted(history_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict):
            entries.append({"file": path.name, **data})
    return entries


def detect_trend_regressions(
    entries: list[dict[str, Any]],
    threshold_percent: float = 10.0,
) -> list[dict[str, Any]]:
    """연속된 두 실행의 평균(또는 target_mean_ms)을 비교해 임계치 이상 느려진 구간을 반환합니다."""
    regressions: list[dict[str, Any]] = []
    previous_ms: float | None = None
    previous_file = ""

    for entry in entries:
        current_raw = entry.get("target_mean_ms", entry.get("mean_ms"))
        if not isinstance(current_raw, (int, float)) or current_raw < 0:
            continue
        current_ms = float(current_raw)
        if previous_ms is not None and previous_ms > 0:
            delta_percent = (current_ms - previous_ms) / previous_ms * 100.0
            if delta_percent >= threshold_percent:
                regressions.append(
                    {
                        "from_file": previous_file,
                        "to_file": entry.get("file", ""),
                        "previous_ms": round(previous_ms, 3),
                        "current_ms": round(current_ms, 3),
                        "delta_percent": round(delta_percent, 2),
                    }
                )
        previous_ms = current_ms
        previous_file = str(entry.get("file", ""))
    return regressions
