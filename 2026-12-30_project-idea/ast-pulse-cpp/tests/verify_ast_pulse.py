"""ast-pulse-cpp 분석 프로그램의 동작을 점검하는 자동 테스트 파일."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, Final, List, Sequence, Set

# 이 파일이 들어 있는 폴더와 프로젝트 기준 폴더를 미리 정리한다.
TESTS_DIR: Final[Path] = Path(__file__).resolve().parent
PROJECT_ROOT: Final[Path] = TESTS_DIR.parent
BINARY_PATH: Final[Path] = PROJECT_ROOT / "build" / "ast_pulse"
SAMPLE_REPO: Final[Path] = TESTS_DIR / "sample_repo"

# 샘플 저장소에 들어 있는 코드 파일 개수
EXPECTED_FILE_COUNT: Final[int] = 4

# 결과 자료에서 심볼 이름을 담고 있을 만한 목록
_NAME_KEYS: Final[Set[str]] = {
    "name",
    "symbol",
    "symbol_name",
    "caller_symbol",
    "callee_symbol",
    "identifier",
    "qualified_name",
    "caller",
    "callee",
    "from",
    "to",
}

# 자료 모양을 나타내는 목록 (심볼 이름으로 취급하지 않는다)
_STRUCTURE_KEYS: Final[Set[str]] = {
    "summary",
    "definitions",
    "calls",
    "files",
    "file",
    "edges",
    "nodes",
    "metadata",
    "statistics",
    "stats",
    "language",
    "impact",
}

_HANGUL_PATTERN: Final[re.Pattern[str]] = re.compile(r"[가-힣]")


def _run_pulse(arguments: Sequence[str], timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    """명령 줄 인자를 받아 분석 실행 파일을 돌리고 실행 결과를 돌려준다."""
    command: List[str] = [str(BINARY_PATH), *arguments]
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _collect_names(node: Any) -> Set[str]:
    """분석 결과 자료 안에서 찾을 수 있는 심볼 이름을 모두 모은다."""
    found: Set[str] = set()

    if isinstance(node, dict):
        for key, value in node.items():
            if key in _STRUCTURE_KEYS:
                found |= _collect_names(value)
                continue
            if key in _NAME_KEYS and isinstance(value, str) and value:
                found.add(value)
                continue
            if isinstance(value, (dict, list, tuple, set)):
                # 자료형에 따라 이름이 목록의 목록 열에 있을 수 있으므로 함께 모아 둔다.
                found |= _collect_names(value)
                if isinstance(key, str) and key:
                    found.add(key)
        return found

    if isinstance(node, (list, tuple, set)):
        for item in node:
            if isinstance(item, str) and item:
                found.add(item)
            else:
                found |= _collect_names(item)

    return found


def _read_summary_value(summary: Any, key: str) -> Any:
    """요약 자료에서 원하는 값을 꺼낸다. 한 단계 안쪽까지 함께 살핀다."""
    if not isinstance(summary, dict):
        return None
    if key in summary:
        return summary[key]

    for value in summary.values():
        if isinstance(value, dict) and key in value:
            return value[key]
    return None


def _has_korean_text(text: str) -> bool:
    """문자열 안에 한국어 글자가 하나 이상 들어 있는지 살펴본다."""
    return _HANGUL_PATTERN.search(text) is not None


@unittest.skipUnless(BINARY_PATH.is_file(), "분석 실행 파일이 아직 만들어지지 않았다")
class AstPulseCommandLineTests(unittest.TestCase):
    """명령 줄 사용법과 결과 출력 형식을 검사하는 묶음."""

    def test_json_export_contains_definitions_and_calls(self) -> None:
        """결과 파일에 정의 목록과 호출 관계가 알맞게 담기는지 확인한다."""
        with tempfile.TemporaryDirectory() as temp_dir:
            result_path = Path(temp_dir) / "ast_pulse_result.json"

            completed = _run_pulse(
                [
                    "--dir",
                    str(SAMPLE_REPO),
                    "--out",
                    str(result_path),
                    "--threads",
                    "2",
                ]
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertTrue(result_path.is_file(), "결과 파일이 만들어지지 않았다")

            payload: Dict[str, Any] = json.loads(result_path.read_text(encoding="utf-8"))

            for top_key in ("summary", "definitions", "calls"):
                self.assertIn(top_key, payload, "빠진 최상위 항목이 있다")

            scanned = _read_summary_value(payload["summary"], "scanned_files")
            self.assertEqual(scanned, EXPECTED_FILE_COUNT, "살핀 파일 개수가 맞지 않다")

            definition_names = _collect_names(payload["definitions"])
            for expected in ("TokenCounter", "ReportFormatter", "build_prompt", "run_demo"):
                self.assertIn(expected, definition_names, "정의 목록에 없는 이름이다")

            call_names = _collect_names(payload["calls"])
            for expected in ("build_prompt", "count_tokens"):
                self.assertIn(expected, call_names, "호출 관계에 없는 이름이다")

    def test_impact_query_for_build_prompt(self) -> None:
        """영향 질의가 관련 파일을 quickly 찾아내고 빠르게 끝나는지 확인한다."""
        with tempfile.TemporaryDirectory() as temp_dir:
            result_path = Path(temp_dir) / "impact_result.json"

            started = time.perf_counter()
            completed = _run_pulse(
                [
                    "--dir",
                    str(SAMPLE_REPO),
                    "--out",
                    str(result_path),
                    "--impact",
                    "build_prompt",
                ]
            )
            elapsed = time.perf_counter() - started

            self.assertEqual(completed.returncode, 0, completed.stderr)

            combined_output = f"{completed.stdout}\n{completed.stderr}"
            self.assertIn("app.cpp", combined_output, "호출하는 쪽 파일이 언급되지 않았다")
            self.assertIn("agent_helper.py", combined_output, "다른 언어의 호출 쪽 파일이 언급되지 않았다")
            self.assertLess(elapsed, 1.0, "영향 질의 응답이 너무 느리다")

    def test_impact_query_for_missing_symbol(self) -> None:
        """없는 심볼을 물어볼 때program 이 흔들리지 않고 한국어 안내를 주는지 확인한다."""
        with tempfile.TemporaryDirectory() as temp_dir:
            result_path = Path(temp_dir) / "missing_impact.json"

            completed = _run_pulse(
                [
                    "--dir",
                    str(SAMPLE_REPO),
                    "--out",
                    str(result_path),
                    "--impact",
                    "nonexistent_symbol_xyz",
                ]
            )

            self.assertEqual(completed.returncode, 0, "없는 심볼이라도 정상 종료해야 한다")

            combined_output = f"{completed.stdout}\n{completed.stderr}"
            self.assertNotIn("Traceback", combined_output, "오래.stack trace 가 화면에 나왔다")
            self.assertTrue(_has_korean_text(combined_output), "한국어 안내 문장이 없다")

    def test_invalid_directory_returns_error(self) -> None:
        """없는 폴더를 넣으면 오류 코드로 알맞이 끝나는지 확인한다."""
        with tempfile.TemporaryDirectory() as temp_dir:
            result_path = Path(temp_dir) / "bad_dir_result.json"

            completed = _run_pulse(
                [
                    "--dir",
                    "/path/does/not/exist",
                    "--out",
                    str(result_path),
                ]
            )

            self.assertNotEqual(completed.returncode, 0, "없는 폴더인데 정상 종료했다")


if __name__ == "__main__":
    unittest.main()
