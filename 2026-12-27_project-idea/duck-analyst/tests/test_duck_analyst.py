"""duck_analyst 핵심 모듈과 CLI 종단 간 흐름을 검증하는 pytest 테스트."""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from duck_analyst.cli import main
from duck_analyst.llm_client import extract_sql_block, extract_summary_lines
from duck_analyst.report_writer import build_markdown_report, save_markdown_report
from duck_analyst.schema_profiler import (
    format_profiles_for_prompt,
    profile_directory,
    sanitize_table_name,
)
from duck_analyst.sql_executor import (
    UnsafeSQLError,
    execute_readonly_query,
    format_result_as_markdown,
    validate_readonly_sql,
)


def _create_sample_dataset(data_dir: Path) -> None:
    """테스트용 CSV 및 Parquet 파일을 data_dir에 생성합니다."""
    csv_path = data_dir / "metrics.csv"
    csv_path.write_text(
        "service_name,request_count,latency_ms\n"
        "api,100,40.5\n"
        "asr,25,210.0\n"
        "sql,60,120.2\n"
        "llm,40,305.4\n",
        encoding="utf-8",
    )

    parquet_path = data_dir / "summary_runs.parquet"
    con = duckdb.connect()
    try:
        con.execute(
            f"""
            COPY (
                SELECT service_name, request_count * 2 AS doubled_requests
                FROM read_csv_auto('{csv_path.as_posix()}')
            ) TO '{parquet_path.as_posix()}' (FORMAT PARQUET)
            """
        )
    finally:
        con.close()


def test_sanitize_table_name() -> None:
    """파일 이름이 안전한 SQL 테이블 식별자로 변환되는지 확인합니다."""
    assert sanitize_table_name(Path("server_metrics.csv")) == "server_metrics"
    assert sanitize_table_name(Path("My-Log File.parquet")) == "my_log_file"
    assert sanitize_table_name(Path("2026_metrics.csv")) == "t_2026_metrics"


def test_profile_directory_csv_and_parquet(tmp_path: Path) -> None:
    """CSV와 Parquet 파일을 스캔해 스키마, 행 수, 상위 3개 샘플 행을 추출하는지 확인합니다."""
    _create_sample_dataset(tmp_path)
    profiles = profile_directory(tmp_path, sample_limit=3)

    assert len(profiles) == 2
    by_name = {profile.table_name: profile for profile in profiles}
    assert "metrics" in by_name
    assert "summary_runs" in by_name
    assert by_name["metrics"].row_count == 4
    assert len(by_name["metrics"].sample_rows) == 3

    prompt_text = format_profiles_for_prompt(profiles)
    assert "metrics" in prompt_text
    assert "summary_runs" in prompt_text


def test_validate_readonly_sql_allows_select_and_with() -> None:
    """안전한 SELECT/WITH 쿼리와 주석 내 금지어는 허용되는지 확인합니다."""
    assert validate_readonly_sql("SELECT * FROM metrics;") == "SELECT * FROM metrics"
    cte_sql = "/* DROP TABLE metrics */ WITH c AS (SELECT 1 AS x) SELECT * FROM c"
    assert validate_readonly_sql(cte_sql).startswith("/* DROP")


@pytest.mark.parametrize(
    "bad_sql",
    [
        "",
        "   ",
        "DROP TABLE metrics",
        "DELETE FROM metrics WHERE request_count > 10",
        "SELECT 1; DROP TABLE metrics",
        "INSERT INTO metrics VALUES ('x', 1, 1.0)",
    ],
)
def test_validate_readonly_sql_blocks_dangerous_queries(bad_sql: str) -> None:
    """위험한 쓰기·다중 문장 SQL이 UnsafeSQLError로 차단되는지 확인합니다."""
    with pytest.raises(UnsafeSQLError):
        validate_readonly_sql(bad_sql)


def test_execute_readonly_query_and_truncation(tmp_path: Path) -> None:
    """최대 행 수 제한(max_rows)과 마크다운 표 변환이 정확히 동작하는지 확인합니다."""
    _create_sample_dataset(tmp_path)
    profiles = profile_directory(tmp_path)

    result = execute_readonly_query(
        profiles,
        "SELECT service_name, request_count FROM metrics ORDER BY request_count DESC",
        max_rows=2,
    )
    assert result.is_truncated is True
    assert len(result.rows) == 2

    markdown_table = format_result_as_markdown(result)
    assert "| service_name | request_count |" in markdown_table
    assert "| api | 100 |" in markdown_table


def test_extract_sql_and_summary_helpers() -> None:
    """코드 펜스 SQL 추출과 3줄 불릿 정제가 정상 동작하는지 확인합니다."""
    raw_sql = "다음 쿼리를 실행하세요.\n```sql\nSELECT 1 AS count;\n```"
    assert extract_sql_block(raw_sql) == "SELECT 1 AS count;"

    raw_summary = "- 첫 번째 핵심 수치\n2. 두 번째 핵심 수치\n* 세 번째 핵심 수치\n- 네 번째 줄은 제외"
    lines = extract_summary_lines(raw_summary, max_lines=3)
    assert lines == ["첫 번째 핵심 수치", "두 번째 핵심 수치", "세 번째 핵심 수치"]


def test_report_writer_saves_markdown(tmp_path: Path) -> None:
    """마크다운 리포트 생성 및 파일 저장을 확인합니다."""
    _create_sample_dataset(tmp_path)
    profiles = profile_directory(tmp_path)
    content = build_markdown_report(
        question="서비스별 요청 수는?",
        profiles=profiles,
        executed_sql="SELECT service_name, request_count FROM metrics",
        result_markdown_table="| service_name | request_count |\n| --- | --- |\n| api | 100 |",
        summary_lines=["api 요청 수 100건", "총 4개 서비스 존재", "최대 지연시간 305.4ms"],
        is_truncated=False,
        model_name="test-model",
    )
    out_path = save_markdown_report(tmp_path / "reports" / "out.md", content)
    assert out_path.exists()
    saved = out_path.read_text(encoding="utf-8")
    assert "```sql" in saved
    assert "api 요청 수 100건" in saved


def test_cli_mock_sql_end_to_end(tmp_path: Path) -> None:
    """--mock-sql 옵션으로 CLI 전체 파이프라인이 정상 종료하고 리포트를 생성하는지 확인합니다."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _create_sample_dataset(data_dir)
    report_path = tmp_path / "out" / "report.md"

    exit_code = main(
        [
            "--data-dir",
            str(data_dir),
            "--question",
            "가장 요청 수가 많은 서비스는?",
            "--output",
            str(report_path),
            "--mock-sql",
            "SELECT service_name, request_count FROM metrics ORDER BY request_count DESC LIMIT 2",
        ]
    )
    assert exit_code == 0
    assert report_path.exists()
    report_text = report_path.read_text(encoding="utf-8")
    assert "SELECT service_name, request_count FROM metrics" in report_text
    assert "| api | 100 |" in report_text
