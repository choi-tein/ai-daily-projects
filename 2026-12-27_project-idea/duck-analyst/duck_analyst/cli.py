"""duck-analyst 명령행 도구의 전체 실행 흐름을 정리한 모듈.

데이터 디렉터리를 훑어 스키마를 파악하고, 자연어 질문을 읽기 전용 질의문으로
바꾼 뒤, 조회 결과를 마크다운 보고서로 저장하는 순차 절차를 제공한다.
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from duck_analyst.llm_client import (
    DEFAULT_API_BASE_URL,
    DEFAULT_MODEL_NAME,
    DEFAULT_TIMEOUT_SECONDS,
    LLMConfig,
    LocalLLMClient,
)
from duck_analyst.report_writer import build_markdown_report, save_markdown_report
from duck_analyst.schema_profiler import format_profiles_for_prompt, profile_directory
from duck_analyst.sql_executor import (
    DEFAULT_MAX_ROWS,
    UnsafeSQLError,
    execute_readonly_query,
    format_result_as_markdown,
)

KEY_METRIC_COUNT = 3
LIST_MARKER_PATTERN = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*")


def build_arg_parser() -> argparse.ArgumentParser:
    """도구가 사용하는 명령행 인자 정의를 담은 파서를 반환한다."""
    parser = argparse.ArgumentParser(
        prog="duck-analyst",
        description=(
            "데이터 디렉터리에 자연어 질문을 적용하고, 읽기 전용 조회 결과와 "
            "핵심 지표 요약을 마크다운 보고서로 저장합니다."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--data-dir",
        required=True,
        type=Path,
        help="분석할 표 형식 파일이 담긴 디렉터리",
    )
    parser.add_argument(
        "--question",
        required=True,
        type=str,
        help="데이터에 대해 묻고 싶은 자연어 질문",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("reports/analysis_report.md"),
        help="저장할 마크다운 보고서 경로",
    )
    parser.add_argument(
        "--api-url",
        type=str,
        default=os.getenv("STRATA_URL", DEFAULT_API_BASE_URL),
        help="언어 모델 서버 주소",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=os.getenv("STRATA_MODEL", DEFAULT_MODEL_NAME),
        help="사용할 언어 모델 이름",
    )
    parser.add_argument(
        "--api-key",
        type=str,
        default=os.getenv("STRATA_API_KEY"),
        help="언어 모델 서버 인증 키",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="언어 모델 요청 제한 시간, 초 단위",
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=DEFAULT_MAX_ROWS,
        help="조회 결과로 허용할 최대 행 수",
    )
    parser.add_argument(
        "--sample-rows",
        type=int,
        default=3,
        help="스키마 분석에서 확인할 표본 행 수",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=1,
        help="SQL 실행 오류 시 에러 메시지를 LLM에 전달해 재시도할 횟수",
    )
    parser.add_argument(
        "--mock-sql",
        type=str,
        default=None,
        help="언어 모델 호출을 건너뛰고 사용할 질의문, 오프라인 검증용",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """명령행 파이프라인을 끝까지 실행하고 종료 코드를 반환한다."""
    args = build_arg_parser().parse_args(argv)
    try:
        _validate_arguments(args)

        print(f"[1/5] 스키마를 분석합니다: {args.data_dir}")
        profiles = profile_directory(args.data_dir, sample_limit=args.sample_rows)
        schema_context = format_profiles_for_prompt(profiles)

        client: LocalLLMClient | None = (
            None if args.mock_sql else LocalLLMClient(_build_llm_config(args))
        )

        print("[2/5] 실행할 질의문을 준비합니다.")
        sql_query = _prepare_sql_query(args, schema_context, client)

        print("[3/5] 읽기 전용 질의를 실행합니다.")
        sql_query, query_result = _execute_with_retry(
            args=args,
            profiles=profiles,
            schema_context=schema_context,
            client=client,
            initial_sql=sql_query,
        )
        result_markdown = format_result_as_markdown(query_result)

        print("[4/5] 핵심 지표를 요약합니다.")
        summary_lines = _prepare_summary_lines(args, query_result, result_markdown, client, sql_query)
        row_count = _count_result_rows(query_result, result_markdown)

        print("[5/5] 마크다운 보고서를 작성해 저장합니다.")
        report_markdown = build_markdown_report(
            question=args.question,
            profiles=profiles,
            executed_sql=query_result.sql,
            result_markdown_table=result_markdown,
            summary_lines=summary_lines,
            is_truncated=query_result.is_truncated,
            model_name="mock-sql" if args.mock_sql else args.model,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        saved_path = save_markdown_report(args.output, report_markdown)
    except (FileNotFoundError, ValueError, UnsafeSQLError, RuntimeError) as error:
        print(f"작업을 마칠 수 없습니다: {error}", file=sys.stderr)
        return 1

    _print_result_summary(saved_path, sql_query, summary_lines, row_count)
    return 0


def _validate_arguments(args: argparse.Namespace) -> None:
    """실행에 부적절한 인자 값을 미리 걸러낸다."""
    if not args.data_dir.exists():
        raise FileNotFoundError(f"데이터 디렉터리를 찾을 수 없습니다: {args.data_dir}")
    if args.max_rows < 1:
        raise ValueError("최대 행 수는 1 이상이어야 합니다.")
    if args.sample_rows < 1:
        raise ValueError("표본 행 수는 1 이상이어야 합니다.")
    if args.timeout <= 0:
        raise ValueError("제한 시간은 0보다 커야 합니다.")
    if args.max_retries < 0:
        raise ValueError("재시도 횟수는 0 이상이어야 합니다.")


def _execute_with_retry(
    args: argparse.Namespace,
    profiles: Sequence[Any],
    schema_context: str,
    client: LocalLLMClient | None,
    initial_sql: str,
) -> tuple[str, Any]:
    """읽기 전용 SQL을 실행하고, 일반 오류 발생 시 LLM에 에러를 돌려보내 재시도한다.

    보안 위반(UnsafeSQLError)은 우회 위험이 있으므로 재시도하지 않고 즉시 차단한다.
    """
    current_sql = initial_sql
    attempts_allowed = 1 + (args.max_retries if client is not None and not args.mock_sql else 0)
    last_error: Exception | None = None

    for attempt in range(1, attempts_allowed + 1):
        try:
            return current_sql, execute_readonly_query(profiles, current_sql, max_rows=args.max_rows)
        except UnsafeSQLError:
            raise
        except Exception as error:
            last_error = error
            if attempt >= attempts_allowed or client is None:
                raise
            print(f"  [재시도 {attempt}/{args.max_retries}] SQL 오류로 수정 요청 중: {error}")
            retry_question = (
                f"{args.question}\n\n"
                f"이전 SQL이 실패했습니다:\n```sql\n{current_sql}\n```\n"
                f"오류 메시지: {error}\n"
                "오류를 수정한 읽기 전용 SELECT SQL만 다시 작성하세요."
            )
            current_sql = _clean_sql_text(client.generate_sql(schema_context, retry_question))

    assert last_error is not None
    raise last_error


def _build_llm_config(args: argparse.Namespace) -> LLMConfig:
    """명령행 인자를 언어 모델 설정 객체로 바꾼다.

    설정 객체가 정의한 필드 이름만 골라 전달하므로 필드 이름이 조금 달라도
    같은 값을 안전하게 반영할 수 있다.
    """
    candidate_values: dict[str, Any] = {
        "api_url": args.api_url,
        "api_base_url": args.api_url,
        "base_url": args.api_url,
        "model": args.model,
        "api_key": args.api_key,
        "timeout": args.timeout,
        "timeout_seconds": args.timeout,
    }
    if not dataclasses.is_dataclass(LLMConfig):
        return LLMConfig(args.api_url, args.model, args.api_key, args.timeout)
    supported_fields = {field.name for field in dataclasses.fields(LLMConfig)}
    keyword_values = {
        name: value for name, value in candidate_values.items() if name in supported_fields
    }
    return LLMConfig(**keyword_values)


def _prepare_sql_query(
    args: argparse.Namespace,
    schema_context: str,
    client: LocalLLMClient | None,
) -> str:
    """실제로 실행할 읽기 전용 질의문을 확정한다."""
    if args.mock_sql:
        return _clean_sql_text(args.mock_sql)
    if client is None:
        raise ValueError("언어 모델 클라이언트가 준비되지 않았습니다.")
    generated_sql = client.generate_duckdb_sql(
        question=args.question,
        schema_context=schema_context,
    )
    return _clean_sql_text(str(generated_sql))


def _prepare_summary_lines(
    args: argparse.Namespace,
    query_result: Any,
    result_markdown: str,
    client: LocalLLMClient | None,
    sql_query: str = "",
) -> list[str]:
    """핵심 지표 세 가지를 담은 문장 목록을 만든다."""
    if args.mock_sql:
        return _build_fallback_summary_lines(query_result, result_markdown)
    if client is None:
        raise ValueError("언어 모델 클라이언트가 준비되지 않았습니다.")
    return client.summarize_key_metrics(
        question=args.question,
        sql_query=sql_query,
        result_markdown_table=result_markdown,
    )


def _clean_sql_text(text: str) -> str:
    """코드 블록 표기와 앞뒤 공백을 걷어낸 순수 질의문을 반환한다."""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines.pop()
        stripped = "\n".join(lines)
    return stripped.strip()


def _normalize_summary_lines(text: str, limit: int = KEY_METRIC_COUNT) -> list[str]:
    """응답 문단에서 지표 문장만 골라 정해진 개수까지 정리한다."""
    lines: list[str] = []
    for raw_line in text.splitlines():
        cleaned = LIST_MARKER_PATTERN.sub("", raw_line).strip()
        if not cleaned:
            continue
        lines.append(cleaned)
        if len(lines) >= limit:
            break
    if not lines:
        lines.append("요약된 핵심 지표를 응답에서 찾지 못했습니다.")
    return lines


def _format_summary_markdown(summary_lines: Sequence[str]) -> str:
    """요약 문장 목록을 마크다운 목록 형태로 바꾼다."""
    if not summary_lines:
        return "- 요약된 핵심 지표가 없습니다."
    return "\n".join(f"- {line}" for line in summary_lines)


def _build_fallback_summary_lines(query_result: Any, result_markdown: str) -> list[str]:
    """언어 모델을 쓰지 않는 검증 경로에서 핵심 지표 세 가지를 직접 만든다."""
    rows = _to_row_list(query_result)
    columns = _extract_column_names(query_result)
    row_count = len(rows) or _count_markdown_table_rows(result_markdown)
    if not rows:
        return [
            f"조회된 행은 {row_count}건이며 따로 집계할 수치를 계산하지 못했습니다.",
            "결과의 열 구성이나 숫자 값을 직접 읽지 못했습니다.",
            "보고서의 결과 표를 확인한 뒤 질문을 다듬어 다시 실행해 주십시오.",
        ]
    if columns:
        structure_sentence = f"결과 표는 {len(columns)}개 열이며 {', '.join(columns)} 순서입니다."
    else:
        structure_sentence = "결과 표의 열 이름을 따로 읽지 못했습니다."
    metric_sentences = [
        f"조회된 행 수는 {len(rows)}건입니다.",
        structure_sentence,
        _describe_numeric_column(rows, columns),
    ]
    return [
        f"핵심 지표 {index}번: {sentence}"
        for index, sentence in enumerate(metric_sentences, start=1)
    ]


def _describe_numeric_column(rows: Sequence[Sequence[Any]], columns: Sequence[str]) -> str:
    """숫자 열을 찾아 합계와 평균을 설명 문장으로 만든다."""
    for index, column_name in enumerate(columns):
        values: list[float] = []
        for row in rows:
            try:
                values.append(float(row[index]))
            except (IndexError, KeyError, TypeError, ValueError):
                values.clear()
                break
        if not values:
            continue
        total = sum(values)
        return (
            f"열 {column_name}의 합계는 {_format_number(total)}, "
            f"평균은 {_format_number(total / len(values))}입니다."
        )
    return "숫자로 계산할 수 있는 열이 없어 합계와 평균을 내지 못했습니다."


def _format_number(value: float) -> str:
    """부동소수 값을 보기 좋은 숫자 문자열로 바꾼다."""
    text = f"{value:,.2f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _to_row_list(query_result: Any) -> list[Sequence[Any]]:
    """조회 결과를 행 목록으로 변환한다."""
    fetch_all = getattr(query_result, "fetchall", None)
    if callable(fetch_all):
        return list(fetch_all())
    if isinstance(query_result, dict):
        rows = query_result.get("rows")
        if isinstance(rows, list):
            return list(rows)
        return []
    if isinstance(query_result, (list, tuple)):
        return list(query_result)
    return []


def _extract_column_names(query_result: Any) -> list[str]:
    """조회 결과에서 열 이름 목록을 최대한 추출한다."""
    names = _names_from_container(getattr(query_result, "columns", None))
    if names:
        return names
    if isinstance(query_result, dict):
        names = _names_from_container(query_result.get("columns"))
        if names:
            return names
        rows = query_result.get("rows")
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            return [str(key) for key in rows[0]]
    return []


def _names_from_container(container: Any) -> list[str]:
    """열 정보 목록에서 이름만 뽑아낸다."""
    if container is None:
        return []
    if isinstance(container, str):
        return [container]
    if not isinstance(container, (list, tuple)):
        return []
    names: list[str] = []
    for item in container:
        if isinstance(item, str):
            names.append(item)
            continue
        label = getattr(item, "name", None)
        if label is None:
            label = getattr(item, "column_name", None)
        names.append(str(label) if label is not None else str(item))
    return names


def _count_result_rows(query_result: Any, result_markdown: str) -> int:
    """조회된 행 개수를 계산하고, 실패하면 보고서 표를 참고해 추정한다."""
    try:
        rows = _to_row_list(query_result)
    except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
        rows = []
    if rows:
        return len(rows)
    return _count_markdown_table_rows(result_markdown)


def _count_markdown_table_rows(markdown_text: str) -> int:
    """마크다운 표에서 데이터 행 개수를 세어낸다."""
    body_rows = 0
    header_seen = False
    for raw_line in markdown_text.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells and all(cell and set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        if not header_seen:
            header_seen = True
            continue
        body_rows += 1
    return body_rows


def _print_result_summary(
    saved_path: Path,
    sql_query: str,
    summary_lines: Sequence[str],
    row_count: int,
) -> None:
    """사용자에게 보여줄 간단한 진행 결과 요약을 출력한다."""
    print("분석이 완료되었습니다.")
    print(f"- 보고서 저장 위치: {saved_path}")
    print(f"- 적용한 질의문: {' '.join(sql_query.split())}")
    print(f"- 조회된 행 수: {row_count}건")
    for line in summary_lines:
        print(f"- {line}")


if __name__ == "__main__":
    raise SystemExit(main())
