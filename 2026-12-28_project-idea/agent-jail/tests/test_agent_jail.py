"""agent-jail 실행 파일을 대상으로 기본 동작을 확인하는 테스트 모음이다.

표준 라이브러리 unittest 만 사용한다.
테스트를 실행하기 전에 아래 명령으로 실행 파일을 미리 만들어 두어야 한다.

    cargo build --release
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


# 이 테스트 파일이 들어 있는 tests 폴더를 기준으로 프로젝트 루트 경로를 계산한다.
CURRENT_FILE_PATH = os.path.abspath(__file__)
PROJECT_ROOT_PATH = os.path.dirname(os.path.dirname(CURRENT_FILE_PATH))

# 릴리스 빌드 실행 파일을 먼저 찾고, 없으면 디버그 빌드 실행 파일을 대신 사용한다.
RELEASE_BINARY_PATH = os.path.normpath(
    os.path.join(PROJECT_ROOT_PATH, "target", "release")
)
DEBUG_BINARY_PATH = os.path.normpath(
    os.path.join(PROJECT_ROOT_PATH, "target", "debug")
)


def build_binary_candidate_paths():
    """찾아 볼 실행 파일 경로를 목록으로 만들어 돌려준다."""
    file_names = ["agent-jail"]
    if sys.platform.startswith("win"):
        file_names.append("agent-jail.exe")

    candidate_paths = []
    for base_directory in (RELEASE_BINARY_PATH, DEBUG_BINARY_PATH):
        for file_name in file_names:
            candidate_paths.append(os.path.join(base_directory, file_name))
    return candidate_paths


def find_jail_binary():
    """실제로 존재하는 agent-jail 실행 파일 경로를 찾아서 돌려준다."""
    for candidate_path in build_binary_candidate_paths():
        if os.path.isfile(candidate_path) and os.access(candidate_path, os.X_OK):
            return candidate_path

    raise unittest.SkipTest(
        "agent-jail 실행 파일을 찾을 수 없다. "
        "cargo build --release 명령으로 먼저 빌드해 주세요."
    )


def parse_report_from_stdout(stdout_text):
    """표준 출력 글자에서 검사 결과 사전을 찾아서 돌려준다.

    사전을 찾지 못하면 None 을 돌려준다.
    """
    trimmed_lines = [line.strip() for line in stdout_text.splitlines() if line.strip()]

    # 마지막 줄이 검사 결과일 가능성이 높으므로 거꾸로 확인한다.
    candidate_texts = list(reversed(trimmed_lines))
    candidate_texts.append(stdout_text.strip())

    for candidate_text in candidate_texts:
        if not candidate_text:
            continue
        try:
            parsed_value = json.loads(candidate_text)
        except ValueError:
            continue
        if isinstance(parsed_value, dict):
            return parsed_value

    return None


def run_jail(args, timeout=15, working_directory=None):
    """agent-jail 실행 파일을 지정된 인자로 실행하고 결과를 사전 값으로 돌려준다.

    working_directory 를 주면 그 폴더를 작업 폴더로 정해서 실행한다.
    돌려주는 사전에는 다음 값이 들어 있다.

        returncode: 실행 파일이 종료하면서 남긴 숫자 코드
        stdout: 표준 출력 글자 전체
        stderr: 표준 에러 글자 전체
        report: 표준 출력에서 읽은 검사 결과 사전 (없으면 None)
    """
    binary_path = find_jail_binary()
    command = [binary_path] + list(args)

    completed = subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
        cwd=working_directory,
    )

    return {
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "report": parse_report_from_stdout(completed.stdout),
    }


def normalize_path_text(path_text):
    """경로 글자의 구분자를slash 문자 하나로 맞춰서 돌려준다."""
    return path_text.replace("\\", "/")


class AgentJailCommandTest(unittest.TestCase):
    """agent-jail 로 명령을 돌리고 남기는 보고서를 확인하는 검사 묶음이다."""

    def setUp(self):
        """각 검사마다 깨끗한 임시 작업 폴더를 하나씩 만들어 준다."""
        self.work_directory = tempfile.mkdtemp(prefix="agent-jail-work-")
        self.addCleanup(shutil.rmtree, self.work_directory, True)

    def write_text_file(self, relative_path, content):
        """작업 폴더 안에 파일을 만들고 내용을 채워 넣는다."""
        full_path = os.path.join(self.work_directory, relative_path)
        parent_directory = os.path.dirname(full_path)
        if parent_directory and not os.path.isdir(parent_directory):
            os.makedirs(parent_directory, exist_ok=True)

        with open(full_path, "w", encoding="utf-8") as output_file:
            output_file.write(content)

        return full_path

    def read_text_file(self, relative_path):
        """작업 폴더 안의 파일 내용을 글자로 읽어서 돌려준다."""
        full_path = os.path.join(self.work_directory, relative_path)
        with open(full_path, "r", encoding="utf-8") as input_file:
            return input_file.read()

    def run_command_in_work_directory(self, command_words, extra_arguments=None):
        """작업 폴더 안에서 agent-jail 로 명령을 실행하고 보고서를 확인한다."""
        arguments = list(extra_arguments or []) + ["--"] + list(command_words)
        result = run_jail(arguments, timeout=15, working_directory=self.work_directory)

        self.assertIsNotNone(
            result["report"],
            "검사 결과를 읽지 못했다. 표준 출력: " + result["stdout"],
        )
        return result

    def read_changed_file_lists(self, result):
        """검사 결과에서 변경 파일 목록 사전을 꺼내고 모양을 먼저 확인한다."""
        report = result["report"]
        self.assertIn("changed_files", report)
        changed_files = report["changed_files"]

        for list_name in ("created", "modified", "deleted"):
            self.assertIn(list_name, changed_files)
            self.assertIsInstance(changed_files[list_name], list)

        return changed_files

    def test_basic_command_execution(self):
        """기본 명령 하나를 실행하고 보고서의 기본 값들을 확인한다."""
        self.write_text_file("sample.txt", "처음 내용\n")

        result = self.run_command_in_work_directory(["echo", "hello_sandbox"])
        report = result["report"]

        self.assertEqual(report["exit_code"], 0)
        self.assertFalse(report["is_timed_out"])
        self.assertIn("hello_sandbox", report["stdout"])
        self.assertGreaterEqual(report["elapsed_ms"], 0)

        changed_files = self.read_changed_file_lists(result)
        self.assertEqual(changed_files["deleted"], [])
        self.assertEqual(changed_files["modified"], [])

    def test_snapshot_detects_file_changes(self):
        """만들고 고치고 지운 파일이snapshot 보고에 모두 보이는지 확인한다."""
        self.write_text_file("keep.txt", "처음 내용\n")
        self.write_text_file("old.txt", "지울 파일\n")

        shell_script = (
            "echo 새 내용 > new.txt; "
            "echo 고친 내용 > keep.txt; "
            "rm old.txt"
        )
        result = self.run_command_in_work_directory(["sh", "-c", shell_script])
        changed_files = self.read_changed_file_lists(result)

        self.assertIn("new.txt", changed_files["created"])
        self.assertIn("keep.txt", changed_files["modified"])
        self.assertIn("old.txt", changed_files["deleted"])
        self.assertIn("고친 내용", self.read_text_file("keep.txt"))

    def test_read_only_violation_detection(self):
        """읽기 전용 폴더 안의 파일을 고치면 위반으로 잡히는지 확인한다."""
        self.write_text_file(os.path.join("ro_dir", "secret.txt"), "지키기 대상\n")

        shell_script = "echo 잠깐 고침 > ro_dir/secret.txt"
        result = self.run_command_in_work_directory(
            ["sh", "-c", shell_script],
            extra_arguments=["--ro", "ro_dir"],
        )
        report = result["report"]

        self.assertIn("ro_violations", report)
        violations = report["ro_violations"]
        self.assertTrue(
            violations,
            "읽기 전용 위반이 보고되지 않았다. 표준 출력: " + result["stdout"],
        )

        expected_path = "ro_dir/secret.txt"
        normalized_violations = [
            normalize_path_text(str(one_violation)) for one_violation in violations
        ]
        self.assertTrue(
            any(expected_path in one_path for one_path in normalized_violations),
            "위반 목록에서 {} 을(를) 찾지 못했다. 위반 목록: {}".format(
                expected_path, violations
            ),
        )

    def test_timeout_kills_slow_command(self):
        """제한 시간보다 오래 걸리는 명령을 중간에 잘라 내는지 확인한다."""
        result = run_jail(
            ["--timeout", "500ms", "--", "sleep", "5"],
            timeout=15,
            working_directory=self.work_directory,
        )
        report = result["report"]
        self.assertIsNotNone(
            report, "검사 결과를 읽지 못했다. 표준 출력: " + result["stdout"]
        )

        self.assertTrue(report["is_timed_out"])
        self.assertLess(report["elapsed_ms"], 4000)

    def test_invalid_arguments_return_error(self):
        """명령 없이 실행하면 실패 종료 코도와 에러 글자를 남기는지 확인한다."""
        result = run_jail(
            ["--timeout", "1s"],
            timeout=15,
            working_directory=self.work_directory,
        )

        self.assertNotEqual(result["returncode"], 0)
        self.assertTrue(
            result["stderr"].strip(),
            "표준 에러 글자가 비어 있다. 표준 출력: " + result["stdout"],
        )

    def test_exit_code_propagation(self):
        """명령이 남긴 종료 코드가 보고서에 그대로 담기는지 확인한다."""
        result = self.run_command_in_work_directory(["sh", "-c", "exit 7"])
        report = result["report"]

        self.assertEqual(report["exit_code"], 7)
        self.assertFalse(report["is_timed_out"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
