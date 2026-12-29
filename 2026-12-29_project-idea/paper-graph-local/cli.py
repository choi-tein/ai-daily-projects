"""paper-graph-local 명령행 진입점.

PDF 파일 하나를 받아 본문 추출 -> 지식그래프 생성 -> 저장까지 한 번에
실행하는 전체 파이프라인을 연결하고, 저장 결과물을 한국어 문구로 요약해
출력하는 역할을 담당한다.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from config import (
    DEFAULT_GRAPH_JSON_FILENAME,
    DEFAULT_MARKDOWN_FILENAME,
    DEFAULT_SQLITE_FILENAME,
    build_default_config,
    validate_config,
)
from graph_store import load_graph_summary, save_graph_to_sqlite
from llm_extractor import extract_knowledge_graph
from markdown_exporter import save_graph_as_json, save_markdown_summary
from pdf_parser import parse_pdf_document


def build_argument_parser() -> argparse.ArgumentParser:
    """명령행 인자를 정의한 파서를 만들어 반환한다."""
    parser = argparse.ArgumentParser(
        prog="paper-graph-local",
        description="PDF 논문에서 지식그래프를 만들어 로컬에 저장하는 도구",
    )
    parser.add_argument("--pdf", required=True, type=Path, help="분석할 PDF 파일 경로")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="결과물 저장 폴더 (기본값: output)",
    )
    parser.add_argument(
        "--llm-url",
        type=str,
        default=None,
        help="OpenAI 호환 LLM API 기본 URL",
    )
    parser.add_argument(
        "--llm-model",
        type=str,
        default=None,
        help="사용할 LLM 모델 ID",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="로컬 LLM 서버 없이 테스트용 목(mock) 추출기 사용",
    )
    return parser


def count_items(items: Any) -> int:
    """개수를 세는 대상이 None이거나 길이를support하지 않아도 0을 돌려주게 방어한다."""
    if items is None:
        return 0
    try:
        return len(items)
    except TypeError:
        return 0


def run_pipeline(
    pdf_path: Path,
    output_dir: Path,
    llm_url: str | None = None,
    llm_model: str | None = None,
    use_mock_llm: bool = False,
) -> dict[str, object]:
    """PDF 파싱부터 저장, 요약 조회까지 순서대로 실행하고 결과를 반환한다."""
    # 1. 기본 설정을 만들고 명령행 값으로 덮은 뒤 즉시 검증해 실패를 빨리 발견한다.
    config = build_default_config(pdf_path=pdf_path, output_dir=output_dir)
    if llm_url is not None:
        config.llm_base_url = llm_url
    if llm_model is not None:
        config.llm_model = llm_model
    config.use_mock_llm = use_mock_llm
    validate_config(config)

    # 2. PDF에서 본문과 페이지/섹션 구조를 추출한다.
    document = parse_pdf_document(config.pdf_path)

    # 3. 문서 내용을 바탕으로 지식그래프를 생성한다.
    graph = extract_knowledge_graph(document, config)

    # 4~6. 같은 그래프를 저장 형식별로 각각 남긴다.
    sqlite_path = config.output_dir / DEFAULT_SQLITE_FILENAME
    graph_json_path = config.output_dir / DEFAULT_GRAPH_JSON_FILENAME
    markdown_path = config.output_dir / DEFAULT_MARKDOWN_FILENAME

    document_id = save_graph_to_sqlite(sqlite_path, document, graph)
    save_graph_as_json(graph_json_path, document, graph)
    save_markdown_summary(markdown_path, document, graph)

    # 7. 실제로 저장된 내용을 다시 읽어 요약 개수를 확인한다.
    sqlite_counts = load_graph_summary(sqlite_path)

    return {
        "document_id": document_id,
        "total_pages": count_items(getattr(document, "pages", None)),
        "sections_count": count_items(getattr(document, "sections", None)),
        "nodes_count": count_items(getattr(graph, "nodes", None)),
        "edges_count": count_items(getattr(graph, "edges", None)),
        "sqlite_counts": dict(sqlite_counts) if isinstance(sqlite_counts, dict) else {},
        "output_files": {
            "sqlite": sqlite_path,
            "graph_json": graph_json_path,
            "markdown": markdown_path,
        },
    }


def print_pipeline_summary(result: dict[str, object]) -> None:
    """파이프라인 결과를 사용자가 읽기 쉬운 한국어 문장으로 출력한다."""
    output_files = result.get("output_files", {})
    print("지식그래프 생성이 완료되었습니다.")
    print(f"- 문서 ID: {result.get('document_id', '-')}")
    print(f"- 페이지 수: {result.get('total_pages', 0)}")
    print(f"- 섹션 수: {result.get('sections_count', 0)}")
    print(f"- 노드 수: {result.get('nodes_count', 0)}")
    print(f"- 엣지 수: {result.get('edges_count', 0)}")
    print("- 저장 파일:")
    print(f"  SQLite: {output_files.get('sqlite', '-')}")
    print(f"  JSON:   {output_files.get('graph_json', '-')}")
    print(f"  Markdown: {output_files.get('markdown', '-')}")
    print(f"- 저장소 요약 개수: {result.get('sqlite_counts', {})}")


def main() -> int:
    """명령행을 실행하고 종료 코드를 반환한다."""
    parser = build_argument_parser()
    args = parser.parse_args()

    try:
        result = run_pipeline(
            pdf_path=args.pdf,
            output_dir=args.output_dir,
            llm_url=args.llm_url,
            llm_model=args.llm_model,
            use_mock_llm=args.mock,
        )
    except FileNotFoundError as error:
        print(f"오류: 파일을 찾을 수 없습니다. 경로를 확인해 주세요. ({error})")
        return 1
    except ValueError as error:
        print(f"오류: 설정 값이 올바르지 않습니다. 값을 확인해 주세요. ({error})")
        return 1
    except RuntimeError as error:
        print(f"오류: 처리 중 문제가 발생했습니다. 잠시 후 다시 시도해 주세요. ({error})")
        return 1

    print_pipeline_summary(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
