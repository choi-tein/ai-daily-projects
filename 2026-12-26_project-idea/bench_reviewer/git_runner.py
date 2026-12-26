"""벤치마크 리뷰어에서 git 명령을 실행하기 위한 헬퍼 모듈.

이 모듈은 다음 세 가지 일을 제공합니다.

1. ``resolve_commit_hash``
   git 참조(git_ref)에 해당하는 커밋 해시를 찾아 문자열로 돌려줍니다.

2. ``get_git_diff``
   두 커밋 사이의 변경 사항(diff)을 문자열로 돌려줍니다.
   너무 긴 diff는 일부만 잘라서 돌려줍니다.

3. ``run_benchmark_in_worktree``
   특정 커밋을 임시 작업 디렉터리(git worktree)로 꺼낸 뒤,
   벤치마크 명령을 정해진 횟수만큼 반복 실행하고 걸린 시간을 모읍니다.

작성 원칙
- 함수 하나에는 한 가지 일만 시키려고 노력했습니다.
- 에러가 나면 "무엇이" "왜" 실패했는지 한국어 메시지에 담아 예외를 던집니다.
- 임시로 만든 디렉터리는 ``try/finally`` 를 사용해 항상 정리합니다.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from bench_reviewer.config import (
    DEFAULT_COMMAND_TIMEOUT_SECONDS,
    DEFAULT_MAX_DIFF_CHARS,
)

#: 로그를 보여줄 때 최대 몇 글자까지만 잘라서 보여줄지 정하는 값입니다.
MAX_OUTPUT_SNIPPET_CHARS = 500

#: 잘라낸 diff 끝에 붙여 주는 안내 문구입니다.
DIFF_TRUNCATION_SUFFIX = "\n... (diff 일부 생략)"


def _make_output_snippet(text: str | None, max_chars: int = MAX_OUTPUT_SNIPPET_CHARS) -> str:
    """명령어 출력문에서 앞부분만 골라 읽기 쉬운 형태로 만듭니다.

    stdout/stderr が 길면 원인 파악이 어려우므로,
    앞 ``max_chars`` 글자만 보고자 할 때 사용합니다.

    Args:
        text: 명령어가 출력한 문자열입니다. ``None`` 일 수도 있습니다.
        max_chars: 보여줄 최대 글자 수입니다.

    Returns:
        공백만 있는 문자열이면 ``"(출력 없음)"`` 을 돌려줍니다.
        ``max_chars`` 를 넘으면 마지막에 ``"... (이하 생략)"`` 을 붙여 돌려줍니다.
    """
    normalized = (text or "").strip()
    if not normalized:
        return "(출력 없음)"

    if len(normalized) <= max_chars:
        return normalized

    return normalized[:max_chars] + "... (이하 생략)"


def resolve_commit_hash(repo_path: Path, git_ref: str) -> str:
    """git 참조에 대응하는 커밋 해시를 찾아 반환합니다.

    예를 들어 ``git_ref`` 가 ``"main"`` 또는 ``"abc123"`` 이면,
    ``git rev-parse`` 명령으로 완전히展开된 커밋 해시(40자리 문자열)를 얻습니다.

    Args:
        repo_path: 대상 git 저장소 경로입니다.
        git_ref: 해시를 알고 싶은 참조 이름입니다. (브랜치명, 태그명, 짧은 해시 등)

    Returns:
        공백을 제거한 커밋 해시 문자열입니다.

    Raises:
        RuntimeError: git 명령이 실패한 경우, 원인 설명이 담긴 메시지를 던집니다.
    """
    command = ["git", "-C", str(repo_path), "rev-parse", git_ref]
    completed = subprocess.run(command, capture_output=True, text=True)

    if completed.returncode != 0:
        error_message = (
            "커밋 해시를 찾지 못했습니다.\n"
            f"- git_ref: {git_ref}\n"
            f"- 저장소 경로: {repo_path}\n"
            f"- git 오류 메시지: {_make_output_snippet(completed.stderr)}"
        )
        raise RuntimeError(error_message)

    return completed.stdout.strip()


def get_git_diff(
    repo_path: Path,
    base_ref: str,
    target_ref: str,
    max_chars: int = DEFAULT_MAX_DIFF_CHARS,
) -> str:
    """두 커밋 사이의 차이(diff)를 문자열로 돌려줍니다.

    ``base_ref`` 에서 ``target_ref`` 로 가는 방향의 diff 를 얻습니다.
   也就是 ``git diff base_ref target_ref`` 의 실행 결과입니다.

    diff 가 ``max_chars`` 글자를 넘으면 뒤쪽을 잘라내고,
    잘렸다는 안내 문구를 마지막에 붙여 돌려줍니다.

    Args:
        repo_path: 대상 git 저장소 경로입니다.
        base_ref: 비교의 출발점이 되는 참조입니다. (예: ``"HEAD~1"``)
        target_ref: 비교의 도착점이 되는 참조입니다. (예: ``"HEAD"``)
        max_chars: 돌려줄 diff 의 최대 글자 수입니다.

    Returns:
        diff 전문, 또는 길어서 잘라낸 diff 문자열입니다.

    Raises:
        RuntimeError: git 명령이 실패한 경우, 원인 설명이 담긴 메시지를 던집니다.
    """
    command = ["git", "-C", str(repo_path), "diff", base_ref, target_ref]
    completed = subprocess.run(command, capture_output=True, text=True)

    if completed.returncode != 0:
        error_message = (
            "git diff 명령을 실행하지 못했습니다.\n"
            f"- 비교 시작 참조(base_ref): {base_ref}\n"
            f"- 비교 대상 참조(target_ref): {target_ref}\n"
            f"- 저장소 경로: {repo_path}\n"
            f"- git 오류 메시지: {_make_output_snippet(completed.stderr)}"
        )
        raise RuntimeError(error_message)

    diff_text = completed.stdout

    if len(diff_text) > max_chars:
        diff_text = diff_text[:max_chars] + DIFF_TRUNCATION_SUFFIX

    return diff_text


def _add_detached_worktree(repo_path: Path, git_ref: str, worktree_path: Path) -> None:
    """임시 디렉터리에 특정 커밋의 작업 디렉터리를 만듭니다.

    ``--detach`` 옵션을 쓰는 이유는 브랜치를 만들지 않고
    "그 커밋 그대로"의 코드만 꺼내 쓰기 위해서입니다.

    Args:
        repo_path: 원래 git 저장소 경로입니다.
        git_ref: 꺼내올 커밋을 가리키는 참조입니다.
        worktree_path: 새로 만들 임시 디렉터리 경로입니다.

    Raises:
        RuntimeError: ``git worktree add`` 가 실패한 경우 던집니다.
    """
    command = [
        "git",
        "-C",
        str(repo_path),
        "worktree",
        "add",
        "--detach",
        str(worktree_path),
        git_ref,
    ]
    completed = subprocess.run(command, capture_output=True, text=True)

    if completed.returncode != 0:
        error_message = (
            "임시 작업 디렉터리를 만들지 못했습니다.\n"
            f"- git_ref: {git_ref}\n"
            f"- 임시 디렉터리: {worktree_path}\n"
            f"- git 오류 메시지: {_make_output_snippet(completed.stderr)}"
        )
        raise RuntimeError(error_message)


def _run_single_benchmark(
    worktree_path: Path,
    benchmark_command: str,
    timeout_seconds: float,
) -> float:
    """벤치마크 명령을 한 번 실행하고 걸린 시간을 돌려줍니다.

    Args:
        worktree_path: 명령을 실행할 디렉터리입니다.
        benchmark_command: 셸에서 실행할 벤치마크 명령 문자열입니다.
        timeout_seconds: 이 시간(초)을 넘기면 실패로 처리합니다.

    Returns:
        명령 실행에 걸린 시간(초)을 부동소수점으로 돌려줍니다.

    Raises:
        RuntimeError: 시간이 초과했거나 명령이 실패한 경우 던집니다.
    """
    start = time.perf_counter()

    try:
        completed = subprocess.run(
            benchmark_command,
            shell=True,
            cwd=str(worktree_path),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as timeout_error:
        error_message = (
            "벤치마크 명령이 제한 시간 안에 끝나지 않았습니다.\n"
            f"- 명령어: {benchmark_command}\n"
            f"- 작업 디렉터리: {worktree_path}\n"
            f"- 제한 시간(초): {timeout_seconds}\n"
            f"- stderr: {_make_output_snippet(str(timeout_error.stderr or ''))}"
        )
        raise RuntimeError(error_message) from timeout_error

    if completed.returncode != 0:
        error_message = (
            "벤치마크 명령이 실패했습니다.\n"
            f"- 명령어: {benchmark_command}\n"
            f"- 작업 디렉터리: {worktree_path}\n"
            f"- 종료 코드: {completed.returncode}\n"
            f"- stdout: {_make_output_snippet(completed.stdout)}\n"
            f"- stderr: {_make_output_snippet(completed.stderr)}"
        )
        raise RuntimeError(error_message)

    return time.perf_counter() - start


def _remove_worktree(repo_path: Path, worktree_path: Path) -> None:
    """만든 임시 작업 디렉터리를 정리합니다.

    정리는 실패할 수 있는 일이므로(파일 잠금, 권한 문제 등)
    예외를 던지지 않고 조용히 넘어갑니다.
    그래야 원래 문제의 에러가 이 정리 코지에 가려지지 않습니다.

    Args:
        repo_path: 원래 git 저장소 경로입니다.
        worktree_path: 지울 임시 디렉터리 경로입니다.
    """
    remove_command = [
        "git",
        "-C",
        str(repo_path),
        "worktree",
        "remove",
        "--force",
        str(worktree_path),
    ]
    subprocess.run(remove_command, capture_output=True, text=True)

    shutil.rmtree(worktree_path, ignore_errors=True)


def run_benchmark_in_worktree(
    repo_path: Path,
    git_ref: str,
    benchmark_command: str,
    repeat_count: int,
    timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> list[float]:
    """특정 커밋을 임시 디렉터리로 꺼내 벤치마크를 반복 실행합니다.

    동작 순서
    1. ``repeat_count`` 가 1 이상인지 확인합니다.
    2. ``tempfile.mkdtemp`` 으로 임시 디렉터리를 만듭니다.
    3. ``git worktree add --detach`` 로 해당 커밋의 코드를 임시 디렉터리에 꺼냅니다.
    4. 벤치마크 명령을 ``repeat_count`` 번 실행하며 걸린 시간을 모읍니다.
    5. ``finally`` 절에서 git worktree 와 임시 디렉터리를 정리합니다.

    Args:
        repo_path: 원본 git 저장소 경로입니다.
        git_ref: 벤치마크할 커밋을 가리키는 참조입니다.
        benchmark_command: 셸에서 실행할 벤치마크 명령 문자열입니다.
        repeat_count: 벤치마크를 반복할 횟수입니다. 1 이상이어야 합니다.
        timeout_seconds: 한 번의 벤치마크가 허용되는 최대 시간(초)입니다.

    Returns:
        실행 순서대로 측정한 소요 시간(초) 목록입니다. 길이는 ``repeat_count`` 입니다.

    Raises:
        ValueError: ``repeat_count`` 가 1 미만이면 던집니다.
        RuntimeError: worktree 생성, 벤치마크 실행 중 문제가 생기면 던집니다.
    """
    if repeat_count < 1:
        raise ValueError(
            "벤치마크 반복 횟수는 1 이상이어야 합니다. "
            f"(입력값: {repeat_count})"
        )

    worktree_path = Path(tempfile.mkdtemp(prefix="bench_reviewer_"))
    elapsed_times: list[float] = []

    try:
        _add_detached_worktree(repo_path, git_ref, worktree_path)

        for _ in range(repeat_count):
            elapsed_seconds = _run_single_benchmark(
                worktree_path,
                benchmark_command,
                timeout_seconds,
            )
            elapsed_times.append(elapsed_seconds)

        return elapsed_times
    finally:
        _remove_worktree(repo_path, worktree_path)
