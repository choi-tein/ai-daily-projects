#!/usr/bin/env python3
"""wt-swarm 마일스톤 2: 현재 Git 저장소의 모든 worktree 상태(브랜치, 변경 파일 수)를 요약합니다."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any


def parse_worktree_list(porcelain_output: str) -> list[dict[str, str]]:
    """`git worktree list --porcelain` 출력을 구조화된 목록으로 변환합니다."""
    items: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for raw_line in porcelain_output.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                items.append(current)
                current = {}
            continue
        if " " in line:
            key, val = line.split(" ", 1)
            current[key] = val
        else:
            current[line] = "true"
    if current:
        items.append(current)
    return items


def summarize_worktrees(repo_path: Path) -> list[dict[str, Any]]:
    """각 worktree 폴더의 미커밋 변경 건수를 함께 조회해 JSON 요약으로 반환합니다."""
    proc = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=str(repo_path),
        text=True,
        capture_output=True,
        check=True,
    )
    summaries: list[dict[str, Any]] = []
    for entry in parse_worktree_list(proc.stdout):
        wt_path = Path(entry.get("worktree", ""))
        dirty_count = 0
        if wt_path.exists():
            status_proc = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=str(wt_path),
                text=True,
                capture_output=True,
                check=False,
            )
            dirty_count = len([l for l in status_proc.stdout.splitlines() if l.strip()])
        summaries.append(
            {
                "path": str(wt_path),
                "branch": entry.get("branch", "detached"),
                "dirty_files": dirty_count,
                "is_clean": dirty_count == 0,
            }
        )
    return summaries


def main() -> int:
    parser = argparse.ArgumentParser(description="wt-swarm worktree 상태 요약기")
    parser.add_argument("repo_path", type=Path, nargs="?", default=Path("."), help="대상 Git 저장소 경로")
    args = parser.parse_args()
    print(json.dumps(summarize_worktrees(args.repo_path), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
