#!/usr/bin/env python3
"""로컬 VLM 기반 자가 치유 웹·UI QA 에이전트 데모 실행 진입점."""

from __future__ import annotations

import argparse
from pathlib import Path

from vision_qa.runner import run_self_healing_qa

DEFAULT_SCENARIO_PATH = Path(__file__).parent / "scenarios" / "login_search_scenario.json"
DEFAULT_ARTIFACTS_DIR = Path(__file__).parent / "artifacts"


def parse_cli_args() -> argparse.Namespace:
    """명령행 옵션을 파싱한다."""
    parser = argparse.ArgumentParser(
        description="로컬 VLM 기반 자가 치유 웹·UI 테스트 에이전트 최소 데모"
    )
    parser.add_argument(
        "--scenario",
        type=Path,
        default=DEFAULT_SCENARIO_PATH,
        help="실행할 시나리오 JSON 파일 경로",
    )
    parser.add_argument(
        "--artifacts-dir",
        type=Path,
        default=DEFAULT_ARTIFACTS_DIR,
        help="스크린샷, 접근성 트리, QA 마크다운 리포트를 저장할 폴더",
    )
    parser.add_argument(
        "--driver",
        choices=["auto", "simulated", "playwright"],
        default="auto",
        help="브라우저 드라이버 선택 (기본: auto)",
    )
    parser.add_argument(
        "--vlm-url",
        type=str,
        default=None,
        help="로컬 OpenAI 호환 VLM API 엔드포인트 URL",
    )
    parser.add_argument(
        "--vlm-model",
        type=str,
        default=None,
        help="로컬 VLM 모델 ID",
    )
    parser.add_argument(
        "--mock-vlm",
        action="store_true",
        help="외부/로컬 VLM API 호출 없이 내장 휴리스틱 분석기만 사용",
    )
    return parser.parse_args()


def main() -> int:
    """전체 실행 흐름: 옵션 파싱 -> 자가 치유 QA 실행 -> 요약 출력."""
    args = parse_cli_args()

    print("[1/3] 자가 치유 QA 시나리오 실행 시작")
    print(f"      시나리오: {args.scenario}")
    print(f"      드라이버: {args.driver} | VLM 모드: {'내장 휴리스틱' if args.mock_vlm else '로컬 API + 폴백'}")

    report = run_self_healing_qa(
        scenario_path=args.scenario,
        artifacts_dir=args.artifacts_dir,
        driver_mode=args.driver,
        vlm_api_url=args.vlm_url,
        vlm_model=args.vlm_model,
        use_mock_vlm=args.mock_vlm,
    )

    print("[2/3] 실행 결과 요약")
    print(f"      사용 드라이버: {report.driver_name}")
    print(f"      1차 실행 통과 여부: {report.is_initial_run_passed}")
    print(f"      자가 치유 제안 수: {len(report.healing_suggestions)}")
    print(f"      재실행 최종 통과 여부: {report.is_final_run_passed}")

    for suggestion in report.healing_suggestions:
        print(
            f"      - 치유 [{suggestion.step_id}]: "
            f"{suggestion.broken_selector} -> {suggestion.suggested_selector} "
            f"(전략={suggestion.selector_strategy}, 백엔드={suggestion.vlm_backend}, 신뢰도={suggestion.confidence:.2f})"
        )

    print("[3/3] 마크다운 QA 리포트 저장 완료")
    print(f"      리포트 경로: {report.report_markdown_path}")
    return 0 if report.is_final_run_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
