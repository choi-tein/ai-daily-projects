"""duck-analyst SQL 자동 재시도 루프(_execute_with_retry) 단위 테스트."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from duck_analyst.cli import _execute_with_retry
from duck_analyst.schema_profiler import profile_directory
from duck_analyst.sql_executor import UnsafeSQLError


class _FakeRetryLLM:
    def __init__(self, fixed_sql: str) -> None:
        self.fixed_sql = fixed_sql
        self.calls: list[str] = []

    def generate_sql(self, schema_context: str, question: str) -> str:
        self.calls.append(question)
        return self.fixed_sql


def _make_sample_csv(tmp_path: Path) -> Path:
    csv_path = tmp_path / "metrics.csv"
    csv_path.write_text("name,score\nalpha,10\nbeta,20\n", encoding="utf-8")
    return tmp_path


def test_execute_with_retry_recovers_after_syntax_error(tmp_path: Path) -> None:
    data_dir = _make_sample_csv(tmp_path)
    profiles = profile_directory(data_dir)
    args = argparse.Namespace(
        question="평균 점수를 알려줘",
        max_rows=50,
        max_retries=1,
        mock_sql=None,
    )
    fake_llm = _FakeRetryLLM("SELECT AVG(score) AS avg_score FROM metrics")

    sql, result = _execute_with_retry(
        args=args,
        profiles=profiles,
        schema_context="metrics(name, score)",
        client=fake_llm,
        initial_sql="SELECT AVG(missing_col) FROM metrics",
    )
    assert "avg_score" in sql
    assert len(fake_llm.calls) == 1
    assert "missing_col" in fake_llm.calls[0]
    assert result.rows == [(15.0,)]


def test_execute_with_retry_blocks_unsafe_sql_without_retry(tmp_path: Path) -> None:
    data_dir = _make_sample_csv(tmp_path)
    profiles = profile_directory(data_dir)
    args = argparse.Namespace(
        question="데이터 삭제",
        max_rows=50,
        max_retries=2,
        mock_sql=None,
    )
    fake_llm = _FakeRetryLLM("SELECT 1")

    with pytest.raises(UnsafeSQLError):
        _execute_with_retry(
            args=args,
            profiles=profiles,
            schema_context="metrics(name, score)",
            client=fake_llm,
            initial_sql="DROP TABLE metrics",
        )
    assert fake_llm.calls == []
