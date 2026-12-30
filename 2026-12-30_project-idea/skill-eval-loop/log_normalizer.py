"""원천 로그를 정리하고 평가용 데이터셋을 읽고 쓰는 모듈.

이 모듈은 모델이 뱉은 원시 응답을 분류하고, 실패 유형을 붙인 정제된
레코드를 jsonl 파일로 남기며, 준비된 평가 데이터셋을 다시 읽어오는
일을 담당한다. 외부 의존성은 표준 라이브러리만 사용한다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from config import ALLOWED_TOOL_NAMES, EXPECTED_FIELD_TYPES, REQUIRED_RESPONSE_FIELDS

# 코드 울타리 표식을 문자 코드로 만들어 넣는다. 소스에 직접 쓰지 않는다.
FENCE_MARKER = chr(96) * 3

TAG_OK = "ok"
TAG_MARKDOWN_FENCE_LEAK = "markdown_fence_leak"
TAG_JSON_PARSE_ERROR = "json_parse_error"
TAG_MISSING_REQUIRED_FIELD = "missing_required_field"
TAG_INVALID_FIELD_TYPE = "invalid_field_type"
TAG_INVALID_TOOL_NAME = "invalid_tool_name"
TAG_CONFIDENCE_OUT_OF_RANGE = "confidence_out_of_range"
TAG_WRONG_TOOL_SELECTED = "wrong_tool_selected"

TAG_NOTE_MESSAGES: Dict[str, str] = {
    TAG_OK: "정상 응답",
    TAG_MARKDOWN_FENCE_LEAK: "코드 울타리 표지가 응답에 섞여 들어옴",
    TAG_JSON_PARSE_ERROR: "json 형식을 해석하지 못했거나 객체가 아님",
    TAG_MISSING_REQUIRED_FIELD: "반드시 필요한 항목이 빠짐",
    TAG_INVALID_FIELD_TYPE: "항목의 자료형이 맞지 않음",
    TAG_INVALID_TOOL_NAME: "등록되지 않은 도구 이름을 사용",
    TAG_CONFIDENCE_OUT_OF_RANGE: "신뢰도 값이 허용 범위를 벗어남",
    TAG_WRONG_TOOL_SELECTED: "기대했던 도구가 아니라 다른 도구를 골랐음",
}

NORMALIZED_KEYS = (
    "case_id",
    "user_request",
    "expected_tool",
    "original_raw_output",
    "original_latency_ms",
    "original_status",
    "failure_tag",
    "note",
)

__all__ = [
    "FENCE_MARKER",
    "NORMALIZED_KEYS",
    "tag_raw_output",
    "normalize_logs_to_jsonl",
    "load_eval_dataset",
]


def convert_to_float(value: Any, default: float = 0.0) -> float:
    """값을 부동소수점으로 바꿔 돌려준다. 바꿀 수 없으면 기본값을 쓴다."""
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def matches_expected_type(value: Any, expected_type: Any) -> bool:
    """값이 기대한 자료형에 맞는지 확인한다. 불리언은 숫자로 인정하지 않는다."""
    if isinstance(expected_type, str):
        normalized_type = expected_type.strip().lower()
        if normalized_type == "str":
            return isinstance(value, str)
        if normalized_type == "dict":
            return isinstance(value, dict)
        if normalized_type in ("number", "float"):
            return isinstance(value, (int, float)) and not isinstance(value, bool)
        if normalized_type == "int":
            return isinstance(value, int) and not isinstance(value, bool)
        if normalized_type == "bool":
            return isinstance(value, bool)
        return False
    if isinstance(value, bool):
        return expected_type is bool
    if expected_type is float and isinstance(value, int):
        return True
    return isinstance(value, expected_type)


def parse_json_object(raw_output: str) -> Dict[str, Any]:
    """문자열을 객체로 바꿔 돌려준다. 실패하면 ValueError를 낸다."""
    try:
        parsed = json.loads(raw_output)
    except ValueError as error:
        raise ValueError("json을 해석하지 못했습니다") from error
    if not isinstance(parsed, dict):
        raise ValueError("최종 결과도 객체여야 합니다")
    return parsed


def tag_raw_output(raw_output: str, expected_tool: str) -> str:
    """원시 응답을 훑어 실패 유형 하나를 정해 돌려준다.

    판정 순서는 다음과 같다.
    응답이 비어 있거나 객체가 아니면 형식 오류, 코드 울타리 표식이 있으면
    표식 유출, 필수 항목 누락, 자료형 불일치, 도구 이름 오류, 신뢰도 범위
    이탈, 마지막으로 기대했던 도구와 다르면 다른 도구 선택으로 본다.
    """
    if not isinstance(raw_output, str) or not raw_output.strip():
        return TAG_JSON_PARSE_ERROR

    if FENCE_MARKER in raw_output:
        return TAG_MARKDOWN_FENCE_LEAK

    try:
        parsed = parse_json_object(raw_output)
    except ValueError:
        return TAG_JSON_PARSE_ERROR

    for field_name in REQUIRED_RESPONSE_FIELDS:
        if field_name not in parsed:
            return TAG_MISSING_REQUIRED_FIELD

    for field_name, expected_type in EXPECTED_FIELD_TYPES.items():
        if field_name not in parsed:
            continue
        if not matches_expected_type(parsed[field_name], expected_type):
            return TAG_INVALID_FIELD_TYPE

    confidence = parsed.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return TAG_INVALID_FIELD_TYPE
    if not 0.0 <= float(confidence) <= 1.0:
        return TAG_CONFIDENCE_OUT_OF_RANGE

    tool_name = parsed.get("tool_name")
    if tool_name not in ALLOWED_TOOL_NAMES:
        return TAG_INVALID_TOOL_NAME

    if tool_name != expected_tool:
        return TAG_WRONG_TOOL_SELECTED

    return TAG_OK


def build_note(failure_tag: str, given_note: Any) -> str:
    """기록할 메모를 정한다. 직접 준 메모가 없으면 유형 설명을 쓴다."""
    if isinstance(given_note, str) and given_note.strip():
        return given_note.strip()
    if failure_tag == TAG_OK:
        return ""
    return TAG_NOTE_MESSAGES.get(failure_tag, "원인을 판단하지 못함")


def build_normalized_record(log: Dict[str, Any], index: int) -> Dict[str, Any]:
    """원천 로그 한 건을 정제된 레코드 하나로 바꿔 만든다."""
    raw_output = log.get("raw_output", "")
    if not isinstance(raw_output, str):
        raw_output = "" if raw_output is None else str(raw_output)

    expected_tool = log.get("expected_tool", "")
    if not isinstance(expected_tool, str):
        expected_tool = "" if expected_tool is None else str(expected_tool)

    failure_tag = tag_raw_output(raw_output, expected_tool)
    case_id = log.get("case_id", index + 1)

    record: Dict[str, Any] = {
        "case_id": case_id,
        "user_request": log.get("user_request", ""),
        "expected_tool": expected_tool,
        "original_raw_output": raw_output,
        "original_latency_ms": convert_to_float(log.get("original_latency_ms")),
        "original_status": log.get("original_status", ""),
        "failure_tag": failure_tag,
        "note": build_note(failure_tag, log.get("note")),
    }
    return record


def write_jsonl(records: List[Dict[str, Any]], output_path: Path) -> None:
    """정제된 레코드들을 유닉스 형식 한 줄 끝에 하나씩 기록한다."""
    with Path(output_path).open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def normalize_logs_to_jsonl(
    raw_logs: List[Dict[str, Any]],
    output_path: Path,
) -> List[Dict[str, Any]]:
    """원천 로그 목록을 정제하고 파일을 만든 뒤 정제된 목록을 돌려준다.

    상위 폴더가 없으면 먼저 만들고, 글자는 모두 유니코드 그대로 기록한다.
    """
    if raw_logs is None:
        raw_logs = []

    normalized: List[Dict[str, Any]] = []
    for index, log in enumerate(raw_logs):
        if not isinstance(log, dict):
            continue
        normalized.append(build_normalized_record(log, index))

    target = Path(output_path)
    parent = target.parent
    if str(parent) and not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)

    write_jsonl(normalized, target)
    return normalized


def parse_jsonl_line(line: str, line_number: int) -> Dict[str, Any]:
    """한 줄을 객체로 바꿔 돌려준다. 형식이 다르면 ValueError를 낸다."""
    try:
        parsed = json.loads(line)
    except ValueError as error:
        raise ValueError(f"{line_number}번째 줄을 json으로 해석하지 못했습니다: {error}") from error
    if not isinstance(parsed, dict):
        raise ValueError(f"{line_number}번째 줄은 객체 형식이어야 합니다")
    return parsed


def load_eval_dataset(dataset_path: Path) -> List[Dict[str, Any]]:
    """평가 데이터셋 jsonl 파일을 읽고 레코드 목록을 돌려준다.

    빈 줄은 건너뛰고, 파일이 없거나 줄 형식이 틀리면 안내 문구를 붙여
    예외를 던진다.
    """
    target = Path(dataset_path)
    if not target.exists():
        raise FileNotFoundError(f"평가 데이터셋 파일을 찾을 수 없습니다: {target}")
    if not target.is_file():
        raise ValueError(f"평가 데이터셋 경로는 파일이어야 합니다: {target}")

    records: List[Dict[str, Any]] = []
    with target.open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()
            if not line:
                continue
            records.append(parse_jsonl_line(line, line_number))

    if not records:
        raise ValueError(f"평가 데이터셋에 usable한 레코드가 없습니다: {target}")

    return records
