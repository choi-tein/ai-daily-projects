"""에이전트 응답 스키마를 검사하는 모듈.

원본 응답 문자열을 단계별로 살펴 보면서 가장 먼저 어긋난 지점을
식별 태그와 한국어 설명 메시지로 함께 돌려준다.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence, Tuple, Union

try:
    from .config import ALLOWED_TOOL_NAMES, EXPECTED_FIELD_TYPES, REQUIRED_RESPONSE_FIELDS
except ImportError:
    from config import ALLOWED_TOOL_NAMES, EXPECTED_FIELD_TYPES, REQUIRED_RESPONSE_FIELDS


__all__ = [
    "FENCE_MARKER",
    "ValidationResult",
    "validate_agent_response",
]


# 코드 블록 표시 줄. 문자열 안에 그대로 쓰지 위해 함수로 만들어 낸다.
FENCE_MARKER = chr(96) * 3


# 검사 결과 식별 태그
TAG_OK = "ok"
TAG_EMPTY_OUTPUT = "empty_output"
TAG_MARKDOWN_FENCE_LEAK = "markdown_fence_leak"
TAG_JSON_PARSE_ERROR = "json_parse_error"
TAG_NOT_JSON_OBJECT = "not_json_object"
TAG_MISSING_REQUIRED_FIELD = "missing_required_field"
TAG_INVALID_FIELD_TYPE = "invalid_field_type"
TAG_INVALID_TOOL_NAME = "invalid_tool_name"
TAG_CONFIDENCE_OUT_OF_RANGE = "confidence_out_of_range"
TAG_EMPTY_SUMMARY = "empty_summary"


# 문자열 별칭을 실제 자료형으로 바꾸는 표
_TYPE_ALIASES: Dict[str, type] = {
    "str": str,
    "string": str,
    "text": str,
    "int": int,
    "integer": int,
    "float": float,
    "double": float,
    "bool": bool,
    "boolean": bool,
    "list": list,
    "array": list,
    "dict": dict,
    "object": dict,
    "mapping": dict,
    "none": type(None),
    "null": type(None),
}


TypeSpec = Union[type, str, Sequence[Any]]


@dataclass
class ValidationResult:
    """한 번의 응답 검사 결과를 담는 값 묶음.

    속성:
        is_valid: 스키마를 모두 통과하면 참.
        error_tag: 통과하면 "ok", 어긋난 종류를 나타내는 태그 문자열.
        error_message: 한국어로 쓴 설명. 통과하면 빈 문자열.
        parsed_payload: JSON 을 열어 만든 사전. 열지 못하면 없음.
        is_tool_match: 응답의 도구 이름이 기대한 도구와 같으면 참.
    """

    is_valid: bool
    error_tag: str
    error_message: str
    parsed_payload: Optional[Dict[str, Any]] = None
    is_tool_match: bool = False

    def describe(self) -> str:
        """로그에 남기기 쉬운 한 줄 문장을 만들어 돌려준다."""
        if self.is_valid:
            return TAG_OK
        if self.error_message:
            return f"{self.error_tag}: {self.error_message}"
        return self.error_tag


def validate_agent_response(raw_output: str, expected_tool: str) -> ValidationResult:
    """원본 응답 문자열을 스키마에 맞게 검사한다.

    검사 순서:
        1. 빈 출력인지 본다.
        2. 코드 블록 표시가 섞였는지 본다.
        3. JSON 으로 열리는지 본다.
        4. 사전 형태인지 본다.
        5. 필요한 필드가 모두 있는지 본다.
        6. 각 필드 자료형을 엄격하게 맞춘다.
        7. 도구 이름이 허용 목록에 있는지 본다.
        8. 신뢰도가 0.0 에서 1.0 사이인지 본다.
        9. 요약이 빈 공백만은 아닌지 본다.

    인자:
        raw_output: 에이전트가 돌려준 원본 문자열.
        expected_tool: 이번 단계에서 기대한 도구 이름.

    반환:
        검사 결과 묶음. 어긋난 부분은 가장 앞 단계 하나만 보고한다.
    """
    text = _trim_text(raw_output)

    if not text:
        return _build_failure(
            TAG_EMPTY_OUTPUT,
            "응답이 비어 있습니다. 스키마를 채운 문장을 돌려주어야 합니다.",
        )

    if FENCE_MARKER in text:
        return _build_failure(
            TAG_MARKDOWN_FENCE_LEAK,
            "응답에 코드 블록 표시가 섞여 있습니다. 순수한 JSON 본문만 돌려주어야 합니다.",
        )

    opened, payload = _open_json(text)
    if not opened:
        return _build_failure(
            TAG_JSON_PARSE_ERROR,
            "응답을 JSON 으로 해석하지 못했습니다. 쉼표나 따옴표를 다시 확인해 주세요.",
        )

    if not isinstance(payload, dict):
        return _build_failure(
            TAG_NOT_JSON_OBJECT,
            "JSON 숫자나 문자열·목록은 사전을 대신할 수 없습니다. 필드 사전을 통째로 돌려주어야 합니다.",
        )

    missing_names = [name for name in REQUIRED_RESPONSE_FIELDS if name not in payload]
    if missing_names:
        return _build_failure(
            TAG_MISSING_REQUIRED_FIELD,
            "꼭 넣어야 할 필드가 빠져 있습니다: " + ", ".join(f"'{n}'" for n in missing_names),
        )

    mismatch = _find_type_mismatch(payload)
    if mismatch is not None:
        field_name, allowed_names = mismatch
        return _build_failure(
            TAG_INVALID_FIELD_TYPE,
            f"'{field_name}' 필드는 {allowed_names} 자료형이어야 합니다. "
            "참·거짓 값은 숫자로 읽지 않습니다.",
        )

    tool_name = payload.get("tool_name")
    if tool_name not in ALLOWED_TOOL_NAMES:
        allowed_tools = ", ".join(f"'{name}'" for name in ALLOWED_TOOL_NAMES)
        return _build_failure(
            TAG_INVALID_TOOL_NAME,
            f"도구 이름 '{tool_name}' 는 허용 목록에 없습니다. 다음 중 하나를 골라 주세요: {allowed_tools}",
        )

    confidence = payload.get("confidence")
    if not _accepts_value(confidence, (int, float)):
        return _build_failure(
            TAG_INVALID_FIELD_TYPE,
            "신뢰도는 숫자여야 하며 참·거짓 값은 허용하지 않습니다.",
        )
    if not (0.0 <= float(confidence) <= 1.0):
        return _build_failure(
            TAG_CONFIDENCE_OUT_OF_RANGE,
            f"신뢰도 {confidence} 는 0.0 에서 1.0 사이로 정해야 합니다.",
        )

    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return _build_failure(
            TAG_EMPTY_SUMMARY,
            "요약 문장이 비어 있습니다. 결과를 한두 문장으로 채워 넣어야 합니다.",
        )

    return ValidationResult(
        is_valid=True,
        error_tag=TAG_OK,
        error_message="",
        parsed_payload=payload,
        is_tool_match=(tool_name == expected_tool),
    )


def _trim_text(raw_output: Any) -> str:
    """양끝 공백을 벗긴 문자열을 돌려준다. 문자열이 아니면 빈 문자열로 본다."""
    if not isinstance(raw_output, str):
        return ""
    return raw_output.strip()


def _open_json(text: str) -> Tuple[bool, Any]:
    """JSON 을 열어 결과를 돌려준다.

    반환:
        (열었는지 여부, 열어 obtained 값)
    """
    try:
        import json
    except ImportError:  # 표준 라이브러리이므로 거의 발생하지 않는다
        return False, None
    try:
        return True, json.loads(text)
    except ValueError:
        return False, None


def _find_type_mismatch(
    payload: Dict[str, Any],
) -> Optional[Tuple[str, str]]:
    """자료형이 어긋난 첫 필드를 찾아보고 없으면 비워 둔다.

    반환:
        (필드 이름, 기대 자료형을 나타내는 문구) 또는 없음
    """
    for field_name in REQUIRED_RESPONSE_FIELDS:
        if field_name not in payload:
            continue
        allowed_types = _resolve_type_names(EXPECTED_FIELD_TYPES.get(field_name))
        if not allowed_types:
            continue
        if _accepts_value(payload[field_name], allowed_types):
            continue
        return field_name, " / ".join(_name_of(item) for item in allowed_types)
    return None


def _resolve_type_names(spec: Any) -> Tuple[type, ...]:
    """형 선언 하나 또는 목록을 실제 자료형 묶음으로 정리한다."""
    if isinstance(spec, (list, tuple, set, frozenset)):
        items: Sequence[Any] = tuple(spec)
    else:
        items = (spec,)

    resolved: list = []
    for item in items:
        materialized = _lookup_type_name(item)
        if materialized is not None and materialized not in resolved:
            resolved.append(materialized)
    return tuple(resolved)


def _lookup_type_name(item: Any) -> Optional[type]:
    """자료형 또는 별칭 문자열을 자료형으로 바꾼다. 모르면 비워 둔다."""
    if isinstance(item, type):
        return item
    if isinstance(item, str):
        return _TYPE_ALIASES.get(item.strip().lower())
    return None


def _accepts_value(value: Any, allowed_types: Tuple[type, ...]) -> bool:
    """값이 허용 자료형에 맞는지 엄격하게 가린다.

    참·거짓 값은 정수나 실수로 세지 않는다.
    """
    for candidate in allowed_types:
        if candidate is bool:
            if isinstance(value, bool):
                return True
            continue
        if isinstance(value, bool):
            continue
        if isinstance(value, candidate):
            return True
    return False


def _name_of(materialized: type) -> str:
    """자료형 이름을 보기 좋은 글자로 돌려준다."""
    return getattr(materialized, "__name__", str(materialized))


def _build_failure(error_tag: str, error_message: str) -> ValidationResult:
    """어긋난 결과를 담는 묶음을 만들어 돌려준다."""
    return ValidationResult(
        is_valid=False,
        error_tag=error_tag,
        error_message=error_message,
        parsed_payload=None,
        is_tool_match=False,
    )
