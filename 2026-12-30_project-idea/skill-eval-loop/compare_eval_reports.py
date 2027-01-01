#!/usr/bin/env python3
"""skill-eval-loop 마일스톤 2: 두 평가 결과 JSON을 비교해 통과율·지연 시간 변화를 판정합니다."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def compare_eval_results(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    """기준 평가와 신규 평가의 통과율(pass_rate) 및 평균 지연 변화를 계산합니다."""
    base_rate = float(baseline.get("pass_rate", 0.0))
    cand_rate = float(candidate.get("pass_rate", 0.0))
    base_ms = float(baseline.get("avg_latency_ms", 0.0))
    cand_ms = float(candidate.get("avg_latency_ms", 0.0))

    rate_delta = round(cand_rate - base_rate, 4)
    latency_delta = round(cand_ms - base_ms, 2)
    return {
        "baseline_pass_rate": base_rate,
        "candidate_pass_rate": cand_rate,
        "pass_rate_delta": rate_delta,
        "latency_delta_ms": latency_delta,
        "is_improved": rate_delta > 0 or (rate_delta == 0 and latency_delta < 0),
        "is_regressed": rate_delta < 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="skill-eval-loop 평가 결과 비교기")
    parser.add_argument("baseline_json", type=Path, help="기준 평가 JSON")
    parser.add_argument("candidate_json", type=Path, help="신규 평가 JSON")
    args = parser.parse_args()
    base = json.loads(args.baseline_json.read_text(encoding="utf-8"))
    cand = json.loads(args.candidate_json.read_text(encoding="utf-8"))
    print(json.dumps(compare_eval_results(base, cand), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
