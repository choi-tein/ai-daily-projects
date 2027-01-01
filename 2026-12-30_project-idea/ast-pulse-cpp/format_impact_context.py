#!/usr/bin/env python3
"""ast-pulse-cpp 마일스톤 2: 심볼/호출 그래프 JSON을 에이전트 프롬프트용 압축 컨텍스트로 정리합니다."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def build_impact_prompt(graph_data: dict[str, Any], target_symbol: str, max_items: int = 20) -> str:
    """대상 심볼과 연결된 호출자·피호출자 목록만 골라 짧은 마크다운 블록을 생성합니다."""
    edges = graph_data.get("edges") or graph_data.get("calls") or []
    callers: list[str] = []
    callees: list[str] = []

    for edge in edges:
        src = str(edge.get("from") or edge.get("caller") or "")
        dst = str(edge.get("to") or edge.get("callee") or "")
        if dst == target_symbol and src and src not in callers:
            callers.append(src)
        if src == target_symbol and dst and dst not in callees:
            callees.append(dst)

    lines = [
        f"## 영향 범위 요약: `{target_symbol}`",
        f"- 호출하는 곳 ({len(callers)}건): " + (", ".join(callers[:max_items]) or "없음"),
        f"- 호출되는 곳 ({len(callees)}건): " + (", ".join(callees[:max_items]) or "없음"),
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="ast-pulse-cpp 영향 범위 프롬프트 생성기")
    parser.add_argument("graph_json", type=Path, help="ast-pulse 그래프 JSON 파일")
    parser.add_argument("symbol", help="영향 범위를 확인할 심볼 이름")
    args = parser.parse_args()
    data = json.loads(args.graph_json.read_text(encoding="utf-8"))
    print(build_impact_prompt(data, args.symbol))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
