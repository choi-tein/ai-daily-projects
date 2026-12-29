"""paper-graph-local 파이프라인의 핵심 단계를 검증하는 테스트 모듈.

표준 라이브러리 unittest 만 사용하므로
`python -m unittest discover -s tests` 와 `pytest` 양쪽에서 실행할 수 있다.
"""

from __future__ import annotations

import json
import re
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

# 프로젝트 루트와 src 를 함께 경로에 넣어, 설치 여부와 무관하게
# `from paper_graph import ...` 가 동작하도록 한다.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
for _candidate_path in (PROJECT_ROOT, PROJECT_ROOT / "src"):
    if _candidate_path.is_dir() and str(_candidate_path) not in sys.path:
        sys.path.insert(0, str(_candidate_path))

from cli import run_pipeline  # noqa: E402
from config import PipelineConfig, validate_config  # noqa: E402
from create_sample_pdf import create_sample_research_pdf  # noqa: E402
from graph_store import load_graph_summary, save_graph_to_sqlite  # noqa: E402
from llm_extractor import extract_json_text, parse_knowledge_graph  # noqa: E402
from markdown_exporter import render_markdown_summary  # noqa: E402
from pdf_parser import is_section_heading, parse_pdf_document  # noqa: E402

EXPECTED_OUTPUT_FILE_NAMES = ("paper_graph.db", "paper_graph.json", "paper_summary.md")
EXPECTED_SECTION_TITLES = ("Introduction", "Method", "Limitations")
SAMPLE_TOTAL_PAGES = 2


def read_field(entity: Any, *candidate_names: str) -> Any:
    """dataclass 나 dict 에서 첫 번째로 찾은 필드 값을 돌려준다.

    필드 이름이 구현마다 다를 수 있어 후보 목록을 받아 순서대로 확인한다.
    """
    data = asdict(entity) if is_dataclass(entity) else dict(entity)
    for name in candidate_names:
        if name in data:
            return data[name]
    raise AssertionError(f"{candidate_names} 필드가 없는 개체입니다: {entity!r}")


def build_sample_graph_payload() -> dict[str, Any]:
    """LLM 응답 형태로 쓸 지식 그래프 JSON 을 만든다.

    정의되지 않은 node_type, 없는 노드를 가리키는 엣지,
    페이지 범위를 벗어난 근거 페이지를 일부러 섞어 정규화 동작을 검증한다.
    """
    return {
        "nodes": [
            {"id": "concept-transformer", "name": "Transformer", "node_type": "concept"},
            {"id": "claim-baseline", "name": "Baseline 대비 성능 우수", "node_type": "claim"},
            {"id": "misc-node", "name": "Undefined", "node_type": "unclassified"},
        ],
        "edges": [
            {
                "source": "concept-transformer",
                "target": "claim-baseline",
                "relation": "supports",
                "evidence_page": 2,
            },
            {
                "source": "concept-transformer",
                "target": "missing-node",
                "relation": "mentions",
                "evidence_page": 1,
            },
            {
                "source": "claim-baseline",
                "target": "concept-transformer",
                "relation": "derives_from",
                "evidence_page": 999,
            },
        ],
    }


def build_pipeline_config(pdf_path: Path, output_dir: Path) -> PipelineConfig:
    """테스트에 필요한 최소 항목만 채운 설정 객체를 만든다."""
    from config import build_default_config

    return build_default_config(pdf_path=pdf_path, output_dir=output_dir, use_mock_llm=True)


def collect_section_titles(document: Any) -> set[str]:
    """추출된 섹션 제목을 집합으로 모은다.

    섹션이 dict 로 전달되는 구현과 객체로 전달되는 구현 모두support해
    테스트가 내부 자료구조 변화에 흔들리지 않게 한다.
    """
    titles: set[str] = set()
    for section in document.sections:
        if isinstance(section, dict):
            titles.add(str(section.get("title", "")))
        else:
            titles.add(str(getattr(section, "title", "")))
    return titles


def read_sqlite_counts(database_path: Path) -> dict[str, int]:
    """DB 에서 표별 행 개수를 직접 세어 저장 멱등성을 검증한다.

    로더 API 에 의존하지 않고 저장 결과를 그대로 확인하기 위한 보조 함수.
    """
    counts: dict[str, int] = {}
    with sqlite3.connect(database_path) as connection:
        for table_name in ("documents", "nodes", "edges"):
            row = connection.execute(f"SELECT COUNT(*) FROM {table_name}").fetchone()
            counts[table_name] = int(row[0])
    return counts


class PipelineTest(unittest.TestCase):
    """설정 검증부터 파이프라인 실행까지의 기본 동작을 확인한다."""

    def test_validate_config_rejects_missing_or_non_pdf_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            base_directory = Path(temporary_directory)

            with self.assertRaises(FileNotFoundError):
                validate_config(build_pipeline_config(base_directory / "absent.pdf", base_directory))

            not_a_pdf = base_directory / "notes.txt"
            not_a_pdf.write_text("pdf 가 아닌 일반 텍스트 파일", encoding="utf-8")
            with self.assertRaises(ValueError):
                validate_config(build_pipeline_config(not_a_pdf, base_directory))

    def test_parse_pdf_document_extracts_pages_and_sections(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            document = parse_pdf_document(
                create_sample_research_pdf(Path(temporary_directory) / "sample.pdf")
            )

        self.assertEqual(document.total_pages, SAMPLE_TOTAL_PAGES)
        pages = getattr(document, "pages", None)
        if pages is not None:
            self.assertEqual(len(pages), SAMPLE_TOTAL_PAGES)

        titles = collect_section_titles(document)
        for expected_title in EXPECTED_SECTION_TITLES:
            self.assertTrue(
                any(expected_title in title for title in titles),
                f"'{expected_title}' 섹션이 추출된 제목 목록({titles})에 없습니다.",
            )

    def test_is_section_heading(self) -> None:
        self.assertTrue(is_section_heading("3. Method"))
        self.assertTrue(is_section_heading("Limitations"))
        self.assertFalse(is_section_heading(""))
        self.assertFalse(
            is_section_heading(
                "In this section we describe the overall architecture of the proposed model in detail."
            )
        )

    def test_extract_json_text_and_parse_knowledge_graph(self) -> None:
        payload = build_sample_graph_payload()
        raw_json = json.dumps(payload, ensure_ascii=False)
        fenced_response = f"```json\n{raw_json}\n```"

        json_text = extract_json_text(fenced_response)
        self.assertFalse(json_text.lstrip().startswith("```"))

        graph = parse_knowledge_graph(json_text, "sample_paper.pdf", total_pages=2)
        self.assertGreaterEqual(len(graph.nodes), 1)
        for node in graph.nodes:
            self.assertIn(node.node_type, ("concept", "claim", "limitation"))
            self.assertGreaterEqual(node.evidence_page, 1)
            self.assertLessEqual(node.evidence_page, 2)

        valid_ids = {node.node_id for node in graph.nodes}
        for edge in graph.edges:
            self.assertIn(edge.source_id, valid_ids)
            self.assertIn(edge.target_id, valid_ids)

    def test_save_and_reload_sqlite_graph_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            pdf_path = create_sample_research_pdf(temp_path / "sample.pdf")
            db_path = temp_path / "paper_graph.db"
            document = parse_pdf_document(pdf_path)
            graph = parse_knowledge_graph(
                json.dumps(build_sample_graph_payload(), ensure_ascii=False),
                document.file_name,
                document.total_pages,
            )

            save_graph_to_sqlite(db_path, document, graph)
            first_counts = load_graph_summary(db_path)

            save_graph_to_sqlite(db_path, document, graph)
            second_counts = load_graph_summary(db_path)

            self.assertEqual(first_counts["documents"], 1)
            self.assertEqual(first_counts, second_counts)

    def test_render_markdown_summary_contains_expected_sections(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            pdf_path = create_sample_research_pdf(Path(temp_dir) / "sample.pdf")
            document = parse_pdf_document(pdf_path)
            graph = parse_knowledge_graph(
                json.dumps(build_sample_graph_payload(), ensure_ascii=False),
                document.file_name,
                document.total_pages,
            )

            markdown_text = render_markdown_summary(document, graph)
            self.assertIn(document.file_name, markdown_text)
            self.assertIn("1", markdown_text)
            self.assertIn("2", markdown_text)

    def test_run_pipeline_mock_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            pdf_path = create_sample_research_pdf(temp_path / "sample.pdf")
            output_dir = temp_path / "out"

            result = run_pipeline(
                pdf_path=pdf_path,
                output_dir=output_dir,
                use_mock_llm=True,
            )

            self.assertEqual(result["total_pages"], 2)
            self.assertTrue((output_dir / "paper_graph.db").is_file())
            self.assertTrue((output_dir / "paper_graph.json").is_file())
            self.assertTrue((output_dir / "paper_summary.md").is_file())
            self.assertGreater((output_dir / "paper_summary.md").stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
