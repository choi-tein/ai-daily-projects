"""skill-eval-loop 핵심 모듈 동작을 검증하는 단위 테스트."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

# 상위 폴더의 모듈을 import 할 수 있도록 경로에 추가합니다.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import (
    PROMPT_VERSION_A_NAME,
    PROMPT_VERSION_A_TEXT,
    PROMPT_VERSION_B_NAME,
    PROMPT_VERSION_B_TEXT,
    EvalConfig,
)
from eval_runner import evaluate_prompt_version
from log_normalizer import load_eval_dataset, normalize_logs_to_jsonl, tag_raw_output
from report_generator import render_markdown_report, save_markdown_report
from sample_logs import get_sample_logs
from schema_validator import validate_agent_response


def make_valid_json(tool_name: str = "read_file", confidence: object = 0.9) -> str:
    """테스트용 정상 에이전트 응답 JSON 문자열을 만듭니다."""
    payload = {
        "tool_name": tool_name,
        "arguments": {"path": "main.py"},
        "confidence": confidence,
        "summary": "메인 실행 파일을 읽어 구조를 확인합니다.",
    }
    return json.dumps(payload, ensure_ascii=False)


class SkillEvalLoopTests(unittest.TestCase):
    """로그 정규화, 스키마 검증, 모의 평가 파이프라인을 검증합니다."""

    def test_sample_logs_count_and_normalization(self) -> None:
        """샘플 로그 20건을 JSONL로 저장하고 다시 읽을 수 있는지 확인합니다."""
        raw_logs = get_sample_logs()
        self.assertEqual(len(raw_logs), 20)

        with tempfile.TemporaryDirectory() as temp_dir:
            dataset_path = Path(temp_dir) / "eval_dataset.jsonl"
            normalized = normalize_logs_to_jsonl(raw_logs, dataset_path)
            loaded = load_eval_dataset(dataset_path)

            self.assertEqual(len(normalized), 20)
            self.assertEqual(len(loaded), 20)
            self.assertIn("failure_tag", loaded[0])

    def test_schema_validator_cases(self) -> None:
        """정상 응답과 주요 실패 유형을 정확히 분류하는지 확인합니다."""
        valid_result = validate_agent_response(make_valid_json("read_file", 0.9), "read_file")
        self.assertTrue(valid_result.is_valid)
        self.assertTrue(valid_result.is_tool_match)
        self.assertEqual(valid_result.error_tag, "ok")

        fence = chr(96) * 3
        fenced_output = f"{fence}json\n{make_valid_json()}\n{fence}"
        self.assertEqual(
            validate_agent_response(fenced_output, "read_file").error_tag,
            "markdown_fence_leak",
        )
        self.assertEqual(
            validate_agent_response(make_valid_json(confidence=True), "read_file").error_tag,
            "invalid_field_type",
        )
        self.assertEqual(
            validate_agent_response(make_valid_json(confidence=1.5), "read_file").error_tag,
            "confidence_out_of_range",
        )
        self.assertEqual(
            validate_agent_response(make_valid_json(tool_name="delete_all"), "read_file").error_tag,
            "invalid_tool_name",
        )
        missing_payload = json.dumps(
            {"tool_name": "read_file", "arguments": {}, "summary": "요약"},
            ensure_ascii=False,
        )
        self.assertEqual(
            validate_agent_response(missing_payload, "read_file").error_tag,
            "missing_required_field",
        )

    def test_tag_raw_output_distinguishes_wrong_tool(self) -> None:
        """스키마는 정상이지만 기대한 도구와 다를 때 wrong_tool_selected를 반환합니다."""
        wrong_tool_json = make_valid_json(tool_name="git_diff", confidence=0.85)
        self.assertEqual(tag_raw_output(wrong_tool_json, "read_file"), "wrong_tool_selected")

    def test_mock_end_to_end_pipeline(self) -> None:
        """모의 실행으로 두 프롬프트를 비교하고 마크다운 리포트를 저장합니다."""
        raw_logs = get_sample_logs()
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_root = Path(temp_dir)
            dataset_path = temp_root / "eval_dataset.jsonl"
            report_path = temp_root / "eval_report.md"

            normalize_logs_to_jsonl(raw_logs, dataset_path)
            dataset = load_eval_dataset(dataset_path)
            config = EvalConfig(dataset_path=dataset_path, report_path=report_path, use_mock=True)

            baseline = evaluate_prompt_version(
                PROMPT_VERSION_A_NAME, PROMPT_VERSION_A_TEXT, dataset, config
            )
            candidate = evaluate_prompt_version(
                PROMPT_VERSION_B_NAME, PROMPT_VERSION_B_TEXT, dataset, config
            )

            self.assertGreaterEqual(candidate.schema_pass_rate, baseline.schema_pass_rate)
            self.assertGreater(candidate.tool_match_rate, 0.9)

            markdown = render_markdown_report(
                baseline, candidate, dataset_size=len(dataset), is_mock_mode=True
            )
            saved_path = save_markdown_report(markdown, report_path)
            self.assertTrue(saved_path.is_file())

            saved_text = saved_path.read_text(encoding="utf-8")
            self.assertIn("요약 비교표", saved_text)
            self.assertIn("실패 유형별 분류", saved_text)


if __name__ == "__main__":
    unittest.main()
