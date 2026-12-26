"""bench_reviewer 패키지의 핵심 모듈을 검증하는 단위 테스트.

이 파일은 외부 의존성 없이 표준 라이브러리 ``unittest`` 만을 사용한다.
(AGENTS.md 원칙: 표준 라이브러리 우선, 테스트는 한국어 docstring 으로 의도를 문서화)

검증 대상:
* ``bench_reviewer.config``      : ``ReviewConfig``, ``DEFAULT_REPORT_JSON_NAME``, ``DEFAULT_REPORT_MD_NAME``
* ``bench_reviewer.metrics``     : ``CommitBenchmarkStats``, ``BenchmarkComparison``, ``compute_commit_stats``,
                                   ``compare_benchmarks``, ``comparison_to_dict``, ``save_comparison_json``
* ``bench_reviewer.git_runner``  : ``resolve_commit_hash``, ``get_git_diff``, ``run_benchmark_in_worktree``
* ``bench_reviewer.llm_analyzer``: ``build_analysis_prompt``, ``request_llm_analysis``,
                                   ``render_markdown_report``, ``save_markdown_report``
* ``bench_reviewer.cli``         : ``run_review_pipeline``, ``main``

실행 방법::

    python -m unittest tests.test_bench_reviewer -v
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from bench_reviewer import cli, config, git_runner, llm_analyzer, metrics

# ---------------------------------------------------------------------------
# 테스트 공통 상수
# ---------------------------------------------------------------------------

# 실제 실행되는 벤치마크 명령. 현재 인터프리터를 직접 사용하지 않고 경로에 공백이
# 있어도 안전하게 동작하도록 따옴표로 감싼다.
_PYTHON_EXE = sys.executable or "python3"
SUCCESS_COMMAND = f'"{_PYTHON_EXE}" -c "print(1)"'
FAILURE_COMMAND = f'"{_PYTHON_EXE}" -c "import sys; sys.exit(2)"'

# 프롬프트/리포트 검증에 사용할 단순 명령(따옴표 이스케이프 변수를 배제하기 위함).
PROMPT_COMMAND = "python -m pytest -q"

# git diff 검증에 사용하는 샘플 diff 원문.
SAMPLE_DIFF = (
    "--- a/app.py\n"
    "+++ b/app.py\n"
    "@@ -1 +1 @@\n"
    "-VALUE = 1\n"
    "+VALUE = 2\n"
)


# ---------------------------------------------------------------------------
# 헬퍼 함수
# ---------------------------------------------------------------------------


def _run_git(repo_dir: Path, *args: str) -> str:
    """임시 저장소에서 ``git`` 명령을 실행하고 표준 출력을 반환한다.

    명령이 실패하면 원인을 즉시 알 수 있도록 ``RuntimeError`` 를 발생시킨다.
    """

    result = subprocess.run(
        ["git", *args],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 실패: {result.stderr.strip()}")
    return result.stdout


def _create_temp_git_repo() -> Path:
    """커밋이 두 개인 임시 git 저장소를 생성하고 경로를 반환한다.

    호출자가 임시 디렉터리 정리(``shutil.rmtree``)를 책임지도록, 정리 코드는
    포함하지 않는다.
    """

    repo_dir = Path(tempfile.mkdtemp(prefix="bench-reviewer-repo-"))
    _run_git(repo_dir, "init", "-q")
    # 커밋author 정보를 저장소 로컬 범위로만 설정해 전역 설정에 영향을 주지 않는다.
    _run_git(repo_dir, "config", "user.name", "Bench Reviewer Test")
    _run_git(repo_dir, "config", "user.email", "bench-reviewer@example.com")
    _run_git(repo_dir, "config", "commit.gpgsign", "false")

    app_py = repo_dir / "app.py"
    app_py.write_text("VALUE = 1\n", encoding="utf-8")
    _run_git(repo_dir, "add", "app.py")
    _run_git(repo_dir, "commit", "-q", "-m", "chore: 첫 번째 커밋")

    app_py.write_text("VALUE = 2\n", encoding="utf-8")
    _run_git(repo_dir, "add", "app.py")
    _run_git(repo_dir, "commit", "-q", "-m", "perf: 두 번째 커밋")

    return repo_dir


def _contains_any(text: str, tokens: Sequence[str]) -> bool:
    """주어진 문구 중 하나라도 포함되는지 대소문자 무시하고 확인한다.

    리포트 문구는 구현에 따라 한국어/영어 모두 가능하므로 여러 후보를 허용한다.
    """

    lowered = text.lower()
    return any(token.lower() in lowered for token in tokens)


def _make_temp_dir(prefix: str) -> Path:
    """임시 디렉터리를 만들고 테스트 종료 시 자동 정리되도록 등록한다."""

    path = Path(tempfile.mkdtemp(prefix=prefix))
    shutil.rmtree  # (정리는 호출자의 addCleanup 에서 수행)
    return path


# ---------------------------------------------------------------------------
# metrics 테스트
# ---------------------------------------------------------------------------


class TestMetrics(unittest.TestCase):
    """``bench_reviewer.metrics`` 의 통계 계산/비교/저장 기능을 검증한다."""

    def test_compute_commit_stats_basic(self) -> None:
        """[1.0, 2.0, 3.0] 측정값의 평균/중앙값/최솟값/최댓값을 검증한다."""

        stats = metrics.compute_commit_stats("HEAD", "commit-basic", [1.0, 2.0, 3.0])

        self.assertIsInstance(stats, metrics.CommitBenchmarkStats)
        self.assertAlmostEqual(2.0, stats.mean_seconds)
        self.assertAlmostEqual(2.0, stats.median_seconds)
        self.assertAlmostEqual(1.0, stats.min_seconds)
        self.assertAlmostEqual(3.0, stats.max_seconds)

    def test_compute_commit_stats_empty_raises(self) -> None:
        """측정값이 비어 있으면 ValueError 를 발생시켜 잘못된 입력을 조기에 드러낸다."""

        with self.assertRaises(ValueError):
            metrics.compute_commit_stats("HEAD", "commit-empty", [])

    def _build_comparison(self, target_mean: float) -> metrics.BenchmarkComparison:
        """기준 커밋(평균 1.0)과 목표 커밋(평균 ``target_mean``)의 비교 객체를 만든다."""

        base_stats = metrics.compute_commit_stats("HEAD~1", "base-commit", [1.0, 1.0, 1.0])
        target_stats = metrics.compute_commit_stats(
            "HEAD", "target-commit", [target_mean, target_mean, target_mean]
        )
        return metrics.compare_benchmarks(
            benchmark_command=PROMPT_COMMAND,
            base_stats=base_stats,
            target_stats=target_stats,
            threshold_percent=10.0,
        )

    def test_compare_benchmarks_detects_regression(self) -> None:
        """기준 평균 1.0 → 목표 평균 1.15 는 회귀로 판정되고 변화율은 15.0% 이다."""

        comparison = self._build_comparison(1.15)

        self.assertIsInstance(comparison, metrics.BenchmarkComparison)
        self.assertTrue(comparison.is_regression)
        self.assertAlmostEqual(15.0, comparison.mean_change_percent, places=6)

    def test_compare_benchmarks_no_regression(self) -> None:
        """기준 평균 1.0 → 목표 평균 1.05 는 회귀로 판정하지 않는다."""

        comparison = self._build_comparison(1.05)

        self.assertFalse(comparison.is_regression)

    def test_save_comparison_json_creates_file(self) -> None:
        """비교 결과를 JSON 으로 저장한 뒤 다시 읽어 필수 키를 확인한다."""

        tmp_dir = _make_temp_dir("bench-reviewer-json-")
        self.addCleanup(shutil.rmtree, tmp_dir, ignore_errors=True)

        comparison = self._build_comparison(1.15)
        result = metrics.save_comparison_json(
            comparison, tmp_dir / config.DEFAULT_REPORT_JSON_NAME
        )

        # 구현에 따라 저장된 파일 경로를 반환할 수도, 기본 파일명으로 디렉터리에
        # 저장할 수도 있으므로 두 경우 모두 지원해 파일 위치를 찾아낸다.
        json_path: Path | None = None
        if result is not None:
            candidate = Path(result)
            if candidate.is_file():
                json_path = candidate
        if json_path is None:
            json_path = tmp_dir / config.DEFAULT_REPORT_JSON_NAME

        self.assertTrue(json_path.is_file(), f"저장된 JSON이 없다: {json_path}")

        data = json.loads(json_path.read_text(encoding="utf-8"))
        for key in (
            "benchmark_command",
            "base",
            "target",
            "is_regression",
            "mean_change_percent",
        ):
            self.assertIn(key, data)

        self.assertTrue(data["is_regression"])
        self.assertAlmostEqual(15.0, float(data["mean_change_percent"]), places=6)

        # comparison_to_dict 의 결과도 save_comparison_json 의 결과와 동일한 키를 가져야 한다.
        as_dict = metrics.comparison_to_dict(comparison)
        self.assertEqual(sorted(as_dict), sorted(data))


# ---------------------------------------------------------------------------
# git_runner 테스트
# ---------------------------------------------------------------------------


class TestGitRunner(unittest.TestCase):
    """``bench_reviewer.git_runner`` 의 커밋 해석/diff/워크트리 실행을 검증한다."""

    def _init_temp_repo(self) -> Path:
        """커밋 2개인 임시 git 저장소를 만들고 경로를 반환한다.

        정리 작업은 ``addCleanup`` 으로 등록하여 테스트 실패 여부와 관계없이
        임시 디렉터리가 남지 않도록 한다.
        """

        repo_dir = _create_temp_git_repo()
        self.addCleanup(shutil.rmtree, repo_dir, ignore_errors=True)
        return repo_dir

    def test_resolve_commit_hash(self) -> None:
        """HEAD 와 HEAD~1 이 서로 다른 40자 hex 커밋 해시로 해석된다."""

        repo = self._init_temp_repo()

        head = git_runner.resolve_commit_hash(str(repo), "HEAD")
        parent = git_runner.resolve_commit_hash(str(repo), "HEAD~1")

        self.assertRegex(head, r"^[0-9a-f]{40}$")
        self.assertRegex(parent, r"^[0-9a-f]{40}$")
        self.assertNotEqual(head, parent)

    def test_get_git_diff(self) -> None:
        """두 커밋 사이의 변경 내용이 diff 문자열에 포함된다."""

        repo = self._init_temp_repo()

        diff = git_runner.get_git_diff(str(repo), "HEAD~1", "HEAD")

        self.assertIsInstance(diff, str)
        self.assertTrue(diff.strip(), "diff 가 비어 있다")
        self.assertIn("VALUE = 1", diff)
        self.assertIn("VALUE = 2", diff)

    def test_run_benchmark_in_worktree_returns_timings(self) -> None:
        """HEAD~1 워크트리에서 벤치마크를 3회 실행하고 양수 시간 값을 받는다."""

        repo = self._init_temp_repo()

        timings = git_runner.run_benchmark_in_worktree(
            repo_path=repo,
            git_ref="HEAD~1",
            benchmark_command=SUCCESS_COMMAND,
            repeat_count=3,
        )

        self.assertEqual(3, len(timings))
        for timing in timings:
            self.assertIsInstance(timing, float)
            self.assertGreater(timing, 0.0)

    def test_run_benchmark_in_worktree_invalid_command_raises(self) -> None:
        """벤치마크 명령이 실패 코드로 종료하면 RuntimeError 를 발생시킨다."""

        repo = self._init_temp_repo()

        with self.assertRaises(RuntimeError):
            git_runner.run_benchmark_in_worktree(
                str(repo), FAILURE_COMMAND, "HEAD", repeat_count=1
            )

    def test_run_benchmark_in_worktree_invalid_repeat_raises(self) -> None:
        """반복 횟수가 0이면 명령 실행 전에 ValueError 를 발생시킨다."""

        repo = self._init_temp_repo()

        with self.assertRaises(ValueError):
            git_runner.run_benchmark_in_worktree(
                str(repo), SUCCESS_COMMAND, "HEAD", repeat_count=0
            )


# ---------------------------------------------------------------------------
# llm_analyzer 테스트
# ---------------------------------------------------------------------------


class TestLlmAnalyzer(unittest.TestCase):
    """``bench_reviewer.llm_analyzer`` 의 프롬프트/호출/리포트 기능을 검증한다."""

    LLM_CONTENT = "## 원인 요약\n테스트 응답입니다."

    def _build_comparison(self, target_mean: float = 1.15) -> metrics.BenchmarkComparison:
        """LLM 입력에 사용할 비교 객체(15% 회귀)를 생성한다."""

        base_stats = metrics.compute_commit_stats("HEAD~1", "base-commit", [1.0, 1.0, 1.0])
        target_stats = metrics.compute_commit_stats(
            "HEAD", "target-commit", [target_mean, target_mean, target_mean]
        )
        return metrics.compare_benchmarks(
            benchmark_command=PROMPT_COMMAND,
            base_stats=base_stats,
            target_stats=target_stats,
            threshold_percent=10.0,
        )

    def test_build_analysis_prompt_contains_diff_and_metrics(self) -> None:
        """분석 프롬프트에 diff 원문과 벤치마크 명령, 지표 수치가 포함된다."""

        comparison = self._build_comparison()

        prompt = llm_analyzer.build_analysis_prompt(
            comparison=comparison, git_diff=SAMPLE_DIFF
        )

        self.assertIsInstance(prompt, str)
        self.assertIn("VALUE = 2", prompt)
        self.assertIn("VALUE = 1", prompt)
        self.assertIn(PROMPT_COMMAND, prompt)
        # 지표(변화율 15.0% 또는 목표 평균 1.15)가 프롬프트에 반영되었는지 확인한다.
        self.assertTrue(
            _contains_any(prompt, ("15", "1.15")),
            "프롬프트에 벤치마크 지표가 포함되지 않았다",
        )

    def test_request_llm_analysis_with_mock_server(self) -> None:
        """로컬 HTTP 서버로 LLM 호출을 흉내 내고 Bearer 인증 헤더와 응답을 검증한다."""

        captured: dict[str, str] = {}
        payload = json.dumps(
            {"choices": [{"message": {"content": self.LLM_CONTENT}}]},
            ensure_ascii=False,
        ).encode("utf-8")

        class _MockLLMHandler(BaseHTTPRequestHandler):
            """OpenAIchat 호환 응답만 반환하는 최소 HTTP 핸들러."""

            def do_POST(self) -> None:
                # 요청 본문을 소비한 뒤 인증 헤더를 기록하고 고정 응답을 반환한다.
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length:
                    self.rfile.read(length)
                captured["authorization"] = self.headers.get("Authorization", "")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                # 테스트 출력이 지저분해지지 않도록 접근 로그를 숨긴다.
                return

        server = HTTPServer(("127.0.0.1", 0), _MockLLMHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            api_base = f"http://127.0.0.1:{server.server_port}/v1"
            prompt = llm_analyzer.build_analysis_prompt(
                comparison=self._build_comparison(), git_diff=SAMPLE_DIFF
            )

            answer = llm_analyzer.request_llm_analysis(
                base_url=api_base,
                model="test-model",
                prompt=prompt,
                api_key="test-key",
                timeout_seconds=10.0,
            )

            self.assertIn("테스트 응답", answer)
            self.assertTrue(
                captured.get("authorization", "").startswith("Bearer test-key"),
                f"Authorization 헤더가 올바르지 않다: {captured.get('authorization')!r}",
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_render_markdown_report_with_and_without_llm(self) -> None:
        """마크다운 리포트에 제목/회귀 상태가 포함되고, LLM 분석은 있을 때만 포함된다."""

        comparison = self._build_comparison()
        llm_text = "## 원인 요약\n테스트 응답입니다."

        with_llm = llm_analyzer.render_markdown_report(
            comparison=comparison, llm_analysis_text=llm_text
        )
        without_llm = llm_analyzer.render_markdown_report(
            comparison=comparison, llm_analysis_text=None
        )

        for report in (with_llm, without_llm):
            self.assertIsInstance(report, str)
            self.assertTrue(report.strip(), "리포트가 비어 있다")
            # 제목: 마크다운 최상위 헤더(#)로 시작해야 한다.
            self.assertTrue(report.lstrip().startswith("#"), "제목 헤더가 없다")
            # 회귀 상태 안내 문구가 있어야 한다(한국어/영어 문구 모두 허용).
            self.assertTrue(
                _contains_any(report, ("회귀", "regression", "변화율", "성능")),
                "회귀 상태 안내가 없다",
            )

        # LLM 분석 결과를 제공한 경우에만 해당 내용이 리포트에 포함된다.
        self.assertIn("테스트 응답", with_llm)
        self.assertNotIn("테스트 응답", without_llm)


# ---------------------------------------------------------------------------
# cli 테스트
# ---------------------------------------------------------------------------


class TestCli(unittest.TestCase):
    """``bench_reviewer.cli`` 의 파이프라인 실행과 명령행 진입점을 검증한다."""

    def test_run_review_pipeline_skip_llm_creates_reports(self) -> None:
        """skip_llm=True 로 파이프라인을 실행하면 JSON/마크다운 리포트가 생성된다."""

        repo = _create_temp_git_repo()
        self.addCleanup(shutil.rmtree, repo, ignore_errors=True)
        tmp_out = _make_temp_dir("bench-reviewer-out-")
        self.addCleanup(shutil.rmtree, tmp_out, ignore_errors=True)

        cfg = config.ReviewConfig(
            repo_path=repo,
            benchmark_command=SUCCESS_COMMAND,
            base_ref="HEAD~1",
            target_ref="HEAD",
            repeat_count=2,
            output_dir=tmp_out,
            skip_llm=True,
        )

        exit_code = cli.run_review_pipeline(cfg)
        self.assertEqual(0, exit_code)

        json_path = tmp_out / config.DEFAULT_REPORT_JSON_NAME
        md_path = tmp_out / config.DEFAULT_REPORT_MD_NAME
        self.assertTrue(json_path.is_file(), f"JSON 리포트가 없다: {json_path}")
        self.assertTrue(md_path.is_file(), f"마크다운 리포트가 없다: {md_path}")

        # JSON 이 정상 파싱되며 핵심 키를 포함하는지 확인한다.
        data = json.loads(json_path.read_text(encoding="utf-8"))
        for key in (
            "benchmark_command",
            "base",
            "target",
            "is_regression",
            "mean_change_percent",
        ):
            self.assertIn(key, data)

        report = md_path.read_text(encoding="utf-8")
        self.assertTrue(report.lstrip().startswith("#"), "마크다운 제목이 없다")

    def test_main_invalid_repo_returns_nonzero(self) -> None:
        """존재하지 않는 저장소를 지정하면 main 은 0 이 아닌 1 을 반환한다."""

        exit_code = cli.main(["--repo", "/nonexistent/path/xyz", "--cmd", "echo hi"])

        self.assertEqual(1, exit_code)


if __name__ == "__main__":
    unittest.main()
