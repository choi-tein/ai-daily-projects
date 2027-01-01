#!/usr/bin/env python3
"""hybrid_rrf.py (마일스톤 2: BM25 + 벡터 RRF 병합) 단위·통합 테스트."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hybrid_rrf import (
    build_char_ngram_vector,
    cosine_similarity,
    fuse_with_rrf,
    hybrid_search,
    load_line_documents,
)


class TestHybridRrf(unittest.TestCase):
    def test_fuse_with_rrf_prefers_overlap_items(self) -> None:
        bm25 = [
            {"file_path": "a.txt", "line_number": 1, "snippet": "alpha", "score": 5.0},
            {"file_path": "b.txt", "line_number": 2, "snippet": "beta", "score": 4.0},
        ]
        vec = [
            {"file_path": "b.txt", "line_number": 2, "snippet": "beta", "score": 0.9},
            {"file_path": "c.txt", "line_number": 3, "snippet": "gamma", "score": 0.8},
        ]
        fused = fuse_with_rrf(bm25, vec, top_k=3)
        self.assertEqual(fused[0]["file_path"], "b.txt")
        self.assertEqual(fused[0]["bm25_rank"], 2)
        self.assertEqual(fused[0]["vector_rank"], 1)

    def test_cosine_similarity_korean_partial_match(self) -> None:
        vec_q = build_char_ngram_vector("역색인 검색")
        vec_hit = build_char_ngram_vector("BM25 역색인으로 빠른 검색을 구현")
        vec_miss = build_char_ngram_vector("완전 무관한 파이썬 설정")
        self.assertGreater(cosine_similarity(vec_q, vec_hit), cosine_similarity(vec_q, vec_miss))

    def test_load_line_documents_skips_hidden_and_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "valid.md").write_text("hello world\n", encoding="utf-8")
            (root / ".hidden").mkdir()
            (root / ".hidden" / "secret.txt").write_text("should ignore\n", encoding="utf-8")
            (root / "bin.dat").write_bytes(b"\x00\x01\x02hello")
            docs = load_line_documents(root)
            self.assertEqual(len(docs), 1)
            self.assertTrue(docs[0]["file_path"].endswith("valid.md"))

    def test_hybrid_search_end_to_end_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes.md").write_text("로컬 RTX 4090 GPU에서 BM25 하이브리드 검색\n", encoding="utf-8")
            (root / "other.md").write_text("오늘 점심 메뉴 기록\n", encoding="utf-8")
            result = hybrid_search(root, "BM25 하이브리드", top_k=2)
            for key in ("query", "elapsed_ms", "indexed_documents", "results"):
                self.assertIn(key, result)
            self.assertGreaterEqual(len(result["results"]), 1)
            self.assertTrue(result["results"][0]["file_path"].endswith("notes.md"))


if __name__ == "__main__":
    unittest.main()
