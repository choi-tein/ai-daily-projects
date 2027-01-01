#!/usr/bin/env python3
"""snap-dedup 마일스톤 2: 원본 크기와 저장 청크 크기를 비교해 중복 제거율과 절감 용량을 계산합니다."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def calculate_dedup_report(original_bytes: int, stored_bytes: int, chunk_count: int) -> dict[str, Any]:
    """중복 제거율(%), 절감 바이트, 평균 청크 크기를 반환합니다."""
    if original_bytes < 0 or stored_bytes < 0 or chunk_count < 0:
        raise ValueError("바이트 수와 청크 개수는 0 이상이어야 합니다.")
    saved_bytes = max(0, original_bytes - stored_bytes)
    ratio = (saved_bytes / original_bytes * 100.0) if original_bytes > 0 else 0.0
    avg_chunk = (stored_bytes / chunk_count) if chunk_count > 0 else 0.0
    return {
        "original_bytes": original_bytes,
        "stored_bytes": stored_bytes,
        "saved_bytes": saved_bytes,
        "dedup_ratio_percent": round(ratio, 2),
        "chunk_count": chunk_count,
        "avg_chunk_bytes": round(avg_chunk, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="snap-dedup 중복 제거율 계산기")
    parser.add_argument("stats_json", type=Path, help="original_bytes/stored_bytes/chunk_count JSON 파일")
    args = parser.parse_args()
    data = json.loads(args.stats_json.read_text(encoding="utf-8"))
    report = calculate_dedup_report(
        int(data.get("original_bytes", 0)),
        int(data.get("stored_bytes", 0)),
        int(data.get("chunk_count", 0)),
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
