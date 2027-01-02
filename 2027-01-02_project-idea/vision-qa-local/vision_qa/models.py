"""시각 정보와 접근성 정보를 함께 사용하는 로컬 품질 보증 도구의 자료 모델 모음.

이 파일은 파이썬 표준 라이브러리(dataclasses, json, pathlib, typing)만 사용하고
외부 패키지에 전혀 의존하지 않는 단순한 자료구조를 정의합니다.

구성 요소
    * ``BoundingBox``         : 화면에서 요소가 차지하는 정수 사각형 영역
    * ``AccessibilityNode``   : 접근성 트리에서 추출한 요소 한 개의 정보
    * ``ScenarioStep``        : 시나리오 파일에 적힌 한 단계의 지시
    * ``ScenarioDefinition``  : 시나리오 파일 전체를 나타내는 자료구조
    * ``HealingSuggestion``   : 끊긴 선택자를 대신할 선택자 추천 정보
    * ``StepExecutionResult`` : 한 단계의 실행 결과
    * ``QaRunReport``         : 시나리오 한 번 실행에 대한 종합 보고서

모든 값은 객체를 만드는 시점에 바로 검증하며, 문제가 있으면 한국어로 된
명확한 메시지를 담은 ``ValueError`` 를 던져서 문제를 빨리 찾을 수 있게 했습니다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

__all__ = [
    "SUPPORTED_ACTIONS",
    "SUPPORTED_SELECTOR_STRATEGIES",
    "BoundingBox",
    "AccessibilityNode",
    "ScenarioStep",
    "ScenarioDefinition",
    "HealingSuggestion",
    "StepExecutionResult",
    "QaRunReport",
    "is_supported_action",
    "describe_accessibility_node",
]


# ---------------------------------------------------------------------------
# 상수 정의
# ---------------------------------------------------------------------------

#: 시나리오 단계에서 사용할 수 있는 동작 이름 전체 모음.
SUPPORTED_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        "login_submit",
        "search_submit",
        "assert_text",
        "click",
        "fill",
    }
)

#: 선택자 추천이 사용할 수 있는 전략 이름 전체 모음.
SUPPORTED_SELECTOR_STRATEGIES: Final[frozenset[str]] = frozenset(
    {
        "data-testid",
        "role_and_name",
        "aria-label",
        "id",
        "text_and_position",
    }
)

#: 로컬 시각 모델 서버를 사용해 추천을 만든 경우 사용하는 백엔드 이름.
LOCAL_VLM_API_BACKEND: Final[str] = "local_vlm_api"

#: 시각 모델 서버를 쓰지 못하고 규칙만으로 추천을 만든 경우 사용하는 백엔드 이름.
LOCAL_HEURISTIC_BACKEND: Final[str] = "local_heuristic_fallback"

#: 신뢰도가 이 값 이상이면 "매우 신뢰할 만한 추천"으로 봅니다.
HIGH_CONFIDENCE_THRESHOLD: Final[float] = 0.7

#: 각 동작마다 반드시 값이 채워져 있어야 하는 항목 이름.
ACTION_REQUIRED_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    "login_submit": ("selector", "username_selector", "password_selector"),
    "search_submit": ("selector",),
    "assert_text": ("selector", "expected_text"),
    "click": ("selector",),
    "fill": ("selector", "input_selector", "input_value"),
}


# ---------------------------------------------------------------------------
# 내부 검증 함수
# ---------------------------------------------------------------------------


def _ensure_required_text(raw: dict[str, object], field_name: str) -> str:
    """딕셔너리에서 꼭 필요한 문자열 값을 꺼내 정제해서 돌려줍니다.

    Args:
        raw: 값들을 담고 있는 딕셔너리.
        field_name: 꺼내려는 항목 이름이며, 오류 메시지에 사용합니다.

    Returns:
        양쪽 공백을 제거한 문자열.

    Raises:
        ValueError: 항목이 없거나 문자열이 아니거나 비어 있으면 발생합니다.
    """
    value = raw.get(field_name)
    if value is None:
        raise ValueError(f"꼭 필요한 항목 '{field_name}'이(가) 없습니다.")
    if not isinstance(value, str):
        raise ValueError(
            f"꼭 필요한 항목 '{field_name}'의 값은 문자열이어야 합니다. (받은 값: {value!r})"
        )
    cleaned_value = value.strip()
    if not cleaned_value:
        raise ValueError(f"꼭 필요한 항목 '{field_name}'의 값이 비어 있습니다.")
    return cleaned_value


def _read_optional_text(raw: dict[str, object], field_name: str) -> str:
    """딕셔너리에서 있어도 좋고 없어도 좋은 문자열 값을 꺼내 정제해서 돌려줍니다.

    Args:
        raw: 값들을 담고 있는 딕셔너리.
        field_name: 꺼내려는 항목 이름입니다.

    Returns:
        값이 있으면 양쪽 공백을 제거한 문자열, 없으면 빈 문자열.

    Raises:
        ValueError: 값이 문자열이 아니면 발생합니다.
    """
    value = raw.get(field_name)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(
            f"항목 '{field_name}'의 값은 문자열이어야 합니다. (받은 값: {value!r})"
        )
    return value.strip()


def _ensure_non_negative_int(value: object, field_name: str) -> int:
    """정수가 0 이상인지 확인한 뒤 정수 그대로 돌려줍니다.

    Args:
        value: 확인하려는 값.
        field_name: 오류 메시지에 사용할 항목 이름.

    Returns:
        확인을 마친 정수 값.

    Raises:
        ValueError: 정수가 아니거나 0보다 작으면 발생합니다.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"'{field_name}' 값은 정수여야 합니다. (받은 값: {value!r})"
        )
    if value < 0:
        raise ValueError(
            f"'{field_name}' 값은 0 이상이어야 합니다. (받은 값: {value})"
        )
    return value


def _parse_json_text(raw_text: str, file_path: Path) -> Any:
    """문자열을 json 자료로 바꿔 주며, 형식이 잘못되면 한국어 메시지를 던집니다.

    Args:
        raw_text: 파일에서 읽어들인 원본 문자열.
        file_path: 오류 메시지에 함께 표시할 파일 경로.

    Returns:
        json 을 읽어서 만든 자료.

    Raises:
        ValueError: json 형식이 올바르지 않으면 발생합니다.
    """
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError as decode_error:
        raise ValueError(
            f"시나리오 파일의 json 형식이 올바르지 않습니다. "
            f"파일: {file_path} / 오류: {decode_error}"
        ) from decode_error


# ---------------------------------------------------------------------------
# 공개 도우미 함수
# ---------------------------------------------------------------------------


def is_supported_action(action: str) -> bool:
    """시나리오 단계의 동작 이름이 우리가 지원하는 동작인지 확인합니다.

    Args:
        action: 확인하려는 동작 이름.

    Returns:
        지원하는 동작이면 ``True``, 그렇지 않으면 ``False``.
    """
    return action.strip() in SUPPORTED_ACTIONS


def describe_accessibility_node(node: AccessibilityNode) -> str:
    """접근성 노드를 사람이 읽기 좋은 한 줄 설명으로 바꿔 줍니다.

    선택자를 다시 찾을 때나 로그를 남길 때 유용합니다.

    Args:
        node: 설명을 만들고 싶은 접근성 노드.

    Returns:
        역할, 이름, 식별자, 위치 정보를 담은 한 줄 문자열.
    """
    role_or_tag = node.role or node.tag
    parts: list[str] = [f"[{role_or_tag}]"]

    if node.name:
        parts.append(f"이름 {node.name!r}")
    if node.text and node.text != node.name:
        parts.append(f"표시 글자 {node.text!r}")
    if node.aria_label:
        parts.append(f"aria-label {node.aria_label!r}")
    if node.placeholder:
        parts.append(f"자리표시 문구 {node.placeholder!r}")
    if node.element_id:
        parts.append(f"id {node.element_id!r}")
    if node.test_id:
        parts.append(f"data-testid {node.test_id!r}")
    if node.css_classes:
        parts.append(f"클래스 {', '.join(node.css_classes)}")

    box = node.bbox
    parts.append(
        f"위치 (x={box.x}, y={box.y}, 너비={box.width}, 높이={box.height})"
    )
    parts.append("보임" if node.is_visible else "숨김")
    return " / ".join(parts)


# ---------------------------------------------------------------------------
# 자료구조 정의
# ---------------------------------------------------------------------------


@dataclass
class BoundingBox:
    """화면에서 어떤 요소가 차지하는 위치와 크기를 나타내는 정수 사각형.

    Attributes:
        x: 사각형 왼쪽 위 모서리의 가로 좌표.
        y: 사각형 왼쪽 위 모서리의 세로 좌표.
        width: 사각형의 너비.
        height: 사각형의 높이.
    """

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        """모든 좌표와 크기가 0 이상의 정수인지 확인합니다."""
        self.x = _ensure_non_negative_int(self.x, "x")
        self.y = _ensure_non_negative_int(self.y, "y")
        self.width = _ensure_non_negative_int(self.width, "width")
        self.height = _ensure_non_negative_int(self.height, "height")

    @property
    def area(self) -> int:
        """사각형의 넓이를 정수로 돌려줍니다. 넓이가 0이면 화면에 크기가 없는 요소입니다."""
        return self.width * self.height

    def to_dict(self) -> dict[str, int]:
        """json 저장이나 로그 출력을 위해 사각형 정보를 딕셔너리로 바꿉니다.

        Returns:
            ``x``, ``y``, ``width``, ``height`` 네 개의 정수 항목을 담은 딕셔너리.
        """
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }


@dataclass
class AccessibilityNode:
    """접근성 트리에서 추출한 요소 한 개의 정보.

    Attributes:
        node_id: 접근성 트리 안에서 이 노드를 구분하는 고유 문자열.
        tag: html 태그 이름. 예 ``button``, ``input``.
        role: 접근성 역할. 예 ``button``, ``textbox``, ``link``.
        name: 화면에 보이는 이름이나 접근성 이름.
        text: 요소 안의 표시 글자.
        element_id: html 의 ``id`` 속성 값.
        test_id: ``data-testid`` 속성 값.
        aria_label: ``aria-label`` 속성 값.
        placeholder: 입력 창의 자리표시 문구.
        css_classes: 요소에 적용된 클래스 이름 목록.
        bbox: 요소가 차지하는 화면 영역.
        is_visible: 화면에 실제로 보이는 요소이면 ``True``.
    """

    node_id: str
    tag: str
    role: str
    name: str
    text: str = ""
    element_id: str = ""
    test_id: str = ""
    aria_label: str = ""
    placeholder: str = ""
    css_classes: list[str] = field(default_factory=list)
    bbox: BoundingBox = field(default_factory=lambda: BoundingBox(0, 0, 100, 32))
    is_visible: bool = True

    def __post_init__(self) -> None:
        """식별자와 태그 이름이 비어 있지 않은지 확인합니다."""
        if not self.node_id.strip():
            raise ValueError("접근성 노드의 node_id 는 비어 있을 수 없습니다.")
        if not self.tag.strip():
            raise ValueError("접근성 노드의 tag 는 비어 있을 수 없습니다.")
        self.node_id = self.node_id.strip()
        self.tag = self.tag.strip()

    @property
    def is_interactive(self) -> bool:
        """사용자가 조작할 수 있는 요소인지 역할 정보만으로 판단합니다.

        Returns:
            클릭하거나 글자를 넣을 수 있는 역할이면 ``True``.
        """
        interactive_roles = {
            "button",
            "link",
            "textbox",
            "searchbox",
            "checkbox",
            "radio",
            "combobox",
            "menuitem",
            "tab",
            "switch",
            "option",
        }
        return self.role.strip().lower() in interactive_roles

    def to_dict(self) -> dict[str, object]:
        """노드 전체 정보를 딕셔너리로 바꿔서 리포트나 로그에 쓰기 좋게 만듭니다.

        Returns:
            모든 항목과 사각형 정보를 담은 딕셔너리.
        """
        return {
            "node_id": self.node_id,
            "tag": self.tag,
            "role": self.role,
            "name": self.name,
            "text": self.text,
            "element_id": self.element_id,
            "test_id": self.test_id,
            "aria_label": self.aria_label,
            "placeholder": self.placeholder,
            "css_classes": list(self.css_classes),
            "bbox": self.bbox.to_dict(),
            "is_visible": self.is_visible,
        }


@dataclass
class ScenarioStep:
    """시나리오 파일에 적힌 한 단계의 지시.

    Attributes:
        step_id: 단계를 구분하는 고유 문자열. 예 ``step_1``.
        description: 사람이 읽을 수 있는 단계 설명.
        action: 수행할 동작 이름. ``SUPPORTED_ACTIONS`` 참고.
        selector: 원래 시나리오에 적힌 선택자.
        target_intent: "사용 이름 입력창", "검색 버튼" 처럼 화면에서 무엇을find할지
            나타내는 의도 문장. 선택자가 깨졌을 때 이 문장으로 다시 찾습니다.
        expected_role: 요소가 가져야 하는 접근성 역할.
        username_selector: 사용자 이름 입력창 선택자.
        password_selector: 비밀번호 입력창 선택자.
        username_value: 사용자 이름 입력 값.
        password_value: 비밀번호 입력 값.
        input_selector: ``fill`` 동작에서 사용할 입력창 선택자.
        input_value: ``fill`` 동작에서 넣을 값.
        expected_text: ``assert_text`` 동작에서 확인할 글자.
    """

    step_id: str
    description: str
    action: str
    selector: str
    target_intent: str
    expected_role: str = ""
    username_selector: str = ""
    password_selector: str = ""
    username_value: str = ""
    password_value: str = ""
    input_selector: str = ""
    input_value: str = ""
    expected_text: str = ""

    @property
    def can_be_executed(self) -> bool:
        """이 단계를 수행하는 데 필요한 값이 모두 채워졌는지 확인합니다.

        Returns:
            필요한 값이 전부 있으면 ``True``.
        """
        return not self.find_missing_required_fields()

    def find_missing_required_fields(self) -> list[str]:
        """동작에 따라 꼭 필요한데 비어 있는 항목 이름을 찾아 돌려줍니다.

        Returns:
            비어 있는 항목 이름 목록. 모두 채워져 있으면 빈 목록.
        """
        required_field_names = ACTION_REQUIRED_FIELDS.get(
            self.action.strip(), ("selector",)
        )
        missing_field_names: list[str] = []
        for field_name in required_field_names:
            field_value = getattr(self, field_name)
            if not field_value.strip():
                missing_field_names.append(field_name)
        return missing_field_names

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> ScenarioStep:
        """딕셔너리 하나로부터 시나리오 단계를 만들어 반환합니다.

        Args:
            raw: 시나리오 파일에서 읽은 한 단계 정보 딕셔너리.

        Returns:
            값이 채워진 ``ScenarioStep`` 객체.

        Raises:
            ValueError: 딕셔너리가 아니거나, 필요한 값이 없거나,
                지원하지 않는 동작이면 발생합니다.
        """
        if not isinstance(raw, dict):
            raise ValueError(
                f"시나리오 단계는 딕셔너리 형태여야 합니다. (받은 자료형: {type(raw).__name__})"
            )

        step = cls(
            step_id=_ensure_required_text(raw, "step_id"),
            description=_ensure_required_text(raw, "description"),
            action=_ensure_required_text(raw, "action"),
            selector=_ensure_required_text(raw, "selector"),
            target_intent=_ensure_required_text(raw, "target_intent"),
            expected_role=_read_optional_text(raw, "expected_role"),
            username_selector=_read_optional_text(raw, "username_selector"),
            password_selector=_read_optional_text(raw, "password_selector"),
            username_value=_read_optional_text(raw, "username_value"),
            password_value=_read_optional_text(raw, "password_value"),
            input_selector=_read_optional_text(raw, "input_selector"),
            input_value=_read_optional_text(raw, "input_value"),
            expected_text=_read_optional_text(raw, "expected_text"),
        )

        if not is_supported_action(step.action):
            supported_text = ", ".join(sorted(SUPPORTED_ACTIONS))
            raise ValueError(
                f"단계 '{step.step_id}'의 동작 이름 '{step.action}'은(는) 지원하지 않습니다. "
                f"사용할 수 있는 동작: {supported_text}"
            )

        missing_field_names = step.find_missing_required_fields()
        if missing_field_names:
            missing_text = ", ".join(missing_field_names)
            raise ValueError(
                f"단계 '{step.step_id}'에 필요한 값이 비어 있습니다: {missing_text}"
            )

        return step


@dataclass
class ScenarioDefinition:
    """시나리오 파일 전체를 나타내는 자료구조.

    Attributes:
        scenario_name: 시나리오 이름.
        description: 시나리오가 무엇을 확인하는지 적힌 문장.
        target_path: 테스트할 화면 경로. 예 ``/login``.
        steps: 수행할 단계 목록.
    """

    scenario_name: str
    description: str
    target_path: str
    steps: list[ScenarioStep]

    def __post_init__(self) -> None:
        """이름, 경로, 단계 목록이 올바른지 확인합니다."""
        self.scenario_name = self.scenario_name.strip()
        self.description = self.description.strip()
        self.target_path = self.target_path.strip()

        if not self.scenario_name:
            raise ValueError("시나리오 이름(scenario_name)은 비어 있을 수 없습니다.")
        if not self.target_path:
            raise ValueError("대상 화면 경로(target_path)는 비어 있을 수 없습니다.")
        if not self.steps:
            raise ValueError("시나리오에는 한 개 이상의 단계가 필요합니다.")

        used_step_ids: set[str] = set()
        for step in self.steps:
            if step.step_id in used_step_ids:
                raise ValueError(
                    f"단계 식별자(step_id) '{step.step_id}'가 시나리오 안에서 중복됩니다."
                )
            used_step_ids.add(step.step_id)

    @property
    def step_count(self) -> int:
        """시나리오에 담긴 단계 개수를 돌려줍니다."""
        return len(self.steps)

    def find_step(self, step_id: str) -> ScenarioStep | None:
        """단계 식별자로 단계를 찾습니다.

        Args:
            step_id: 찾고 싶은 단계 식별자.

        Returns:
            찾은 단계가 있으면 그 단계, 없으면 ``None``.
        """
        wanted_step_id = step_id.strip()
        for step in self.steps:
            if step.step_id == wanted_step_id:
                return step
        return None

    @classmethod
    def from_json_file(cls, path: Path) -> ScenarioDefinition:
        """json 시나리오 파일을 읽어 시나리오 정의 객체로 만듭니다.

        Args:
            path: 읽을 시나리오 파일 경로.

        Returns:
            값이 채워진 ``ScenarioDefinition`` 객체.

        Raises:
            FileNotFoundError: 파일이 없으면 발생합니다.
            ValueError: 경로가 파일이 아니거나, 내용을 읽을 수 없거나,
                json 형식이나 필수 항목이 잘못되면 발생합니다.
        """
        file_path = Path(path)

        if not file_path.exists():
            raise FileNotFoundError(f"시나리오 파일을 찾을 수 없습니다: {file_path}")
        if not file_path.is_file():
            raise ValueError(f"시나리오 파일 경로가 가리키는 것이 파일이 아닙니다: {file_path}")

        try:
            raw_text = file_path.read_text(encoding="utf-8")
        except OSError as read_error:
            raise ValueError(
                f"시나리오 파일을 읽을 수 없습니다: {file_path} / 오류: {read_error}"
            ) from read_error

        raw_data = _parse_json_text(raw_text, file_path)

        if not isinstance(raw_data, dict):
            raise ValueError(
                f"시나리오 파일의 최상위 값은 딕셔너리여야 합니다. (받은 자료형: {type(raw_data).__name__})"
            )

        scenario_name = _ensure_required_text(raw_data, "scenario_name")
        target_path = _ensure_required_text(raw_data, "target_path")
        description = _read_optional_text(raw_data, "description")

        raw_steps = raw_data.get("steps")
        if raw_steps is None:
            raise ValueError("시나리오 파일에 단계 목록(steps) 항목이 없습니다.")
        if not isinstance(raw_steps, list):
            raise ValueError(
                f"단계 목록(steps)은 배열이어야 합니다. (받은 자료형: {type(raw_steps).__name__})"
            )
        if not raw_steps:
            raise ValueError("시나리오 파일의 단계 목록(steps)이 비어 있습니다.")

        parsed_steps: list[ScenarioStep] = []
        for step_index, raw_step in enumerate(raw_steps, start=1):
            if not isinstance(raw_step, dict):
                raise ValueError(
                    f"단계 목록 {step_index}번째 항목은 딕셔너리여야 합니다. "
                    f"(받은 자료형: {type(raw_step).__name__})"
                )
            try:
                parsed_steps.append(ScenarioStep.from_dict(raw_step))
            except ValueError as step_error:
                raise ValueError(
                    f"단계 목록 {step_index}번째 항목을 처리하지 못했습니다: {step_error}"
                ) from step_error

        return cls(
            scenario_name=scenario_name,
            description=description,
            target_path=target_path,
            steps=parsed_steps,
        )


@dataclass
class HealingSuggestion:
    """끊긴 선택자를 대신 사용할 수 있는 선택자 추천 정보.

    Attributes:
        step_id: 추천이 붙는 시나리오 단계 식별자.
        broken_selector: 더 이상 동작하지 않는 원래 선택자.
        suggested_selector: 새로 추천하는 선택자.
        selector_strategy: 추천에 사용한 전략 이름. ``SUPPORTED_SELECTOR_STRATEGIES`` 참고.
        matched_node_id: 새 선택자와 맞춘 접근성 노드 식별자.
        confidence: 0.0 에서 1.0 사이의 신뢰도 값.
        rationale: 왜 이 선택자를 추천했는지 적힌 한국어 문장.
        vlm_backend: 추천을 만든 백엔드 이름. ``LOCAL_VLM_API_BACKEND`` 또는
            ``LOCAL_HEURISTIC_BACKEND``.
    """

    step_id: str
    broken_selector: str
    suggested_selector: str
    selector_strategy: str
    matched_node_id: str
    confidence: float
    rationale: str
    vlm_backend: str = LOCAL_HEURISTIC_BACKEND

    def __post_init__(self) -> None:
        """추천 선택자가 있는지와 신뢰도 범위가 올바른지 확인합니다."""
        self.step_id = self.step_id.strip()
        self.suggested_selector = self.suggested_selector.strip()
        self.selector_strategy = self.selector_strategy.strip()

        if not self.step_id:
            raise ValueError("추천 정보의 step_id 는 비어 있을 수 없습니다.")
        if not self.suggested_selector:
            raise ValueError("추천 선택자(suggested_selector)는 비어 있을 수 없습니다.")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(
                f"신뢰도 값은 0.0 이상 1.0 이어야 합니다. (받은 값: {self.confidence})"
            )

    @property
    def is_high_confidence(self) -> bool:
        """신뢰도가 충분히 높아 바로 적용해도 될 만한 추천인지 판단합니다.

        Returns:
            신뢰도가 ``HIGH_CONFIDENCE_THRESHOLD`` 이상이면 ``True``.
        """
        return self.confidence >= HIGH_CONFIDENCE_THRESHOLD

    @property
    def is_from_heuristic_backend(self) -> bool:
        """시각 모델을 쓰지 않고 규칙만으로 만든 추천인지 확인합니다.

        Returns:
            규칙 기반 백엔드면 ``True``.
        """
        return self.vlm_backend == LOCAL_HEURISTIC_BACKEND


@dataclass
class StepExecutionResult:
    """시나리오 한 단계를 실행한 결과.

    Attributes:
        step_id: 실행한 단계 식별자.
        description: 단계 설명.
        action: 수행한 동작 이름.
        used_selector: 실제로 사용된 선택자. 자동 수정이 일어났다면 수정된 선택자입니다.
        is_passed: 단계가 성공했으면 ``True``.
        is_healed: 선택자를 자동 수정해서 성공했으면 ``True``.
        error_message: 실패했다면 남긴 오류 메시지.
        screenshot_path: 실행 순간에 저장한 그림 파일 경로.
        a11y_snapshot_path: 실행 순간의 접근성 정보 스냅샷 파일 경로.
        healing_suggestion: 자동 수정에 쓴 추천 정보. 없으면 ``None``.
    """

    step_id: str
    description: str
    action: str
    used_selector: str
    is_passed: bool
    is_healed: bool = False
    error_message: str = ""
    screenshot_path: str = ""
    a11y_snapshot_path: str = ""
    healing_suggestion: HealingSuggestion | None = None

    @property
    def is_failed(self) -> bool:
        """단계가 실패했는지 확인합니다. ``is_passed`` 의 반대 값입니다.

        Returns:
            실패하면 ``True``.
        """
        return not self.is_passed

    @property
    def has_healing_suggestion(self) -> bool:
        """이 결과에 추천 정보가 붙어 있는지 확인합니다.

        Returns:
            추천 정보가 있으면 ``True``.
        """
        return self.healing_suggestion is not None


@dataclass
class QaRunReport:
    """시나리오 한 번의 전체 실행에 대한 종합 보고서.

    Attributes:
        scenario_name: 실행한 시나리오 이름.
        driver_name: 브라우저 조작 장치 이름. 예 ``local_chrome``.
        target_url: 실제로 접속한 화면 주소.
        scenario_file_path: 시나리오 파일 경로.
        is_initial_run_passed: 처음 실행이 전부 성공했으면 ``True``.
        is_final_run_passed: 선택자를 수정한 뒤의 실행이 전부 성공했으면 ``True``.
        initial_results: 처음 실행의 단계별 결과 목록.
        healed_results: 선택자를 수정한 뒤 실행의 단계별 결과 목록.
        healing_suggestions: 만들어진 추천 정보 목록.
        unified_diff_text: 수정된 선택자를 표시하는 비교 문구.
        console_errors: 브라우저 콘솔에서 모은 오류 메시지 목록.
        report_markdown_path: 마크다운 보고서 파일 경로.
    """

    scenario_name: str
    driver_name: str
    target_url: str
    scenario_file_path: str
    is_initial_run_passed: bool
    is_final_run_passed: bool
    initial_results: list[StepExecutionResult]
    healed_results: list[StepExecutionResult]
    healing_suggestions: list[HealingSuggestion]
    unified_diff_text: str = ""
    console_errors: list[str] = field(default_factory=list)
    report_markdown_path: str = ""

    @property
    def has_healing_suggestions(self) -> bool:
        """자동 수정을 위해 만들어진 추천이 하나라도 있는지 확인합니다.

        Returns:
            추천이 하나 이상 있으면 ``True``.
        """
        return len(self.healing_suggestions) > 0

    @property
    def healed_step_count(self) -> bool | int:
        """자동 수정이 적용된 단계 개수를 돌려줍니다."""
        return sum(1 for result in self.healed_results if result.is_healed)

    @property
    def has_console_errors(self) -> bool:
        """콘솔 오류가 하나라도 남았는지 확인합니다.

        Returns:
            오류 메시지가 하나 이상 있으면 ``True``.
        """
        return len(self.console_errors) > 0

    @property
    def healed_step_count(self) -> int:
        """자동 수정이 적용된 단계 개수를 돌려줍니다."""
        return sum(1 for result in self.healed_results if result.is_healed)
