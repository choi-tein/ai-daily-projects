#!/usr/bin/env python3
"""voice-ops-local 마일스톤 2: 음성 명령 JSONL 로그에서 의도별 호출 수와 성공률을 집계합니다."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


def summarize_voice_logs(log_path: Path) -> dict[str, Any]:
    """JSONL 실행 로그에서 전체 건수, 성공률, 의도별 분포를 반환합니다."""
    total = 0
    succeeded = 0
    intent_counts: Counter[str] = Counter()

    if log_path.exists():
        for raw_line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            total += 1
            if entry.get("status") in {"ok", "success"} or entry.get("success") is True:
                succeeded += 1
            intent = str(entry.get("intent") or entry.get("tool") or "unknown")
            intent_counts[intent] += 1

    success_rate = round((succeeded / total * 100.0), 2) if total > 0 else 0.0
    return {
        "total_commands": total,
        "succeeded_commands": succeeded,
        "success_rate_percent": success_rate,
        "intent_counts": dict(intent_counts.most_common()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="voice-ops-local 명령 로그 통계 요약기")
    parser.add_argument("log_jsonl", type=Path, help="음성 명령 JSONL 로그 경로")
    args = parser.parse_args()
    print(json.dumps(summarize_voice_logs(args.log_jsonl), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
