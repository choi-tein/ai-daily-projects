"""paper-graph-local의 그래프 저장소 모듈.

표준 라이브러리 sqlite3만 사용하므로 별도 DB 서버 없이도 결과를 재현할 수 있다.
저장 단위는 "문서 한 편"이고, 문서가 삭제되면 그 안의 노드/관계도 함께 지워지도록
외래키 CASCADE를 사용한다.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from llm_extractor import KnowledgeGraph
from pdf_parser import ParsedDocument

__all__ = [
    "initialize_database",
    "save_graph_to_sqlite",
    "load_graph_summary",
    "fetch_document_graph",
]

CREATE_DOCUMENTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name TEXT,
    file_path TEXT UNIQUE,
    total_pages INTEGER,
    summary TEXT,
    created_at TEXT
)
"""

CREATE_NODES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER,
    node_key TEXT,
    label TEXT,
    node_type TEXT,
    summary TEXT,
    evidence_page INTEGER,
    FOREIGN KEY (document_id) REFERENCES documents (id) ON DELETE CASCADE
)
"""

CREATE_EDGES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER,
    source_key TEXT,
    target_key TEXT,
    relation TEXT,
    description TEXT,
    evidence_page INTEGER,
    FOREIGN KEY (document_id) REFERENCES documents (id) ON DELETE CASCADE
)
"""

# 문서별 조회와 삭제jo인 조인이 잦으므로 검색 비용을 줄이기 위한 보조 인덱스.
CREATE_NODE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_nodes_document_id ON nodes (document_id)
"""

CREATE_EDGE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_edges_document_id ON edges (document_id)
"""

UPSERT_DOCUMENT_SQL = """
INSERT INTO documents (file_name, file_path, total_pages, summary, created_at)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(file_path) DO UPDATE SET
    file_name = excluded.file_name,
    total_pages = excluded.total_pages,
    summary = excluded.summary,
    created_at = excluded.created_at
"""

INSERT_NODE_SQL = """
INSERT INTO nodes (document_id, node_key, label, node_type, summary, evidence_page)
VALUES (?, ?, ?, ?, ?, ?)
"""

INSERT_EDGE_SQL = """
INSERT INTO edges (document_id, source_key, target_key, relation, description, evidence_page)
VALUES (?, ?, ?, ?, ?, ?)
"""


def initialize_database(connection: sqlite3.Connection) -> None:
    """테이블 3개를 만들고 외래키 검사를 켠다.

    sqlite는 연결마다 외래키가 기본적으로 꺼져 있으므로, CASCADE가 조용히
    무시되지 않도록 연결 시점에 PRAGMA를 명시적으로 활성화한다.
    """
    connection.execute("PRAGMA foreign_keys = ON")
    for statement in (
        CREATE_DOCUMENTS_TABLE_SQL,
        CREATE_NODES_TABLE_SQL,
        CREATE_EDGES_TABLE_SQL,
        CREATE_NODE_INDEX_SQL,
        CREATE_EDGE_INDEX_SQL,
    ):
        connection.execute(statement)
    connection.commit()


def _open_connection(db_path: Path) -> sqlite3.Connection:
    """DB 파일을 열고 스키마를 확인한 연결을 반환한다.

    row_factory를 지정하면 컬럼 이름으로 값을 읽을 수 있어 인덱스 실수를 줄일 수 있다.
    """
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    initialize_database(connection)
    return connection


def _read_value(record: Any, field_names: tuple[str, ...], default: Any = None) -> Any:
    """객체 속성과 딕셔너리 키 양쪽에서 첫 번째로 찾는 필드 값을 돌려준다.

    추출기가 노드/관계를 객체로도 dict로도 반환할 수 있으므로 별칭을 허용해
    저장 로직이 데이터 구조 변화에 바로 깨지지 않게 한다.
    """
    for field_name in field_names:
        if isinstance(record, dict) and field_name in record:
            return record[field_name]
        value = getattr(record, field_name, None)
        if value is not None:
            return value
    return default


def _to_optional_int(value: Any) -> int | None:
    """페이지 번호처럼 정수가 아닌 값은 None으로 저장해 삽입 실패를 막는다."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _current_timestamp() -> str:
    """정렬과 비교가 쉬운 UTC ISO8601 문자열을 만든다."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _build_node_rows(document_id: int, nodes: Iterable[Any]) -> list[tuple[Any, ...]]:
    """노드 객체들을 INSERT 행 튜플 목록으로 변환한다."""
    rows: list[tuple[Any, ...]] = []
    for index, node in enumerate(nodes, start=1):
        node_key = _read_value(node, ("node_key", "key", "id"), default=f"node-{index}")
        rows.append(
            (
                document_id,
                str(node_key),
                str(_read_value(node, ("label", "name", "title"), default=node_key)),
                str(_read_value(node, ("node_type", "type", "category"), default="concept")),
                str(_read_value(node, ("summary", "description", "detail"), default="")),
                _to_optional_int(_read_value(node, ("evidence_page", "page", "page_number"))),
            )
        )
    return rows


def _build_edge_rows(document_id: int, edges: Iterable[Any]) -> list[tuple[Any, ...]]:
    """관계 객체들을 INSERT 행 튜플 목록으로 변환한다."""
    rows: list[tuple[Any, ...]] = []
    for edge in edges:
        rows.append(
            (
                document_id,
                str(_read_value(edge, ("source_key", "source", "from_node", "src"), default="")),
                str(_read_value(edge, ("target_key", "target", "to_node", "dst"), default="")),
                str(_read_value(edge, ("relation", "predicate", "label"), default="related_to")),
                str(_read_value(edge, ("description", "summary", "detail"), default="")),
                _to_optional_int(_read_value(edge, ("evidence_page", "page", "page_number"))),
            )
        )
    return rows


def _replace_document_row(connection: sqlite3.Connection, document: ParsedDocument) -> int:
    """같은 파일 경로의 문서를 갱신하고 document_id를 반환한다.

    같은 PDF를 두 번 분석해도 노드/관계가 중복 누적되지 않도록,
    기존 document_id의 자식 행을 먼저 지운 뒤 문서 행을 upsert 한다.
    """
    file_path = str(_read_value(document, ("file_path", "path"), default=""))
    existing_row = connection.execute(
        "SELECT id FROM documents WHERE file_path = ?", (file_path,)
    ).fetchone()
    if existing_row is not None:
        existing_id = int(existing_row["id"])
        connection.execute("DELETE FROM nodes WHERE document_id = ?", (existing_id,))
        connection.execute("DELETE FROM edges WHERE document_id = ?", (existing_id,))

    connection.execute(
        UPSERT_DOCUMENT_SQL,
        (
            str(_read_value(document, ("file_name", "name"), default=Path(file_path).name)),
            file_path,
            _to_optional_int(_read_value(document, ("total_pages", "page_count"))),
            str(_read_value(document, ("summary", "abstract"), default="")),
            _current_timestamp(),
        ),
    )
    stored_row = connection.execute(
        "SELECT id FROM documents WHERE file_path = ?", (file_path,)
    ).fetchone()
    return int(stored_row["id"])


def save_graph_to_sqlite(
    db_path: Path, document: ParsedDocument, graph: KnowledgeGraph
) -> int:
    """문서와 지식 그래프를 SQLite에 저장하고 document_id를 반환한다.

    모든 쓰기를 하나의 트랜잭션으로 묶는 이유는, 중간에 예외가 나면
    노드만 들어가고 관계가 없는 반쪽 데이터가 남는 것을 막기 위해서다.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = _open_connection(db_path)
    document_id = 0
    try:
        with connection:  # 정상 종료 시 커밋, 예외 발생 시 자동 롤백
            document_id = _replace_document_row(connection, document)
            node_rows = _build_node_rows(document_id, _read_value(graph, ("nodes",), default=[]) or [])
            edge_rows = _build_edge_rows(document_id, _read_value(graph, ("edges", "relationships"), default=[]) or [])
            if node_rows:
                connection.executemany(INSERT_NODE_SQL, node_rows)
            if edge_rows:
                connection.executemany(INSERT_EDGE_SQL, edge_rows)
    finally:
        connection.close()
    return document_id


def load_graph_summary(db_path: Path) -> dict[str, int]:
    """저장된 문서/노드/관계 개수를 셀로 반환해 저장 상태를 빠르게 확인한다."""
    connection = _open_connection(db_path)
    try:
        counts = {
            table_name: int(
                connection.execute(f"SELECT COUNT(*) AS total FROM {table_name}").fetchone()["total"]
            )
            for table_name in ("documents", "nodes", "edges")
        }
    finally:
        connection.close()
    return counts


def fetch_document_graph(db_path: Path, file_path: str) -> dict[str, object]:
    """문서 행과 노드/관계 목록을 묶어 반환한다.

    저장 결과가 의도대로 들어갔는지 검증하고, 이후 조회 작업의 출발점으로
    쓰기 위해 한 번에 끌어오는 용도다.
    """
    connection = _open_connection(db_path)
    try:
        document_row = connection.execute(
            "SELECT * FROM documents WHERE file_path = ?", (file_path,)
        ).fetchone()
        if document_row is None:
            return {"document": None, "nodes": [], "edges": []}
        document_id = int(document_row["id"])
        node_rows = connection.execute(
            "SELECT * FROM nodes WHERE document_id = ? ORDER BY id", (document_id,)
        ).fetchall()
        edge_rows = connection.execute(
            "SELECT * FROM edges WHERE document_id = ? ORDER BY id", (document_id,)
        ).fetchall()
    finally:
        connection.close()
    return {
        "document": dict(document_row),
        "nodes": [dict(row) for row in node_rows],
        "edges": [dict(row) for row in edge_rows],
    }
