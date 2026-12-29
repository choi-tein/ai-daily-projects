"""로컬 OpenAI 호환 LLM API를 호출해 지식 그래프 JSON을 추출하는 모듈."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from config import PipelineConfig, VALID_NODE_TYPES
from pdf_parser import ParsedDocument, format_document_for_prompt

DEFAULT_TEMPERATURE = 0.1
FALLBACK_NODE_TYPE = "concept"
ALLOWED_RELATIONS = ("supports", "limits", "requires", "uses", "contrasts")
CODE_FENCE_PATTERN = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


@dataclass
class GraphNode:
    """지식 그래프의 핵심 노드(개념, 주장, 한계점)."""

    node_id: str
    label: str
    node_type: str
    summary: str
    evidence_page: int


@dataclass
class GraphEdge:
    """노드 간 관계를 나타내는 방향성 엣지."""

    source_id: str
    target_id: str
    relation: str
    description: str
    evidence_page: int


@dataclass
class KnowledgeGraph:
    """문서 하나에서 추출한 전체 요약과 노드/엣지 묶음."""

    document_name: str
    summary: str
    nodes: list[GraphNode]
    edges: list[GraphEdge]


def build_extraction_messages(document: ParsedDocument, max_chars: int) -> list[dict[str, str]]:
    """OpenAI 호환 채팅 API에 보낼 시스템/사용자 메시지를 생성한다."""
    formatted_text = format_document_for_prompt(document, max_chars=max_chars)
    system_prompt = (
        "당신은 기술 논문과 스펙 문서에서 지식 그래프를 추출하는 도우미입니다. "
        "반드시 순수 JSON 객체만 반환하고 설명 문장이나 마크다운 코드 펜스를 붙이지 마세요. "
        "한국어로 summary와 description을 작성하되 한자나 일본어 문자는 쓰지 마세요."
    )
    user_prompt = (
        f"문서 이름: {document.file_name} (총 {document.total_pages}페이지)\n"
        "아래 문서 본문을 읽고 핵심 개념(concept), 주장(claim), 한계점(limitation)과 "
        "그 사이의 관계를 JSON으로 추출하세요.\n"
        "스키마:\n"
        "{\n"
        '  "summary": "문서 핵심 요약 3~4문장",\n'
        '  "nodes": [{"id": "n1", "label": "짧은 이름", "type": "concept|claim|limitation", '
        '"summary": "설명", "evidence_page": 1}],\n'
        '  "edges": [{"source": "n1", "target": "n2", '
        '"relation": "supports|limits|requires|uses|contrasts", '
        '"description": "관계 설명", "evidence_page": 1}]\n'
        "}\n\n"
        f"문서 본문:\n{formatted_text}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def extract_json_text(raw_response_text: str) -> str:
    """응답 문자열에서 코드 펜스를 제거하고 바깥쪽 JSON 객체 구간만 잘라낸다."""
    stripped_text = raw_response_text.strip()
    fence_match = CODE_FENCE_PATTERN.search(stripped_text)
    if fence_match is not None:
        candidate = fence_match.group(1).strip()
    else:
        candidate = stripped_text

    start_index = candidate.find("{")
    end_index = candidate.rfind("}")
    if start_index == -1 or end_index == -1 or end_index <= start_index:
        raise ValueError(
            "LLM 응답에서 JSON 객체({ ... })를 찾지 못했습니다. "
            "프롬프트 또는 모델 출력을 확인하세요."
        )
    return candidate[start_index : end_index + 1]


def clamp_evidence_page(raw_page: object, total_pages: int) -> int:
    """근거 페이지 번호를 1..total_pages 범위 안의 정수로 보정한다."""
    upper_bound = max(total_pages, 1)
    try:
        page_number = int(raw_page)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1
    if page_number < 1:
        return 1
    if page_number > upper_bound:
        return upper_bound
    return page_number


def parse_knowledge_graph(
    raw_json_text: str,
    document_name: str,
    total_pages: int,
) -> KnowledgeGraph:
    """JSON 문자열을 검증하고 KnowledgeGraph 데이터 구조로 변환한다."""
    try:
        payload = json.loads(raw_json_text)
    except json.JSONDecodeError as error:
        raise ValueError(f"지식 그래프 JSON 파싱에 실패했습니다: {error}") from error

    if not isinstance(payload, dict):
        raise ValueError("지식 그래프 최상위 JSON 값은 객체(dict)여야 합니다.")

    raw_nodes = payload.get("nodes")
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise ValueError("지식 그래프 JSON에 비어 있지 않은 'nodes' 배열이 필요합니다.")

    nodes: list[GraphNode] = []
    valid_node_ids: set[str] = set()
    for index, raw_node in enumerate(raw_nodes, start=1):
        if not isinstance(raw_node, dict):
            continue
        node_id = str(raw_node.get("id") or f"n{index}").strip()
        label = str(raw_node.get("label") or node_id).strip()
        raw_type = str(raw_node.get("type") or FALLBACK_NODE_TYPE).strip().lower()
        node_type = raw_type if raw_type in VALID_NODE_TYPES else FALLBACK_NODE_TYPE
        summary = str(raw_node.get("summary") or "").strip()
        evidence_page = clamp_evidence_page(raw_node.get("evidence_page", 1), total_pages)

        if node_id in valid_node_ids:
            continue
        valid_node_ids.add(node_id)
        nodes.append(
            GraphNode(
                node_id=node_id,
                label=label,
                node_type=node_type,
                summary=summary,
                evidence_page=evidence_page,
            )
        )

    if not nodes:
        raise ValueError("유효한 노드를 하나도 추출하지 못했습니다.")

    raw_edges = payload.get("edges") or []
    edges: list[GraphEdge] = []
    if isinstance(raw_edges, list):
        for raw_edge in raw_edges:
            if not isinstance(raw_edge, dict):
                continue
            source_id = str(raw_edge.get("source") or "").strip()
            target_id = str(raw_edge.get("target") or "").strip()
            # 존재하지 않는 노드를 가리키는 엣지는 그래프 무결성을 위해 제외한다.
            if source_id not in valid_node_ids or target_id not in valid_node_ids:
                continue
            relation = str(raw_edge.get("relation") or "uses").strip().lower()
            if relation not in ALLOWED_RELATIONS:
                relation = "uses"
            description = str(raw_edge.get("description") or "").strip()
            evidence_page = clamp_evidence_page(raw_edge.get("evidence_page", 1), total_pages)
            edges.append(
                GraphEdge(
                    source_id=source_id,
                    target_id=target_id,
                    relation=relation,
                    description=description,
                    evidence_page=evidence_page,
                )
            )

    summary_text = str(payload.get("summary") or "").strip()
    return KnowledgeGraph(
        document_name=document_name,
        summary=summary_text,
        nodes=nodes,
        edges=edges,
    )


def call_openai_compatible_api(
    messages: list[dict[str, str]],
    config: PipelineConfig,
) -> str:
    """표준 라이브러리 urllib로 로컬 OpenAI 호환 채팅 API를 호출한다."""
    endpoint_url = f"{config.llm_base_url.rstrip('/')}/chat/completions"
    request_payload = {
        "model": config.llm_model,
        "messages": messages,
        "temperature": DEFAULT_TEMPERATURE,
    }
    headers = {"Content-Type": "application/json"}
    if config.llm_api_key:
        headers["Authorization"] = f"Bearer {config.llm_api_key}"

    request = urllib.request.Request(
        endpoint_url,
        data=json.dumps(request_payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=config.request_timeout_seconds) as response:
            response_body = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        error_detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"로컬 LLM API HTTP 오류({error.code}): {error_detail[:300]}. "
            f"요청 주소({endpoint_url})와 모델 ID({config.llm_model})를 확인하세요."
        ) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(
            f"로컬 LLM API에 연결할 수 없습니다({endpoint_url}): {error}. "
            "서버가 실행 중인지 확인하거나 오프라인 테스트 시 --mock 옵션을 사용하세요."
        ) from error

    try:
        parsed_body = json.loads(response_body)
        return str(parsed_body["choices"][0]["message"]["content"])
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
        raise RuntimeError(f"LLM API 응답 형식이 예상과 다릅니다: {error}") from error


def extract_knowledge_graph_mock(document: ParsedDocument) -> KnowledgeGraph:
    """LLM 서버 없이 동작 검증을 할 수 있도록 섹션 기반 목 그래프를 만든다."""
    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []

    if not document.sections:
        nodes.append(
            GraphNode(
                node_id="n1",
                label=document.file_name,
                node_type="concept",
                summary="문서에서 별도 섹션 제목을 찾지 못해 문서 자체를 기본 개념으로 생성했습니다.",
                evidence_page=1,
            )
        )
    else:
        for index, section in enumerate(document.sections, start=1):
            lower_title = section.title.lower()
            if "limit" in lower_title:
                node_type = "limitation"
            elif any(keyword in lower_title for keyword in ("result", "eval", "conclusion")):
                node_type = "claim"
            else:
                node_type = "concept"

            snippet = " ".join(section.content.split())[:160]
            nodes.append(
                GraphNode(
                    node_id=f"n{index}",
                    label=section.title,
                    node_type=node_type,
                    summary=snippet or f"{section.title} 섹션 요약(목 데이터)",
                    evidence_page=clamp_evidence_page(section.page_number, document.total_pages),
                )
            )

        for idx in range(len(nodes) - 1):
            source_node = nodes[idx]
            target_node = nodes[idx + 1]
            relation = "limits" if target_node.node_type == "limitation" else "supports"
            edges.append(
                GraphEdge(
                    source_id=source_node.node_id,
                    target_id=target_node.node_id,
                    relation=relation,
                    description=f"{source_node.label}에서 {target_node.label}로 이어지는 흐름",
                    evidence_page=target_node.evidence_page,
                )
            )

    summary = (
        f"'{document.file_name}'({document.total_pages}페이지)에 대해 "
        f"목(mock) 추출기로 섹션 {len(nodes)}개 노드와 {len(edges)}개 관계를 생성했습니다."
    )
    return KnowledgeGraph(
        document_name=document.file_name,
        summary=summary,
        nodes=nodes,
        edges=edges,
    )


def extract_knowledge_graph(
    document: ParsedDocument,
    config: PipelineConfig,
) -> KnowledgeGraph:
    """설정에 따라 목 추출기 또는 로컬 OpenAI 호환 LLM API로 그래프를 추출한다."""
    if config.use_mock_llm:
        return extract_knowledge_graph_mock(document)

    messages = build_extraction_messages(document, max_chars=config.max_chars_per_chunk)
    raw_response = call_openai_compatible_api(messages, config)
    json_text = extract_json_text(raw_response)
    return parse_knowledge_graph(
        raw_json_text=json_text,
        document_name=document.file_name,
        total_pages=document.total_pages,
    )
