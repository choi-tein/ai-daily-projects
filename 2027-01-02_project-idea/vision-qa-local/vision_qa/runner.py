"""시나리오를 브라우저로 실행하고 끊긴 선택자를 스스로 고치는 실행 장치.

이 파일은 시나리오 파일 하나를 읽어 브라우저에서 한 단계씩 실행하고,
선택자를 찾지 못한 단계가 있으면 그림과 접근성 정보를 남겨 둔 뒤
새 선택자를 추천합니다. 그리고 추천한 선택자를 적용해 처음부터 다시 실행하고,
마지막에 마크다운 보고서를 남깁니다.

전체 진행 순서는 아래 두 단계입니다.
    1단계(

    2단계(


한 단계가 실패하면 그 뒤에 남은 단계는 수행하지 않고 멈춥니다.
실제 End to End 자동화 테스트가 깨진 지점에서 멈추는 방식과 같습니다.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final, NamedTuple

from vision_qa.browser_driver import (
    BrowserDriver,
    SelectorNotFoundError,
    create_browser_driver,
)
from vision_qa.models import (
    AccessibilityNode,
    HealingSuggestion,
    QaRunReport,
    ScenarioDefinition,
    ScenarioStep,
    StepExecutionResult,
)
from vision_qa.sample_server import LocalSampleWebServer
from vision_qa.self_healer import (
    create_healing_suggestion,
    generate_scenario_patch_diff,
    render_markdown_report,
    save_markdown_report,
)
from vision_qa.vlm_client import LocalVlmClient

__all__ = [
    "INITIAL_PASS_LABEL",
    "HEALED_PASS_LABEL",
    "execute_single_step",
    "save_accessibility_snapshot",
    "run_scenario_pass",
    "run_self_healing_qa",
]


# ---------------------------------------------------------------------------
# 상수 정의
# ---------------------------------------------------------------------------

#: 처음 실행에 붙이는 이름입니다. 저장하는 그림 파일 이름에도 씁니다.
INITIAL_PASS_LABEL: Final[str] = "pass1"

#: 추천 선택자를 적용해서 다시 실행할 때 붙이는 이름입니다.
HEALED_PASS_LABEL: Final[str] = "pass2_healed"

#: 최종 마크다운 보고서 파일 이름입니다.
REPORT_FILE_NAME: Final[str] = "qa_report.md"

#: 브라우저 실행 방식을 저절로 고르게 하는 기본 설정 값입니다.
DEFAULT_DRIVER_MODE: Final[str] = "auto"

#: 로그 문장 앞에 항상 붙이는 표시입니다.
LOG_PREFIX: Final[str] = "[자기복구 품질보증]"

#: 사용자 이름과 비밀번호을 넣고 로그인 버튼을 누르는 동작 이름입니다.
ACTION_LOGIN_SUBMIT: Final[str] = "login_submit"

#: 검색창에 글자를 넣고 검색 버튼을 누르는 동작 이름입니다.
ACTION_SEARCH_SUBMIT: Final[str] = "search_submit"

#: 화면에 표시된 글자를 확인하는 동작 이름입니다.
ACTION_ASSERT_TEXT: Final[str] = "assert_text"

#: 입력창에 글자를 넣는 동작 이름입니다.
ACTION_FILL: Final[str] = "fill"

#: 요소를 클릭하는 동작 이름입니다.
ACTION_CLICK: Final[str] = "click"

#: 이 실행 장치가 처리할 수 있는 동작 이름 전체 모음입니다.
HANDLED_ACTIONS: Final[frozenset[str]] = frozenset(
    {
        ACTION_LOGIN_SUBMIT,
        ACTION_SEARCH_SUBMIT,
        ACTION_ASSERT_TEXT,
        ACTION_FILL,
        ACTION_CLICK,
    }
)

#: 단계가 잘 됐을 때 저장하는 그림 파일 이름 끝 부분입니다.
SUCCESS_SCREENSHOT_SUFFIX: Final[str] = "ok.png"

#: 단계가 실패했을 때 저장하는 그림 파일 이름 끝 부분입니다.
FAILURE_SCREENSHOT_SUFFIX: Final[str] = "failed.png"

#: 단계가 실패했을 때 저장하는 접근성 정보 파일 이름 끝 부분입니다.
FAILURE_ACCESSIBILITY_SUFFIX: Final[str] = "a11y.json"


# ---------------------------------------------------------------------------
# 실행 결과 묶음
# ---------------------------------------------------------------------------


class _PassRunOutcome(NamedTuple):
    """시나리오를 한 바퀴 돌리고 모은 결과를 묶어 담는 그릇.

    Attributes:
        step_results: 단계별 실행 결과 목록.
        healing_suggestions: 만들어진 선택자 추천 목록.
        console_errors: 브라우저 콘솔에 쌓인 오류 메시지 목록.
        driver_name: 실행에 사용한 브라우저 조작 장치 이름.
    """

    step_results: list[StepExecutionResult]
    healing_suggestions: list[HealingSuggestion]
    console_errors: list[str]
    driver_name: str


# ---------------------------------------------------------------------------
# 작은 도우미 함수
# ---------------------------------------------------------------------------


def _log(message: str) -> None:
    """진행 상황을 한 줄 문자열로 남깁니다.

    Args:
        message: 남길 문장.
    """
    print(f"{LOG_PREFIX} {message}")


def _make_artifact_path(artifacts_dir: Path, file_name: str) -> Path:
    """산출물을 넣을 폴더 안에서 저장할 파일 경로를 만들어 돌려줍니다.

    Args:
        artifacts_dir: 산출물을 넣을 폴더 경로.
        file_name: 저장할 파일 이름.

    Returns:
        폴더와 파일 이름을 이어 붙인 경로.
    """
    return Path(artifacts_dir) / file_name


def _make_pass_artifact_name(pass_label: str, step_id: str, suffix: str) -> str:
    """실행 이름과 단계 식별자, 파일 끝 부분 이어 붙인 파일 이름을 만듭니다.

    Args:
        pass_label: 실행을 구분하는 이름. 예 ``pass1``.
        step_id: 단계 식별자. 예 ``step_1``.
        suffix: ``ok.png`` 처럼 붙일 끝 부분.

    Returns:
        이어 붙여 만든 파일 이름.
    """
    return f"{pass_label}_{step_id}_{suffix}"


def _save_step_screenshot(driver: BrowserDriver, artifacts_dir: Path, file_name: str) -> Path:
    """현재 화면을 그림 파일로 저장하고 그 경로를 돌려줍니다.

    Args:
        driver: 브라우저 조작 장치.
        artifacts_dir: 그림을 넣을 폴더 경로.
        file_name: 저장할 그림 파일 이름.

    Returns:
        저장된 그림 파일 경로.
    """
    saved_path = driver.capture_screenshot(_make_artifact_path(artifacts_dir, file_name))
    return Path(saved_path)


def _open_target_page(driver: BrowserDriver, target_url: str) -> None:
    """지정한 주소의 화면을 브라우저에 엽니다.

    Args:
        driver: 브라우저 조작 장치.
        target_url: 접속할 화면 주소.
    """
    _log(f"화면을 엽니다: {target_url}")
    driver.open_url(target_url)


def _collect_console_errors(driver: BrowserDriver) -> list[str]:
    """브라우저 콘솔에 쌓인 오류 메시지를 복사해서 돌려줍니다.

    Args:
        driver: 브라우저 조작 장치.

    Returns:
        오류 메시지 목록. 오류가 없으면 빈 목록.
    """
    return list(driver.get_console_errors())


# ---------------------------------------------------------------------------
# 단계 하나 실행
# ---------------------------------------------------------------------------


def _check_expected_text(driver: BrowserDriver, step: ScenarioStep, selector: str) -> None:
    """화면에 표시된 글자를 확인하고, 기대한 글자가 없으면 멈춥니다.

    Args:
        driver: 브라우저 조작 장치.
        step: ``assert_text`` 동작인 시나리오 단계.
        selector: 글자를 읽어올 요소 선택자.

    Raises:
        AssertionError: 기대 글자가 실제 글자 안에 없으면 발생합니다.
    """
    actual_text = driver.get_element_text(selector)
    if step.expected_text in actual_text:
        return

    raise AssertionError(
        f"단계 '{step.step_id}'의 글자 확인에 실패했습니다. "
        f"기대 글자: {step.expected_text!r} / 실제 글자: {actual_text!r}"
    )


def execute_single_step(
    driver: BrowserDriver,
    step: ScenarioStep,
    override_selector: str | None = None,
) -> None:
    """시나리오 단계 하나를 브라우저에서 그대로 수행합니다.

    자동 수정으로 바꾼 선택자를 넘기면 원래 선택자 대신 그 선택자를 씁니다.

    Args:
        driver: 브라우저 조작 장치.
        step: 수행할 시나리오 단계.
        override_selector: 대신 사용할 선택자. 주지 않으면 단계에 적힌 선택자를 씁니다.

    Raises:
        SelectorNotFoundError: 선택자가 가리키는 요소를 찾지 못하면 발생합니다.
        AssertionError: ``assert_text`` 동작에서 기대 글자와 달랐으면 발생합니다.
        ValueError: 처리할 수 없는 동작 이름이면 발생합니다.
    """
    active_selector = (override_selector or step.selector).strip()
    action_name = step.action.strip()

    if action_name == ACTION_LOGIN_SUBMIT:
        driver.fill_input(step.username_selector, step.username_value)
        driver.fill_input(step.password_selector, step.password_value)
        driver.click_element(active_selector)
        return

    if action_name == ACTION_SEARCH_SUBMIT:
        driver.fill_input(step.input_selector, step.input_value)
        driver.click_element(active_selector)
        return

    if action_name == ACTION_ASSERT_TEXT:
        _check_expected_text(driver, step, active_selector)
        return

    if action_name == ACTION_FILL:
        driver.fill_input(active_selector, step.input_value)
        return

    if action_name == ACTION_CLICK:
        driver.click_element(active_selector)
        return

    supported_action_text = ", ".join(sorted(HANDLED_ACTIONS))
    raise ValueError(
        f"단계 '{step.step_id}'의 동작 이름 '{step.action}'은(는) 처리할 수 없습니다. "
        f"사용할 수 있는 동작: {supported_action_text}"
    )


# ---------------------------------------------------------------------------
# 접근성 정보 저장
# ---------------------------------------------------------------------------


def save_accessibility_snapshot(
    nodes: list[AccessibilityNode],
    output_path: Path,
) -> Path:
    """접근성 트리 정보를 json 파일로 저장하고 그 경로를 돌려줍니다.

    Args:
        nodes: 저장할 접근성 노드 목록.
        output_path: 저장할 파일 경로.

    Returns:
        저장한 파일 경로.
    """
    snapshot_path = Path(output_path)
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)

    payload = [node.to_dict() for node in nodes]
    snapshot_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    _log(f"접근성 정보를 저장했습니다: {snapshot_path}")
    return snapshot_path


# ---------------------------------------------------------------------------
# 실패 단계 기록
# ---------------------------------------------------------------------------


def _record_missing_selector_failure(
    driver: BrowserDriver,
    step: ScenarioStep,
    used_selector: str,
    artifacts_dir: Path,
    pass_label: str,
    error: SelectorNotFoundError,
    vlm_client: LocalVlmClient | None,
) -> tuple[StepExecutionResult, HealingSuggestion | None]:
    """선택자를 찾지 못한 단계를 기록하고, 필요하면 새 선택자를 추천합니다.

    실패한 화면의 그림과 접근성 정보를 남긴 뒤, 시각 모델을 쓸 수 있으면
    화면을 보고 요소 위치를 찾고 그 결과로 선택자 추천을 만듭니다.

    Args:
        driver: 브라우저 조작 장치.
        step: 실패한 시나리오 단계.
        used_selector: 이번 실행에서 실제로 써 tried 선택자.
        artifacts_dir: 그림과 접근성 정보를 넣을 폴더 경로.
        pass_label: 그림 파일 이름에 붙일 실행 이름.
        error: 발생한 선택자 찾기 오류.
        vlm_client: 시각 모델클라이언트. 쓰지 않으면 ``None``.

    Returns:
        (실패한 단계 결과, 만든 추천 정보) 묶음. 추천이 없으면 둘 번째 값은 ``None``.
    """
    screenshot_path = _save_step_screenshot(
        driver,
        artifacts_dir,
        _make_pass_artifact_name(pass_label, step.step_id, FAILURE_SCREENSHOT_SUFFIX),
    )
    accessibility_nodes = driver.extract_accessibility_tree()
    accessibility_path = save_accessibility_snapshot(
        accessibility_nodes,
        _make_artifact_path(
            artifacts_dir,
            _make_pass_artifact_name(pass_label, step.step_id, FAILURE_ACCESSIBILITY_SUFFIX),
        ),
    )

    healing_suggestion: HealingSuggestion | None = None
    if vlm_client is not None:
        locator_result = vlm_client.locate_target_element(
            screenshot_path,
            accessibility_nodes,
            used_selector,
            step.target_intent,
            step.expected_role,
        )
        healing_suggestion = create_healing_suggestion(step, accessibility_nodes, locator_result)
        _log(
            f"단계 '{step.step_id}'에 대해 새 선택자를 추천했습니다: "
            f"{healing_suggestion.suggested_selector} "
            f"(신뢰도 {healing_suggestion.confidence:.2f})"
        )

    failure_result = StepExecutionResult(
        step_id=step.step_id,
        description=step.description,
        action=step.action,
        used_selector=used_selector,
        is_passed=False,
        error_message=str(error),
        screenshot_path=str(screenshot_path),
        a11y_snapshot_path=str(accessibility_path),
        healing_suggestion=healing_suggestion,
    )
    return failure_result, healing_suggestion


def _record_assertion_failure(
    driver: BrowserDriver,
    step: ScenarioStep,
    used_selector: str,
    artifacts_dir: Path,
    pass_label: str,
    error: AssertionError,
) -> StepExecutionResult:
    """기대 글자가 맞지 않아 멈춘 단계를 그림과 함께 기록합니다.

    Args:
        driver: 브라우저 조작 장치.
        step: 실패한 시나리오 단계.
        used_selector: 이번 실행에서 실제로 쓴 선택자.
        artifacts_dir: 그림을 넣을 폴더 경로.
        pass_label: 그림 파일 이름에 붙일 실행 이름.
        error: 발생한 글자 확인 오류.

    Returns:
        실패를 담은 단계별 결과.
    """
    screenshot_path = _save_step_screenshot(
        driver,
        artifacts_dir,
        _make_pass_artifact_name(pass_label, step.step_id, FAILURE_SCREENSHOT_SUFFIX),
    )
    return StepExecutionResult(
        step_id=step.step_id,
        description=step.description,
        action=step.action,
        used_selector=used_selector,
        is_passed=False,
        error_message=str(error),
        screenshot_path=str(screenshot_path),
    )


# ---------------------------------------------------------------------------
# 시나리오 한 바퀴 실행
# ---------------------------------------------------------------------------


def run_scenario_pass(
    driver: BrowserDriver,
    target_url: str,
    scenario: ScenarioDefinition,
    artifacts_dir: Path,
    pass_label: str,
    selector_overrides: dict[str, str] | None = None,
    vlm_client: LocalVlmClient | None = None,
) -> tuple[list[StepExecutionResult], list[HealingSuggestion]]:
    """시나리오 단계를 순서대로 실행하고 단계별 결과와 추천 정보를 모읍니다.

    한 단계가 실패하면 뒤에 남은 단계는 수행하지 않고 바로 멈춥니다.
    그래서 1단계 실행은 실패 지점에서 멈추고, 2단계 실행은 추천 선택자를
    적용해서 처음부터 모두 다시 확인하게 됩니다.

    Args:
        driver: 브라우저 조작 장치.
        target_url: 접속할 화면 주소.
        scenario: 실행할 시나리오 정의.
        artifacts_dir: 그림, 접근성 정보 등을 넣을 폴더 경로.
        pass_label: 저장하는 파일 이름에 붙일 실행 이름. 예 ``pass1``.
        selector_overrides: 단계 식별자를 기준으로 대신 쓸 선택자를 담은 딕셔너리.
        vlm_client: 선택자를 찾을 때 쓰는 시각 모델클라이언트. 없으면 ``None``.

    Returns:
        (단계별 결과 목록, 선택자 추천 목록) 묶음.
    """
    step_results: list[StepExecutionResult] = []
    healing_suggestions: list[HealingSuggestion] = []
    active_overrides = selector_overrides or {}

    _open_target_page(driver, target_url)

    for step in scenario.steps:
        used_selector = active_overrides.get(step.step_id, step.selector)
        is_healed = step.step_id in active_overrides

        try:
            execute_single_step(driver, step, override_selector=used_selector)
        except SelectorNotFoundError as select_error:
            failure_result, suggestion = _record_missing_selector_failure(
                driver=driver,
                step=step,
                used_selector=used_selector,
                artifacts_dir=artifacts_dir,
                pass_label=pass_label,
                error=select_error,
                vlm_client=vlm_client,
            )
            step_results.append(failure_result)
            if suggestion is not None:
                healing_suggestions.append(suggestion)
            _log(
                f"단계 '{step.step_id}'에서 선택자를 찾지 못해 '{pass_label}' 실행을 멈춥니다."
            )
            break

        except AssertionError as assert_error:
            step_results.append(
                _record_assertion_failure(
                    driver=driver,
                    step=step,
                    used_selector=used_selector,
                    artifacts_dir=artifacts_dir,
                    pass_label=pass_label,
                    error=assert_error,
                )
            )
            _log(f"단계 '{step.step_id}'에서 글자가 맞지 않아 '{pass_label}' 실행을 멈춥니다.")
            break

        success_screenshot_path = _save_step_screenshot(
            driver,
            artifacts_dir,
            _make_pass_artifact_name(pass_label, step.step_id, SUCCESS_SCREENSHOT_SUFFIX),
        )
        step_results.append(
            StepExecutionResult(
                step_id=step.step_id,
                description=step.description,
                action=step.action,
                used_selector=used_selector,
                is_passed=True,
                is_healed=is_healed,
                screenshot_path=str(success_screenshot_path),
            )
        )
        _log(f"단계 '{step.step_id}' 수행에 성공했습니다.")

    return step_results, healing_suggestions


# ---------------------------------------------------------------------------
# 실행 준비와 판단
# ---------------------------------------------------------------------------


def _create_vlm_client(
    vlm_api_url: str | None,
    vlm_model: str | None,
    use_mock_vlm: bool,
) -> LocalVlmClient:
    """시각 모델클라이언트를 만들어 돌려줍니다.

    Args:
        vlm_api_url: 시각 모델 서버 주소. 없으면 ``None``.
        vlm_model: 사용할 모델 이름. 없으면 ``None``.
        use_mock_vlm: 실제로 서버를 부르지 않고 대신하는 정보를 쓰려면 ``True``.

    Returns:
        설정이 반영된 시각 모델클라이언트.
    """
    return LocalVlmClient(
        api_url=vlm_api_url,
        model_name=vlm_model,
        use_mock_only=use_mock_vlm,
    )


def _build_target_url(base_url: str, target_path: str) -> str:
    """서버 주소와 시나리오 화면 경로를 이어 붙인 완전한 주소를 만듭니다.

    Args:
        base_url: 서버 기본 주소. 예 ``http://127.0.0.1:8765/``.
        target_path: 시나리오에 적힌 화면 경로. 예 ``/login``.

    Returns:
        슬래시가 겹치지 않게 이어 붙인 주소.
    """
    cleaned_base_url = base_url.rstrip("/")
    cleaned_target_path = target_path.strip().lstrip("/")
    if not cleaned_target_path:
        return cleaned_base_url
    return f"{cleaned_base_url}/{cleaned_target_path}"


def _is_scenario_fully_passed(
    step_results: list[StepExecutionResult],
    scenario: ScenarioDefinition,
) -> bool:
    """시나리오의 모든 단계가 성공했는지 판단합니다.

    Args:
        step_results: 실행에서 모은 단계별 결과 목록.
        scenario: 확인할 시나리오 정의.

    Returns:
        계획한 단계 개수만큼 실행되고 전부 성공했으면 ``True``.
    """
    if len(step_results) != scenario.step_count:
        return False
    return all(result.is_passed for result in step_results)


def _build_selector_overrides(
    healing_suggestions: list[HealingSuggestion],
) -> dict[str, str]:
    """추천 정보 목록을 ``{단계 식별자: 새 선택자}`` 딕셔너리로 바꿔 줍니다.

    Args:
        healing_suggestions: 만들어진 선택자 추천 목록.

    Returns:
        다음 실행에 바로 넘길 수 있는 선택자 덮어쓰기 딕셔너리.
    """
    return {
        suggestion.step_id: suggestion.suggested_selector
        for suggestion in healing_suggestions
    }


def _run_single_pass(
    *,
    driver_mode: str,
    headless: bool,
    target_url: str,
    scenario: ScenarioDefinition,
    artifacts_dir: Path,
    pass_label: str,
    selector_overrides: dict[str, str] | None = None,
    vlm_client: LocalVlmClient | None = None,
) -> _PassRunOutcome:
    """브라우저를 새로 열어 시나리오 한 바퀴를 돌리고 결과를 모읍니다.

    성공하든 실패하든 마지막에 반드시 브라우저를 닫습니다.

    Args:
        driver_mode: 브라우저 실행 방식.
        headless: 화면을 띄우지 않고 돌리면 ``True``.
        target_url: 접속할 화면 주소.
        scenario: 실행할 시나리오 정의.
        artifacts_dir: 산출물을 넣을 폴더 경로.
        pass_label: 저장하는 파일 이름에 붙일 실행 이름.
        selector_overrides: 대신 쓸 선택자를 담은 딕셔너리.
        vlm_client: 시각 모델클라이언트. 없으면 ``None``.

    Returns:
        이번 실행의 단계별 결과, 추천 목록, 콘솔 오류, 브라우저 이름을 담은 묶음.
    """
    driver = create_browser_driver(driver_mode, headless=headless)
    driver_name = driver.driver_name
    _log(f"'{pass_label}' 실행을 시작합니다. (브라우저: {driver_name})")

    try:
        step_results, healing_suggestions = run_scenario_pass(
            driver=driver,
            target_url=target_url,
            scenario=scenario,
            artifacts_dir=artifacts_dir,
            pass_label=pass_label,
            selector_overrides=selector_overrides,
            vlm_client=vlm_client,
        )
        console_errors = _collect_console_errors(driver)
    finally:
        driver.close()

    passed_step_count = sum(1 for result in step_results if result.is_passed)
    _log(
        f"'{pass_label}' 실행을 마쳤습니다. "
        f"성공 {passed_step_count}단계 / 전체 {scenario.step_count}단계, "
        f"선택자 추천 {len(healing_suggestions)}건."
    )
    return _PassRunOutcome(
        step_results=step_results,
        healing_suggestions=healing_suggestions,
        console_errors=console_errors,
        driver_name=driver_name,
    )


# ---------------------------------------------------------------------------
# 보고서 만들기
# ---------------------------------------------------------------------------


def _write_markdown_report(report: QaRunReport, artifacts_dir: Path) -> Path:
    """보고서를 마크다운 글로 만들어 파일로 저장하고 경로를 돌려줍니다.

    Args:
        report: 저장할 종합 보고서.
        artifacts_dir: 보고서를 넣을 폴더 경로.

    Returns:
        저장한 마크다운 보고서 파일 경로.
    """
    report_markdown_text = render_markdown_report(report)
    report_path = _make_artifact_path(artifacts_dir, REPORT_FILE_NAME)
    save_markdown_report(report_path, report_markdown_text)
    report.report_markdown_path = str(report_path)
    _log(f"마크다운 보고서를 저장했습니다: {report_path}")
    return report_path


def _build_qa_run_report(
    *,
    scenario: ScenarioDefinition,
    scenario_path: Path,
    artifacts_dir: Path,
    driver_mode: str,
    base_url: str,
    vlm_client: LocalVlmClient,
    headless: bool,
) -> QaRunReport:
    """1단계 실행과 2단계 실행을 모두 거쳐 종합 보고서를 만듭니다.

    Args:
        scenario: 실행할 시나리오 정의.
        scenario_path: 시나리오 파일 경로.
        artifacts_dir: 산출물을 넣을 폴더 경로.
        driver_mode: 브라우저 실행 방식.
        base_url: 접속할 서버 기본 주소.
        vlm_client: 1단계 실행에서 쓸 시각 모델클라이언트.
        headless: 화면을 띄우지 않고 돌리면 ``True``.

    Returns:
        두 번의 실행 결과가 담긴 종합 보고서.
    """
    target_url = _build_target_url(base_url, scenario.target_path)

    initial_outcome = _run_single_pass(
        driver_mode=driver_mode,
        headless=headless,
        target_url=target_url,
        scenario=scenario,
        artifacts_dir=artifacts_dir,
        pass_label=INITIAL_PASS_LABEL,
        vlm_client=vlm_client,
    )
    is_initial_run_passed = _is_scenario_fully_passed(
        initial_outcome.step_results,
        scenario,
    )

    selector_overrides = _build_selector_overrides(initial_outcome.healing_suggestions)
    healed_results: list[StepExecutionResult] = []
    if selector_overrides:
        healed_outcome = _run_single_pass(
            driver_mode=driver_mode,
            headless=headless,
            target_url=target_url,
            scenario=scenario,
            artifacts_dir=artifacts_dir,
            pass_label=HEALED_PASS_LABEL,
            selector_overrides=selector_overrides,
        )
        healed_results = healed_outcome.step_results
        is_final_run_passed = _is_scenario_fully_passed(healed_results, scenario)
    else:
        # 추천할 선택자가 없으니 1단계 실행 결과를 그대로 최종 결과로 씁니다.
        is_final_run_passed = is_initial_run_passed

    report = QaRunReport(
        scenario_name=scenario.scenario_name,
        driver_name=initial_outcome.driver_name,
        target_url=target_url,
        scenario_file_path=str(scenario_path),
        is_initial_run_passed=is_initial_run_passed,
        is_final_run_passed=is_final_run_passed,
        initial_results=initial_outcome.step_results,
        healed_results=healed_results,
        healing_suggestions=initial_outcome.healing_suggestions,
        unified_diff_text=generate_scenario_patch_diff(
            scenario_path,
            initial_outcome.healing_suggestions,
        ),
        console_errors=initial_outcome.console_errors,
    )
    _write_markdown_report(report, artifacts_dir)
    return report


# ---------------------------------------------------------------------------
# 외부로 여는 대표 실행 함수
# ---------------------------------------------------------------------------


def run_self_healing_qa(
    scenario_path: Path,
    artifacts_dir: Path,
    driver_mode: str = "auto",
    target_base_url: str | None = None,
    vlm_api_url: str | None = None,
    vlm_model: str | None = None,
    use_mock_vlm: bool = False,
    headless: bool = True,
) -> QaRunReport:
    """시나리오 하나를 끝까지 실행하고 자기복구까지 모두 처리합니다.

    주소를 따로 넘기지 않으면 데모용 로컬 서버를 직접 띄우고,
    주소가 있으면 그 주소를 그대로 사용합니다.

    Args:
        scenario_path: 읽을 시나리오 json 파일 경로.
        artifacts_dir: 그림, 접근성 정보, 보고서를 넣을 폴더 경로.
        driver_mode: 브라우저 실행 방식. 기본 값은 저절로 고르는 ``auto``.
        target_base_url: 접속할 서버 기본 주소. ``None``이면 로컬 서버를 띄웁니다.
        vlm_api_url: 시각 모델 서버 주소.
        vlm_model: 사용할 시각 모델 이름.
        use_mock_vlm: 시각 모델 서버 대신 내장 정보를 쓰면 ``True``.
        headless: 화면을 띄우지 않고 돌리면 ``True``.

    Returns:
        두 번의 실행 결과와 추천 정보가 담긴 종합 보고서.

    Raises:
        FileNotFoundError: 시나리오 파일이 없으면 발생합니다.
        ValueError: 시나리오 내용이나 경로가 올바르지 않으면 발생합니다.
    """
    resolved_scenario_path = Path(scenario_path)
    resolved_artifacts_dir = Path(artifacts_dir)
    resolved_artifacts_dir.mkdir(parents=True, exist_ok=True)

    scenario = ScenarioDefinition.from_json_file(resolved_scenario_path)
    _log(
        f"시나리오 '{scenario.scenario_name}'을 읽었습니다. "
        f"전체 {scenario.step_count}단계."
    )

    vlm_client = _create_vlm_client(vlm_api_url, vlm_model, use_mock_vlm)

    if target_base_url is None:
        with LocalSampleWebServer() as local_base_url:
            _log(f"데모용 로컬 서버를 띄웠습니다: {local_base_url}")
            return _build_qa_run_report(
                scenario=scenario,
                scenario_path=resolved_scenario_path,
                artifacts_dir=resolved_artifacts_dir,
                driver_mode=driver_mode,
                base_url=local_base_url,
                vlm_client=vlm_client,
                headless=headless,
            )

    return _build_qa_run_report(
        scenario=scenario,
        scenario_path=resolved_scenario_path,
        artifacts_dir=resolved_artifacts_dir,
        driver_mode=driver_mode,
        base_url=target_base_url,
        vlm_client=vlm_client,
        headless=headless,
    )
