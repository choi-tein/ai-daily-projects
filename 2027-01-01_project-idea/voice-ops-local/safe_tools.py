"""voice-ops-local 전용 안전 도구 모음입니다.

이 파일은 표준 라이브러리만 사용해 GPU, 디스크, 메모리 상태를
읽기 전용으로 조회하는 도구를 제공합니다.

설계 이유:
- 모든 도구는 ToolResult라는 한 가지 형태로 답을 주기 때문에,
  음성 운영 루프가 성공과 실패를 항상 같은 방식으로 다룰 수 있습니다.
- 실행 가능한 도구는 ALLOWED_TOOLS에 등록된 이름뿐이므로
  임의 명령어 실행 위험을 미리 막을 수 있습니다.
- 조회 실패는 예외로 바깥에 던지지 않고 실패 결과를 돌려주므로,
  음성 대화가 중간에 끊기지 않습니다.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# 단위 환산 상수를 이름으로 모아두면 계산식을 읽는 사람이 단위를 바로 알 수 있습니다.
BYTES_PER_GIB: float = 1024.0 ** 3
MIB_PER_GIB: float = 1024.0
KIB_PER_GIB: float = 1024.0 ** 2

# nvidia-smi는 옵션을 한 문자열이 아니라 인자 목록으로 받는 편이
#따옴표나 공백 문제로 안전하므로 리스트로 고정합니다.
GPU_QUERY_COMMAND: list[str] = [
    "nvidia-smi",
    "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
    "--format=csv,noheader,nounits",
]

MEMINFO_KEY_TOTAL: str = "MemTotal"
MEMINFO_KEY_AVAILABLE: str = "MemAvailable"


@dataclass
class ToolResult:
    """모든 도구가 공통으로 돌려주는 결과 그릇입니다.

    tool_name     : 어떤 도구인지 식별하는 이름
    is_success    : 호출이 성공했는지 여부
    summary_text  : 음성으로 읽어줄 핵심 요약 문장
    raw_output    : 원문 출력(디버깅이나 로그 확인용)
    """

    tool_name: str
    is_success: bool
    summary_text: str
    raw_output: str

    def format_speech_text(self) -> str:
        """음성 합성기가 바로 읽을 수 있게 앞말을 붙여 정리합니다."""
        prefix = "조회 완료" if self.is_success else "조회 실패"
        return f"{prefix}: {self.summary_text}"


def build_success_result(
    tool_name: str, summary_text: str, raw_output: str = ""
) -> ToolResult:
    """성공 결과를 만들어 주는 헬퍼입니다. 반복 코드를 줄이기 위해 따로 뺐습니다."""
    return ToolResult(
        tool_name=tool_name,
        is_success=True,
        summary_text=summary_text,
        raw_output=raw_output,
    )


def build_failure_result(
    tool_name: str, summary_text: str, raw_output: str = ""
) -> ToolResult:
    """실패 결과를 만들어 주는 헬퍼입니다. 실패 문장도 반드시 한국어로 남깁니다."""
    return ToolResult(
        tool_name=tool_name,
        is_success=False,
        summary_text=summary_text,
        raw_output=raw_output,
    )


def convert_bytes_to_gib(byte_count: int) -> float:
    """바이트 수를 GiB로 바꿔 소수점 둘째 자리까지 반올림합니다."""
    return round(byte_count / BYTES_PER_GIB, 2)


def convert_mib_to_gib(mib_count: float) -> float:
    """MiB 수를 GiB로 바꿔 소수점 둘째 자리까지 반올림합니다."""
    return round(mib_count / MIB_PER_GIB, 2)


def convert_kib_to_gib(kib_count: float) -> float:
    """KiB 수를 GiB로 바꿔 소수점 둘째 자리까지 반올림합니다."""
    return round(kib_count / KIB_PER_GIB, 2)


def convert_text_to_float(raw_text: str) -> float | None:
    """글자를 실수로 바꿉니다. N/A처럼 숫자가 아닌 값은 None을 돌려줍니다."""
    cleaned_text = raw_text.strip()
    try:
        return float(cleaned_text)
    except ValueError:
        return None


def read_kib_value_from_meminfo(meminfo_text: str, key_name: str) -> float | None:
    """meminfo 문서에서 원하는 항목의 KiB 값을 찾아 실수로 돌려줍니다."""
    for raw_line in meminfo_text.splitlines():
        if not raw_line.startswith(key_name):
            continue
        # 예: "MemTotal:  16314204 kB" -> 두 번째 칸이 숫자
        value_parts = raw_line.split()
        if len(value_parts) >= 2:
            value_number = convert_text_to_float(value_parts[1])
            if value_number is not None:
                return value_number
    return None


def parse_gpu_line_to_summary(gpu_line: str, gpu_index: int) -> str:
    """nvidia-smi가 준 한 줄을 사람이 읽기 좋은 한국어 문장으로 바꿉니다."""
    fields = [field.strip() for field in gpu_line.split(",")]
    if len(fields) < 5:
        # 열 개수가 예상과 다르면 계산하지 않고 원문을 그대로 알려 위험을 피합니다.
        return f"{gpu_index + 1}번 GPU: {gpu_line.strip() or '빈 줄'}"

    gpu_name, used_raw, total_raw, utilization_raw, temperature_raw = fields[:5]
    display_name = gpu_name if gpu_name else "이름 미확인"
    summary_parts = [f"{gpu_index + 1}번 GPU {display_name}"]

    used_mib = convert_text_to_float(used_raw)
    total_mib = convert_text_to_float(total_raw)
    if used_mib is None or total_mib is None:
        summary_parts.append(f"메모리 정보 없음({used_raw or 'N/A'})")
    else:
        memory_percent = (used_mib / total_mib * 100.0) if total_mib > 0 else 0.0
        used_gib = convert_mib_to_gib(used_mib)
        total_gib = convert_mib_to_gib(total_mib)
        summary_parts.append(
            f"메모리 {used_mib:.0f}/{total_mib:.0f}MiB"
            f"({used_gib}GiB/{total_gib}GiB, {memory_percent:.1f}% 사용)"
        )

    utilization_percent = convert_text_to_float(utilization_raw)
    if utilization_percent is None:
        summary_parts.append("사용률을 읽지 못함")
    else:
        summary_parts.append(f"사용률 {utilization_percent:.0f}%")

    temperature_celsius = convert_text_to_float(temperature_raw)
    if temperature_celsius is None:
        summary_parts.append("온도를 읽지 못함")
    else:
        summary_parts.append(f"온도 {temperature_celsius:.0f}도")

    return " - ".join(summary_parts)


def check_gpu_status(timeout_seconds: float = 5.0) -> ToolResult:
    """nvidia-smi를 실행해 연결된 GPU의 메모리와 사용률, 온도를 조회합니다.

    프로그램이 없거나 응답이 늦는 경우를 대비해
    shutil.which 확인과 예외 처리를 함께 섞어 두지 않습니다.
    """
    tool_name = "gpu_status"

    if shutil.which("nvidia-smi") is None:
        return build_failure_result(
            tool_name=tool_name,
            summary_text=(
                "nvidia-smi 프로그램을 찾을 수 없어서 GPU 상태를 읽지 못했습니다. "
                "드라이버가 설치되어 있지 않거나 실행 경로에 등록되지 않았을 수 있습니다."
            ),
        )

    try:
        completed_process = subprocess.run(
            GPU_QUERY_COMMAND,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError:
        # which에서는 찾렸지만 실행 직전에 사라진 경우를 대비한 이중 방어입니다.
        return build_failure_result(
            tool_name=tool_name,
            summary_text="nvidia-smi를 실행하려고 했지만 프로그램을 실제로 찾을 수 없었습니다.",
        )
    except subprocess.TimeoutExpired:
        return build_failure_result(
            tool_name=tool_name,
            summary_text=(
                f"GPU 상태 조회가 {timeout_seconds}초 안에 끝나지 않아 중단했습니다. "
                "드라이버가 응답하지 않거나 GPU가.sleep 중일 수 있습니다."
            ),
        )
    except OSError as error:
        return build_failure_result(
            tool_name=tool_name,
            summary_text=f"GPU 상태 조회 중 시스템 오류가 발생했습니다: {error}",
        )

    if completed_process.returncode != 0:
        error_text = completed_process.stderr.strip()
        return build_failure_result(
            tool_name=tool_name,
            summary_text=(
                f"nvidia-smi가 오류 코드 {completed_process.returncode}로 "
                "종료해서 GPU 상태를 읽지 못했습니다."
            ),
            raw_output=error_text,
        )

    gpu_lines = [line for line in completed_process.stdout.splitlines() if line.strip()]
    if not gpu_lines:
        return build_failure_result(
            tool_name=tool_name,
            summary_text="GPU가 발견되지 않았거나 nvidia-smi가 아무것도 출력하지 않았습니다.",
            raw_output=completed_process.stdout,
        )

    summary_lines = [
        parse_gpu_line_to_summary(gpu_line, gpu_index)
        for gpu_index, gpu_line in enumerate(gpu_lines)
    ]
    summary_text = "\n".join([f"GPU {len(gpu_lines)}개를 확인했습니다."] + summary_lines)

    return build_success_result(
        tool_name=tool_name,
        summary_text=summary_text,
        raw_output=completed_process.stdout,
    )


def check_disk_usage(target_path: str = "/") -> ToolResult:
    """지정한 경로의 디스크 전체 용량과 사용량, 남는 용량을 조회합니다."""
    tool_name = "disk_usage"

    try:
        disk_usage = shutil.disk_usage(target_path)
    except FileNotFoundError:
        return build_failure_result(
            tool_name=tool_name,
            summary_text=f"'{target_path}' 경로가 없어서 디스크 사용량을 읽지 못했습니다.",
        )
    except OSError as error:
        # PermissionError, NotADirectoryError 등은 모두 OSError 계열이라 한 곳에서 처리합니다.
        return build_failure_result(
            tool_name=tool_name,
            summary_text=f"'{target_path}' 경로의 디스크 사용량을 읽지 못했습니다: {error}",
        )

    total_gib = convert_bytes_to_gib(disk_usage.total)
    used_gib = convert_bytes_to_gib(disk_usage.used)
    free_gib = convert_bytes_to_gib(disk_usage.free)
    # 전체 용량이 0인 특수 파일_system이 있어 0으로 나누는 일을 미리 막습니다.
    used_percent = (disk_usage.used / disk_usage.total * 100.0) if disk_usage.total > 0 else 0.0

    summary_text = (
        f"{target_path} 경로의 디스크는 전체 {total_gib}GiB 중 "
        f"{used_gib}GiB를 사용하고 {free_gib}GiB가 남아 있으며, "
        f"사용 비율은 {used_percent:.1f}% 입니다."
    )
    raw_output = (
        f"path={target_path}\n"
        f"total_bytes={disk_usage.total}\n"
        f"used_bytes={disk_usage.used}\n"
        f"free_bytes={disk_usage.free}"
    )

    return build_success_result(
        tool_name=tool_name,
        summary_text=summary_text,
        raw_output=raw_output,
    )


def check_memory_status(meminfo_path: str = "/proc/meminfo") -> ToolResult:
    """meminfo 파일을 읽어 전체 메모리와 사용 가능 메모리, 사용 비율을 계산합니다."""
    tool_name = "memory_status"

    try:
        meminfo_text = Path(meminfo_path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return build_failure_result(
            tool_name=tool_name,
            summary_text=(
                f"'{meminfo_path}' 파일을 찾을 수 없습니다. "
                "이 도구는 리눅스의 /proc/meminfo에 의존합니다."
            ),
        )
    except PermissionError:
        return build_failure_result(
            tool_name=tool_name,
            summary_text=f"'{meminfo_path}' 파일을 읽을 권한이 없습니다.",
        )
    except OSError as error:
        return build_failure_result(
            tool_name=tool_name,
            summary_text=f"'{meminfo_path}' 파일을 읽는 중 오류가 발생했습니다: {error}",
        )

    total_kib = read_kib_value_from_meminfo(meminfo_text, MEMINFO_KEY_TOTAL)
    available_kib = read_kib_value_from_meminfo(meminfo_text, MEMINFO_KEY_AVAILABLE)

    if total_kib is None:
        return build_failure_result(
            tool_name=tool_name,
            summary_text=f"{meminfo_path}에서 {MEMINFO_KEY_TOTAL} 값을 찾지 못했습니다.",
        )
    if available_kib is None:
        # MemFree로 대신 계산하면 캐시까지 사용 불가로 착각할 수 있어
        # 처음 쓰는 사용자에게는 실패를 정직하게 알리는 편이 낫습니다.
        return build_failure_result(
            tool_name=tool_name,
            summary_text=f"{meminfo_path}에서 {MEMINFO_KEY_AVAILABLE} 값을 찾지 못했습니다.",
        )

    total_gib = convert_kib_to_gib(total_kib)
    available_gib = convert_kib_to_gib(available_kib)
    used_gib = convert_kib_to_gib(total_kib - available_kib)
    used_percent = (total_kib - available_kib) / total_kib * 100.0 if total_kib > 0 else 0.0

    summary_text = (
        f"메모리는 전체 {total_gib}GiB 중 "
        f"{used_gib}GiB를 사용하고 {available_gib}GiB가 남아 있으며, "
        f"사용 비율은 {used_percent:.1f}% 입니다."
    )
    raw_output = (
        f"path={meminfo_path}\n"
        f"MemTotal_kib={total_kib}\n"
        f"MemAvailable_kib={available_kib}"
    )

    return build_success_result(
        tool_name=tool_name,
        summary_text=summary_text,
        raw_output=raw_output,
    )


def run_gpu_status_tool(timeout_seconds: float) -> ToolResult:
    """ALLOWED_TOOLS가 요구하는 통일된 형태에 맞춰 GPU 조회를 감쌉니다."""
    return check_gpu_status(timeout_seconds)


def run_disk_usage_tool(timeout_seconds: float) -> ToolResult:
    """디스크 조회는 즉시 끝나므로 시간 인자는 인터페이스 통일용으로만 받습니다."""
    del timeout_seconds  # 의도를 rõ히 위해 사용하지 않는 인자를 명시적으로 표시합니다.
    return check_disk_usage()


def run_memory_status_tool(timeout_seconds: float) -> ToolResult:
    """메모리 조회는 파일 읽기 한 번이라 시간 인자는 인터페이스 통일용으로만 받습니다."""
    del timeout_seconds
    return check_memory_status()


ALLOWED_TOOLS: dict[str, Callable[[float], ToolResult]] = {
    "gpu_status": run_gpu_status_tool,
    "disk_usage": run_disk_usage_tool,
    "memory_status": run_memory_status_tool,
}

TOOL_DESCRIPTIONS: dict[str, str] = {
    "gpu_status": "GPU 이름과 메모리 사용량, 사용률, 온도를 조회합니다.",
    "disk_usage": "지정한 경로의 디스크 전체 용량과 남은 용량을 조회합니다.",
    "memory_status": "시스템 메모리 전체 용량과 사용 가능 용량을 조회합니다.",
}


def execute_allowed_tool(tool_name: str, timeout_seconds: float = 5.0) -> ToolResult:
    """허용 목록에 등록된 도구만 실행하고 결과를 돌려줍니다.

    목록에 없는 이름이 들어오면 예외 대신 실패 결과를 반환해서
    음성 대화 흐름이 끊기는 일을 막습니다.
    """
    normalized_name = tool_name.strip().lower()
    tool_function = ALLOWED_TOOLS.get(normalized_name)

    if tool_function is None:
        available_names = ", ".join(sorted(ALLOWED_TOOLS))
        return build_failure_result(
            tool_name=normalized_name or tool_name,
            summary_text=(
                f"'{tool_name}'은(는) 실행을 허용하지 않는 도구입니다. "
                f"사용 가능한 도구: {available_names}"
            ),
        )

    try:
        return tool_function(timeout_seconds)
    except Exception as error:  # noqa: BLE001 - 음성 루프 전체를 보호하기 위한 마지막 방어선입니다.
        return build_failure_result(
            tool_name=normalized_name,
            summary_text=f"'{normalized_name}' 도구 실행 중 예상하지 못한 오류가 발생했습니다: {error}",
        )


def format_tool_list_text() -> str:
    """허용된 도구 이름과 설명을 한 번에 읽을 수 있는 문장으로 정리합니다."""
    guide_lines = ["실행 가능한 도구 목록입니다."]
    for allowed_tool_name, tool_description in TOOL_DESCRIPTIONS.items():
        guide_lines.append(f"- {allowed_tool_name}: {tool_description}")
    return "\n".join(guide_lines)


def main() -> None:
    """명령행에서 바로 확인해보는용도용 간이 데모입니다."""
    print(format_tool_list_text())
    print("-" * 40)

    for demo_tool_name in ("gpu_status", "disk_usage", "memory_status"):
        demo_result = execute_allowed_tool(demo_tool_name)
        print(f"[{demo_result.tool_name}] 성공 여부: {demo_result.is_success}")
        print(demo_result.format_speech_text())
        print("-" * 40)

    blocked_result = execute_allowed_tool("delete_everything")
    print(blocked_result.format_speech_text())


if __name__ == "__main__":
    main()
