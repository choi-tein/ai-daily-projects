"""분석 결과를 초심자 친화적인 마크다운 리포트로 조립하고 저장하는 모듈."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from duck_analyst.schema_profiler import TableProfile


def build_schema_summary_markdown(profiles: list[TableProfile]) -> str:
    """스캔한 테이블 목록의 이름, 형식, 행 수, 컬럼 구조를 마크다운 불릿으로 정리합니다."""
    if not profiles:
        return "_스캔된 데이터셋이 없습니다._"

    lines: list[str] = []
    for profile in profiles:
        column_descriptions = ", ".join(
            f"`{column.name}` ({column.data_type})" for column in profile.columns
        )
        lines.append(
            f"- **`{profile.table_name}`** (`{profile.file_format}`, {profile.row_count:,}행): "
            f"{column_descriptions}"
        )
    return "\n".join(lines)


def build_markdown_report(
    question: str,
    profiles: list[TableProfile],
    executed_sql: str,
    result_markdown_table: str,
    summary_lines: list[str],
    is_truncated: bool = False,
    model_name: str = "",
) -> str:
    """질문, 핵심 수치 3줄 요약, 결과 표, 재현용 SQL, 스키마 요약을 포함한 마크다운 문서를 만듭니다."""
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = [
        "# 로컬 데이터 분석 리포트",
        "",
        f"- **생성 시각**: {generated_at}",
    ]
    if model_name:
        lines.append(f"- **사용 모델**: `{model_name}`")
    lines.extend(
        [
            "",
            "## 1. 분석 질문",
            "",
            f"> {question.strip()}",
            "",
            "## 2. 핵심 수치 3줄 요약",
            "",
        ]
    )

    if summary_lines:
        for item in summary_lines[:3]:
            lines.append(f"- {item.strip()}")
    else:
        lines.append("- _요약 문장이 생성되지 않았습니다._")

    lines.extend(
        [
            "",
            "## 3. 조회 결과 표",
            "",
        ]
    )
    if is_truncated:
        lines.append("_안내: 결과가 최대 행 수 상한을 넘어 일부만 표시했습니다._")
        lines.append("")
    if result_markdown_table.strip():
        lines.append(result_markdown_table.strip())
    else:
        lines.append("_조회된 결과가 없습니다._")

    lines.extend(
        [
            "",
            "## 4. 재현 가능한 조회 문장 (SQL)",
            "",
            "아래 SQL을 그대로 복사해 DuckDB에서 같은 결과를 다시 확인할 수 있습니다.",
            "",
            "```sql",
            executed_sql.strip(),
            "```",
            "",
            "## 5. 스캔한 데이터셋 구조 요약",
            "",
            build_schema_summary_markdown(profiles),
            "",
            "---",
            "",
            "_이 문서는 `duck-analyst`가 자동으로 작성했습니다._",
            "",
        ]
    )
    return "\n".join(lines)


def save_markdown_report(output_path: Path, report_content: str) -> Path:
    """마크다운 리포트 내용을 UTF-8 파일로 저장하고 절대 경로를 반환합니다."""
    resolved_path = output_path.expanduser().resolve()
    resolved_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_path.write_text(report_content, encoding="utf-8")
    return resolved_path
