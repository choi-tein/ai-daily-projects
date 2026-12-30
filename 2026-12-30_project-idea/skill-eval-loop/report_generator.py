"""프롬프트 평가 결과를 서로 비교하고, 사람이 읽기 좋은 보고서 문서를 만드는 모듈입니다.

이 모듈은 기준 버전과 비교 버전의 평가 요약을 나란히 놓고 차이를 계산한 뒤,
초보자도 내용을 바로 이해할 수 있도록 마크다운 형식의 문서로 정리해 줍니다.
외부 라이브러리 없이 파이썬 기본 기능만 사용합니다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from config import MAX_LATENCY_REGRESSION_RATIO, MIN_SCHEMA_PASS_RATE_GAIN
from eval_runner import PromptEvalSummary

# 판정 결과 이름
VERDICT_PROMOTE = "승격"
VERDICT_CAUTION = "주의"
VERDICT_HOLD = "보류"

# 판정 이름마다 보고서에 함께 쓰는 표시 문구
_VERDICT_MARK: Dict[str, str] = {
    VERDICT_PROMOTE: "승격 권고",
    VERDICT_CAUTION: "조건 확인 후 승격",
    VERDICT_HOLD: "승격 보류",
}

# 보고서에 담을 대표 실패 사례 개수
_SAMPLE_LIMIT = 5

# 표 안에 메시지를 넣을 때 잘라낼 최대 글자 수
_CELL_LIMIT = 120


def _pick(source: Any, names: Sequence[str], default: Any = None) -> Any:
    """객체 속성이나 사전 키에서 첫 번째로 값을 꺼냅니다."""
    for name in names:
        if isinstance(source, Mapping):
            value = source.get(name)
            if value is not None:
                return value
        elif hasattr(source, name):
            value = getattr(source, name)
            if value is not None:
                return value
    return default


def _to_float(value: Any, default: float = 0.0) -> float:
    """숫자로 바꾸기 어려운 값은 기본값으로 대체합니다."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    """정수로 바꾸기 어려운 값은 기본값으로 대체합니다."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_fraction(value: Any) -> float:
    """통과율을 0.0부터 1.0 사이의 비율로 맞춥니다.

    백분율 형식(예: 92.5)으로 들어오면 비율 형식(0.925)으로 바꿔 계산합니다.
    """
    number = _to_float(value, 0.0)
    if abs(number) > 1.0:
        return number / 100.0
    return number


def _schema_pass_rate(summary: Any) -> float:
    """요약에서 스키마 통과율을 원래 단위로 꺼냅니다."""
    return _to_float(_pick(summary, ("schema_pass_rate", "schema_pass_ratio", "pass_rate"), 0.0))


def _tool_match_rate(summary: Any) -> float:
    """요약에서 도구 일치율을 원래 단위로 꺼냅니다."""
    return _to_float(
        _pick(
            summary,
            ("tool_match_rate", "tool_call_match_rate", "tool_match_ratio", "tool_accuracy"),
            0.0,
        )
    )


def _average_latency(summary: Any) -> float:
    """요약에서 평균 지연 시간(밀리초)을 꺼냅니다."""
    return _to_float(
        _pick(summary, ("average_latency_ms", "avg_latency_ms", "mean_latency_ms", "latency_ms"), 0.0)
    )


def _version_label(summary: Any, fallback: str) -> str:
    """버전 이름을 꺼내고 없으면 대신 쓸 이름을 돌려줍니다."""
    raw = _pick(summary, ("version", "prompt_version", "name", "label"), None)
    if raw is None:
        return fallback
    text = str(raw).strip()
    return text or fallback


def _failure_counts(summary: Any) -> Dict[str, int]:
    """실패 유형별 건수를 사전으로 모읍니다."""
    counts: Dict[str, int] = {}
    raw = _pick(summary, ("failure_counts", "failure_type_counts", "errors_by_type", "error_counts"), None)

    if isinstance(raw, Mapping):
        for key, value in raw.items():
            name = str(key).strip() or "기타"
            counts[name] = counts.get(name, 0) + _to_int(value)
    elif isinstance(raw, Iterable) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if isinstance(item, Mapping) or hasattr(item, "__dict__"):
                label = str(_pick(item, ("failure_type", "error_tag", "type", "name"), "기타")).strip() or "기타"
                value = _pick(item, ("count", "total", "value", "cases"), 0)
            else:
                label, value = "기타", item
            counts[label] = counts.get(label, 0) + _to_int(value)
    return counts


def _failure_total(summary: Any) -> int:
    """실패 건수를 요약을통으로 꺼내고, 없으면 유형별 합계를 씁니다."""
    direct = _pick(summary, ("failure_count", "failed_count", "failure_total", "errors"), None)
    if direct is not None:
        return _to_int(direct)
    return sum(_failure_counts(summary).values())


def _failure_cases(summary: Any, limit: int = _SAMPLE_LIMIT) -> List[Tuple[str, str, str]]:
    """실패 사례에서 사례 번호, 오류 태그, 오류 메시지 몇 개만 꺼냅니다."""
    cases: List[Tuple[str, str, str]] = []
    raw = _pick(summary, ("failure_cases", "failed_cases", "failures", "error_cases", "samples"), None)
    if not isinstance(raw, Iterable) or isinstance(raw, (str, bytes)):
        return cases

    for item in raw:
        case_id = str(_pick(item, ("case_id", "id", "sample_id", "case"), "정보 없음"))
        tag = str(_pick(item, ("error_tag", "tag", "failure_type", "type", "category"), "태그 없음"))
        message = str(_pick(item, ("error_message", "message", "detail", "error", "reason"), "메시지 없음"))
        cases.append((case_id.strip() or "정보 없음", tag.strip() or "태그 없음", message.strip() or "메시지 없음"))
        if len(cases) >= limit:
            break
    return cases


def _clean_cell(text: str) -> str:
    """표 안에서 깨지지 않도록 기호와 줄바꿈을 정리합니다."""
    one_line = " ".join(str(text).split())
    one_line = one_line.replace("|", "/")
    if len(one_line) > _CELL_LIMIT:
        one_line = one_line[:_CELL_LIMIT] + "..."
    return one_line or "정보 없음"


def _format_percent(value: Any) -> str:
    """비율 값을 백분율 문자로 바꿉니다."""
    return f"{_as_fraction(value) * 100:.1f}%"


def _format_points(delta: float) -> str:
    """백분율 차이를 포인트 문자로 바꿉니다."""
    return f"{delta * 100:+.1f}포인트"


def _format_latency(value: float) -> str:
    """지연 시간을 밀리초 문자로 바꿉니다."""
    return f"{value:,.1f}밀리초"


def decide_promotion_verdict(
    baseline: PromptEvalSummary,
    candidate: PromptEvalSummary,
) -> Tuple[str, str]:
    """두 평가 요약을 비교해서 승격 판정과 이유 문장을 돌려줍니다.

    반환 형식은 (판정 이름, 한국어 이유 문장)입니다.
    """
    if baseline is None or candidate is None:
        return VERDICT_HOLD, "비교할 평가 결과가 하나라도 없어서 승격을 보류합니다."

    baseline_rate = _as_fraction(_schema_pass_rate(baseline))
    candidate_rate = _as_fraction(_schema_pass_rate(candidate))
    gain = candidate_rate - baseline_rate

    baseline_latency = _average_latency(baseline)
    candidate_latency = _average_latency(candidate)
    if baseline_latency > 0:
        latency_ratio = candidate_latency / baseline_latency
    else:
        latency_ratio = 1.0

    min_gain = _to_float(MIN_SCHEMA_PASS_RATE_GAIN, 0.0)
    max_ratio = _to_float(MAX_LATENCY_REGRESSION_RATIO, 1.0)

    if gain < 0:
        return VERDICT_HOLD, (
            f"스키마 통과율이 {_format_points(gain)} 떨어져 "
            "지금 상태로 승격할 수 없습니다."
        )

    if gain < min_gain:
        return VERDICT_HOLD, (
            f"스키마 통과율 개선 폭이 {_format_points(gain)}로 "
            f"승격 기준 {_format_points(min_gain)}에 미치지 못합니다."
        )

    if latency_ratio > max_ratio:
        note = ""
        if baseline_latency <= 0:
            note = " 기준 지연 시간이 0이라 비율을 1.00배로 계산했습니다."
        return VERDICT_CAUTION, (
            f"스키마 통과율은 {_format_points(gain)} 올라갔지만 "
            f"평균 지연 시간이 {latency_ratio:.2f}배로 "
            f"허용 상한 {max_ratio:.2f}배를 넘었습니다.{note}"
        )

    return VERDICT_PROMOTE, (
        f"스키마 통과율이 {_format_points(gain)} 올라 승격 기준을 채웠고 "
        f"평균 지연 시간도 {latency_ratio:.2f}배로 "
        f"허용 상한 {max_ratio:.2f}배 안에 머물렀습니다."
    )


def _overview_lines(
    baseline: Any,
    candidate: Any,
    dataset_size: int,
    is_mock_mode: bool,
    verdict: str,
    reason: str,
) -> List[str]:
    """표지와 기본 정보를 담은 문단을 만듭니다."""
    baseline_name = _version_label(baseline, "기준 버전")
    candidate_name = _version_label(candidate, "비교 버전")
    mode_text = "모의 실행" if is_mock_mode else "실제 API 실행"
    mark = _VERDICT_MARK.get(verdict, verdict)
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")

    return [
        "# 프롬프트 평가 보고서",
        "",
        "평가 결과를 처음 보는 분도 내용을 이해할 수 있도록 표와 문장으로 정리했습니다.",
        "",
        "## 1. 기본 정보",
        "",
        "| 항목 | 내용 |",
        "| --- | --- |",
        f"| 기준 버전 | {_clean_cell(baseline_name)} |",
        f"| 비교 버전 | {_clean_cell(candidate_name)} |",
        f"| 평가 데이터 수 | {_to_int(dataset_size):,}건 |",
        f"| 실행 방식 | {mode_text} |",
        f"| 보고서 생성 시각 | {stamp} |",
        f"| 최종 판정 | {mark} ({_clean_cell(verdict)}) |",
        f"| 판정 이유 | {_clean_cell(reason)} |",
        "",
    ]


def _comparison_table_lines(baseline: Any, candidate: Any) -> List[str]:
    """두 버전의 주요 지표를 한 표로 모읍니다."""
    baseline_name = _version_label(baseline, "기준 버전")
    candidate_name = _version_label(candidate, "비교 버전")

    base_rate = _as_fraction(_schema_pass_rate(baseline))
    cand_rate = _as_fraction(_schema_pass_rate(candidate))
    base_tool = _as_fraction(_tool_match_rate(baseline))
    cand_tool = _as_fraction(_tool_match_rate(candidate))
    base_latency = _average_latency(baseline)
    cand_latency = _average_latency(candidate)
    base_fails = _failure_total(baseline)
    cand_fails = _failure_total(candidate)

    latency_delta = cand_latency - base_latency
    if base_latency > 0:
        latency_note = f"{latency_delta:+,.1f}밀리초 (기준 대비 {cand_latency / base_latency:.2f}배)"
    else:
        latency_note = f"{latency_delta:+,.1f}밀리초 (기준 값이 0이라 비율을 계산하지 않음)"

    lines = [
        "## 2. 요약 비교표",
        "",
        "| 버전 | 스키마 통과율 | 도구 일치율 | 평균 지연 시간 | 실패 건수 |",
        "| --- | ---: | ---: | ---: | ---: |",
        f"| 기준 ({_clean_cell(baseline_name)}) | {_format_percent(base_rate)} | {_format_percent(base_tool)} | "
        f"{_format_latency(base_latency)} | {base_fails:,}건 |",
        f"| 비교 ({_clean_cell(candidate_name)}) | {_format_percent(cand_rate)} | {_format_percent(cand_tool)} | "
        f"{_format_latency(cand_latency)} | {cand_fails:,}건 |",
        f"| 변화 | {_format_points(cand_rate - base_rate)} | {_format_points(cand_tool - base_tool)} | "
        f"{_clean_cell(latency_note)} | {cand_fails - base_fails:+,}건 |",
        "",
    ]
    return lines


def _delta_analysis_lines(baseline: Any, candidate: Any) -> List[str]:
    """통과율, 도구 일치율, 지연 시간 변화를 단계별로 설명합니다."""
    base_rate = _as_fraction(_schema_pass_rate(baseline))
    cand_rate = _as_fraction(_schema_pass_rate(candidate))
    rate_gain = cand_rate - base_rate

    base_tool = _as_fraction(_tool_match_rate(baseline))
    cand_tool = _as_fraction(_tool_match_rate(candidate))
    tool_gain = cand_tool - base_tool

    base_latency = _average_latency(baseline)
    cand_latency = _average_latency(candidate)
    if base_latency > 0:
        latency_ratio = cand_latency / base_latency
    else:
        latency_ratio = 1.0

    min_gain = _to_float(MIN_SCHEMA_PASS_RATE_GAIN, 0.0)
    max_ratio = _to_float(MAX_LATENCY_REGRESSION_RATIO, 1.0)

    if rate_gain < 0:
        rate_judgment = "통과율이 떨어졌으니 프롬프트를 다시 다듬어야 합니다."
    elif rate_gain < min_gain:
        rate_judgment = "개선 폭이 기준보다 작아 지금은 바꾸기 이릅니다."
    else:
        rate_judgment = "개선 폭이 기준을 채웠습니다."

    if tool_gain < 0:
        tool_judgment = "도구를 고르는 정확도가 떨어졌습니다."
    elif tool_gain == 0:
        tool_judgment = "도구 선택 정확도가 그대로입니다."
    else:
        tool_judgment = "도구를 더 잘 고릅니다."

    if base_latency <= 0:
        latency_judgment = "기준 지연 시간이 0이라 속도 변화를 판단할 수 없습니다."
    elif latency_ratio > max_ratio:
        latency_judgment = f"응답이 {_format_points(0) if False else latency_ratio:.2f}배로 느려져 허용 상한을 넘었습니다."
    elif latency_ratio <= 1.0:
        latency_judgment = "응답 속도가 그대로이거나 오히려 빨라졌습니다."
    else:
        latency_judgment = "응답이 조금 느려졌지만 허용 범위 안입니다."

    return [
        "## 3. 차이 분석",
        "",
        "### 3.1 스키마 통과율 변화",
        "",
        f"- 기준 통과율: {_format_percent(base_rate)}",
        f"- 비교 통과율: {_format_percent(cand_rate)}",
        f"- 변화: {_format_points(rate_gain)}",
        f"- 승격에 필요한 최소 개선 폭: {_format_points(min_gain)}",
        f"- 판단: {rate_judgment}",
        "",
        "### 3.2 도구 일치율 변화",
        "",
        f"- 기준 도구 일치율: {_format_percent(base_tool)}",
        f"- 비교 도구 일치율: {_format_percent(cand_tool)}",
        f"- 변화: {_format_points(tool_gain)}",
        f"- 판단: {tool_judgment}",
        "",
        "### 3.3 지연 시간 변화",
        "",
        f"- 기준 평균 지연 시간: {_format_latency(base_latency)}",
        f"- 비교 평균 지연 시간: {_format_latency(cand_latency)}",
        f"- 차이: {cand_latency - base_latency:+,.1f}밀리초",
        f"- 기준 대비 배수: {latency_ratio:.2f}배",
        f"- 허용 상한 배수: {max_ratio:.2f}배",
        f"- 판단: {latency_judgment}",
        "",
    ]


def _failure_breakdown_lines(baseline: Any, candidate: Any) -> List[str]:
    """실패 유형별 건수를 비교하는 표를 만듭니다."""
    base_counts = _failure_counts(baseline)
    cand_counts = _failure_counts(candidate)
    keys = sorted(set(base_counts) | set(cand_counts), key=lambda name: (-max(base_counts.get(name, 0), cand_counts.get(name, 0)), name))

    lines = ["## 4. 실패 유형별 분류", ""]
    if not keys:
        lines.append("- 기록된 실패 유형이 없습니다. 두 버전 모두 정상 동작에 가까움을 뜻합니다.")
        lines.append("")
        return lines

    lines.extend(
        [
            "| 실패 유형 | 기준 버전 | 비교 버전 | 변화 |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    for key in keys:
        base_value = base_counts.get(key, 0)
        cand_value = cand_counts.get(key, 0)
        delta = cand_value - base_value
        delta_text = "변화 없음" if delta == 0 else f"{delta:+,}건"
        lines.append(f"| {_clean_cell(key)} | {base_value:,}건 | {cand_value:,}건 | {delta_text} |")

    worst_key = max(keys, key=lambda name: cand_counts.get(name, 0))
    worst_value = cand_counts.get(worst_key, 0)
    lines.append("")
    if worst_value > 0:
        lines.append(f"- 비교 버전에서 가장 많이 남은 실패 유형은 '{_clean_cell(worst_key)}' ({worst_value:,}건)입니다.")
    else:
        lines.append("- 비교 버전에는 남은 실패 유형이 거의 없습니다.")
    lines.append("")
    return lines


def _case_table_lines(title: str, cases: Sequence[Tuple[str, str, str]]) -> List[str]:
    """대표 실패 사례 표를 만듭니다."""
    lines = [f"### {title}", ""]
    if not cases:
        lines.append("- 기록된 실패 사례가 없습니다.")
        lines.append("")
        return lines

    lines.extend(
        [
            "| 사례 번호 | 오류 태그 | 오류 메시지 |",
            "| --- | --- | --- |",
        ]
    )
    for case_id, tag, message in cases:
        lines.append(f"| {_clean_cell(case_id)} | {_clean_cell(tag)} | {_clean_cell(message)} |")
    lines.append("")
    return lines


def _sample_failure_lines(baseline: Any, candidate: Any) -> List[str]:
    """두 버전의 대표 실패 사례를 최대 다섯 개씩 담습니다."""
    lines = ["## 5. 대표 실패 사례", ""]
    lines.append(f"각 버전에서 최대 {_SAMPLE_LIMIT}개씩 골라 담았습니다.")
    lines.append("")
    lines.extend(_case_table_lines(f"기준 버전 사례", _failure_cases(baseline)))
    lines.extend(_case_table_lines("비교 버전 사례", _failure_cases(candidate)))
    return lines


def _recommendation_lines(verdict: str, is_mock_mode: bool) -> List[str]:
    """최종 권고와 다음 단계 문단을 만듭니다."""
    if verdict == VERDICT_PROMOTE:
        advice = "비교 버전을 기본 버전으로 바꿔도 좋습니다."
        steps = [
            "비교 버전을 운영 설정에 적용합니다.",
            "변경 후 하루 동안 평균 지연 시간과 실패 건수를 함께 관찰합니다.",
            "관찰 동안 문제가 없으면 기준 버전을 비교 버전으로 갱신합니다.",
        ]
    elif verdict == VERDICT_CAUTION:
        advice = "통과율은 좋아졌지만 응답이 느려졌으니 속도를 먼저 해결해야 합니다."
        steps = [
            "응답이 가장 오래 걸린 사례를 찾아 nguyên인을 확인합니다.".replace(" nguyên인", " 원인"),
            "지연이 큰 단계(모델 호출, 도구 호출, 응답 정리)를 나누어 측정합니다.",
            "필요하면 출력 길이 제한이나 도구 호출 횟수를 줄입니다.",
            "다시 평가해 지연 비율이 허용 상한 안으로 들어오면 승격을 진행합니다.",
        ]
    else:
        advice = "지금 자료만으로는 승격을 권하지 않습니다."
        steps = [
            "실패 사례를 하나씩 열어 오류 태그별 원인을 정리합니다.",
            "지시가 모호한 부분을 더 명확하게 고쳐 프롬프트를 수정합니다.",
            "비슷한 사례를 늘려 평가 데이터 수를 확보합니다.",
            "수정한 버전을 같은 데이터로 다시 평가해 차이를 확인합니다.",
        ]

    lines = ["## 6. 최종 권고와 다음 단계", "", f"- 권고: {advice}", "", "다음 단계:"]
    lines.extend(f"{index}. {step}" for index, step in enumerate(steps, start=1))
    lines.append("")

    if is_mock_mode:
        lines.append("- 참고: 이번 결과는 모의 실행으로 만들어졌습니다. 실제 API로 다시 평가한 뒤 최종 결정을 내리세요.")
    else:
        lines.append("- 참고: 이번 결과는 실제 API 실행으로 만들어졌습니다. 운영 환경과 같은 조건에서 비교했으므로 그대로 판단에 쓸 수 있습니다.")
    lines.append("")
    return lines


def render_markdown_report(
    baseline: PromptEvalSummary,
    candidate: PromptEvalSummary,
    dataset_size: int,
    is_mock_mode: bool,
) -> str:
    """두 평가 요약으로 마크다운 보고서 문서를 만듭니다."""
    if baseline is None and candidate is None:
        return "# 프롬프트 평가 보고서\n\n비교할 평가 결과가 없어 내용을 만들 수 없습니다.\n"

    verdict, reason = decide_promotion_verdict(baseline, candidate)

    sections: List[str] = []
    sections.extend(_overview_lines(baseline, candidate, dataset_size, is_mock_mode, verdict, reason))
    sections.extend(_comparison_table_lines(baseline, candidate))
    sections.extend(_delta_analysis_lines(baseline, candidate))
    sections.extend(_failure_breakdown_lines(baseline, candidate))
    sections.extend(_sample_failure_lines(baseline, candidate))
    sections.extend(_recommendation_lines(verdict, is_mock_mode))

    return "\n".join(sections).rstrip() + "\n"


def save_markdown_report(markdown_text: str, output_path: Path) -> Path:
    """보고서 문서를 파일로 남기고 저장한 경로를 돌려줍니다."""
    target = Path(output_path)
    body = markdown_text if isinstance(markdown_text, str) else ""

    parent = target.parent
    if parent is not None and not parent.exists():
        parent.mkdir(parents=True, exist_ok=True)

    target.write_text(body, encoding="utf-8")
    return target
