"""음성 운영 도구(voice-ops-local)에서 로컬 LLM을 안전하게 사용하는 모듈.

이 파일은 외부 패키지 없이 표준 라이브러리만 사용한다.
그래서 모델을 설 치하지 않은 환경에서도 파일을 그대로 복사해 쓸 수 있고,
의존성 문제로 인한 실행 실패를 미리 막을 수 있다.

또한 모든 LLM 호출은 "선택 기능"으로 취급한다.
로컬 모델이 꺼져 있거나 엉뚱한 답을 해도 규칙 기반 분류로 즉시 되돌아갈 수
있게, 예외를 상위 계층으로 던지지 않고 기본값으로 수렴시키는 구조다.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

# 허용되는 도구 이름을 한 곳에서 관리한다.
# 문자열이 코드 여러 곳에 흩어지면 오타로 인한 버그를 찾기 어려우므로
# 검증 상수를 모듈 최상단에 모아 두었다.
ALLOWED_TOOL_NAMES: tuple[str, ...] = (
    "gpu_status",
    "disk_usage",
    "memory_status",
)

# 키워드 규칙은 위에서 아래로 검사하므로 순서가 결과에 영향을 준다.
# 더 구체적으로 와닿는 단어를 앞에 두면 오탐을 줄일 수 있다.
KEYWORD_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "gpu_status",
        ("gpu", "vram", "nvidia", "그래픽", "그래픽카드"),
    ),
    (
        "disk_usage",
        ("disk", "디스크", "용량", "저장공간", "여유"),
    ),
    (
        "memory_status",
        ("mem", "memory", "ram", "메모리", "램"),
    ),
)

# 의도 분류 전용 시스템 프롬프트.
# JSON만 쓰라고 강하게 못박아야 후속 파싱이 흔들리지 않는다.
INTENT_SYSTEM_PROMPT: str = (
    "너는 음성 비서 서버의 의도 분류기다. "
    "사용자 발화를 읽고 아래 형식의 JSON 한 개만 출력한다. "
    '{"tool_name": "gpu_status" | "disk_usage" | "memory_status" | null, "reason": "짧은 근거"} '
    "도구가 필요 없으면 tool_name은 null로 둔다. "
    "설명 문장, 따옴표 없는 서식, 코드 블록은 절대 넣지 않는다."
)

# 음성 요약 전용 시스템 프롬프트.
# TTS로 읽히려면 문장 부호만 남은 자연스러운 한국어가 필요하므로 조건을 명시한다.
SPOKEN_SYSTEM_PROMPT: str = (
    "너는 음성 합성에 쓰주는 한국어 요약 도우미다. "
    "주어진 도구 결과를 1~2 문장의 짧은 구어체 한국어로 다시 쓴다. "
    "마크다운 목록, 불릿, 이모지, 괄호 약어는 쓰지 않는다. "
    "숫자와 단위는 사람이 읽는 형태로 그대로 말한다."
)

# LLM이 응답하지 않았을 때 쓰는 안전한 문장 틀.
# tool_summary가 이미 완결된 문장이어도 어색하지 않도록 마지막 문장을 덧붙인다.
FALLBACK_SPOKEN_TEMPLATE: str = "{tool_summary} 위 내용을 확인했습니다. 더 필요하시면 말씀해 주세요."


@dataclass
class IntentDecision:
    """사용자 발화를 어떤 도구로 처리할지 결정한 결과.

    tool_name이 None이면 도구를 호출하지 않고 음성 응답만 생성한다는 뜻이다.
    used_llm은 실제로 LLM을 호출했는지 기록해, 응답 품질 문제 추적에 쓰인다.
    """

    tool_name: str | None
    reason: str
    used_llm: bool


@dataclass
class SpokenResponse:
    """TTS로 바로 읽을 최종 답변 문장.

    used_llm이 False면 규칙 기반 문장이라는 의미이므로,
    로그에서 오프라인 모드 응답을 구분할 수 있다.
    """

    answer_text: str
    used_llm: bool


def read_api_key() -> str | None:
    """환경 변수에서 API 키를 읽어 온다.

    로컬 모델은 보통 키가 없어도 동작하지만, 일부 게이트웨이 서버는
    Authorization 헤더를 요구하므로 두 가지 키 이름을 순서대로 확인한다.
    """

    # 두 변수 이름을 모두 지원하는 이유는, 기존 프로젝트마다 쓰던 키 이름이
    # 달라도 그대로 호환되도록 하려는 목적이다.
    for env_name in ("VOICE_OPS_API_KEY", "STRATA_API_KEY"):
        api_key = os.environ.get(env_name)
        if api_key:
            return api_key
    return None


def extract_chat_completion_text(response_body: dict[str, Any]) -> str:
    """OpenAI 호환 응답 JSON에서 대화 내용을 꺼낸다.

    서버가 오류 객체나 다른 형식을 돌려주는 경우가 있어,
    키가 없으면 한국어 RuntimeError로 명확히 알리는 편이 디버깅에 유리하다.
    """

    choices = response_body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise RuntimeError("로컬 LLM 응답에 choices가 없어 답변을 추출할 수 없습니다.")

    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise RuntimeError("로컬 LLM 응답의 첫 항목 형식이 올바르지 않습니다.")

    message = first_choice.get("message")
    if not isinstance(message, dict):
        raise RuntimeError("로컬 LLM 응답에 message 항목이 없습니다.")

    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("로컬 LLM이 빈 답변을 반환했습니다.")

    # 앞뒤 공백은 TTS나 JSON 파싱에 방해가 되므로 반드시 제거한다.
    return content.strip()


def call_openai_compatible_chat(
    base_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    timeout_seconds: float = 20.0,
) -> str:
    """OpenAI 호환 서버의 /chat/completions를 호출하고 답변 문자열을 받는다.

    표준 라이브러리 urllib만 사용한다. 네트워크나 JSON 문제가 생기면
    한국어 RuntimeError로 감싸서 올려보내므로, 호출 측에서는
    "LLM 실패"라는 하나의 예외 타입만 다루면 된다.
    """

    # base_url 끝에 /가 있어도 경로가 이중으로 되지 않도록 정리한다.
    url = f"{base_url.rstrip('/')}/chat/completions"

    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        # 분류 작업은 재현 가능성이 중요하므로 온도를 낮게 고정한다.
        "temperature": 0.1,
        # 짧은 응답만 필요하므로 토큰 상한을 걸어 지연 시간을 제한한다.
        "max_tokens": 200,
    }

    headers: dict[str, str] = {"Content-Type": "application/json"}
    api_key = read_api_key()
    if api_key:
        # 키가 있을 때만 헤더를 붙여 로컬 모델과의 호환성을 해치지 않는다.
        headers["Authorization"] = f"Bearer {api_key}"

    request = urllib.request.Request(
        url=url,
        # ensure_ascii=False로 두면 한글이 \uXXXX로 깨지지 않는다.
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            response_text = response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        raise RuntimeError(
            f"로컬 LLM 호출이 실패했습니다(HTTP {error.code}). 서버 주소를 확인하세요: {url}"
        ) from error
    except urllib.error.URLError as error:
        raise RuntimeError(
            f"로컬 LLM 서버에 연결할 수 없습니다. 서버가 실행 중인지 확인하세요: {url}"
        ) from error
    except TimeoutError as error:
        raise RuntimeError(
            f"로컬 LLM 응답이 시간 제한({timeout_seconds}초)을 초과했습니다."
        ) from error

    try:
        response_body = json.loads(response_text)
    except json.JSONDecodeError as error:
        raise RuntimeError("로컬 LLM 응답이 올바른 JSON 형식이 아닙니다.") from error

    return extract_chat_completion_text(response_body)


def remove_code_fences(raw_text: str) -> str:
    """마크다운 코드 블록 표시를 제거한다.

    로컬 모델은 지시와 무관하게 코드 블록 표식으로 감싸 응답할 수 있다.
    이를 걷어내지 않으면 json.loads가 실패하므로 별도 단계로 처리한다.
    """
    fence = "`" * 3
    text = raw_text.strip()
    if not text.startswith(fence):
        return text

    first_newline = text.find("\n")
    if first_newline != -1:
        text = text[first_newline + 1 :]

    stripped_text = text.rstrip()
    if stripped_text.endswith(fence):
        text = stripped_text[: -len(fence)].rstrip()
    return text


ALLOWED_TOOL_NAMES: frozenset[str] = frozenset({"gpu_status", "disk_usage", "memory_status"})


def classify_intent_by_keywords(user_text: str) -> IntentDecision:
    """키워드 규칙만으로 사용자 발화의 의도를 판별한다.

    로컬 LLM 서버에 연결할 수 없거나 --no-llm 옵션이 켜져 있을 때
    결정적이고 빠르게 안전한 읽기 전용 도구를 고르기 위한 기본 경로다.
    """
    normalized_text = user_text.strip().lower()
    if any(keyword in normalized_text for keyword in ("gpu", "vram", "nvidia", "그래픽", "그래픽카드")):
        return IntentDecision(
            tool_name="gpu_status",
            reason="GPU 상태 관련 키워드가 포함되어 있습니다.",
            used_llm=False,
        )
    if any(keyword in normalized_text for keyword in ("mem", "memory", "ram", "메모리", "램")):
        return IntentDecision(
            tool_name="memory_status",
            reason="시스템 메모리 관련 키워드가 포함되어 있습니다.",
            used_llm=False,
        )
    if any(keyword in normalized_text for keyword in ("disk", "디스크", "용량", "저장공간")):
        return IntentDecision(
            tool_name="disk_usage",
            reason="디스크 여유 공간 관련 키워드가 포함되어 있습니다.",
            used_llm=False,
        )
    return IntentDecision(
        tool_name=None,
        reason="허용된 시스템 조회 키워드를 찾지 못했습니다.",
        used_llm=False,
    )


def classify_user_intent(
    user_text: str,
    base_url: str,
    model: str,
    timeout_seconds: float = 20.0,
    use_llm: bool = True,
) -> IntentDecision:
    """사용자 요청을 허용된 도구 이름으로 분류한다.

    use_llm이 True이면 로컬 OpenAI 호환 API에 JSON 형식 응답을 요청하고,
    네트워크 오류나 형식 오류가 발생하면 키워드 분류기로 안전하게 폴백한다.
    """
    if not use_llm:
        return classify_intent_by_keywords(user_text)

    system_prompt = (
        "당신은 안전한 서버 운영 의도 분류기입니다. "
        "사용자 요청을 분석해 반드시 다음 JSON 한 개만 출력하세요: "
        '{"tool_name": "gpu_status" | "disk_usage" | "memory_status" | null, "reason": "짧은 한국어 이유"}.'
    )
    try:
        raw_reply = call_openai_compatible_chat(
            base_url=base_url,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_text,
            timeout_seconds=timeout_seconds,
        )
        cleaned_json = remove_code_fences(raw_reply)
        parsed = json.loads(cleaned_json)
        if not isinstance(parsed, dict):
            return classify_intent_by_keywords(user_text)

        candidate_tool = parsed.get("tool_name")
        reason_text = str(parsed.get("reason") or "로컬 LLM이 의도를 분류했습니다.")
        if candidate_tool is None:
            return IntentDecision(tool_name=None, reason=reason_text, used_llm=True)
        if isinstance(candidate_tool, str) and candidate_tool in ALLOWED_TOOL_NAMES:
            return IntentDecision(tool_name=candidate_tool, reason=reason_text, used_llm=True)
    except Exception:
        # LLM 장애나 비정상 JSON 응답이 전체 음성 루프를 멈추지 않도록 폴백한다.
        return classify_intent_by_keywords(user_text)

    return classify_intent_by_keywords(user_text)


def generate_spoken_response(
    user_text: str,
    tool_summary: str,
    base_url: str,
    model: str,
    timeout_seconds: float = 20.0,
    use_llm: bool = True,
) -> SpokenResponse:
    """도구 실행 요약을 TTS로 읽기 좋은 1~2문장의 한국어 답변으로 만든다."""
    fallback_answer = tool_summary.strip()
    if not use_llm:
        return SpokenResponse(answer_text=fallback_answer, used_llm=False)

    system_prompt = (
        "당신은 로컬 음성 운영 어시스턴트입니다. "
        "마크다운 기호나 이모지 없이, 귀로 들었을 때 자연스러운 짧은 한국어 1~2문장으로만 답하세요."
    )
    user_prompt = f"사용자 질문: {user_text}\n도구 실행 결과: {fallback_answer}"
    try:
        answer_text = call_openai_compatible_chat(
            base_url=base_url,
            model=model,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            timeout_seconds=timeout_seconds,
        )
        cleaned_answer = remove_code_fences(answer_text).strip()
        if cleaned_answer:
            return SpokenResponse(answer_text=cleaned_answer, used_llm=True)
    except Exception:
        return SpokenResponse(answer_text=fallback_answer, used_llm=False)

    return SpokenResponse(answer_text=fallback_answer, used_llm=False)
