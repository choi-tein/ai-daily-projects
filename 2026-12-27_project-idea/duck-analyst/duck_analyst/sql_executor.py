"""읽기 전용 DuckDB SQL 실행을 담당하는 모듈.

이 모듈은 사용자가 입력한 SQL 문장을 검사한 뒤, 메모리 DuckDB 연결에서
안전하게 실행하고 그 결과를 데이터클래스와 마크다운 표 형태로 정리한다.
데이터 파일이 변경되는 일은 없으며 오직 조회만 허용한다.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass

import duckdb

from duck_analyst.schema_profiler import TableProfile

__all__ = [
    "ALLOWED_START_KEYWORDS",
    "DEFAULT_MAX_ROWS",
    "FORBIDDEN_KEYWORDS",
    "QueryExecutionResult",
    "UnsafeSQLError",
    "execute_readonly_query",
    "format_result_as_markdown",
    "register_profile_views",
    "strip_sql_comments_and_strings",
    "validate_readonly_sql",
]

DEFAULT_MAX_ROWS = 100

ALLOWED_START_KEYWORDS = ("SELECT", "WITH", "DESCRIBE", "SUMMARIZE", "EXPLAIN")

FORBIDDEN_KEYWORDS = (
    "INSERT",
    "UPDATE",
    "DELETE",
    "DROP",
    "CREATE",
    "ALTER",
    "TRUNCATE",
    "REPLACE",
    "ATTACH",
    "DETACH",
    "COPY",
    "EXPORT",
    "IMPORT",
    "PRAGMA",
    "CALL",
    "LOAD",
    "INSTALL",
)

# 문장의 맨 앞에서 첫 단어(키워드)를 뽑아내는 정규식
_FIRST_KEYWORD_PATTERN = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)")

# 프로파일에서 데이터 파일 경로를 찾을 때 뒤지는 속성 이름들
_PATH_ATTRIBUTES: tuple[str, ...] = (
    "path",
    "file_path",
    "source_path",
    "source",
    "file",
)

# 프로파일에서 파일 형식을 찾을 때 뒤지는 속성 이름들
_FORMAT_ATTRIBUTES: tuple[str, ...] = (
    "file_format",
    "file_type",
    "format",
    "source_format",
    "source_type",
)

_PARQUET_MARKERS = frozenset({"parquet", "pq"})
_CSV_MARKERS = frozenset({"csv", "tsv", "text"})
_PARQUET_EXTENSIONS = frozenset({".parquet", ".pq", ".parquet.zst"})
_CSV_EXTENSIONS = frozenset({".csv", ".tsv", ".txt", ".json", ".ndjson"})

_EMPTY_ROWS_MESSAGE = "조회된 행이 없습니다. 조건이나 조회 범위를 다시 확인해 보세요."
_TRUNCATED_MESSAGE = "조회 결과가 잘렸습니다. 위 표에는 상위 {count}행만 담겨 있습니다."


class UnsafeSQLError(ValueError):
    """읽기 전용 규칙에 어긋나는 SQL이 입력되었을 때 발생하는 오류."""


@dataclass
class QueryExecutionResult:
    """읽기 전용 조회 한 번의 결과를 담는 값 객체.

    속성 설명:
        sql: 실제로 실행에 사용된 정규화된 SQL 문장.
        columns: 결과 표의 열 이름 목록.
        rows: 조회된 행들의 튜플 목록.
        total_fetched_rows: 결과에 담긴 행의 개수.
        is_truncated: 더 많은 행이 있어 결과 자름이 적용되었는지 여부.
    """

    sql: str
    columns: list[str]
    rows: list[tuple[object, ...]]
    total_fetched_rows: int
    is_truncated: bool


def strip_sql_comments_and_strings(sql: str) -> str:
    """주석과 문자열 리터럴을 제거한 검사용 문장을 돌려준다.

   키워드 검증이 문자열 안의 단어나 주석 때문에 오히려 오류를 내지 않도록,
    한 줄 주석, 블록 주석, 작은따옴표 문자열 리터럴을 모두 빈 자리표시로 바꾼다.
    문자열 자리에는 톤이 섞이지 않도록 빈 문자열 표식 두 개를 남겨 두어
    단어 경계가 어긋나지 않게 한다.

    인수:
        sql: 원본 SQL 문장.

    반환:
        주석과 문자열 리터럴이 제거된 문장.

    오류:
        UnsafeSQLError: 문자열 리터럴이 닫히지 않은 경우.
    """
    pieces: list[str] = []
    index = 0
    length = len(sql)

    while index < length:
        char = sql[index]

        # 한 줄 주석: 줄 끝(줄바꿈 문자)까지 건너뛴다.
        if char == "-" and index + 1 < length and sql[index + 1] == "-":
            index += 2
            while index < length and sql[index] != "\n":
                index += 1
            continue

        # 블록 주석: 닫는 표시가 나올 때까지 건너뛴다.
        if char == "/" and index + 1 < length and sql[index + 1] == "*":
            index += 2
            closed = False
            while index < length:
                if sql[index] == "*" and index + 1 < length and sql[index + 1] == "/":
                    index += 2
                    closed = True
                    break
                index += 1
            if not closed:
                raise UnsafeSQLError("주석 블록이 닫히지 않았습니다. '/*' 에 대응하는 '*/' 가 필요합니다.")
            continue

        # 문자열 리터럴: 안의 내용을 지우고 빈 표식만 남긴다.
        if char == "'":
            index += 1
            closed = False
            while index < length:
                current = sql[index]
                # 역슬래시 탈출 문자 두 개를 한 번에 건너뛴다.
                if current == "\\" and index + 1 < length:
                    index += 2
                    continue
                if current == "'":
                    # 같은 표호가 두 개면 이스케이프 문자이므로 건너뛴다.
                    if index + 1 < length and sql[index + 1] == "'":
                        index += 2
                        continue
                    index += 1
                    closed = True
                    break
                index += 1
            if not closed:
                raise UnsafeSQLError("문자열 리터럴이 닫히지 않았습니다. 작은따옴표 짝을 확인해 주세요.")
            pieces.append("''")
            continue

        pieces.append(char)
        index += 1

    return "".join(pieces)


def validate_readonly_sql(sql: str) -> str:
    """읽기 전용으로 실행할 수 있는 SQL인지 검사하고 정규화된 문장을 돌려준다.

    검사 규칙:
        - 빈 문장은 거부한다.
        - 문장 끝 세미콜론은 하나만 허용하고, 그 밖의 세미콜론은 거부한다.
        - 허용된 키워드로 시작하는 문장만 실행한다.
        - 데이터를 바꾸거나 외부에 내보내는 키워드가 하나라도 있으면 거부한다.

    인수:
        sql: 사용자가 입력한 SQL 문장.

    반환:
        끝의 세미콜론이 제거된 정규화 SQL 문장.

    오류:
        UnsafeSQLError: 검사에 통과하지 못한 경우.
    """
    statement = (sql or "").strip()
    if not statement:
        raise UnsafeSQLError("실행할 SQL 문장이 비어 있습니다.")

    # 문장 끝의 세미콜론 하나만 인정하고 제거한다.
    if statement.endswith(";"):
        statement = statement[:-1].strip()
        if not statement:
            raise UnsafeSQLError("실행할 SQL 문장이 비어 있습니다.")

    masked = strip_sql_comments_and_strings(statement)

    if ";" in masked:
        raise UnsafeSQLError(
            "여러 문장을 한 번에 실행할 수 없습니다. 세미콜론으로 구분된 문장은 하나만 허용됩니다."
        )

    matched = _FIRST_KEYWORD_PATTERN.match(masked)
    if matched is None:
        raise UnsafeSQLError("SQL 문의 시작 부분이 올바르지 않습니다. 알파벳으로 시작하는 키워드여야 합니다.")

    first_keyword = matched.group(1).upper()
    if first_keyword not in ALLOWED_START_KEYWORDS:
        allowed = ", ".join(ALLOWED_START_KEYWORDS)
        raise UnsafeSQLError(
            f"'{first_keyword}' 로 시작하는 문장은 실행할 수 없습니다. 다음 키워드로 시작해야 합니다: {allowed}."
        )

    upper_masked = masked.upper()
    violations: list[str] = []
    for keyword in FORBIDDEN_KEYWORDS:
        if re.search(rf"\b{keyword}\b", upper_masked):
            violations.append(keyword)
    if violations:
        raise UnsafeSQLError(
            "읽기 전용 조회가 아닌 키워드가 포함되어 실행할 수 없습니다: " + ", ".join(violations) + "."
        )

    return statement


def _resolve_profile_path(profile: TableProfile) -> str:
    """프로파일에서 데이터 파일 경로를 찾아 문자열로 돌려준다."""
    for attribute in _PATH_ATTRIBUTES:
        value = getattr(profile, attribute, None)
        if isinstance(value, (str, os.PathLike)):
            text = str(value).strip()
            if text:
                return text
    table_name = str(getattr(profile, "table_name", "unknown"))
    raise UnsafeSQLError(f"프로파일 '{table_name}' 에서 데이터 파일 경로를 찾을 수 없습니다.")


def _resolve_reader_name(profile: TableProfile) -> str:
    """프로파일 정보가 가리키는 읽기 함수 이름을 판별해 돌려준다."""
    declared: str | None = None
    for attribute in _FORMAT_ATTRIBUTES:
        value = getattr(profile, attribute, None)
        if isinstance(value, str) and value.strip():
            declared = value.strip().lower()
            break

    path = _resolve_profile_path(profile)
    extension = os.path.splitext(path)[1].lower()
    extension = _PARQUET_EXTENSIONS and extension or extension
    # 압축이 붙은 이름도 대비하기 위해 접미사를 조금 더 넓게 보지 않고 그대로 사용한다.

    if declared in _PARQUET_MARKERS or extension in _PARQUET_EXTENSIONS:
        return "read_parquet"
    if declared in _CSV_MARKERS or extension in _CSV_EXTENSIONS:
        return "read_csv_auto"

    table_name = str(getattr(profile, "table_name", "unknown"))
    raise UnsafeSQLError(
        f"프로파일 '{table_name}' 의 파일 형식을 판별할 수 없습니다. csv 또는 parquet 형식만 지원합니다."
    )


def _escape_sql_string_literal(value: str) -> str:
    """SQL 문자열 리터럴 안에 넣을 때 작은따옴표를 безопас하게 이스케이프한다."""
    return value.replace("'", "''")


def _quote_identifier(name: str) -> str:
    """뷰 이름이나 테이블 이름을 큰따옴표로 감싸 безопас하게 만든다."""
    if not name or any(ord(char) < 32 for char in name):
        raise UnsafeSQLError("올바르지 않은 테이블 이름입니다. 공백이나 제어 문자는 사용할 수 없습니다.")
    return '"' + name.replace('"', '""') + '"'


def register_profile_views(con: duckdb.DuckDBPyConnection, profiles: list[TableProfile]) -> None:
    """각 프로파일을 임시 뷰로 등록해 사용자 SQL에서 이름으로 조회하게 한다.

    csv 파일이면 read_csv_auto, parquet 파일이면 read_parquet 를 사용한다.
    임시 뷰를 만들어, 사용자 SQL이 프로파일의 테이블 이름으로 직접
    표를 조회할 수 있게 한다.

    인수:
        con: 사용할 메모리 DuckDB 연결.
        profiles: 뷰로 등록할 프로파일 목록.

    오류:
        UnsafeSQLError: 프로파일 정보에 이름이나 경로가 없거나 형식을 판별할 수 없는 경우.
    """
    if not profiles:
        return

    for profile in profiles:
        table_name = str(getattr(profile, "table_name", "")).strip()
        if not table_name:
            raise UnsafeSQLError("테이블 이름이 없는 프로파일은 뷰로 등록할 수 없습니다.")

        reader_name = _resolve_reader_name(profile)
        path_literal = "'" + _escape_sql_string_literal(_resolve_profile_path(profile)) + "'"
        view_name = _quote_identifier(table_name)
        con.execute(
            f"CREATE OR REPLACE TEMP VIEW {view_name} AS SELECT * FROM {reader_name}({path_literal})"
        )


def execute_readonly_query(
    profiles: list[TableProfile],
    sql: str,
    max_rows: int = DEFAULT_MAX_ROWS,
) -> QueryExecutionResult:
    """검증을 거친 읽기 전용 SQL을 메모리 DuckDB 에서 실행한다.

    처리 순서:
        - SQL 을 읽기 전용 규칙으로 검사한다.
        - 메모리 연결을 열고 프로파일 뷰를 등록한다.
        - 잘림을 정확히 알아내기 위해 요청 행 수보다 하나 더 읽어온다.
        - 연결은 반드시 마지막에 닫는다.

    인수:
        profiles: 조회에 사용할 프로파일 목록.
        sql: 사용자 SQL 문장.
        max_rows: 결과에 담을 최대 행 개수.

    반환:
        열 이름, 행, 잘림 여부를 담은 QueryExecutionResult.

    오류:
        UnsafeSQLError: SQL 검사에 통과하지 못한 경우.
        ValueError: 최대 행 개수가 1 미만인 경우.
        duckdb.Error: SQL 실행 중 데이터베이스 오류가어난 경우.
    """
    normalized_sql = validate_readonly_sql(sql)

    if max_rows < 1:
        raise ValueError("조회할 최대 행 개수는 1 이상이어야 합니다.")

    limit = int(max_rows)
    con = duckdb.connect(database=":memory:")
    try:
        register_profile_views(con, profiles)
        cursor = con.execute(normalized_sql)
        description = cursor.description or ()
        columns = [str(item[0]) for item in description]

        fetched = cursor.fetchmany(limit + 1)
        is_truncated = len(fetched) > limit
        rows: list[tuple[object, ...]] = [tuple(row) for row in fetched[:limit]]

        if not columns:
            columns = [f"column_{index + 1}" for index in range(len(rows[0]) if rows else 0)]

        return QueryExecutionResult(
            sql=normalized_sql,
            columns=columns,
            rows=rows,
            total_fetched_rows=len(rows),
            is_truncated=is_truncated,
        )
    finally:
        con.close()


def _escape_markdown_cell(value: object) -> str:
    """표 안의 한 칸에 넣을 텍스트를 안전하고 한 줄로 정리한다."""
    if value is None:
        return ""
    text = str(value)
    text = text.replace("\\", "\\\\")
    text = text.replace("|", "\\|")
    text = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return text.strip()


def format_result_as_markdown(result: QueryExecutionResult) -> str:
    """조회 결과를 깃허브 플러버드 마크다운 표로 정리한다.

    인수:
        result: 잘서진 조회 결과 객체.

    반환:
        열과 행을 담은 마크다운 표 문자열. 행이 없으면 친절한 안내 문장을 넣고,
        결과가 잘렸Then 잘림 안내 문장도 함께 붙인다.
    """
    if not result.columns:
        return "_표시할 열 정보가 없습니다._"

    header_cells = [_escape_markdown_cell(column) for column in result.columns]
    header_line = "| " + " | ".join(header_cells) + " |"
    separator_line = "| " + " | ".join("---" for _ in result.columns) + " |"

    lines: list[str] = [header_line, separator_line]

    if not result.rows:
        lines.append("")
        lines.append("_" + _EMPTY_ROWS_MESSAGE + "_")
        return "\n".join(lines)

    for row in result.rows:
        cells = [_escape_markdown_cell(row[index] if index < len(row) else "") for index in range(len(result.columns))]
        lines.append("| " + " | ".join(cells) + " |")

    if result.is_truncated:
        lines.append("")
        lines.append("_" + _TRUNCATED_MESSAGE.format(count=result.total_fetched_rows) + "_")

    return "\n".join(lines)


# 아래 두 줄은 문서화용 별칭이다. 순서 인자를 바꿔 쓰는 경우를 대비해 두지 않고,
# 리스트 형태 입력을 그대로 받도록 유지한다.
def _as_sequence(profiles: Sequence[TableProfile]) -> list[TableProfile]:
    """프로파일 입력을 리스트로 확실히 바꿔 돌려준다."""
    return list(profiles)
