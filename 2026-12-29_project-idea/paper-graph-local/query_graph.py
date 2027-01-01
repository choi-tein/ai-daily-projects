#!/usr/bin/env python3
"""paper-graph-local 마일스톤 2: SQLite 지식 그래프에서 키워드·다중 홉(1~2홉) 연관 노드를 탐색합니다."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any


def query_related_subgraph(
    db_path: Path,
    keyword: str,
    max_hops: int = 1,
    limit: int = 20,
) -> dict[str, Any]:
    """키워드에 일치하는 시작 노드와 지정된 홉 수 이내의 연결 엣지·노드를 반환합니다."""
    if not db_path.is_file():
        raise FileNotFoundError(f"그래프 DB를 찾을 수 없습니다: {db_path}")
    term = f"%{keyword.strip()}%"

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        seed_rows = conn.execute(
            "SELECT * FROM nodes WHERE label LIKE ? OR node_type LIKE ? LIMIT ?",
            (term, term, limit),
        ).fetchall()
        seed_ids = {row["node_key"] for row in seed_rows}
        visited_ids = set(seed_ids)
        frontier = set(seed_ids)
        collected_edges: list[dict[str, Any]] = []

        for _ in range(max(0, max_hops)):
            if not frontier:
                break
            placeholders = ",".join("?" for _ in frontier)
            params = list(frontier) + list(frontier)
            edge_rows = conn.execute(
                f"SELECT * FROM edges WHERE source_key IN ({placeholders}) OR target_key IN ({placeholders})",
                params,
            ).fetchall()
            next_frontier: set[str] = set()
            for row in edge_rows:
                edge_dict = dict(row)
                collected_edges.append(edge_dict)
                for neighbor in (edge_dict.get("source_key"), edge_dict.get("target_key")):
                    if neighbor and neighbor not in visited_ids:
                        visited_ids.add(neighbor)
                        next_frontier.add(neighbor)
            frontier = next_frontier

        nodes: list[dict[str, Any]] = []
        if visited_ids:
            placeholders = ",".join("?" for _ in visited_ids)
            node_rows = conn.execute(
                f"SELECT * FROM nodes WHERE node_key IN ({placeholders})",
                list(visited_ids),
            ).fetchall()
            nodes = [dict(row) for row in node_rows]

    return {
        "keyword": keyword,
        "max_hops": max_hops,
        "nodes": nodes,
        "edges": collected_edges,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="paper-graph-local SQLite 다중 홉 탐색 CLI")
    parser.add_argument("db_path", type=Path, help="paper_graph.db 경로")
    parser.add_argument("keyword", help="검색할 개념 키워드")
    parser.add_argument("--hops", type=int, default=1, help="탐색 홉 수 (기본 1)")
    args = parser.parse_args()
    print(json.dumps(query_related_subgraph(args.db_path, args.keyword, args.hops), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
