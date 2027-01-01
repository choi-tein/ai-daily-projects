"""voice-ops-local의 음성 파일 생성과 실행 로그 저장 역할을 담당하는 모듈.

외부에 설치된 espeak 계열 TTS 프로그램을 먼저 찾아보고,
프로그램이 없거나 실패하면 표준 라이브러리(wave/math/struct)만으로
알림용 사인파 WAV 파일을 직접 만들어 음성을 대체한다.
(여기서는 '소리'라는 개념만 표현하고 모든 설명은 한국어로 적는다.)

별도 패키지를 쓰지 않는 이유는, 설치하기 어려운 사용자 환경에서도
스크립트 하나만 copied하여 그대로 실행할 수 있게 하려는 목적 때문이다.
"""

import math
import shutil
import struct
import subprocess
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

__all__ = [
    "TtsResult",
    "synthesize_speech_to_wav",
    "generate_notification_tone_wav",
    "append_markdown_log",
]

# ---------------------------------------------------------------------------
# 기본 설정 값
# ---------------------------------------------------------------------------

DEFAULT_SAMPLE_RATE_HZ: int = 16000  # 말소리 인식/재생에 무난한 표본 주파수
MIN_TONE_SECONDS: float = 0.35  # 알림음이 너무 짧아지지 않게 하는 하한
MAX_TONE_SECONDS: float = 1.2  # 알림음이 너무 길어지지 않게 하는 상한
SECONDS_PER_CHARACTER: float = 0.012  # 글자 한 자당 늘리는 시간(완전히 비례하지 않게 조금만)
BUILTIN_TONE_BACKEND_NAME: str = "builtin-wav-tone"  # 대체 알림음을 뜻하는 백엔드 이름
EXTERNAL_TTS_BACKEND_NAMES: tuple[str, ...] = ("espeak-ng", "espeak")  # 우선순위 순서
EXTERNAL_TTS_TIMEOUT_SECONDS: float = 20.0  # 외부 프로그램이 멈출 때를 대비한 제한 시간

# 알림음에 쓸 주파수 두 개(위쪽 음 -> 아래쪽 음 순으로 이어 재생한다).
TONE_FREQUENCIES_HZ: tuple[float, float] = (659.25, 880.0)
TONE_PEAK_AMPLITUDE: int = 12000  # 16비트 PCM 범위 안에서 여유를 둔 진폭
FADE_IN_RATIO: float = 0.15  # 음의 앞부분을 서서히 켜는 비율(찌릿한 소리를 막기 위함)
FADE_OUT_RATIO: float = 0.35  # 음의 뒷부분을 서서히 줄이는 비율
PCM16_MIN_VALUE: int = -32768
PCM16_MAX_VALUE: int = 32767


# ---------------------------------------------------------------------------
# 결과 자료 구조
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TtsResult:
    """음성 파일 생성 결과를 담는 얇은 자료 구조.

    호출하는 쪽이 '파일이 어디 있는지', '어떤 백엔드로 만들었는지',
    '정말 음성인지 아니면 대체 알림음인지'를 한 번에 알 수 있어야
    사용자에게 đúng한 문장을 보여줄 수 있기 때문에 이 세 필드만 रख는다.
    """

    output_path: Path
    backend_name: str
    is_fallback_tone: bool

    def describe(self) -> str:
        """사용자에게 보여줄 한 줄 설명을 만든다.

        대체 알림음인지 여부를 문장으로 알려 주어야 사용자가
        '목소리가 아니다'라는 점을 오해하지 않기 때문에 만든다.
        """
        kind_label = "대체 알림음" if self.is_fallback_tone else "음성 синтез"
        return f"{self.output_path} ({self.backend_name}, {kind_label})"


# ---------------------------------------------------------------------------
# 외부 TTS 백엔드 관련 함수
# ---------------------------------------------------------------------------


def find_installed_tts_backends() -> list[str]:
    """PATH에서 찾을 수 있는 외부 TTS 프로그램 이름을 우선순위 순으로 돌려준다.

    shutil.which로 실제 실행 경로를 확인해야
    '설치된 것처럼 보이지만 없는 명령'으로 인한 오류를 미리 막을 수 있다.
    """
    installed_names: list[str] = []
    for backend_name in EXTERNAL_TTS_BACKEND_NAMES:
        if shutil.which(backend_name) is not None:
            installed_names.append(backend_name)
    return installed_names


def build_espeak_command(backend_name: str, text: str, output_wav_path: Path) -> list[str]:
    """espeak 계열 프로그램에 전달할 명령 인자 목록을 조립한다.

    인자를 문자열이 아닌 목록으로 만들어야
    문장에 공백이나 특수 문자가 있어도 안전하게 전달할 수 있다.
    """
    return [
        backend_name,
        "-v",
        "ko",
        "-w",
        str(output_wav_path),
        text,
    ]


def delete_output_file_if_empty(output_wav_path: Path) -> None:
    """용량이 0바이트인 중간 산출물을 남기지 않고 삭제한다.

    빈 파일이 남아 있으면 '성공한 것처럼' 오해할 수 있으므로 정리한다.
    """
    try:
        if output_wav_path.is_file() and output_wav_path.stat().st_size == 0:
            output_wav_path.unlink()
    except OSError:
        # 삭제가 실패해도 전체 흐름을 중단시키지 않는다.
        pass


def run_external_tts_backend(
    backend_name: str,
    text: str,
    output_wav_path: Path,
    timeout_seconds: float = EXTERNAL_TTS_TIMEOUT_SECONDS,
) -> bool:
    """외부 TTS 프로그램을 실행하고 실제 음성 파일이 생겼는지로 성공 여부를 판정한다.

    반환 코드만 보면 빈 파일이 남는 상황을 놓칠 수 있으므로
    '파일 존재 + 용량 0보다 큼'까지 함께 확인한다.
    """
    command = build_espeak_command(backend_name, text, output_wav_path)
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        # 프로그램이 없는 경우, 권한 문제, 시간 초과 등은 모두 '실패'로 취급한다.
        return False

    if completed.returncode != 0:
        delete_output_file_if_empty(output_wav_path)
        return False

    if output_wav_path.is_file() and output_wav_path.stat().st_size > 0:
        return True

    delete_output_file_if_empty(output_wav_path)
    return False


# ---------------------------------------------------------------------------
# 대체 알림음(내장 톤) 생성 함수
# ---------------------------------------------------------------------------


def clamp_tone_duration_seconds(text_length: int) -> float:
    """글자 길이에 맞춰 알림음 길이를 정하되 최소/최대 범위로 제한한다.

    글자가 아무리 길어도 알림음이 지나치게 길어지면
    사용자가 기다리기 어려워지므로 범위를 명확히 잘라 낸다.
    """
    raw_seconds = MIN_TONE_SECONDS + max(0, text_length) * SECONDS_PER_CHARACTER
    clamped_seconds = min(MAX_TONE_SECONDS, max(MIN_TONE_SECONDS, raw_seconds))
    return round(clamped_seconds, 3)


def calculate_fade_multiplier(position_ratio: float) -> float:
    """한 음의 진행률(0.0~1.0)에 맞춰 볼륨 배율을 돌려준다.

    시작과 끝을 서서히 켜고 끄지 않으면
    사인파가 0이 아닌 지점에서 잘려 '딸그럼' 소리가 나기 때문이다.
    """
    if position_ratio < FADE_IN_RATIO:
        return position_ratio / FADE_IN_RATIO
    if position_ratio > 1.0 - FADE_OUT_RATIO:
        return (1.0 - position_ratio) / FADE_OUT_RATIO
    return 1.0


def build_tone_sample_values(sample_rate_hz: int, duration_seconds: float) -> list[int]:
    """두 개의 부드러운 사인파를 이어 붙인 16비트 정수 표본 목록을 만든다.

    표본을 목록으로 만들어 두면
    파일 쓰기 부분(wave 모듈)과 값 계산 부분(math 모듈)이 분리되어 이해하기 쉬워진다.
    """
    tone_count = len(TONE_FREQUENCIES_HZ)
    seconds_per_tone = duration_seconds / tone_count
    frames_per_tone = max(1, int(round(seconds_per_tone * sample_rate_hz)))
    last_frame_index = max(1, frames_per_tone - 1)

    sample_values: list[int] = []
    for frequency_hz in TONE_FREQUENCIES_HZ:
        for frame_index in range(frames_per_tone):
            position_ratio = frame_index / last_frame_index
            fade_multiplier = calculate_fade_multiplier(position_ratio)
            radians_per_frame = 2.0 * math.pi * frequency_hz * frame_index / sample_rate_hz
            raw_value = math.sin(radians_per_frame) * TONE_PEAK_AMPLITUDE * fade_multiplier
            clipped_value = int(
                max(PCM16_MIN_VALUE, min(PCM16_MAX_VALUE, round(raw_value)))
            )
            sample_values.append(clipped_value)
    return sample_values


def write_pcm16_mono_wav(
    output_wav_path: Path,
    sample_rate_hz: int,
    sample_values: list[int],
) -> Path:
    """표본 값 목록을 16비트 모노 PCM WAV 파일로 저장한다.

    저장 전에 부모 폴더를 만들어 두지 않으면
    경로가 깊은 위치에서 쓰기 단계가 실패하기 때문이다.
    """
    output_wav_path.parent.mkdir(parents=True, exist_ok=True)

    # 표본 하나당 2바이트(16비트)이므로 bytearray를 만들고 struct로 채운다.
    frame_buffer = bytearray(len(sample_values) * 2)
    for index, sample_value in enumerate(sample_values):
        struct.pack_into("<h", frame_buffer, index * 2, sample_value)

    with wave.open(str(output_wav_path), "wb") as wav_file:
        wav_file.setnchannels(1)  # 모노: 재생 대상이 단순 알림음이기 때문이다.
        wav_file.setsampwidth(2)  # 16비트 = 2바이트
        wav_file.setframerate(sample_rate_hz)
        wav_file.writeframes(bytes(frame_buffer))
    return output_wav_path


def generate_notification_tone_wav(
    output_wav_path: Path,
    text_length: int,
    sample_rate_hz: int = DEFAULT_SAMPLE_RATE_HZ,
) -> Path:
    """외부 TTS를 쓸 수 없을 때를 대비한 알림용 WAV 파일을 직접 만든다.

    표준 라이브러리만으로 '주의를 끄는 소리'를 guarantee하기 위해
    두 개의 사인파를 이어 붙이고, 길이는 글자 수에 따라 아주 조금만 늘린다.
    """
    safe_sample_rate_hz = max(8000, int(sample_rate_hz))
    duration_seconds = clamp_tone_duration_seconds(text_length)
    sample_values = build_tone_sample_values(safe_sample_rate_hz, duration_seconds)
    return write_pcm16_mono_wav(
        output_wav_path=output_wav_path,
        sample_rate_hz=safe_sample_rate_hz,
        sample_values=sample_values,
    )


# ---------------------------------------------------------------------------
# 음성 생성 진입 함수
# ---------------------------------------------------------------------------


def synthesize_speech_to_wav(
    text: str,
    output_wav_path: Path,
    sample_rate_hz: int = DEFAULT_SAMPLE_RATE_HZ,
) -> TtsResult:
    """주어진 문장을 WAV 파일로 만들고 어떤 백엔드를 썼는지 결과로 알려준다.

    처리 순서는 '외부 백엔드 시도 -> 실패 시 내장 알림음'이다.
    이렇게 하면 사용자 환경에 따라 음성 품질이 자동으로 보완되도록 한다.
    """
    output_wav_path.parent.mkdir(parents=True, exist_ok=True)
    spoken_text = text.strip()

    if spoken_text:
        for backend_name in find_installed_tts_backends():
            if run_external_tts_backend(backend_name, spoken_text, output_wav_path):
                return TtsResult(
                    output_path=output_wav_path,
                    backend_name=backend_name,
                    is_fallback_tone=False,
                )

    # 외부 백엔드가 없거나 모두 실패했으므로 내장 알림음으로 대체한다.
    generate_notification_tone_wav(
        output_wav_path,
        text_length=len(text),
        sample_rate_hz=sample_rate_hz,
    )
    return TtsResult(
        output_path=output_wav_path,
        backend_name=BUILTIN_TONE_BACKEND_NAME,
        is_fallback_tone=True,
    )


# ---------------------------------------------------------------------------
# 마크다운 로그 저장 함수
# ---------------------------------------------------------------------------


def format_timestamp(moment: datetime) -> str:
    """로그에 붙일 시각 문자열을 일관된 형식으로 만들어 돌려준다."""
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def format_bool_flag(flag_value: bool) -> str:
    """불린 값을 마크다운에서 읽기 쉬운 한국어 표기로 바꿔 준다."""
    return "예" if flag_value else "아니오"


def collapse_to_single_line(text: str, fallback_text: str = "없음") -> str:
    """마크다운 목록 한 줄에 넣을 수 있도록 개행과 연속 공백을 정리한다.

    사용자가 입력한 문장에는 개행이 섞여 있을 수 있고,
    그대로 쓰면 목록 구조가 깨지기 때문에 한 줄로 합쳐 둔다.
    """
    collapsed_text = " ".join(text.split())
    return collapsed_text if collapsed_text else fallback_text


def write_markdown_header_if_missing(log_file_path: Path) -> bool:
    """로그 파일이 없으면 한국어 머리말을 쓰고 True를 돌려준다.

    파일이 이미 존재하는 경우 머리말을 다시 쓰면
    기존 기록이 지워지므로 존재 여부를 먼저 확인한다.
    """
    if log_file_path.exists():
        return False

    header_lines = [
        "# voice-ops-local 실행 로그",
        "",
        "이 파일은 voice-ops-local가 실행될 때마다 기록을 아래로 추가한다.",
        "",
    ]
    with log_file_path.open("w", encoding="utf-8", newline="\n") as log_file:
        log_file.write("\n".join(header_lines))
    return True


def append_markdown_log(
    log_file_path: Path,
    user_text: str,
    tool_name: str | None,
    tool_summary: str,
    answer_text: str,
    wav_path: Path,
    used_llm: bool,
) -> Path:
    """한 번의 실행 기록을 마크다운 로그 파일 끝에 덧붙이고 경로를 돌려준다.

    실행 기록을 남기는 이유는
    '어떤 요청이 들어왔고 어떤 도구를 썼으며 최종 답이 무엇이었는지'를
    나중에 다시 확인할 수 있기 때문이다.
    """
    log_file_path.parent.mkdir(parents=True, exist_ok=True)
    write_markdown_header_if_missing(log_file_path)

    timestamp_text = format_timestamp(datetime.now())
    display_tool_name = "없음" if tool_name is None else collapse_to_single_line(tool_name)
    log_lines = [
        f"## {timestamp_text}",
        "",
        f"- 사용자 요청: {collapse_to_single_line(user_text)}",
        f"- 선택한 도구: {display_tool_name}",
        f"- 도구 결과 요약: {collapse_to_single_line(tool_summary)}",
        f"- 어시스턴트 응답: {collapse_to_single_line(answer_text)}",
        f"- 음성 파일: {wav_path}",
        f"- 로컬 LLM 사용 여부: {format_bool_flag(used_llm)}",
        "",
    ]

    with log_file_path.open("a", encoding="utf-8", newline="\n") as log_file:
        log_file.write("\n".join(log_lines))
    return log_file_path
