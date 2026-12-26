"""로컬 LLM 을 이용해 벤치마크 회귀(성능 저하) 원인을 분석하는 모듈.

전체 흐름(초보자 눈높이 설명):
1. build_analysis_prompt: 비교 결과(BenchmarkComparison) + git diff 를 묶어
   LLM 에게 보낼 질문 문장을 만듭니다.
2. request_llm_analysis: 그 질문을 로컬 LLM 서버(HTTP) 에 보내고 답 문자열을 받습니다.
3. render_markdown_report: 통계 표 + LLM 답을 합쳐 읽기 좋은 마크다운을 만듭니다.
4. save_markdown_report: 마크다운을 UTF-8 파일로 저장합니다.

이 파일은 표준 라이브러리만 사용하며, BenchmarkComparison 의 필드명이略有(약간)
달라도 깨지지 않도록 _attribute()/ _seconds() 같은 안전한 조회 헬퍼를 사용합니다.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Sequence

from bench_reviewer.config import DEFAULT_LLM_TIMEOUT_SECONDS
from bench_reviewer.metrics import BenchmarkComparison

__all__ = [
    "build_analysis_prompt",
    "request_llm_analysis",
    "render_markdown_report",
    "save_markdown_report",
]

# LLM 에게 역할(페르소나)을 알려주는 시스템 메시지.
SYSTEM_PROMPT = (
    "당신은 성능 벤치마크 회귀를 진단하는 시니어 엔진어입니다. "
    "주어진 통계 표와 git diff 를 근거로 원인 가설을 한국어로簡潔히 정리하세요. "
    "확실하지 않은推测은 '가능성' 으로 표시하고, 검증 방법과 개선 아이디어를 함께 제시하세요."
)

_MAX_DIFF_CHARS = 8000


def _attribute(obj: Any, names: Sequence[str], default: Any = None) -> Any:
    """obj 에서 주어진 이름 후보 중 실제로 값이 있는 첫 항목을 찾아 반환합니다."""
    for name in names:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return default


def _seconds(value: Any) -> float | None:
    """숫자(정수/실수)만 안전하게 float 로 변환하고, 그 외에는 None 을 반환합니다."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _stat_seconds(stats: Any, names: Sequence[str]) -> float | None:
    """통계 객체에서 초 단위 값 하나를 꺼내 float 로 변환합니다."""
    return _seconds(_attribute(stats, names))


def _change_percent(base: float | None, target: float | None) -> float | None:
    """기준값 대비 대상값의 변화율(퍼센트) 을 계산합니다. 계산 불가하면 None."""
    if base is None or target is None or base == 0:
        return None
    return (target - base) / base * 100.0


def _fmt_seconds(value: float | None) -> str:
    """초 단위 숫자를 보기 좋은 문자열로 바꿉니다."""
    return "n/a" if value is None else f"{value:.4f} 초"


def _fmt_percent(value: float | None) -> str:
    """변화율 숫자를 '+5.30 %' 형태의 문자열로 바꿉니다."""
    return "n/a" if value is None else f"{value:+.2f} %"


def _short_ref(value: Any) -> str:
    """git 참조 문자열을 짧은 해시(앞 7자) 형태로 정리합니다."""
    text = "" if value is None else str(value)
    return text if not text else text[:7]


def _metric_rows(comparison: BenchmarkComparison) -> list[tuple[str, float | None, float | None, float | None]]:
    """비교 결과에서 (지표 이름, 기준값, 대상값, 변화율) 표 데이터를 만듭니다."""
    base_stats = _attribute(comparison, ("base", "base_stats", "baseline", "base_result"))
    target_stats = _attribute(comparison, ("target", "target_stats", "candidate", "target_result"))
    specs: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("평균", ("mean", "mean_seconds", "average", "avg")),
        ("중앙값", ("median", "median_seconds")),
        ("최솟값", ("min", "min_seconds", "minimum", "fastest")),
        ("최댓값", ("max", "max_seconds", "maximum", "slowest")),
    )
    rows: list[tuple[str, float | None, float | None, float | None]] = []
    for label, names in specs:
        base_value = _stat_seconds(base_stats, names)
        target_value = _stat_seconds(target_stats, names)
        rows.append((label, base_value, target_value, _change_percent(base_value, target_value)))
    return rows


def _summary_fields(comparison: BenchmarkComparison) -> dict[str, Any]:
    """리포트 상단 요약에 필요한 값들을 비교 객체에서 꺼냅니다."""
    base_stats = getattr(comparison, "base_stats", None)
    target_stats = getattr(comparison, "target_stats", None)
    base_label = ""
    target_label = ""
    if base_stats is not None:
        base_label = f"{base_stats.git_ref} ({base_stats.commit_hash[:8]})"
    if target_stats is not None:
        target_label = f"{target_stats.git_ref} ({target_stats.commit_hash[:8]})"
    return {
        "command": comparison.benchmark_command,
        "base_ref": base_label,
        "target_ref": target_label,
        "threshold": comparison.threshold_percent,
        "regression": bool(comparison.is_regression),
    }


def _render_table(rows: Sequence[tuple[str, float | None, float | None, float | None]]) -> list[str]:
    """마크다운 표 문자열 행 목록을 만들어 반환합니다."""
    lines = ["| 지표 | 기준(base) | 대상(target) | 변화율 |", "| --- | --- | --- | --- |"]
    for label, base_value, target_value, percent in rows:
        lines.append(
            f"| {label} | {_fmt_seconds(base_value)} | {_fmt_seconds(target_value)} | {_fmt_percent(percent)} |"
        )
    return lines


def build_analysis_prompt(comparison: BenchmarkComparison, git_diff: str) -> str:
    """BenchmarkComparison 와 git diff 로부터 LLM 에게 보낼 프롬프트를 만듭니다."""
    summary = _summary_fields(comparison)
    threshold = _seconds(summary["threshold"])
    judgment = "회귀 감지" if summary["regression"] else "정상 범위"

    diff_text = (git_diff or "").strip()
    if len(diff_text) > _MAX_DIFF_CHARS:
        diff_text = diff_text[:_MAX_DIFF_CHARS] + "\n...(이하 diff 생략)..."
    if not diff_text:
        diff_text = "(변경된 소스 코드가 없습니다)"

    threshold_text = "정보 없음" if threshold is None else f"{threshold:.2f} 퍼센트"
    lines = [
        "아래 벤치마크 측정 결과와 코드 변경량을 근거로 회귀 원인을 분석해 주세요.",
        "",
        "[측정 정보]",
        f"- 명령: {summary['command']}",
        f"- 기준(base): {_short_ref(summary['base_ref']) or '미상'}",
        f"- 대상(target): {_short_ref(summary['target_ref']) or '미상'}",
        f"- 자동 판정: {judgment} (허용 임계값 {threshold_text})",
        "",
        "[측정 결과 표]",
        *_render_table(_metric_rows(comparison)),
        "",
        "[git diff]",
        diff_text,
        "",
        "[요청 사항]",
        "1. 가장 가능성이 큰 원인 가설 2~3개",
        "2. 각 가설을 확인할 수 있는 구체적 검증 방법",
        "3. 즉시 적용 가능한 개선 제안",
        "각 항목은 2~3문장으로 간결하게 한국어로 작성하세요.",
    ]
    return "\n".join(lines)


def request_llm_analysis(
    base_url: str,
    model: str,
    prompt: str,
    api_key: str = "",
    timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS,
) -> str:
    """로컬 LLM 서버에 분석 요청을 보내고 응답 본문(text) 을 돌려받습니다."""
    url = f"{base_url.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            raw_body = response.read().decode("utf-8", errors="replace")
        data = json.loads(raw_body)
        content = data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"LLM 서버가 요청을 거부했습니다(HTTP {exc.code}): {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LLM 서버에 접속할 수 없습니다({base_url}): {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError("LLM 응답이 올바른 JSON 형식이 아닙니다.") from exc
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("LLM 응답 구조를 해석할 수 없습니다. 서버 주소를 확인하세요.") from exc

    if not isinstance(content, str):
        raise RuntimeError("LLM 응답 본문이 문자열이 아니어서 분석할 수 없습니다.")
    return content.strip()


def render_markdown_report(comparison: BenchmarkComparison, llm_analysis_text: str | None) -> str:
    """비교 결과(선택적으로 LLM 분석 텍스트) 로 마크다운 리포트를 만듭니다."""
    summary = _summary_fields(comparison)
    threshold = _seconds(summary["threshold"])
    judgment = "회귀 감지" if summary["regression"] else "정상 범위"

    lines: list[str] = ["# 벤치마크 회귀 분석 리포트", ""]
    lines += [
        "## 측정 요약",
        "",
        f"- 명령: `{summary['command']}`",
        f"- 기준(base): `{_short_ref(summary['base_ref']) or '미상'}`",
        f"- 대상(target): `{_short_ref(summary['target_ref']) or '미상'}`",
        f"- 판정: **{judgment}**",
        f"- 회귀 임계값: {'정보 없음' if threshold is None else f'{threshold:.2f} %'}",
        "",
        "## 성능 비교 표",
        "",
        *_render_table(_metric_rows(comparison)),
        "",
    ]

    analysis = (llm_analysis_text or "").strip()
    if analysis:
        lines += ["## 로컬 LLM 원인 분석", "", analysis, ""]
    else:
        lines += [
            "## 로컬 LLM 원인 분석",
            "",
            "LLM 분석은 건너뛰었습니다(LLM 미설정, 호출 실패, 또는 분석이 필요하지 않은 경우).",
            "위 표와 git diff 만으로도 1차 원인은 충분히 추정할 수 있습니다.",
            "",
        ]
    return "\n".join(lines)


def save_markdown_report(markdown_text: str, output_path: Path) -> Path:
    """마크다운을 UTF-8 로 저장하고 저장된 경로를 돌려줍니다."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(markdown_text, encoding="utf-8")
    return path
