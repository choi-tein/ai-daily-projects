#!/usr/bin/env python3
"""BM25(C++ CLI) 결과와 벡터(문자 n-gram TF-IDF 코사인) 결과를 RRF로 병합하는
hybrid_search 마일스톤 2 실행 스크립트입니다.

외부 임베딩 패키지 없이 표준 라이브러리만으로 바로 동작하며,
추후 PyTorch/ONNX Runtime 임베딩 백엔드를 연결하기 쉽게 함수 단위로 분리했습니다.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import time
from collections import Counter
from pathlib import Path
from typing import Any

# RRF(Reciprocal Rank Fusion) 순위 완화 상수 (일반적으로 60을 표준으로 사용)
DEFAULT_RRF_K = 60
IGNORED_DIRS = {".git", "build", "target", "__pycache__", ".pytest_cache", ".venv", "venv"}
MAX_INDEX_FILE_BYTES = 1_000_000
TOKEN_PATTERN = re.compile(r"[a-zA-Z0-9_]+|[가-힣]+")


def is_probably_binary(raw: bytes) -> bool:
    """앞부분에 널 바이트가 있으면 바이너리 파일로 판단합니다."""
    return b"\x00" in raw[:4096]


def build_char_ngram_vector(text: str, n: int = 3) -> Counter[str]:
    """한글·영문 부분 일치에 강한 문자 n-gram + 단어 토큰 벡터를 만듭니다."""
    normalized = re.sub(r"\s+", " ", text.lower()).strip()
    vector: Counter[str] = Counter()
    for word in TOKEN_PATTERN.findall(normalized):
        vector[f"w:{word}"] += 2
        if len(word) >= n:
            for idx in range(len(word) - n + 1):
                vector[f"c:{word[idx : idx + n]}"] += 1
    return vector


def cosine_similarity(vec_a: Counter[str], vec_b: Counter[str]) -> float:
    """두 희소 Counter 벡터의 코사인 유사도를 계산합니다."""
    if not vec_a or not vec_b:
        return 0.0
    if len(vec_a) > len(vec_b):
        vec_a, vec_b = vec_b, vec_a

    dot = sum(weight * vec_b.get(key, 0) for key, weight in vec_a.items())
    if dot == 0:
        return 0.0
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    return dot / (norm_a * norm_b)


def load_line_documents(target_dir: Path) -> list[dict[str, Any]]:
    """PROJECT_DECISIONS.md 제외 규칙을 지켜 텍스트 라인 문서를 수집합니다."""
    docs: list[dict[str, Any]] = []
    if not target_dir.exists():
        return docs

    for path in sorted(target_dir.rglob("*")):
        if not path.is_file():
            continue
        if any(part.startswith(".") or part in IGNORED_DIRS for part in path.relative_to(target_dir).parts):
            continue
        try:
            if path.stat().st_size > MAX_INDEX_FILE_BYTES:
                continue
            raw = path.read_bytes()
            if is_probably_binary(raw):
                continue
            text = raw.decode("utf-8", errors="ignore")
        except OSError:
            continue

        for line_no, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            docs.append(
                {
                    "file_path": str(path),
                    "line_number": line_no,
                    "snippet": stripped[:240],
                }
            )
    return docs


def run_bm25_cli(bm25_bin: Path, target_dir: Path, query: str, top_k: int) -> dict[str, Any]:
    """C++ bm25_cli 프로세스를 호출해 키워드 검색 상위 결과를 가져옵니다."""
    if not bm25_bin.is_file():
        return {"indexed_documents": 0, "results": []}

    proc = subprocess.run(
        [str(bm25_bin), str(target_dir), "--top-k", str(top_k)],
        input=f"{query}\n:quit\n",
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    if proc.returncode != 0:
        return {"indexed_documents": 0, "results": []}

    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    return {"indexed_documents": 0, "results": []}


def run_vector_search(docs: list[dict[str, Any]], query: str, top_k: int) -> list[dict[str, Any]]:
    """문자 n-gram 코사인 유사도 기반으로 상위 K개 문서를 반환합니다."""
    q_vec = build_char_ngram_vector(query)
    if not q_vec:
        return []

    scored: list[tuple[float, dict[str, Any]]] = []
    for doc in docs:
        d_vec = build_char_ngram_vector(doc["snippet"])
        sim = cosine_similarity(q_vec, d_vec)
        if sim > 0.0:
            scored.append((sim, {**doc, "score": round(sim, 4)}))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item for _, item in scored[:top_k]]


def fuse_with_rrf(
    bm25_results: list[dict[str, Any]],
    vector_results: list[dict[str, Any]],
    top_k: int,
    rrf_k: int = DEFAULT_RRF_K,
) -> list[dict[str, Any]]:
    """Reciprocal Rank Fusion(RRF)으로 BM25 순위와 벡터 순위를 하나로 병합합니다."""
    merged: dict[tuple[str, int], dict[str, Any]] = {}

    for rank, item in enumerate(bm25_results, start=1):
        key = (str(item["file_path"]), int(item["line_number"]))
        entry = merged.setdefault(
            key,
            {
                "file_path": key[0],
                "line_number": key[1],
                "snippet": item.get("snippet", ""),
                "score": 0.0,
                "bm25_rank": None,
                "vector_rank": None,
            },
        )
        entry["bm25_rank"] = rank
        entry["score"] += 1.0 / (rrf_k + rank)

    for rank, item in enumerate(vector_results, start=1):
        key = (str(item["file_path"]), int(item["line_number"]))
        entry = merged.setdefault(
            key,
            {
                "file_path": key[0],
                "line_number": key[1],
                "snippet": item.get("snippet", ""),
                "score": 0.0,
                "bm25_rank": None,
                "vector_rank": None,
            },
        )
        entry["vector_rank"] = rank
        entry["score"] += 1.0 / (rrf_k + rank)

    ranked = sorted(merged.values(), key=lambda x: x["score"], reverse=True)[:top_k]
    for entry in ranked:
        entry["score"] = round(entry["score"], 6)
    return ranked


def hybrid_search(
    target_dir: Path,
    query: str,
    top_k: int = 5,
    bm25_bin: Path | None = None,
    rrf_k: int = DEFAULT_RRF_K,
) -> dict[str, Any]:
    """BM25 + 벡터 검색 + RRF 병합을 실행해 PROJECT_DECISIONS.md 스키마로 반환합니다."""
    started = time.perf_counter()
    default_bin = Path(__file__).resolve().parent / "build" / "bm25_cli"
    cli_path = bm25_bin or default_bin

    candidate_k = max(top_k * 3, 10)
    bm25_payload = run_bm25_cli(cli_path, target_dir, query, candidate_k)
    docs = load_line_documents(target_dir)
    vector_results = run_vector_search(docs, query, candidate_k)
    fused = fuse_with_rrf(bm25_payload.get("results", []), vector_results, top_k, rrf_k=rrf_k)
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)

    return {
        "query": query,
        "elapsed_ms": elapsed_ms,
        "indexed_documents": max(int(bm25_payload.get("indexed_documents", 0)), len(docs)),
        "results": fused,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="BM25 + 벡터 RRF 하이브리드 검색 CLI")
    parser.add_argument("target_dir", type=Path, help="검색할 디렉터리 경로")
    parser.add_argument("query", help="검색 질의 문자열")
    parser.add_argument("--top-k", type=int, default=5, help="반환할 최대 결과 수")
    args = parser.parse_args()

    payload = hybrid_search(args.target_dir, args.query, top_k=max(1, args.top_k))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
