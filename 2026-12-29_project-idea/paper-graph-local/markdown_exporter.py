"""paper-graph-local 분석 결과를 JSON과 마크다운 노트로 내보내는 모듈.

결과 파일을 남겨 두면 원본 PDF를 다시 열지 않고도
핵심 개념, 주장, 한계점과 그 사이의 관계를 바로 되짚을 수 있다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from llm_extractor import KnowledgeGraph
from pdf_parser import ParsedDocument

# 마크다운에 노드를 나열할 때 사용할 유형 순서와 한국어 제목.
NODE_TYPE_ORDER: tuple[str, ...] = ("concept", "claim", "limitation")
NODE_TYPE_HEADINGS: dict[str, str] = {
    "concept": "핵심 개념",
    "claim": "주장",
    "limitation": "한계점",
}
OTHER_NODE_HEADING: str = "그 외 항목"
EMPTY_PLACEHOLDER: str = "없음"


def _first_value(obj: Any, field_names: tuple[str, ...], default: Any = None) -> Any:
    """후보 이름 목록 중 실제로 값이 들어 있는 속성 하나를 찾아 반환한다.

    파서와 추출기의 속성 이름이 조금 달라도 내보내기가 깨지지 않게 보호하기 위한 헬퍼다.
    """
    for field_name in field_names:
        value = getattr(obj, field_name, None)
        if value is not None:
            return value
    return default


def _text(value: Any, fallback: str = "") -> str:
    """표시용 문자열을 만든다. None 값은 빈 문자열로 바꿔 표가 깨지는 것을 막는다."""
    return fallback if value is None else str(value)


def _page_label(value: Any) -> str:
    """근거 페이지를 표기용 짧은 문자열로 바꾼다. 정보가 없으면 '-' 로 표시한다."""
    return EMPTY_PLACEHOLDER if value in (None, "", 0) else str(value)


def _escape_cell(text: str) -> str:
    """마크다운 표에서 셀이 밀리지 않도록 파이프와 줄바꿈을 정리한다."""
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _document_name(document: ParsedDocument) -> str:
    return _text(_first_value(document, ("document_name", "name", "title")), "제목 없는 문서")


def _file_path(document: ParsedDocument) -> str:
    return _text(_first_value(document, ("file_path", "path", "source_path")))


def _total_pages(document: ParsedDocument) -> int:
    pages = _first_value(document, ("pages",), default=()) or ()
    value = _first_value(document, ("total_pages", "page_count"), len(pages))
    return int(value) if str(value).isdigit() else len(pages)


def _document_summary(document: ParsedDocument) -> str:
    return _text(_first_value(document, ("summary", "overview", "abstract")))


def _collect_sections(document: ParsedDocument) -> list[Any]:
    return list(_first_value(document, ("sections",), default=()) or ())


def _collect_nodes(graph: KnowledgeGraph) -> list[Any]:
    return list(_first_value(graph, ("nodes",), default=()) or ())


def _collect_edges(graph: KnowledgeGraph) -> list[Any]:
    return list(_first_value(graph, ("edges", "relations"), default=()) or ())


def _node_type(node: Any) -> str:
    """노드 유형을 소문자 문자열로 정규화한다. 알 수 없는 유형은 'other' 로 묶는다."""
    raw_type = _text(_first_value(node, ("node_type", "type", "kind", "category"))).strip().lower()
    return raw_type or "other"


def _group_nodes_by_type(nodes: list[Any]) -> dict[str, list[Any]]:
    """노드를 유형별로 묶어 두면 마크다운에서 주제별로 읽기 쉬워진다."""
    grouped: dict[str, list[Any]] = {}
    for node in nodes:
        grouped.setdefault(_node_type(node), []).append(node)
    return grouped


def _node_to_dict(node: Any) -> dict[str, Any]:
    """노드 하나를 JSON에 담기 좋은 단순한 딕셔너리로 바꾼다."""
    return {
        "type": _node_type(node),
        "label": _text(_first_value(node, ("label", "name", "title")), EMPTY_PLACEHOLDER),
        "summary": _text(_first_value(node, ("summary", "description", "detail"))),
        "evidence_page": _first_value(node, ("evidence_page", "page", "page_number")),
    }


def _edge_to_dict(edge: Any) -> dict[str, Any]:
    """관계 하나를 JSON에 담기 좋은 단순한 딕셔너리로 바꾼다."""
    return {
        "source_label": _text(_first_value(edge, ("source_label", "source"), EMPTY_PLACEHOLDER)),
        "relation": _text(_first_value(edge, ("relation", "relation_type", "label")), "관련"),
        "target_label": _text(_first_value(edge, ("target_label", "target"), EMPTY_PLACEHOLDER)),
        "description": _text(_first_value(edge, ("description", "summary"))),
        "evidence_page": _first_value(edge, ("evidence_page", "page", "page_number")),
    }


def _render_section_rows(sections: list[Any]) -> list[str]:
    rows: list[str] = []
    for section in sections:
        title = _text(_first_value(section, ("title", "name", "section_title")), "제목 없음")
        start_page = _page_label(_first_value(section, ("start_page", "page", "page_number")))
        rows.append(f"| {_escape_cell(title)} | {start_page} |")
    return rows


def _render_node_lines(nodes: list[Any]) -> list[str]:
    lines: list[str] = []
    for node in nodes:
        label = _text(_first_value(node, ("label", "name", "title")), "이름 없는 항목")
        summary = _text(_first_value(node, ("summary", "description", "detail")), "설명이 없습니다.")
        page = _page_label(_first_value(node, ("evidence_page", "page", "page_number")))
        lines.append(f"- **{label}**: {summary} (근거 페이지: {page})")
    return lines


def _render_edge_rows(edges: list[Any]) -> list[str]:
    rows: list[str] = []
    for edge in edges:
        source = _text(_first_value(edge, ("source_label", "source")), EMPTY_PLACEHOLDER)
        relation = _text(_first_value(edge, ("relation", "relation_type", "label")), "관련")
        target = _text(_first_value(edge, ("target_label", "target")), EMPTY_PLACEHOLDER)
        description = _text(_first_value(edge, ("description", "summary")), EMPTY_PLACEHOLDER)
        page = _page_label(_first_value(edge, ("evidence_page", "page", "page_number")))
        rows.append(f"| {source} | {relation} | {target} | {_escape_cell(description)} | {page} |")
    return rows


def save_graph_as_json(json_path: Path, document: ParsedDocument, graph: KnowledgeGraph) -> Path:
    """문서 정보와 지식 그래프를 읽기 좋은 JSON 파일로 저장하고 경로를 돌려준다."""
    json_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "document_name": _document_name(document),
        "file_path": _file_path(document),
        "total_pages": _total_pages(document),
        "summary": _document_summary(document),
        "nodes": [_node_to_dict(node) for node in _collect_nodes(graph)],
        "edges": [_edge_to_dict(edge) for edge in _collect_edges(graph)],
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return json_path


def render_markdown_summary(document: ParsedDocument, graph: KnowledgeGraph) -> str:
    """문서와 지식 그래프를 초보자도 읽기 쉬운 한국어 마크다운 노트로 바꾼다."""
    nodes = _collect_nodes(graph)
    edges = _collect_edges(graph)
    grouped_nodes = _group_nodes_by_type(nodes)
    source_path = _file_path(document)
    file_name = Path(source_path).name if source_path else EMPTY_PLACEHOLDER

    lines: list[str] = [
        f"# {_document_name(document)}",
        "",
        "## 문서 정보",
        "",
        f"- 파일 이름: `{file_name}`",
        f"- 전체 페이지 수: {_total_pages(document)}",
        f"- 추출된 노드 수: {len(nodes)}",
        f"- 추출된 관계 수: {len(edges)}",
        "",
        "## 요약",
        "",
        _document_summary(document) or "요약이 아직 없습니다.",
        "",
        "## 문서 섹션",
        "",
    ]

    section_rows = _render_section_rows(_collect_sections(document))
    if section_rows:
        lines.append("| 섹션 제목 | 시작 페이지 |")
        lines.append("| --- | --- |")
        lines.extend(section_rows)
    else:
        lines.append("추출된 섹션이 없습니다.")
    lines.append("")

    ordered_types = list(NODE_TYPE_ORDER)
    ordered_types += sorted(set(grouped_nodes) - set(NODE_TYPE_ORDER))
    for node_type in ordered_types:
        heading = NODE_TYPE_HEADINGS.get(node_type, OTHER_NODE_HEADING)
        lines += [f"## {heading}", ""]
        node_lines = _render_node_lines(grouped_nodes.get(node_type, []))
        lines += node_lines if node_lines else [f"- {EMPTY_PLACEHOLDER}"]
        lines.append("")

    lines += ["## 관계 목록", ""]
    edge_rows = _render_edge_rows(edges)
    if edge_rows:
        lines.append("| 출발 항목 | 관계 | 도착 항목 | 설명 | 근거 페이지 |")
        lines.append("| --- | --- | --- | --- | --- |")
        lines.extend(edge_rows)
    else:
        lines.append("추출된 관계가 없습니다.")
    lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def save_markdown_summary(markdown_path: Path, document: ParsedDocument, graph: KnowledgeGraph) -> Path:
    """마크다운 요약 노트를 UTF-8 파일로 저장하고 경로를 돌려준다."""
    markdown_path.parent.mkdir(parents=True, exist_ok=True)
    markdown_path.write_text(
        render_markdown_summary(document, graph),
        encoding="utf-8",
    )
    return markdown_path

def _text(value: Any, fallback: str = "") -> str:
    """표시용 문자열을 만든다. None 값은 빈 문자열로 바꿔 표가 깨지지 않게 한다."""
    return fallback if value is None else str(value)

def _page_label(value: Any) -> str:
    """근거 페이지를 표기용 문자열로 바꾼다. 정보가 없으면 '-' 로 표시한다."""
    return EMPTY_PLACEHOLDER if value in (None, "", 0) else str(value)
