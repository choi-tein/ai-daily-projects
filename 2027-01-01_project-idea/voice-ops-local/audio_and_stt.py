"""마이크 녹음과 음성 인식(STT)을 담당하는 모듈.

표준 라이브러리만으로도 이 파일을 가져올 수 있도록, 무거운 외부 라이브러리인
faster-whisper 는 필요할 때만 늦게 불러온다. 이렇게 하면 라이브러리가 설치된
환경이 아니더라도 다른 코드를 정상적으로 import 할 수 있고, 에러 원인도 쉽게
찾을 수 있다.
"""

from __future__ import annotations

import importlib
import importlib.util
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ARECORD_COMMAND_NAME: Final[str] = 'arecord'
FASTER_WHISPER_PACKAGE_NAME: Final[str] = 'faster_whisper'
FASTER_WHISPER_BACKEND_NAME: Final[str] = 'faster-whisper'
MOCK_BACKEND_NAME: Final[str] = 'mock'
STOP_WAIT_TIMEOUT_SECONDS: Final[float] = 3.0


@dataclass
class TranscriptionResult:
    """음성 인식 결과를 담는 자료 구조.

    is_mock 필드를 두는 이유는, 실제 음성 인식 결과인지 임시로 만든 값인지
    호출하는 코드가 구분해야 처리 방식을 달리할 수 있기 때문이다.
    backend_name 은 어떤 도구로 결과를 만들었는지 기록해 디버깅에 쓴다.
    """

    text: str
    is_mock: bool
    backend_name: str


def is_faster_whisper_available() -> bool:
    """faster-whisper 가 지금 환경에 설치되어 있는지 확인한다.

    실제로 임포트하지 않고 위치만 확인하는 이유는, 임포트하면 모델 파일까지
    읽으면서 수백 밀리초가 걸리기 때문이다.
    """
    try:
        module_spec = importlib.util.find_spec(FASTER_WHISPER_PACKAGE_NAME)
    except (ImportError, ValueError):
        # 패키지 이름이 이상하거나 일부 설치 절차가 깨진 경우 설치되지 않은 것으로 본다.
        return False
    return module_spec is not None


def stop_recording_process(process: subprocess.Popen[bytes]) -> None:
    """녹음 프로세스를 안전한 순서로 멈춘다.

    먼저 정상 종료 신호를 보내고, 잠시 기다린 뒤에도 끝내지 않으면 강제 종료한다.
    그래야 wav 파일 헤더가 제대로 저장되고 좀비 프로세스가 남지 않는다.
    """
    if process.poll() is not None:
        # 이미 스스로 끝난 프로세스라면 추가로 할 일이 없다.
        return

    process.terminate()
    try:
        process.wait(timeout=STOP_WAIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def read_process_error(process: subprocess.Popen[bytes]) -> str:
    """녹음 프로세스가 남긴 오류 문장을 정리해서 돌려준다.

    오류 메시지를 함께 반환하면 사용자에게 원인(마이크 없음, 권한 부족 등)을
    보여줄 수 있어서 에러 정보를 버리지 않고 모아 둔다.
    """
    if process.stderr is None:
        return ''

    error_bytes = process.stderr.read()
    process.stderr.close()
    return error_bytes.decode('utf-8', errors='replace').strip()


def record_audio_with_enter(
    output_wav_path: Path,
    sample_rate_hz: int = 16000,
    channels: int = 1,
) -> Path:
    """엔터 키로 녹음을 시작하고 끝내는 함수.

    녹음 도구로 arecord 를 사용하며, 사용자는 시작할 때 한 번 엔터를 누르고
    끝낼 때 다시 한 번 엔터를 누른다. 키 입력으로 제어하기 때문에 별도 GUI 없이도
    명령줄에서 편하게 쓸 수 있다.

    Args:
        output_wav_path: 녹음 결과를 저장할 wav 파일 경로.
        sample_rate_hz: 녹음 샘플레이트. 음성 인식 모델은 16000 을 가장 잘 쓴다.
        channels: 녹음 채널 수. 마이크 입력은 보통 1 이다.

    Returns:
        저장된 wav 파일 경로.

    Raises:
        RuntimeError: arecord 가 없거나 녹음이 정상적으로 끝나지 않았을 때.
    """
    arecord_path = shutil.which(ARECORD_COMMAND_NAME)
    if arecord_path is None:
        raise RuntimeError(
            'arecord 명령을 찾을 수 없습니다. ALSA 도구를 설치한 뒤 다시 시도해 주세요. '
            '(예: sudo apt install alsa-utils)'
        )

    # 위쪽 폴더가 없으면 파일 쓰기에 실패하므로 미리 만들어 둔다.
    output_wav_path.parent.mkdir(parents=True, exist_ok=True)

    command = [
        arecord_path,
        '-f', 'S16_LE',
        '-r', str(sample_rate_hz),
        '-c', str(channels),
        '-t', 'wav',
        str(output_wav_path),
    ]

    print('녹음을 시작하려면 Enter 를 누르고, 끝내려면 다시 Enter 를 누르세요.')
    try:
        input()
    except (EOFError, KeyboardInterrupt) as key_error:
        raise RuntimeError('녹음을 시작할 수 없습니다. 키보드 입력이 중단되었습니다.') from key_error

    process = subprocess.Popen(
        command,
        stdout=subprocess.DEVNULL,  # arecord 의 진행 메시지는 화면을 어지럽히므로 버린다.
        stderr=subprocess.PIPE,     # 실패 원인을 나중에 읽기 위해 따로 받아 둔다.
    )

    # 녹음 명령이 잘못되면 프로세스가 바로 끝나므로 먼저 확인해 원인 메시지를 남긴다.
    immediate_exit_code = process.poll()
    if immediate_exit_code is not None:
        error_detail = read_process_error(process)
        raise RuntimeError(
            f'녹음을 시작하지 못했습니다. (종료 코드: {immediate_exit_code}) {error_detail}'.strip()
        )

    try:
        input()
    except (EOFError, KeyboardInterrupt) as key_error:
        # 사용자가 취소했더라도 프로세스를 반드시 정리해야 파일이 남는다.
        stop_recording_process(process)
        raise RuntimeError('녹음을 중간에 취소했습니다.') from key_error

    stop_recording_process(process)
    error_detail = read_process_error(process)

    # 종료 코드가 0 이 아닐 수 있으므로, 진짜 기준은 저장된 파일이 있는지 확인하는 것이다.
    if not output_wav_path.exists() or output_wav_path.stat().st_size == 0:
        raise RuntimeError(
            '녹음 파일을 만들지 못했습니다. 마이크 연결과 권한을 확인해 주세요. '
            f'{error_detail}'.strip()
        )

    return output_wav_path


def transcribe_audio_file(
    audio_path: Path,
    model_size: str = 'small',
    language: str = 'ko',
) -> TranscriptionResult:
    """녹음된 wav 파일을 글로 바꾼다.

    faster-whisper 를 사용하고, 연산량을 줄이기 위해 정수 8비트 연산을 쓴다.
    덕분에 그래픽 처리장치 없이도 손실 없는 속도로 인식할 수 있다.

    Args:
        audio_path: 인식할 녹음 파일 경로.
        model_size: 사용할 모델 크기. 작을수록 빠르고 정확도는 낮다.
        language: 음성 언어 코드. 한국어는 'ko' 이다.

    Returns:
        인식된 글과 처리 정보를 담은 TranscriptionResult.

    Raises:
        FileNotFoundError: 녹음 파일이 없을 때.
        RuntimeError: faster-whisper 가 설치되어 있지 않을 때.
    """
    if not audio_path.exists():
        raise FileNotFoundError(
            f'녹음 파일을 찾을 수 없습니다: {audio_path} '
            '(녹음을 먼저 저장한 뒤 저장 경로를 그대로 알려주세요.)'
        )

    if not is_faster_whisper_available():
        raise RuntimeError(
            'faster-whisper 가 설치되어 있지 않아 음성 인식을 할 수 없습니다. '
            '설치 명령: pip install faster-whisper '
            '(지금은 인식을 건너뛰려면 --text 옵션으로 음성 내용을 직접 입력하세요.)'
        )

    # 무거운 라이브러리는 실제로 쓸 때만 불러온다.
    faster_whisper = importlib.import_module(FASTER_WHISPER_PACKAGE_NAME)
    model = faster_whisper.WhisperModel(
        model_size,
        device='auto',
        compute_type='int8',
    )
    segments, _model_info = model.transcribe(str(audio_path), language=language)

    collected_pieces: list[str] = []
    for segment in segments:
        cleaned_text = segment.text.strip()
        if cleaned_text:
            collected_pieces.append(cleaned_text)

    joined_text = ' '.join(collected_pieces)
    return TranscriptionResult(
        text=joined_text,
        is_mock=False,
        backend_name=FASTER_WHISPER_BACKEND_NAME,
    )


def create_mock_transcription(text: str) -> TranscriptionResult:
    """마이크와 음성 인식 모델 없이 쓸 수 있는 임시 결과를 만든다.

    반환 구조가 실제 인식 결과와 같기 때문에, 호출하는 코드를 바꾸지 않고도
    명령줄 흐름을 먼저 테스트할 수 있다.
    """
    return TranscriptionResult(
        text=text.strip(),
        is_mock=True,
        backend_name=MOCK_BACKEND_NAME,
    )
