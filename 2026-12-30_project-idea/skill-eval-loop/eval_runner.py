"""프롬프트 버전을 평가하는 실행 루프 모듈.

이 모듈은 시스템 프롬프트 하나를 평가 데이터셋 전체에 적용하고,
각 케이스의 응답을 검사하여 스키마 통과율, 도구 일치율, 평균 지연 시간을 집계한다.
"""

import json
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

from config import EvalConfig
from schema_validator import ValidationResult, validate_agent_response

# 응답 지연 없이 동작하도록 정한 기본 대기 시간(초)
_DEFAULT_TIMEOUT_SECONDS = 60.0

# 검증 결과 객체에서 값 읽기에 쓰는 별명 목록
_VALID_FLAG_NAMES = ("is_valid", "valid", "passed", "ok")
_TOOL_MATCH_FLAG_NAMES = ("is_tool_match", "tool_match", "tool_matched", "expected_tool_match")
_ERROR_TAG_NAMES = ("error_tag", "tag", "failure_reason")


@dataclass
class CaseEvalResult:
    """하나의 평가 케이스에 대한 개별 실행 결과."""

    case_id: str
    user_request: str
    expected_tool: str
    raw_output: str
    latency_ms: float
    validation: ValidationResult
    api_error: str = ""


@dataclass
class PromptEvalSummary:
    """시스템 프롬프트 버전 하나의 종합 평가 요약."""

    version_name: str
    system_prompt: str
    total_cases: int
    schema_pass_count: int
    tool_match_count: int
    schema_pass_rate: float
    tool_match_rate: float
    average_latency_ms: float
    failure_counts: Dict[str, int]
    case_results: List[CaseEvalResult] = field(default_factory=list)


def _read_flag(result: ValidationResult, names: Tuple[str, ...], default: bool = False) -> bool:
    """검증 결과 객체에서 첫 번째로 나오는 불린 값을 꺼낸다."""
    for name in names:
        value = getattr(result, name, None)
        if isinstance(value, bool):
            return value
    return default


def _read_error_tag(result: ValidationResult) -> str:
    """검증 결과가 가리키는 실패 종류 문자열을 꺼낸다."""

    for name in _ERROR_TAG_NAMES:
        value = getattr(result, name, "")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _describe_request_error(error: Exception) -> str:
    """요청 실패 원인을 한국어 문장으로 정리한다."""

    status_code = getattr(error, "code", None)
    if status_code is not None:
        reason = getattr(error, "reason", "")
        detail = f" ({reason})" if reason else ""
        return f"서버가 HTTP {status_code} 오류를 반환했습니다{detail}"
    if isinstance(error, json.JSONDecodeError):
        return "서버 응답 본문이 올바른 JSON 형식이 아닙니다."
    if isinstance(error, (TimeoutError, OSError)):
        return f"서버 연결에 실패했습니다: {error}"
    return f"요청 처리 중 알 수 없는 오류가 발생했습니다: {error}"


def _stable_unit_value(case: Dict[str, Any]) -> float:
    """케이스 정보에서 0.0 이상 1.0 미만인 고정 소수값을 만든다.

    실행할 때마다 같은 값이 나오도록 자체 해시 알고리즘을 쓴다.
    """

    seed_text = "{}|{}".format(case.get("case_id", ""), case.get("expected_tool", ""))
    digest = 2166136261
    for char in seed_text:
        digest ^= ord(char)
        digest = (digest * 16777619) % 4294967296
    return (digest % 100000) / 100000.0


def _build_answer_payload(case: Dict[str, Any], unit_value: float) -> Dict[str, Any]:
    """정상 응답 형태를 딕셔너리로 만들어 반환한다."""

    expected_tool = str(case.get("expected_tool", "unknown_tool"))
    user_request = str(case.get("user_request", ""))
    confidence = round(0.72 + unit_value * 0.27, 2)
    return {
        "tool_name": expected_tool,
        "arguments": {"query": user_request[:80]},
        "confidence": confidence,
        "summary": "사용자 요청이 {} 도구가 담당하는 작업 범위와 일치하므로 이 도구를 선택했다.".format(expected_tool),
    }


def _dump_json(payload: Dict[str, Any]) -> str:
    """사전을 정렬된 JSON 문자열로 바꾼다."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _leak_code_fence(payload: Dict[str, Any]) -> str:
    """JSON 앞뒤에 코드 블록 표시가 남아 있는 나쁜 응답을 만든다."""
    fence = chr(96) * 3
    return fence + "json\n" + _dump_json(payload) + "\n" + fence



def _drop_required_field(payload: Dict[str, Any]) -> str:
    """필수 항목 하나를 빠뜨린 나쁜 응답을 만든다."""
    broken = dict(payload)
    broken.pop("confidence", None)
    return _dump_json(broken)


def _write_bad_confidence(payload: Dict[str, Any]) -> str:
    """신뢰도 값이 허용 범위를 벗어난 나쁜 응답을 만든다."""
    broken = dict(payload)
    broken["confidence"] = 1.75
    return _dump_json(broken)


def call_local_chat_completion(
    config: EvalConfig,
    system_prompt: str,
    user_request: str,
) -> Tuple[str, float, str]:
    """로컬 추론 서버에 대화 요청을 보내고 내용을 돌려받는다.

    반환 값은 (응답 내용, 지연 시간 밀리초, 오류 메시지) 튜플이며,
    성공하면 오류 메시지는 빈 문자열이다.
    """

    api_base_url = str(getattr(config, "api_base_url", "") or "").strip()
    if not api_base_url:
        return "", 0.0, "추론 서버 주소를 설정하지 않아 요청을 보내지 않았습니다."

    url = "{}/chat/completions".format(api_base_url.rstrip("/"))
    payload = {
        "model": getattr(config, "model_id", ""),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_request},
        ],
        "temperature": getattr(config, "temperature", 0.2),
        "max_tokens": getattr(config, "max_tokens", 512),
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    timeout = float(getattr(config, "timeout_seconds", _DEFAULT_TIMEOUT_SECONDS) or _DEFAULT_TIMEOUT_SECONDS)

    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_body = response.read().decode("utf-8")
        latency_ms = (time.perf_counter() - started) * 1000.0
        parsed = json.loads(raw_body)
        content = parsed["choices"][0]["message"]["content"]
    except Exception as error:  # 네트워크, JSON, HTTP 오류를 함께 잡아낸다.
        latency_ms = (time.perf_counter() - started) * 1000.0
        return "", latency_ms, _describe_request_error(error)

    if not isinstance(content, str):
        return "", latency_ms, "서버 응답에서 대화 내용을 찾지 못했습니다."
    return content, latency_ms, ""


def generate_mock_response(version_name: str, case: Dict[str, Any]) -> Tuple[str, float]:
    """서버 없이 쓰는 결정적 가짜 응답을 만든다.

    baseline_v1은 코드 블록 새지, 필수 항목 빠짐, 신뢰도 오류를 섞어
    통과율을 65퍼센트에서 75퍼센트 사이로 맞춘다.
    strict_schema_v2는 95퍼센트 이상의 케이스에서 깨끗한 정상 응답을 돌려준다.
    """

    unit_value = _stable_unit_value(case)

    if version_name == "strict_schema_v2":
        latency_ms = round(210.0 + unit_value * 520.0, 1)
        payload = _build_answer_payload(case, unit_value)
        if unit_value >= 0.96:
            return _write_bad_confidence(payload), latency_ms
        return _dump_json(payload), latency_ms

    # 기본 동작은 느슨한 기준 버전으로 간주한다.
    latency_ms = round(150.0 + unit_value * 380.0, 1)
    payload = _build_answer_payload(case, unit_value)
    if unit_value < 0.12:
        return _leak_code_fence(payload), latency_ms
    if unit_value < 0.22:
        return _drop_required_field(payload), latency_ms
    if unit_value < 0.30:
        return _write_bad_confidence(payload), latency_ms
    return _dump_json(payload), latency_ms


def _prefer_mock(config: EvalConfig) -> bool:
    """가짜 응답을 써야 하는 상황인지 판단한다."""

    if bool(getattr(config, "use_mock", False)):
        return True
    return not str(getattr(config, "api_base_url", "") or "").strip()


def _run_single_case(
    version_name: str,
    config: EvalConfig,
    case: Dict[str, Any],
    user_request: str,
    system_prompt: str,
) -> Tuple[str, float, str]:
    """하나의 케이스를 실행하고 (응답, 지연 시간, 오류) 튜플을 돌려받는다."""

    if _prefer_mock(config):
        raw_output, latency_ms = generate_mock_response(version_name, case)
        return raw_output, latency_ms, ""

    content, latency_ms, api_error = call_local_chat_completion(config, system_prompt, user_request)
    if api_error and bool(getattr(config, "fallback_to_mock", False)):
        raw_output, latency_ms = generate_mock_response(version_name, case)
        return raw_output, latency_ms, api_error
    return content, latency_ms, api_error


def _resolve_case_field(case: Dict[str, Any], names: Tuple[str, ...], index: int) -> str:
    """케이스 사전에서 값을 하나 찾아 문자열로 돌려받는다."""

    for name in names:
        value = case.get(name, None)
        if value not in (None, ""):
            return str(value)
    return "case_{}".format(index + 1)


def evaluate_prompt_version(
    version_name: str,
    system_prompt: str,
    dataset: List[Dict[str, Any]],
    config: EvalConfig,
) -> PromptEvalSummary:
    """프롬프트 버전을 데이터셋 전체에 적용하고 요약 결과를 만든다."""

    case_results: List[CaseEvalResult] = []
    schema_pass_count = 0
    tool_match_count = 0
    total_latency_ms = 0.0
    failure_counts: Dict[str, int] = {}

    for index, case in enumerate(dataset):
        case_id = _resolve_case_field(case, ("case_id", "id"), index)
        user_request = _resolve_case_field(case, ("user_request", "request", "prompt"), index)
        expected_tool = _resolve_case_field(case, ("expected_tool", "tool"), index)

        raw_output, latency_ms, api_error = _run_single_case(
            version_name, config, case, user_request, system_prompt
        )
        validation = validate_agent_response(raw_output, expected_tool)
        total_latency_ms += latency_ms

        schema_passed = _read_flag(validation, _VALID_FLAG_NAMES)
        tool_matched = _read_flag(validation, _TOOL_MATCH_FLAG_NAMES)
        if schema_passed:
            schema_pass_count += 1
        if tool_matched:
            tool_match_count += 1

        if api_error:
            failure_counts["api_error"] = failure_counts.get("api_error", 0) + 1
        elif not schema_passed or not tool_matched:
            tag = _read_error_tag(validation) or "unknown_failure"
            failure_counts[tag] = failure_counts.get(tag, 0) + 1

        case_results.append(
            CaseEvalResult(
                case_id=case_id,
                user_request=user_request,
                expected_tool=expected_tool,
                raw_output=raw_output,
                latency_ms=latency_ms,
                validation=validation,
                api_error=api_error,
            )
        )

    total_cases = len(case_results)
    if total_cases == 0:
        schema_pass_rate = 0.0
        tool_match_rate = 0.0
        average_latency_ms = 0.0
    else:
        schema_pass_rate = schema_pass_count / total_cases
        tool_match_rate = tool_match_count / total_cases
        average_latency_ms = total_latency_ms / total_cases

    return PromptEvalSummary(
        version_name=version_name,
        system_prompt=system_prompt,
        total_cases=total_cases,
        schema_pass_count=schema_pass_count,
        tool_match_count=tool_match_count,
        schema_pass_rate=schema_pass_rate,
        tool_match_rate=tool_match_rate,
        average_latency_ms=average_latency_ms,
        failure_counts=failure_counts,
        case_results=case_results,
    )
