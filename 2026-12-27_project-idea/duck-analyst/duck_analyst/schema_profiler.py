"""duck-analyst 프로젝트의 데이터 스키마 조사 모듈.

데이터 디렉터리에 놓인 csv, parquet 파일을 duckdb 로 읽어
테이블 이름, 행 수, 컬럼 구성, 샘플 행을 수집하고
이를 언어 모델 프롬프트에 넣을 수 있는 단순한 텍스트로 바꿔 준다.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb

#: 조사 대상으로 삼는 파일 확장자
SUPPORTED_SUFFIXES: tuple[str, ...] = (".csv", ".parquet")

#: 기본 샘플 행 개수
DEFAULT_SAMPLE_LIMIT: int = 3

#: 프롬프트에 보여 줄 최대 샘플 행 개수
PROMPT_SAMPLE_LIMIT: int = 3


@dataclass
class ColumnProfile:
    """컬럼 한 개에 대한 요약 정보.

    속성:
        name: 컬럼 이름.
        data_type: duckdb 가 알려 준 자료형 문자열.
    """

    name: str
    data_type: str


@dataclass
class TableProfile:
    """테이블 한 개에 대한 요약 정보.

    속성:
        table_name: sql 에서 쓸 수 있는 безопас한... (아래 참고)
    """

    table_name: str
    file_path: Path
    file_format: str
    row_count: int
    columns: list[ColumnProfile]
    sample_rows: list[dict[str, object]] = field(default_factory=list)


def sanitize_table_name(file_path: Path) -> str:
    """파일 이름을 안전한 소문자 sql 식별자로 바꾼다.

    처리 규칙:
        1) 파일 이름 문자가 아닌 문자를 모두 밑줄로 바꾼다.
        2) 앞뒤 밑줄을 제거한다.
        3) 숫자로 시작하거나 비어 있으면 ``t_`` 접두어를 붙인다.

    인자:
        file_path: 조사 대상 파일 경로.

    반환:
        소문자 영문자, 숫자, 밑줄만으로 이루어진 식별자 문자열.
    """
    stem = file_path.stem
    candidate = re.sub(r"[^0-9a-z]+", "_", stem.lower())
    candidate = candidate.strip("_")
    if not candidate or candidate[0].isdigit():
        return f"t_{candidate}"
    return candidate


def _unique_table_name(base_name: str, used_names: set[str]) -> str:
    """이미 쓴 식별자와 겹치면 ``_2``, ``_3`` 접미사를 붙여 유일한 이름을 만든다."""
    candidate = base_name
    counter = 2
    while candidate in used_names:
        candidate = f"{base_name}_{counter}"
        counter += 1
    return candidate


def _escape_sql_string(value: str) -> str:
    """sql 문자열 리터럴에서 작은따옴표를 이스케이프한다."""
    return value.replace("'", "''")


def _source_expression(file_path: Path) -> str:
    """확장자에 맞는 duckdb 읽기 표현식을 만들어 반환한다."""
    suffix = file_path.suffix.lower()
    escaped_path = _escape_sql_string(file_path.as_posix())
    if suffix == ".csv":
        return f"read_csv_auto('{escaped_path}')"
    if suffix == ".parquet":
        return f"read_parquet('{escaped_path}')"
    raise ValueError(f"지원하지 않는 파일 형식입니다: {file_path.name}")


def _to_json_safe(value: Any) -> object:
    """값을 json 으로 표현할 수 있는 기본 자료형으로 변환한다."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return value
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, (Decimal, date, datetime, time, timedelta)):
        return str(value)
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return str(value)
    return value


def profile_table(
    con: duckdb.DuckDBPyConnection,
    file_path: Path,
    sample_limit: int = DEFAULT_SAMPLE_LIMIT,
) -> TableProfile:
    """하나의 데이터 파일을 조사하여 요약 정보를 만든다.

    인자:
        con: 이미 열린 duckdb 커넥션.
        file_path: 조사할 csv 또는 parquet 파일 경로.
        sample_limit: 샘플로 가져올 행 개수.

    반환:
        컬럼 정보, 행 수, 샘플 행이 담긴 ``TableProfile`` 인스턴스.
    """
    if sample_limit < 0:
        raise ValueError("샘플 행 개수는 0 이상이어야 합니다.")

    source = _source_expression(file_path)
    describe_rows = con.execute(f"DESCRIBE SELECT * FROM {source}").fetchall()
    columns = [
        ColumnProfile(name=str(row[0]), data_type=str(row[1]))
        for row in describe_rows
    ]
    column_names = [column.name for column in columns]

    count_value = con.execute(f"SELECT COUNT(*) FROM {source}").fetchone()[0]
    row_count = int(count_value) if count_value is not None else 0

    sample_rows: list[dict[str, object]] = []
    if sample_limit > 0:
        raw_rows = con.execute(
            f"SELECT * FROM {source} LIMIT {sample_limit}"
        ).fetchall()
        for raw_row in raw_rows:
            sample_rows.append(
                dict(
                    zip(
                        column_names,
                        [_to_json_safe(value) for value in raw_row],
                    )
                )
            )

    return TableProfile(
        table_name=sanitize_table_name(file_path),
        file_path=file_path,
        file_format=file_path.suffix.lower().lstrip("."),
        row_count=row_count,
        columns=columns,
        sample_rows=sample_rows,
    )


def profile_directory(
    data_dir: Path,
    sample_limit: int = DEFAULT_SAMPLE_LIMIT,
) -> list[TableProfile]:
    """디렉터리 안의 모든 csv, parquet 파일을 조사한다.

    파일 이름 순서로 조사하며, 파일 이름이 비슷해 식별자가 겹치면
    ``_2``, ``_3`` 접미사를 붙여 구분한다.

    인자:
        data_dir: 조사할 데이터 디렉터리 경로.
        sample_limit: 테이블별로 가져올 샘플 행 개수.

    반환:
        파일 이름 순서대로 정렬된 ``TableProfile`` 목록.

    예외:
        FileNotFoundError: 디렉터리가 없을 때.
        ValueError: 조사할 파일이 없을 때.
    """
    directory = Path(data_dir)
    if not directory.exists():
        raise FileNotFoundError(f"데이터 디렉터리를 찾을 수 없습니다: {directory}")
    if not directory.is_dir():
        raise NotADirectoryError(f"데이터 디렉터리가 아닌 경로입니다: {directory}")

    files = sorted(
        (
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
        ),
        key=lambda path: path.name,
    )
    if not files:
        raise ValueError(
            f"데이터 디렉터리에 csv 또는 parquet 파일이 없습니다: {directory}"
        )

    profiles: list[TableProfile] = []
    used_names: set[str] = set()
    connection = duckdb.connect(database=":memory:")
    try:
        for file_path in files:
            table_name = _unique_table_name(sanitize_table_name(file_path), used_names)
            used_names.add(table_name)
            profile = profile_table(connection, file_path, sample_limit)
            profile.table_name = table_name
            profiles.append(profile)
    finally:
        connection.close()
    return profiles


def _format_sample_row(row: dict[str, object]) -> str:
    """샘플 행 하나를 읽기 쉬운 한 줄 문자열으로 바꾼다."""
    try:
        return json.dumps(row, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(row)


def format_profiles_for_prompt(profiles: list[TableProfile]) -> str:
    """조사 결과를 언어 모델 프롬프트에 넣을 텍스트로 정리한다.

    인자:
        profiles: ``profile_directory`` 가 만든 요약 목록.

    반환:
        테이블 이름, 형식, 파일 경로, 행 수, 컬럼 구성,
        상위 세 개의 샘플 행을 담은 단순 텍스트.
    """
    if not profiles:
        return "조사된 테이블이 없습니다."

    lines: list[str] = []
    for profile in profiles:
        lines.append(f"=== 테이블: {profile.table_name} ===")
        lines.append(f"파일 경로: {profile.file_path}")
        lines.append(f"파일 형식: {profile.file_format}")
        lines.append(f"총 행 수: {profile.row_count}")
        lines.append(f"컬럼 수: {len(profile.columns)}")
        lines.append("컬럼 구성:")
        for column in profile.columns:
            lines.append(f"  - {column.name} ({column.data_type})")

        displayed_rows = profile.sample_rows[:PROMPT_SAMPLE_LIMIT]
        if displayed_rows:
            lines.append(f"상위 {len(displayed_rows)}개 샘플 행:")
            for index, row in enumerate(displayed_rows, start=1):
                lines.append(f"  {index}) {_format_sample_row(row)}")
        else:
            lines.append("샘플 행: 없음")
        lines.append("")

    return "\n".join(lines).strip()
