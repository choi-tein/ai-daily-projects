"""표준 라이브러리만으로 유효한 최소 2페이지 PDF를 생성해 CLI/pytest 테스트용 데이터를 만든다."""

from pathlib import Path


def escape_pdf_text(text: str) -> str:
    """PDF 리터럴 문자열에서 백슬래시와 괄호를 이스케이프한다(구문 오류 방지)."""
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_content_stream(lines: list[str]) -> bytes:
    """한 페이지의 텍스트 라인들을 Td 좌표 이동으로 배치한 콘텐츠 스트림을 만든다."""
    stream = bytearray(b"BT\n/F1 11 Tf\n1 0 0 rg\n")
    y_position = 760
    for index, line in enumerate(lines):
        # 첫 라인은 절대 위치, 이후 라인은 14pt 간격으로 Td 이동
        stream.extend(f"{50} {y_position} Td\n".encode("ascii"))
        stream.extend(f"({escape_pdf_text(line)}) Tj\n".encode("ascii"))
        y_position -= 14
    stream.extend(b"ET\n")
    return bytes(stream)


def build_minimal_pdf_bytes(pages_lines: list[list[str]]) -> bytes:
    """페이지별 텍스트 라인 목록으로 유효한 PDF 1.4 바이트열을 조립한다(xref 오프셋 정확 계산)."""
    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}

    def write_object(number: int, body: bytes) -> None:
        """객체 번호를 기록하며 본문 직전 byte 위치를 오프셋 표에 저장한다."""
        offsets[number] = len(pdf)
        pdf.extend(f"{number} 0 obj\n".encode("ascii"))
        pdf.extend(body)
        pdf.extend(b"\nendobj\n")

    # 페이지 객체와 콘텐츠 스트림은 짝수로 배치: 페이지 i -> 4+2i, 스트림 -> 5+2i
    for page_index, lines in enumerate(pages_lines):
        page_number = 4 + 2 * page_index
        stream_number = 5 + 2 * page_index
        content = build_content_stream(lines)
        page_body = (
            f"<</Type /Page\n/Parent 2 0 R\n/MediaBox [0 0 595 842]\n"
            f"/Resources <</Font <</F1 3 0 R>>>>\n/Contents {stream_number} 0 R>>".encode("ascii")
        )
        write_object(page_number, page_body)
        stream_body = b"<</Length " + str(len(content)).encode("ascii") + b" >>\nstream\n"
        pdf.extend(f"{stream_number} 0 obj\n".encode("ascii"))
        offsets[stream_number] = len(pdf)
        pdf.extend(stream_body + content + b"endstream\nendobj\n")

    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages_lines)))
    write_object(3, b"<</Type /Font\n/Subtype /Type1\n/BaseFont /Helvetica>>")
    write_object(2, f"<</Type /Pages\n/Kids [{kids}]\n/Count {len(pages_lines)}>>".encode("ascii"))
    write_object(1, b"<</Type /Catalog\n/Pages 2 0 R>>")

    # xref 테이블: 크로스레퍼런스 앞 위치를 startxref로 가리켜야 뷰어가 구조를 찾을 수 있다
    total_objects = 3 + 2 * len(pages_lines)
    xref_start = len(pdf)
    pdf.extend(f"xref\n0 {total_objects + 1}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for number in range(1, total_objects + 1):
        pdf.extend(f"{offsets[number]:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<</Size {total_objects + 1}\n/Root 1 0 R>>\n"
        f"startxref\n{xref_start}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)


def create_sample_research_pdf(output_path: Path) -> Path:
    """2페이지짜리 영문 기술 논문 샘플 PDF를 지정 경로에 저장하고 경로를 반환한다."""
    pages: list[list[str]] = [
        [
            "Local Knowledge Graphs for Technical Documents",
            "",
            "1. Introduction",
            "",
            "Retrieval-augmented generation often fails when answers span",
            "multiple chunks of a long technical paper. Flat chunking breaks",
            "the link between a method description and its reported numbers.",
            "We build a local knowledge graph on an RTX 4090 workstation so",
            "document metadata never leaves the user's machine.",
            "",
            "2. Method",
            "",
            "The pipeline parses PDF layout blocks and extracts triples in",
            "JSON format with three relation types: concept, claim, and",
            "limitation. A lightweight model labels spans, and the resulting",
            "graph is stored in a single SQLite file for fast local queries.",
        ],
        [
            "3. Evaluation",
            "",
            "On a 120-paper benchmark the graph improves multi-hop reasoning",
            "accuracy by 18 percent over plain chunk retrieval. Median query",
            "latency stays under 90 milliseconds on the local GPU node.",
            "",
            "4. Limitations",
            "",
            "Scanned PDFs still require OCR before extraction can start, and",
            "entity normalization remains difficult when the same concept",
            "appears with different abbreviations across sections.",
            "",
            "5. Conclusion",
            "",
            "A local SQLite-backed graph makes technical document retrieval",
            "both private and structurally aware at practical latency.",
        ],
    ]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(build_minimal_pdf_bytes(pages))
    return output_path


if __name__ == "__main__":
    saved_path = create_sample_research_pdf(Path("sample_data/sample_paper.pdf"))
    print(f"샘플 PDF 저장 완료: {saved_path}")
