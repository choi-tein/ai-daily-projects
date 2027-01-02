"""접근성 트리 정보와 시각 모델 결과를 이어 붙여 끊긴 셀렉터를 스스로 고치는 도구.

이 파일은 파이썬 표준 라이브러리(difflib, json, pathlib, typing)만 사용하고
역할이 다른 다섯 가지 공개 함수를 한데 섞지 않고, 각각 한 가지 일만 하게 나눴습니다.

    * ``build_robust_selector``        : 접근성 노드로 가장 튼튼한 선택자 만들기
    * ``create_healing_suggestion``    : 깨진 단계에 대한 대체 셀렉터 추천 만들기
    * ``generate_scenario_patch_diff`` : 시나리오 파일을 어떻게 바꿀지 비교 글로 만들기
    * ``render_markdown_report``       : 실행 결과를 한국어 마크다운 보고서로 바꾸기
    * ``save_markdown_report``         : 보고서를 파일로 저장하기

문제가 생기면 항상 한국어로 된 명확한 메시지를 담은 예외를 던져서
어디서 무너졌는지 바로 알 수 있게 했습니다.
"""

from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Final

from vision_qa.models import (
    AccessibilityNode,
    HealingSuggestion,
    QaRunReport,
    ScenarioDefinition,
    ScenarioStep,
    StepExecutionResult,
)
from vision_qa.vlm_client import VlmLocateResult

__all__ = [
    "build_robust_selector",
    "create_healing_suggestion",
    "generate_scenario_patch_diff",
    "render_markdown_report",
    "save_markdown_report",
]

#: 마크다운 표에서 값이 비어 있을 때 대신 쓰는 문구.
EMPTY_TABLE_CELL: Final[str] = "-"

#: 시각 모델이 분석 근거를 남기지 않았을 때 대신 쓰는 문구.
EMPTY_RATIONALE_TEXT: Final[str] = "시각 모델이 남긴 분석 근거가 없습니다."

#: 저장할 때 쓰는 문자 인코딩.
REPORT_ENCODING: Final[str] = "utf-8"


# ---------------------------------------------------------------------------
# 1. 튼튼한 선택자 만들기
# ---------------------------------------------------------------------------


def build_robust_selector(node: AccessibilityNode) -> tuple[str, str]:
    """접근성 노드에 맞춰 가장 튼튼한 선택자 하나를 골라 만듭니다.

    튼튼함은 아래 순서대로 확인해서 정합니다. 앞쪽에 있을수록 화면이 바뀌어도
    잘 살아남습니다.

    1. ``data-testid`` 속성: 개발자가 직접 넣어 주는 표식이라 가장 변하지 않습니다.
    2. 접근성 역할과 이름: 화면 읽기 도구가 쓰는 정보라 유지 보수가 잘 됩니다.
    3. ``aria-label`` 속성: 역할 정보가 없을 때 라벨만으로도 찾습니다.
    4. ``id`` 속성: 위 방법이 모두 막혔을 때 쓰는 마지막 방법입니다.

    Args:
        node: 선택자를 만들고 싶은 접근성 노드.

    Returns:
        ``(선택자 문자열, 전략 이름)`` 짝을 돌려줍니다.

    Raises:
        ValueError: 네 가지 방법 모두에 쓸 정보가 없으면 발생합니다.
    """
    if node.test_id:
        return f"{node.tag}[data-testid='{node.test_id}']", "data-testid"

    accessible_label = _pick_accessible_label(node)
    if node.role and accessible_label:
        return f"role={node.role}[name='{accessible_label}']", "role_and_name"

    if node.aria_label:
        return f"{node.tag}[aria-label='{node.aria_label}']", "aria-label"

    if node.element_id:
        return f"#{node.element_id}", "id"

    raise ValueError(
        f"접근성 노드 '{node.node_id}' 에는 선택자로 쓸 정보가 없습니다. "
        "data-testid, 접근성 역할과 이름, aria-label, id 중 하나가 필요합니다."
    )


def _pick_accessible_label(node: AccessibilityNode) -> str:
    """화면에서 요소를 부르는 이름 하나를 골라 정리해서 돌려줍니다.

    ``aria-label``, ``name``, ``text`` 순으로 채워진 값을 첫 번째로 사용합니다.

    Args:
        node: 이름을 찾을 접근성 노드.

    Returns:
        찾은 이름 문자열. 모두 비어 있으면 빈 문자열.
    """
    for candidate in (node.aria_label, node.name, node.text):
        cleaned_candidate = candidate.strip()
        if cleaned_candidate:
            return cleaned_candidate
    return ""


# ---------------------------------------------------------------------------
# 2. 대체 셀렉터 추천 만들기
# ---------------------------------------------------------------------------


def create_healing_suggestion(
    step: ScenarioStep,
    a11y_nodes: list[AccessibilityNode],
    vlm_result: VlmLocateResult,
) -> HealingSuggestion:
    """깨진 단계와 시각 모델 검색 결과를 이어 붙여 추천 하나를 만듭니다.

    Args:
        step: 선택자가 깨진 시나리오 단계.
        a11y_nodes: 실행 순간에 모은 접근성 노드 목록 전체.
        vlm_result: 시각 모델이 돌려준 요소 위치 검색 결과.

    Returns:
        시나리오 파일에 그대로 넣을 수 있는 ``HealingSuggestion`` 객체.

    Raises:
        ValueError: 시각 모델이 찾은 노드를 접근성 목록에서 찾지 못했거나,
            노드에 선택자 정보를 담고 있지 않으면 발생합니다.
    """
    matched_node_id = vlm_result.matched_node_id.strip()
    if not matched_node_id:
        raise ValueError(
            f"단계 '{step.step_id}' 의 추천을 만들 수 없습니다. "
            "시각 모델이 찾은 접근성 노드 식별자가 비어 있습니다."
        )

    matched_node = _find_node_by_id(a11y_nodes, matched_node_id, step.step_id)
    suggested_selector, selector_strategy = build_robust_selector(matched_node)

    rationale_text = vlm_result.reason.strip() or EMPTY_RATIONALE_TEXT

    return HealingSuggestion(
        step_id=step.step_id,
        broken_selector=step.selector,
        suggested_selector=suggested_selector,
        selector_strategy=selector_strategy,
        matched_node_id=matched_node.node_id,
        confidence=vlm_result.confidence,
        rationale=rationale_text,
        vlm_backend=vlm_result.backend_used,
    )


def _find_node_by_id(
    a11y_nodes: list[AccessibilityNode],
    matched_node_id: str,
    step_id: str,
) -> AccessibilityNode:
    """접근성 노드 목록에서 식별자로 노드 하나를 찾아 돌려줍니다.

    Args:
        a11y_nodes: 찾을 대상이 되는 접근성 노드 목록.
        matched_node_id: 찾고 싶은 노드 식별자.
        step_id: 오류 메시지에 함께 넣을 단계 식별자.

    Returns:
        찾은 접근성 노드.

    Raises:
        ValueError: 목록에 그 노드가 없으면 발생합니다.
    """
    for node in a11y_nodes:
        if node.node_id == matched_node_id:
            return node

    raise ValueError(
        f"단계 '{step_id}' 의 시각 모델 검색 결과에 적힌 접근성 노드 "
        f"'{matched_node_id}' 를 모은 노드 {len(a11y_nodes)}개에서 찾을 수 없습니다. "
        "접근성 트리를 새로 모은 뒤 추천을 다시 만들어 주세요."
    )


# ---------------------------------------------------------------------------
# 3. 시나리오 수정 비교 글 만들기
# ---------------------------------------------------------------------------


def generate_scenario_patch_diff(
    scenario_file_path: Path,
    healing_suggestions: list[HealingSuggestion],
) -> str:
    """추천을 시나리오 파일에 적용했을 때의 변화를 비교 글로 만듭니다.

    비교 글은 읽기 쉽게 만들기 위해 원본 파일과 수정본을 같은 형식
    (json 을 들여쓰기 2칸으로 정리한 형태)으로 다시 정렬한 뒤 두 줄 목록을
    서로 비교합니다. 그래서 파일의 원래 들여쓰기가 어수선해도 비교 글은
    깔끔하게 나옵니다.

    Args:
        scenario_file_path: 비교할 시나리오 파일 경로.
        healing_suggestions: 적용할 추천 목록.

    Returns:
        비교 글 문자열. 추천이 하나도 없으면 빈 문자열을 돌려줍니다.

    Raises:
        FileNotFoundError: 시나리오 파일이 없으면 발생합니다.
        ValueError: 파일이 올바른 시나리오가 아니거나, 추천에 적힌 단계를
            파일에서 찾지 못하면 발생합니다.
    """
    if not healing_suggestions:
        return ""

    file_path = Path(scenario_file_path)
    scenario = ScenarioDefinition.from_json_file(file_path)
    _ensure_suggestion_steps_exist(scenario, healing_suggestions)

    original_data = _read_scenario_json(file_path)
    patched_data = _replace_selectors_in_scenario(original_data, healing_suggestions)

    diff_lines = difflib.unified_diff(
        _dump_json_pretty(original_data).splitlines(),
        _dump_json_pretty(patched_data).splitlines(),
        fromfile=f"a/{file_path.name}",
        tofile=f"b/{file_path.name}",
        lineterm="",
    )
    return "\n".join(diff_lines)


def _ensure_suggestion_steps_exist(
    scenario: ScenarioDefinition,
    healing_suggestions: list[HealingSuggestion],
) -> None:
    """추천에 적힌 단계가 모두 시나리오 파일에 있는지 확인합니다.

    Args:
        scenario: 파일에서 읽어 만든 시나리오 정의.
        healing_suggestions: 확인할 추천 목록.

    Raises:
        ValueError: 파일에 없는 단계 식별자의 추천이 하나라도 있으면 발생합니다.
    """
    missing_step_ids = [
        suggestion.step_id
        for suggestion in healing_suggestions
        if scenario.find_step(suggestion.step_id) is None
    ]
    if not missing_step_ids:
        return

    raise ValueError(
        f"시나리오 '{scenario.scenario_name}' 파일에 없는 단계 식별자의 추천이 있습니다: "
        f"{', '.join(missing_step_ids)}"
    )


def _read_scenario_json(file_path: Path) -> dict[str, object]:
    """시나리오 파일을 읽어 json 딕셔너리로 돌려줍니다.

    Args:
        file_path: 읽을 시나리오 파일 경로.

    Returns:
        파일 내용을 딕셔너리로 바꾼 값.

    Raises:
        ValueError: json 형식이 잘못되거나 최상위 값이 딕셔너리가 아니면 발생합니다.
    """
    raw_text = file_path.read_text(encoding=REPORT_ENCODING)

    try:
        parsed_data = json.loads(raw_text)
    except json.JSONDecodeError as decode_error:
        raise ValueError(
            f"시나리오 파일의 json 형식이 올바르지 않습니다: {file_path} "
            f"/ 오류: {decode_error}"
        ) from decode_error

    if not isinstance(parsed_data, dict):
        raise ValueError(
            f"시나리오 파일의 최상위 값은 딕셔너리여야 합니다: {file_path} "
            f"(받은 자료형: {type(parsed_data).__name__})"
        )
    return parsed_data


def _replace_selectors_in_scenario(
    scenario_data: dict[str, object],
    healing_suggestions: list[HealingSuggestion],
) -> dict[str, object]:
    """추천만큼만 셀렉터를 바꾼 시나리오 복사본을 만듭니다.

    원본 딕셔너리는 그대로 두고, 단계 목록만 새로 만들어 복사본에 넣습니다.

    Args:
        scenario_data: 원본 시나리오 딕셔너리.
        healing_suggestions: 적용할 추천 목록.

    Returns:
        셀렉터를 교체한 시나리오 복사본.

    Raises:
        ValueError: 단계 목록이 배열이 아니거나 항목이 딕셔너리가 아니면 발생합니다.
    """
    suggestions_by_step_id = {
        suggestion.step_id: suggestion for suggestion in healing_suggestions
    }

    raw_steps = scenario_data.get("steps")
    if not isinstance(raw_steps, list):
        raise ValueError("시나리오 파일의 단계 목록(steps)은 배열이어야 합니다.")

    patched_steps: list[object] = []
    for step_index, raw_step in enumerate(raw_steps, start=1):
        if not isinstance(raw_step, dict):
            raise ValueError(
                f"단계 목록 {step_index}번째 항목은 딕셔너리여야 합니다. "
                f"(받은 자료형: {type(raw_step).__name__})"
            )

        patched_step = dict(raw_step)
        step_id = str(patched_step.get("step_id", "")).strip()
        suggestion = suggestions_by_step_id.get(step_id)
        if suggestion is not None:
            patched_step["selector"] = suggestion.suggested_selector
        patched_steps.append(patched_step)

    patched_data = dict(scenario_data)
    patched_data["steps"] = patched_steps
    return patched_data


def _dump_json_pretty(data: object) -> str:
    """자료한개를 한글이 깨지지 않는 예쁜 형식의 문자열로 바꿉니다.

    Args:
        data: 문자열로 바꿀 자료.

    Returns:
        들여쓰기 2칸의 json 문자열과 마지막 줄바꿈 문자.
    """
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


# ---------------------------------------------------------------------------
# 4. 마크다운 보고서 만들기
# ---------------------------------------------------------------------------


def render_markdown_report(report: QaRunReport) -> str:
    """실행 보고서 자료를 처음 보는 사람도 읽기 쉬운 한국어 마크다운으로 바꿉니다.

    보고서에는 다음 내용이 차례대로 들어갑니다.

    1. 요약 표
    2. 1차 실행의 단계별 결과 표
    3. 자가 치유 분석과 대체 셀렉터 제안
    4. 자가 치유 후 재실행 검증 결과 표
    5. 제안한 수정 내용을 담은 비교 글

    Args:
        report: 한 번의 실행에 대한 종합 보고서 자료.

    Returns:
        마지막 줄바꿈으로 끝나는 마크다운 문서 문자열.
    """
    sections = [
        _render_title_section(report),
        _render_summary_section(report),
        _render_initial_run_section(report),
        _render_healing_section(report),
        _render_healed_run_section(report),
        _render_diff_section(report),
    ]

    console_section = _render_console_error_section(report)
    if console_section:
        sections.append(console_section)

    return "\n\n".join(sections).rstrip() + "\n"


def _render_title_section(report: QaRunReport) -> str:
    """문서 제목과 한 문장 설명을 만들어 돌려줍니다."""
    return "\n".join(
        [
            f"# 시나리오 '{report.scenario_name}' 품질 보증 보고서",
            "",
            f"`{report.scenario_file_path}` 시나리오를 `{report.driver_name}` 드라이버로 "
            f"{report.target_url} 화면에서 실행한 결과를 정리했습니다.",
        ]
    )


def _render_summary_section(report: QaRunReport) -> str:
    """실행 전체를 한눈에 볼 수 있는 요약 표를 만들어 돌려줍니다."""
    summary_rows: list[tuple[str, str]] = [
        ("시나리오", report.scenario_name),
        ("드라이버", report.driver_name),
        ("대상 URL", report.target_url),
        ("시나리오 파일", f"`{report.scenario_file_path}`"),
        (
            "1차 실행 결과",
            _describe_run_result(report.is_initial_run_passed, report.initial_results),
        ),
        (
            "자가 치유 후 재실행 결과",
            _describe_run_result(report.is_final_run_passed, report.healed_results),
        ),
        ("콘솔 에러 수", f"{len(report.console_errors)}건"),
    ]

    lines = [
        "## 1. 요약",
        "",
        "표로 먼저 결과를 확인합니다.",
        "",
        "항목 | 내용",
        "--- | ---",
    ]
    lines.extend(_table_row([row_name, row_value]) for row_name, row_value in summary_rows)
    lines.append("")
    lines.append(f"- 선택자를 자동으로 고쳐 재실행한 단계 수: {report.healed_step_count}단계")
    return "\n".join(lines)


def _describe_run_result(is_passed: bool, results: list[StepExecutionResult]) -> str:
    """실행 한 번의 성공 여부를 사람이 읽는 문장으로 바꿔 줍니다."""
    status_text = "통과" if is_passed else "실패"
    if not results:
        return status_text

    passed_count = sum(1 for result in results if result.is_passed)
    return f"{status_text} ({passed_count}/{len(results)}단계 성공)"


def _render_initial_run_section(report: QaRunReport) -> str:
    """1차 실행의 단계별 결과를 담은 표를 만들어 돌려줍니다."""
    lines = [
        "## 2. 1차 실행 단계별 결과",
        "",
        "처음 실행에서 각 단계가 어땠는지 정리한 표입니다.",
        "",
        "단계 ID | 설명 | 사용 셀렉터 | 통과 여부 | 오류 및 아티팩트",
        "--- | --- | --- | --- | ---",
    ]

    if not report.initial_results:
        lines.append(_table_row([EMPTY_TABLE_CELL, "기록된 단계가 없습니다", EMPTY_TABLE_CELL, EMPTY_TABLE_CELL, EMPTY_TABLE_CELL]))
        return "\n".join(lines)

    for result in report.initial_results:
        lines.append(
            _table_row(
                [
                    f"`{result.step_id}`",
                    result.description,
                    f"`{result.used_selector}`",
                    "통과" if result.is_passed else "실패",
                    _describe_step_notes(result),
                ]
            )
        )
    return "\n".join(lines)


def _describe_step_notes(result: StepExecutionResult) -> str:
    """단계 결과에 남은 오류 메시지와 chứng거 파일 경로를 한 줄로 묶습니다."""
    notes: list[str] = []

    if result.is_failed and result.error_message.strip():
        notes.append(f"오류: {result.error_message.strip()}")
    if result.screenshot_path:
        notes.append(f"스크린샷: {result.screenshot_path}")
    if result.a11y_snapshot_path:
        notes.append(f"접근성 트리: {result.a11y_snapshot_path}")

    if not notes:
        return "없음"
    return " / ".join(notes)


def _render_healing_section(report: QaRunReport) -> str:
    """대체 셀렉터 제안 내용을 항목별로 정리해 돌려줍니다."""
    lines = ["## 3. 자가 치유 분석 및 대체 셀렉터 제안", ""]

    if not report.healing_suggestions:
        lines.append("모든 셀렉터가 그대로 동작해서 제안할 대체 셀렉터가 없습니다.")
        return "\n".join(lines)

    initial_results_by_step_id = {
        result.step_id: result for result in report.initial_results
    }

    lines.append(f"총 {len(report.healing_suggestions)}개의 대체 셀렉터를 제안했습니다.")
    lines.append("")

    for suggestion_index, suggestion in enumerate(report.healing_suggestions, start=1):
        failed_result = initial_results_by_step_id.get(suggestion.step_id)
        lines.extend(
            _render_suggestion_block(
                suggestion_index=suggestion_index,
                suggestion=suggestion,
                failed_result=failed_result,
            )
        )
    return "\n".join(lines)


def _render_suggestion_block(
    suggestion_index: int,
    suggestion: HealingSuggestion,
    failed_result: StepExecutionResult | None,
) -> list[str]:
    """추천 하나를 표와 확인 목록으로 구성한 마크다운 줄 목록을 만들어 돌려줍니다."""
    detail_rows: list[tuple[str, str]] = [
        ("깨진 셀렉터", f"`{suggestion.broken_selector}`"),
        ("제안 셀렉터", f"`{suggestion.suggested_selector}`"),
        ("선택 전략", suggestion.selector_strategy),
        ("VLM 백엔드", suggestion.vlm_backend),
        ("신뢰도", _format_confidence(suggestion.confidence)),
        ("바로 적용 가능 여부", "예" if suggestion.is_high_confidence else "아니오"),
        ("분석 근거", suggestion.rationale or EMPTY_RATIONALE_TEXT),
    ]

    lines = [
        f"### 추천 {suggestion_index}. 단계 `{suggestion.step_id}`",
        "",
        "항목 | 내용",
        "--- | ---",
    ]
    lines.extend(_table_row([row_name, row_value]) for row_name, row_value in detail_rows)

    screenshot_path = failed_result.screenshot_path if failed_result else ""
    snapshot_path = failed_result.a11y_snapshot_path if failed_result else ""

    lines.extend(
        [
            "",
            f"- 맞춘 접근성 노드 식별자: `{suggestion.matched_node_id}`",
            f"- 캡처 스크린샷 경로: {_describe_artifact_path(screenshot_path)}",
            f"- 접근성 트리 스냅샷 경로: {_describe_artifact_path(snapshot_path)}",
        ]
    )
    return lines


def _describe_artifact_path(artifact_path: str) -> str:
    """증거 파일 경로를 표기하고, 경로가 없으면 '없음'이라고 알립니다."""
    cleaned_path = artifact_path.strip()
    if not cleaned_path:
        return "없음"
    return f"`{cleaned_path}`"


def _render_healed_run_section(report: QaRunReport) -> str:
    """셀렉터를 고친 뒤의 재실행 결과를 담은 표를 만들어 돌려줍니다."""
    lines = [
        "## 4. 자가 치유 후 재실행 검증 결과",
        "",
        "제안한 선택자로 다시 실행했을 때의 결과입니다.",
        "",
        "단계 ID | 설명 | 사용 셀렉터 | 통과 여부 | 자동 수정 여부",
        "--- | --- | --- | --- | ---",
    ]

    if not report.healed_results:
        lines.append(
            _table_row(
                [
                    EMPTY_TABLE_CELL,
                    "재실행하지 않았습니다",
                    EMPTY_TABLE_CELL,
                    EMPTY_TABLE_CELL,
                    EMPTY_TABLE_CELL,
                ]
            )
        )
        return "\n".join(lines)

    for result in report.healed_results:
        lines.append(
            _table_row(
                [
                    f"`{result.step_id}`",
                    result.description,
                    f"`{result.used_selector}`",
                    "통과" if result.is_passed else "실패",
                    "예" if result.is_healed else "아니오",
                ]
            )
        )
    return "\n".join(lines)


def _render_diff_section(report: QaRunReport) -> str:
    """시나리오 파일 수정 내용을 코드 블록으로 감싸서 돌려줍니다."""
    lines = ["## 5. 제안 패치 Diff", ""]

    diff_text = report.unified_diff_text.strip()
    if not diff_text:
        lines.append("시나리오 파일을 그대로 두어도 좋은 상태라서 제안한 수정 내용이 없습니다.")
        return "\n".join(lines)

    lines.append("아래 내용을 시나리오 파일에 적용하면 선택자 수정이 완성됩니다.")
    lines.append("")
    lines.append("```diff")
    lines.append(diff_text)
    lines.append("```")

    return "\n".join(lines)


def _render_console_error_section(report: QaRunReport) -> str:
    """브라우저 콘솔에 남은 오류가 있을 때만 부록을 만들어 돌려줍니다."""
    if not report.console_errors:
        return ""

    lines = ["## 부록. 브라우저 콘솔 오류", ""]
    lines.extend(
        f"{error_index}. {_clean_table_cell(error_text)}"
        for error_index, error_text in enumerate(report.console_errors, start=1)
    )
    return "\n".join(lines)


def _table_row(cells: list[str]) -> str:
    """표 한 줄을 만들어 돌려줍니다.

    Args:
        cells: 한 줄에 넣을 칸 값들.

    Returns:
        ``|`` 로 연결해 정리한 표 한 줄 문자열.
    """
    return " | ".join(_clean_table_cell(cell) for cell in cells)


def _clean_table_cell(value: str) -> str:
    """표 안에서 형식이 깨지지 않도록 칸 값을 정리합니다.

    줄바꿈과 여러 칸 공백을 한 칸 공백으로 바꾸고, 표를 끊는 ``|`` 문자는
   escape 합니다.

    Args:
        value: 표에 넣을 원본 문자열.

    Returns:
        정리된 문자열. 값이 비어 있으면 ``-``.
    """
    cleaned_value = " ".join(value.split())
    if not cleaned_value:
        return EMPTY_TABLE_CELL
    return cleaned_value.replace("|", "\\|")


def _format_confidence(confidence: float) -> str:
    """신뢰도 값을 백분율 문구로 바꿔 줍니다.

    Args:
        confidence: 0.0 에서 1.0 사이의 신뢰도 값.

    Returns:
        ``82%`` 같은 백분율 문자열.
    """
    return f"{confidence * 100:.0f}%"


# ---------------------------------------------------------------------------
# 5. 보고서 저장
# ---------------------------------------------------------------------------


def save_markdown_report(output_path: Path, markdown_content: str) -> Path:
    """마크다운 보고서를 파일로 저장하고 저장한 경로를 돌려줍니다.

    상위 폴더가 아직 없으면 함께 만들어서 저장 실패를 줄입니다.

    Args:
        output_path: 저장할 파일 경로.
        markdown_content: 저장할 마크다운 문서 내용.

    Returns:
        실제로 저장한 파일 경로.

    Raises:
        OSError: 폴더를 만들거나 파일을 쓰지 못하면 발생합니다.
    """
    file_path = Path(output_path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(markdown_content, encoding=REPORT_ENCODING)
    return file_path
