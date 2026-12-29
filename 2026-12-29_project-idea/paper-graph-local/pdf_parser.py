"""PDF 논문에서 페이지/섹션 구조를 추출하는 파서 모듈.

페이지 번호를 원문과 1:1로 유지하는 것이 핵심이며, 이렇게 해야Later LLM이 인용하는
근거 페이지(evidence_page) 값이 실제 문서 위치와 어긋나지 않는다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "PageContent",
    "SectionItem",
    "ParsedDocument",
    "extract_pdf_pages",
    "is_section_heading",
    "detect_sections",
    "parse_pdf_document",
    "format_document_for_prompt",
]

MAX_HEADING_CHARS = 80
MAX_CONSECUTIVE_BLANK_LINES = 2
DEFAULT_SECTION_TITLE = "Overview"

# '1. Introduction', '2.1 Method' 처럼 번호가 붙은 제목 형태
NUMBERED_HEADING_PATTERN = re.compile(r"^\d{1,2}(?:\.\d{1,2}){0,2}\.?\s+[A-Z].*$")

# 번호 없이 단독으로 등장하는 흔한 학술 논문 섹션 이름
STANDALONE_HEADINGS = frozenset(
    {
        "abstract",
        "introduction",
        "background",
        "related work",
        "related studies",
        "method",
        "methodology",
        "approach",
        "architecture",
        "system design",
        "experiments",
        "experiment",
        "evaluation",
        "results",
        "results and discussion",
        "discussion",
        "limitations",
        "conclusion",
        "conclusions",
        "references",
        "appendix",
    }
)


@dataclass
class PageContent:
    """한 페이지의 원본 텍스트와 원문 페이지 번호."""

    page_number: int
    raw_text: str


@dataclass
class SectionItem:
    """제목으로 인식된 구간의 제목과 본문."""

    title: str
    page_number: int
    content: str


@dataclass
class ParsedDocument:
    """파싱 결과 전체: 페이지 목록과 섹션 목록을 함께 보관한다."""

    file_name: str
    file_path: str
    total_pages: int
    pages: list[PageContent]
    sections: list[SectionItem]


def normalize_text(raw_text: str) -> str:
    """줄 끝 공백과 과도한 빈 줄을 정리해 읽기 쉬운 텍스트로 만든다."""
    unified = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned: list[str] = []
    blank_count = 0
    for line in unified.split("\n"):
        stripped_line = line.rstrip()
        if not stripped_line.strip():
            blank_count += 1
            # 빈 줄이 몰리면 대체로 레이아웃 여백이므로 압축해 노이즈를 줄인다
            if blank_count > MAX_CONSECUTIVE_BLANK_LINES:
                continue
        else:
            blank_count = 0
        cleaned.append(stripped_line)
    return "\n".join(cleaned).strip()


def extract_pdf_pages(pdf_path: Path) -> list[PageContent]:
    """PDF 파일을 페이지별로 나누어 텍스트를 추출한다."""
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF 파일을 찾을 수 없습니다: {pdf_path}")

    try:
        from pypdf import PdfReader
    except ImportError as error:
        raise ImportError(
            "PDF 파싱에는 'pypdf' 패키지가 필요합니다. 터미널에서 'pip install pypdf' 로 설치해주세요."
        ) from error

    reader = PdfReader(str(pdf_path))
    pages: list[PageContent] = []
    # 빈 페이지라도 건너뛰지 않는다: 페이지 번호 어긋남이 생기면 근거 페이지 인용이 깨진다
    for index, pdf_page in enumerate(reader.pages, start=1):
        extracted = pdf_page.extract_text() or ""
        pages.append(PageContent(page_number=index, raw_text=normalize_text(extracted)))
    return pages


def is_section_heading(line: str) -> bool:
    """줄 하나가 논문 섹션 제목으로 보이는지 판정한다."""
    candidate = line.strip()
    if not candidate or len(candidate) > MAX_HEADING_CHARS:
        return False

    # 제목 끝의 마침표는 흔한 추출 노이즈이므로 제거하고 비교한다
    normalized = candidate.rstrip(".").strip()
    if normalized.lower() in STANDALONE_HEADINGS:
        return True
    return bool(NUMBERED_HEADING_PATTERN.match(normalized))


def detect_sections(pages: list[PageContent]) -> list[SectionItem]:
    """페이지를 순회하며 제목을 기준으로 본문을 구분한다."""
    if not pages:
        return []

    sections: list[SectionItem] = []
    current_title = DEFAULT_SECTION_TITLE
    current_page = pages[0].page_number
    body_lines: list[str] = []

    for page in pages:
        for raw_line in page.raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                if body_lines:
                    body_lines.append("")
                continue
            if is_section_heading(line):
                body = "\n".join(body_lines).strip()
                if body:
                    sections.append(SectionItem(current_title, current_page, body))
                current_title = line
                current_page = page.page_number
                body_lines = []
                continue
            body_lines.append(line)

    # 마지막 제목 이후의 남은 본문을 마저 저장한다
    body = "\n".join(body_lines).strip()
    if body:
        sections.append(SectionItem(current_title, current_page, body))
    return sections


def parse_pdf_document(pdf_path: Path) -> ParsedDocument:
    """PDF 경로를 받아 페이지와 섹션이 채워진 문서 객체를 만든다."""
    pages = extract_pdf_pages(pdf_path)
    return ParsedDocument(
        file_name=pdf_path.name,
        file_path=str(pdf_path),
        total_pages=len(pages),
        pages=pages,
        sections=detect_sections(pages),
    )


def format_document_for_prompt(document: ParsedDocument, max_chars: int) -> str:
    """문서에 '[Page N]' 표시자를 붙여 LLM 프롬프트용 문자열로 만든다."""
    header = f"문서: {document.file_name}\n총 페이지 수: {document.total_pages}"
    chunks = [header]
    for page in document.pages:
        body = page.raw_text.strip() or "(추출된 텍스트 없음)"
        # 표시자를 페이지 본문 앞에 붙여 LLM이 evidence_page 를 정확히 고르게 한다
        chunks.append(f"[Page {page.page_number}]\n{body}")

    formatted = "\n\n".join(chunks)
    if len(formatted) <= max_chars:
        return formatted

    notice = f"\n\n... [문서가 길어 {max_chars}자 이후 내용은 생략되었습니다]"
    limit = max(0, max_chars - len(notice))
    truncated = formatted[:limit]
    # 문장 중간에서 자르지 않고 마지막 단락 경계에서 끊어 가독성을 지킨다
    last_break = truncated.rfind("\n\n")
    if last_break > 0:
        truncated = truncated[:last_break]
    return truncated + notice
