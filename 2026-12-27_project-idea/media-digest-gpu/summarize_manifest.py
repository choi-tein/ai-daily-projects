#!/usr/bin/env python3
"""media-digest-gpu 마일스톤 2: manifest.json 무결성을 검증하고 마크다운 챕터 요약을 생성합니다."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def validate_manifest(manifest_path: Path) -> dict[str, Any]:
    """manifest.json에 적힌 키프레임·오디오 파일 존재 여부와 개수를 점검합니다."""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    base_dir = manifest_path.parent

    keyframes = data.get("keyframes") or []
    audio_chunks = data.get("audio_chunks") or []
    missing_files: list[str] = []

    for item in keyframes + audio_chunks:
        rel = item.get("file") or item.get("path") or ""
        if rel and not (base_dir / rel).exists():
            missing_files.append(str(rel))

    return {
        "keyframe_count": len(keyframes),
        "audio_chunk_count": len(audio_chunks),
        "missing_files": missing_files,
        "is_valid": len(missing_files) == 0,
    }


def render_chapter_markdown(manifest_path: Path) -> str:
    """키프레임과 오디오 청크 타임스탬프를 읽기 쉬운 마크다운 챕터 표로 변환합니다."""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    lines = [
        "# 영상 전처리 챕터 요약",
        "",
        f"- 원본 매니페스트: `{manifest_path.name}`",
        f"- 키프레임 수: {len(data.get('keyframes') or [])}",
        f"- 오디오 청크 수: {len(data.get('audio_chunks') or [])}",
        "",
        "| 구분 | 파일 | 시작 시각(초) |",
        "| --- | --- | --- |",
    ]
    for item in data.get("keyframes") or []:
        ts = item.get("timestamp_sec", item.get("timestamp", 0.0))
        lines.append(f"| 키프레임 | `{item.get('file', item.get('path', '-'))}` | {ts} |")
    for item in data.get("audio_chunks") or []:
        ts = item.get("start_sec", item.get("start", 0.0))
        lines.append(f"| 오디오 | `{item.get('file', item.get('path', '-'))}` | {ts} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="media-digest-gpu manifest 검증 및 요약기")
    parser.add_argument("manifest", type=Path, help="manifest.json 경로")
    parser.add_argument("--markdown", action="store_true", help="마크다운 챕터 표 출력")
    args = parser.parse_args()
    if args.markdown:
        print(render_chapter_markdown(args.manifest))
    else:
        print(json.dumps(validate_manifest(args.manifest), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
