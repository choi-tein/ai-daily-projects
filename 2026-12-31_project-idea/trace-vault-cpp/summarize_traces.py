#!/usr/bin/env python3
"""trace-vault-cpp 마일스톤 2: LLM 트레이스 JSONL에서 모델별 평균 TTFT/TPS 및 p95 지연을 집계합니다."""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any


def percentile(values: list[float], ratio: float) -> float:
    """정렬된 값 목록에서 근사 백분위수(0.0~1.0)를 반환합니다."""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * ratio) - 1))
    return round(ordered[idx], 2)


def summarize_traces_jsonl(jsonl_path: Path) -> dict[str, dict[str, Any]]:
    """모델 이름별로 TTFT, TPS, 총 건수, p95 TTFT를 집계합니다."""
    buckets: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"ttft": [], "tps": []})
    for raw_line in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        model = str(row.get("model", "unknown"))
        if isinstance(row.get("ttft_ms"), (int, float)):
            buckets[model]["ttft"].append(float(row["ttft_ms"]))
        if isinstance(row.get("tps"), (int, float)):
            buckets[model]["tps"].append(float(row["tps"]))

    summary: dict[str, dict[str, Any]] = {}
    for model, metrics in sorted(buckets.items()):
        ttft_vals = metrics["ttft"]
        tps_vals = metrics["tps"]
        summary[model] = {
            "count": max(len(ttft_vals), len(tps_vals)),
            "avg_ttft_ms": round(sum(ttft_vals) / len(ttft_vals), 2) if ttft_vals else 0.0,
            "p95_ttft_ms": percentile(ttft_vals, 0.95),
            "avg_tps": round(sum(tps_vals) / len(tps_vals), 2) if tps_vals else 0.0,
        }
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="trace-vault-cpp 트레이스 요약기")
    parser.add_argument("trace_jsonl", type=Path, help="트레이스 JSONL 파일 경로")
    args = parser.parse_args()
    print(json.dumps(summarize_traces_jsonl(args.trace_jsonl), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
