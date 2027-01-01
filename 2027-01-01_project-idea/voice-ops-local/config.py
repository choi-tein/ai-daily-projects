"""로컬 음성 어시스턴트(voice-ops-local)의 기본 설정과 이름 있는 상수를 모은 모듈."""

from dataclasses import dataclass
import os
from pathlib import Path

DEFAULT_LLM_BASE_URL: str = os.environ.get("VOICE_OPS_LLM_URL", "http://127.0.0.1:5712/v1")
DEFAULT_LLM_MODEL: str = os.environ.get("VOICE_OPS_LLM_MODEL", "qwen4-35b-a3b-gsq-rco-q3_k_xl")
DEFAULT_LLM_TIMEOUT_SECONDS: float = 20.0
DEFAULT_COMMAND_TIMEOUT_SECONDS: float = 5.0
DEFAULT_AUDIO_SAMPLE_RATE_HZ: int = 16000
DEFAULT_AUDIO_CHANNELS: int = 1
DEFAULT_WHISPER_MODEL_SIZE: str = os.environ.get("VOICE_OPS_WHISPER_MODEL", "small")
DEFAULT_TTS_WAV_FILENAME: str = "assistant_response.wav"
DEFAULT_LOG_FILENAME: str = "voice_ops_log.md"
BYTES_PER_GIB: float = 1024.0 ** 3
KIB_PER_GIB: float = 1024.0 ** 2


@dataclass(frozen=True)
class AssistantConfig:
    """실행 시 필요한 경로와 모델 설정을 하나로 묶는 설정 객체."""

    llm_base_url: str = DEFAULT_LLM_BASE_URL
    llm_model: str = DEFAULT_LLM_MODEL
    llm_timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS
    command_timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS
    audio_sample_rate_hz: int = DEFAULT_AUDIO_SAMPLE_RATE_HZ
    audio_channels: int = DEFAULT_AUDIO_CHANNELS
    whisper_model_size: str = DEFAULT_WHISPER_MODEL_SIZE
    output_dir: Path = Path("output")
    tts_wav_filename: str = DEFAULT_TTS_WAV_FILENAME
    log_filename: str = DEFAULT_LOG_FILENAME
    use_llm: bool = True

    @property
    def tts_wav_path(self) -> Path:
        """생성할 음성 응답 WAV 파일의 전체 경로를 반환합니다."""
        return self.output_dir / self.tts_wav_filename

    @property
    def log_file_path(self) -> Path:
        """대화 기록 마크다운 파일의 전체 경로를 반환합니다."""
        return self.output_dir / self.log_filename
