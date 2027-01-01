#!/usr/bin/env python3
"""syswatch_agent 마일스톤 2: 저장된 JSON 덤프 파일을 분석해 피크 지표와 경보 요약을 출력합니다."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def summarize_dump_dict(payload: dict[str, Any]) -> dict[str, Any]:
    """단일 syswatch_dump JSON 객체에서 핵심 피크 수치를 추출합니다."""
    event = payload.get("event") or {}
    snapshots = payload.get("snapshots") or []

    peak_cpu = max((float(s.get("cpu_usage_percent", 0.0)) for s in snapshots), default=0.0)
    peak_ram = max(
        (float((s.get("memory") or {}).get("used_percent", 0.0)) for s in snapshots),
        default=0.0,
    )
    gpu_values = [
        float(s["gpu"]["memory_used_percent"])
        for s in snapshots
        if isinstance(s.get("gpu"), dict) and "memory_used_percent" in s["gpu"]
    ]
    peak_vram = max(gpu_values) if gpu_values else None

    return {
        "timestamp_unix_secs": event.get("timestamp_unix_secs"),
        "sustained_secs": event.get("sustained_secs"),
        "reasons": event.get("reasons") or [],
        "snapshot_count": len(snapshots),
        "peak_cpu_percent": round(peak_cpu, 2),
        "peak_ram_percent": round(peak_ram, 2),
        "peak_vram_percent": round(peak_vram, 2) if peak_vram is not None else None,
    }


def analyze_dump_directory(dump_dir: Path) -> list[dict[str, Any]]:
    """지정 폴더 안의 모든 syswatch_dump_*.json 파일을 최신순으로 요약합니다."""
    if not dump_dir.exists():
        return []
    results: list[dict[str, Any]] = []
    for path in sorted(dump_dir.glob("syswatch_dump_*.json"), reverse=True):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        summary = summarize_dump_dict(payload)
        summary["file"] = path.name
        results.append(summary)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="syswatch_agent JSON 덤프 요약 분석기")
    parser.add_argument("dump_dir", type=Path, help="syswatch_dump_*.json 파일이 있는 폴더")
    args = parser.parse_args()
    print(json.dumps(analyze_dump_directory(args.dump_dir), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
