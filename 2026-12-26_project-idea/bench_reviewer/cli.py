"""벤치마크 회귀 검토 도구(bench_reviewer)의 명령행 인터페이스 모듈입니다.

이 모듈은 사용자가 터미널에서 입력하는 명령어를 읽어서
설정 객체(ReviewConfig)로 바꾸고, 전체 검토 파이프라인을
순서대로 실행하는 역할을 담당합니다.

전체 실행 순서(파이프라인)는 다음과 같습니다.

    1단계: 기준 커밋(예: HEAD~1)과 비교 커밋(예: HEAD)의 해시를 찾습니다.
    2단계: 각 커밋을 별도의 작업 트리(worktree)에서 반복 실행하여
           벤치마크 결과를 모읍니다.
    3단계: 두 결과를 통계로 요약하고 비교한 뒤, JSON 리포트를 저장합니다.
    4단계: 성능이 나빠졌다(회귀)고 판단되면 git diff 를 만들어
           LLM 에 원인 분석을 요청합니다.
    5단계: 최종 마크다운 리포트를 만들어 파일로 저장합니다.

초보자를 위해 의도적으로 "한 함수가 한 가지 일"만 하도록
단순한 절차형 코드 단계별로 작성했습니다.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from bench_reviewer.config import (
    DEFAULT_COMMAND_TIMEOUT_SECONDS,
    DEFAULT_LLM_BASE_URL,
    DEFAULT_LLM_MODEL,
    DEFAULT_LLM_TIMEOUT_SECONDS,
    DEFAULT_OUTPUT_DIR_NAME,
    DEFAULT_REGRESSION_THRESHOLD_PERCENT,
    DEFAULT_REPEAT_COUNT,
    DEFAULT_REPORT_JSON_NAME,
    DEFAULT_REPORT_MD_NAME,
    ReviewConfig,
)
from bench_reviewer.git_runner import (
    get_git_diff,
    resolve_commit_hash,
    run_benchmark_in_worktree,
)
from bench_reviewer.llm_analyzer import (
    build_analysis_prompt,
    render_markdown_report,
    request_llm_analysis,
    save_markdown_report,
)
from bench_reviewer.metrics import (
    compare_benchmarks,
    compute_commit_stats,
    save_comparison_json,
)


def build_argument_parser() -> argparse.ArgumentParser:
    """명령행 인자를 해석하는 파서를 만들어서 반환합니다.

    반환값:
        argparse.ArgumentParser: 설정된 옵션 정보가 담긴 파서 객체.

    참고:
        ``--llm-url`` 과 ``--llm-model`` 의 기본값은 환경 변수에서 먼저 읽습니다.
        즉, ``STRATA_URL`` / ``STRATA_MODEL`` 이 설정되어 있으면 그 값을 쓰고,
        설정되어 있지 않으면 모듈 기본값을 사용합니다.
    """
    parser = argparse.ArgumentParser(
        prog="bench-reviewer",
        description=(
            "두 커밋의 벤치마크 결과를 비교하여 성능 회귀를 찾고, "
            "필요하면 LLM 으로 원인 분석 리포트까지 만들어 주는 도구입니다."
        ),
        epilog=(
            "사용 예: bench-reviewer --cmd 'python -m myapp.bench --quick' "
            "--base HEAD~3 --target HEAD --repeat 5"
        ),
    )

    parser.add_argument(
        "--repo",
        default=".",
        help="분석할 git 저장소 경로입니다. 기본값은 현재 폴더('.')입니다.",
    )
    parser.add_argument(
        "--cmd",
        required=True,
        help="각 커밋에서 실행할 벤치마크 명령입니다. 예: 'pytest -q' 또는 'python bench.py'.",
    )
    parser.add_argument(
        "--base",
        default="HEAD~1",
        help="비교할 기준 커밋(변경 이전)입니다. 기본값은 HEAD~1 입니다.",
    )
    parser.add_argument(
        "--target",
        default="HEAD",
        help="검토할 대상 커밋(변경 이후)입니다. 기본값은 HEAD 입니다.",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=DEFAULT_REPEAT_COUNT,
        help="벤치마크를 반복 실행할 횟수입니다. 기본값은 %(default)s 입니다.",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=DEFAULT_REGRESSION_THRESHOLD_PERCENT,
        help=f"회귀로 판정할 변경율 기준 퍼센트입니다. 기본값은 %(default)s 입니다.",
    )
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_OUTPUT_DIR_NAME,
        help="JSON/마크다운 리포트를 저장할 폴더입니다. 기본값은 %(default)s 입니다.",
    )
    parser.add_argument(
        "--llm-url",
        default=os.environ.get("STRATA_URL", DEFAULT_LLM_BASE_URL),
        help="LLM 서버 주소입니다. 환경 변수 STRATA_URL 이 있으면 그 값을 사용합니다.",
    )
    parser.add_argument(
        "--llm-model",
        default=os.environ.get("STRATA_MODEL", DEFAULT_LLM_MODEL),
        help="LLM 모델 이름입니다. 환경 변수 STRATA_MODEL 이 있으면 그 값을 사용합니다.",
    )
    parser.add_argument(
        "--skip-llm",
        action="store_true",
        help="이 옵션을 주면 LLM 분석을 하지 않고 통계 리포트만 저장합니다.",
    )

    return parser


def config_from_args(args: argparse.Namespace) -> ReviewConfig:
    """파서가 만든 args 객체를 도구 내부에서 쓰는 ReviewConfig 로 바꿔 줍니다.

    인자:
        args: ``build_argument_parser()`` 로 읽은 명령행 값이 담긴 객체.

    반환값:
        ReviewConfig: 다른 모듈들로 전달할 수 있는 하나의 설정 객체.
    """
    return ReviewConfig(
        repo_path=Path(args.repo).resolve(),
        benchmark_command=args.cmd,
        base_ref=args.base,
        target_ref=args.target,
        repeat_count=args.repeat,
        regression_threshold_percent=args.threshold,
        output_dir=Path(args.output_dir),
        llm_base_url=args.llm_url,
        llm_model=args.llm_model,
        llm_api_key=os.environ.get("STRATA_API_KEY", ""),
        llm_timeout_seconds=DEFAULT_LLM_TIMEOUT_SECONDS,
        command_timeout_seconds=DEFAULT_COMMAND_TIMEOUT_SECONDS,
        skip_llm=args.skip_llm,
    )


def format_percent_change(value: float | None) -> str:
    """변경율(퍼센트) 값을 보기 좋은 문자열로 바꿔 줍니다.

    인자:
        value: 백분율 변화값. 값이 없으면 ``None`` 입니다.

    반환값:
        str: ``"+12.34%"`` 같은 형태. 값이 ``None`` 이면 ``"-"`` 를 돌려줍니다.
    """
    if value is None:
        return "-"
    return f"{value:+.2f}%"


def validate_config(config: ReviewConfig) -> None:
    """설정한 값이 실제로 실행 가능한지 미리 검사합니다.

    인자:
        config: 사용자가 입력한 값이 담긴 설정 객체.

    발생 가능한 오류:
        ValueError: 저장소 폴더가 없거나, 반복 횟수/임계값이 올바르지 않을 때.
    """
    if not config.repo_path.is_dir():
        raise ValueError(
            f"저장소 폴더를 찾을 수 없습니다: {config.repo_path} "
            "(git 으로 관리되는 폴더 경로를 --repo 로 알려주세요.)"
        )
    if config.repeat_count < 1:
        raise ValueError(
            f"벤치마크 반복 횟수는 1 이상이어야 합니다. (현재 값: {config.repeat_count})"
        )
    if config.regression_threshold_percent < 0:
        raise ValueError(
            "회귀 판정 기준 퍼센트는 0 이상이어야 합니다. "
            f"(현재 값: {config.regression_threshold_percent})"
        )


def run_review_pipeline(config: ReviewConfig) -> int:
    """벤치마크 비교 검토의 전체 절차를 순서대로 실행합니다.

    인자:
        config: 저장소 경로, 명령, 커밋 범위, LLM 설정이 담긴 객체.

    반환값:
        int: 정상 완료면 ``0``, 그 외 상황은 예외로 알립니다.
    """
    # ------------------------------------------------------------------
    # 0단계: 입력 값 검증 (여기서 문제가 있으면 바로 중단합니다)
    # ------------------------------------------------------------------
    validate_config(config)

    print(f"[정보] 저장소 경로: {config.repo_path}")
    print(f"[정보] 벤치마크 명령: {config.benchmark_command}")
    print(
        f"[정보] 반복 횟수: {config.repeat_count}회 / 회귀 기준: "
        f"{config.regression_threshold_percent:.2f}%"
    )

    # ------------------------------------------------------------------
    # 1단계: 기준 커밋과 대상 커밋의 실제 해시(숫자+글자 조합)를 구합니다.
    # ------------------------------------------------------------------
    print("[1/5] 커밋 해시를 확인하는 중...")
    base_commit = resolve_commit_hash(config.repo_path, config.base_ref)
    target_commit = resolve_commit_hash(config.repo_path, config.target_ref)
    print(f"  - 기준 커밋({config.base_ref}): {base_commit}")
    print(f"  - 대상 커밋({config.target_ref}): {target_commit}")

    # ------------------------------------------------------------------
    # 2단계: 두 커밋을 각각 격리된 작업 트리에서 실행해 결과를 모읍니다.
    # ------------------------------------------------------------------
    print("[2/5] 벤치마크를 실행하는 중... (시간이 걸릴 수 있습니다)")
    base_runs = run_benchmark_in_worktree(
        repo_path=config.repo_path,
        git_ref=config.base_ref,
        benchmark_command=config.benchmark_command,
        repeat_count=config.repeat_count,
        timeout_seconds=config.command_timeout_seconds,
    )
    print(f"  - 기준 커밋 실행 완료: {base_commit[:8]}")

    target_runs = run_benchmark_in_worktree(
        repo_path=config.repo_path,
        git_ref=config.target_ref,
        benchmark_command=config.benchmark_command,
        repeat_count=config.repeat_count,
        timeout_seconds=config.command_timeout_seconds,
    )
    print(f"  - 대상 커밋 실행 완료: {target_commit[:8]}")

    # ------------------------------------------------------------------
    # 3단계: 각 결과를 통계로 요약하고, 서로 비교한 뒤 JSON 으로 저장합니다.
    # ------------------------------------------------------------------
    print("[3/5] 벤치마크 결과를 비교하는 중...")
    base_stats = compute_commit_stats(config.base_ref, base_commit, base_runs)
    target_stats = compute_commit_stats(config.target_ref, target_commit, target_runs)
    comparison = compare_benchmarks(
        benchmark_command=config.benchmark_command,
        base_stats=base_stats,
        target_stats=target_stats,
        threshold_percent=config.regression_threshold_percent,
    )

    config.output_dir.mkdir(parents=True, exist_ok=True)
    json_report_path = config.output_dir / DEFAULT_REPORT_JSON_NAME
    save_comparison_json(comparison, json_report_path)

    print("=== 벤치마크 비교 요약 ===")
    print(f"  - 평균 변경율: {format_percent_change(comparison.mean_change_percent)}")
    print(
        f"  - 중앙값 변경율: {format_percent_change(comparison.median_change_percent)}"
    )
    if comparison.is_regression:
        print("  - 판정: 성능 회귀가 감지되었습니다.")
    else:
        print("  - 판정: 의미 있는 성능 저하는 감지되지 않았습니다.")
    print(f"  - JSON 리포트 저장 위치: {json_report_path}")

    # ------------------------------------------------------------------
    # 4단계: 회귀가 있을 때만 LLM 으로 원인 분석을 요청합니다.
    # ------------------------------------------------------------------
    llm_analysis_text: str | None = None
    if comparison.is_regression and not config.skip_llm:
        print("[4/5] git diff 를 만들고 LLM 원인 분석을 요청하는 중...")
        diff_text = get_git_diff(config.repo_path, base_commit, target_commit)
        analysis_prompt = build_analysis_prompt(comparison, diff_text)
        llm_analysis_text = request_llm_analysis(
            base_url=config.llm_base_url,
            model=config.llm_model,
            prompt=analysis_prompt,
            api_key=config.llm_api_key,
            timeout_seconds=config.llm_timeout_seconds,
        )
        print("  - LLM 분석 결과를 받았습니다.")
    else:
        # 회귀가 없거나, 사용자가 --skip-llm 로 생략하도록 요청했습니다.
        print("[4/5] LLM 분석을 건너뜁니다.")
        llm_analysis_text = None

    # ------------------------------------------------------------------
    # 5단계: 마지막에 사람이 읽기 편한 마크다운 리포트를 저장합니다.
    # ------------------------------------------------------------------
    print("[5/5] 마크다운 리포트를 만드는 중...")
    markdown_text = render_markdown_report(
        comparison=comparison,
        llm_analysis_text=llm_analysis_text,
    )
    markdown_report_path = config.output_dir / DEFAULT_REPORT_MD_NAME
    save_markdown_report(markdown_text, markdown_report_path)

    print(f"[완료] 마크다운 리포트 저장 위치: {markdown_report_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """명령행 진입점 함수입니다.

    인자:
        argv: 명령행 인자 목록입니다. ``None`` 이면 실제 터미널 입력을 사용합니다.
              (테스트할 때 목록을 직접 넣어줄 수 있습니다.)

    반환값:
        int: 성공이면 ``0``, 입력 오류나 실행 실패면 ``1`` 입니다.
    """
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        config = config_from_args(args)
        return run_review_pipeline(config)
    except (ValueError, RuntimeError) as exc:
        # 사용자에게 알기 쉬운 문장으로 오류를 보여주고 종료 코드를 1 로 만듭니다.
        print(f"오류 발생: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
