#!/usr/bin/env python3
"""sim-tuner-cuda 마일스톤 2: 시뮬레이션 결과(JSON/CSV)에서 저지연·고처리량 상위 후보를 추천합니다."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Any


def load_simulation_rows(result_path: Path) -> list[dict[str, Any]]:
    """JSON 배열(또는 results 키)이나 CSV 파일에서 시뮬레이션 행 목록을 읽습니다."""
    if result_path.suffix.lower() == ".json":
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return list(payload.get("results") or payload.get("scenarios") or [])
        if isinstance(payload, list):
            return list(payload)
        return []

    rows: list[dict[str, Any]] = []
    with result_path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            converted: dict[str, Any] = {}
            for key, value in row.items():
                try:
                    converted[key] = float(value)
                except (TypeError, ValueError):
                    converted[key] = value
            rows.append(converted)
    return rows


def rank_best_scenarios(
    rows: list[dict[str, Any]],
    top_k: int = 5,
    max_p95_wait: float | None = None,
) -> list[dict[str, Any]]:
    """p95 대기 시간과 평균 대기 시간을 기준으로 최적 시나리오 상위 K개를 반환합니다."""
    candidates: list[dict[str, Any]] = []
    for row in rows:
        p95 = float(row.get("p95_wait", row.get("p95_wait_time", 0.0)))
        if max_p95_wait is not None and p95 > max_p95_wait:
            continue
        candidates.append(row)

    candidates.sort(
        key=lambda r: (
            float(r.get("p95_wait", r.get("p95_wait_time", 0.0))),
            float(r.get("avg_wait", r.get("mean_wait_time", 0.0))),
        )
    )
    return candidates[: max(1, top_k)]


def main() -> int:
    parser = argparse.ArgumentParser(description="sim-tuner-cuda 시뮬레이션 결과 추천 분석기")
    parser.add_argument("result_file", type=Path, help="CSV 또는 JSON 결과 파일")
    parser.add_argument("--top-k", type=int, default=5, help="추천할 상위 시나리오 수")
    parser.add_argument("--max-p95", type=float, default=None, help="허용 최대 p95 대기 시간")
    args = parser.parse_args()
    rows = load_simulation_rows(args.result_file)
    print(json.dumps(rank_best_scenarios(rows, args.top_k, args.max_p95), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
