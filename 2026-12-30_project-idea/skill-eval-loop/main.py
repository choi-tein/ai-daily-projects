"""skill-eval-loop 실행 진입점: 로그 정규화부터 A/B 평가 리포트 생성까지 실행합니다."""

import argparse
from pathlib import Path
from typing import List

from config import (
    DEFAULT_API_BASE_URL,
    DEFAULT_DATASET_PATH,
    DEFAULT_MODEL_ID,
    DEFAULT_REPORT_PATH,
    PROMPT_VERSION_A_NAME,
    PROMPT_VERSION_A_TEXT,
    PROMPT_VERSION_B_NAME,
    PROMPT_VERSION_B_TEXT,
    EvalConfig,
)
from eval_runner import evaluate_prompt_version
from log_normalizer import load_eval_dataset, normalize_logs_to_jsonl
from report_generator import render_markdown_report, save_markdown_report
from sample_logs import get_sample_logs


def parse_cli_arguments() -> EvalConfig:
    """명령줄 인자를 읽어 EvalConfig 객체로 변환합니다."""
    parser = argparse.ArgumentParser(
        description="샘플 에이전트 로그를 정규화하고 두 가지 프롬프트 버전을 비교 평가합니다."
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="로컬 API 대신 결정적 모의 응답으로 파이프라인을 검증합니다.",
    )
    parser.add_argument(
        "--api-url",
        type=str,
        default=DEFAULT_API_BASE_URL,
        help="로컬 OpenAI 호환 API 기본 주소입니다.",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=DEFAULT_MODEL_ID,
        help="평가에 사용할 모델 식별자입니다.",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET_PATH,
        help="정규화된 JSONL 평가셋 저장 경로입니다.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=DEFAULT_REPORT_PATH,
        help="비교 평가 마크다운 리포트 저장 경로입니다.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="실행할 평가 문항의 최대 개수입니다 (1 이상).",
    )
    args = parser.parse_args()

    if args.limit < 1:
        raise ValueError("--limit 값은 1 이상이어야 합니다. 예: --limit 20")

    return EvalConfig(
        api_base_url=args.api_url,
        model_id=args.model,
        dataset_path=args.dataset,
        report_path=args.report,
        use_mock=args.mock,
        sample_limit=args.limit,
    )


def run_evaluation_pipeline(config: EvalConfig) -> Path:
    """전체 평가 흐름(로그 준비 → 정규화 → A/B 평가 → 리포트 저장)을 순차 실행합니다."""
    print("[1/4] 샘플 에이전트 로그 20건을 불러옵니다...")
    raw_logs = get_sample_logs()

    print(f"[2/4] JSONL 평가셋으로 정규화해 저장합니다: {config.dataset_path}")
    normalize_logs_to_jsonl(raw_logs, config.dataset_path)
    dataset = load_eval_dataset(config.dataset_path)
    selected_dataset: List[dict] = dataset[: config.sample_limit]
    mode_label = "모의 실행" if config.use_mock else f"실제 API ({config.api_base_url})"
    print(f"      선택 문항 수: {len(selected_dataset)}건 / 실행 모드: {mode_label}")

    print(f"[3/4] 프롬프트 두 버전을 동일 문항으로 평가합니다 ({PROMPT_VERSION_A_NAME} vs {PROMPT_VERSION_B_NAME})...")
    baseline_summary = evaluate_prompt_version(
        PROMPT_VERSION_A_NAME, PROMPT_VERSION_A_TEXT, selected_dataset, config
    )
    candidate_summary = evaluate_prompt_version(
        PROMPT_VERSION_B_NAME, PROMPT_VERSION_B_TEXT, selected_dataset, config
    )

    print(f"[4/4] 마크다운 비교 평가 리포트를 생성합니다: {config.report_path}")
    markdown_report = render_markdown_report(
        baseline_summary,
        candidate_summary,
        dataset_size=len(selected_dataset),
        is_mock_mode=config.use_mock,
    )
    saved_path = save_markdown_report(markdown_report, config.report_path)

    print("\n=== 평가 요약 ===")
    print(
        f"- {baseline_summary.version_name}: 스키마 통과율 {baseline_summary.schema_pass_rate * 100:.1f}%, "
        f"도구 일치율 {baseline_summary.tool_match_rate * 100:.1f}%, "
        f"평균 지연 {baseline_summary.average_latency_ms:.1f}ms"
    )
    print(
        f"- {candidate_summary.version_name}: 스키마 통과율 {candidate_summary.schema_pass_rate * 100:.1f}%, "
        f"도구 일치율 {candidate_summary.tool_match_rate * 100:.1f}%, "
        f"평균 지연 {candidate_summary.average_latency_ms:.1f}ms"
    )
    print(f"- 리포트 저장 완료: {saved_path}")
    return saved_path


if __name__ == "__main__":
    eval_config = parse_cli_arguments()
    run_evaluation_pipeline(eval_config)
