"""voice-ops-local 음성 운영 어시스턴트 파이프라인의 명령행 진입점.

이 파일은 전체 실행 흐름을 아래 네 단계로 이어 주는 오케스트레이터 역할을 한다.

    1) 설정 준비       : 명령행 인자를 AssistantConfig 객체로 변환한다.
    2) 음성/텍스트 입력 : 마이크 녹음, 기존 WAV 전사, --text 직접 입력 중 하나를 선택한다.
    3) 파이프라인 실행   : 의도 분류 -> 허용된 도구 실행 -> 응답 문장 생성 -> 음성 합성 -> 로그 기록
    4) 결과 출력        : 읽기 쉬운 한국어 요약과 산출물 경로를 화면에 보여 준다.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------
# 형제 모듈 import
# ---------------------------------------------------------------------------
try:
    # 디렉터리 이름이 파이썬 식별자로 쓸 수 있을 때는 상대 import 가 정상 동작한다.
    from . import audio_and_stt, config, llm_router, safe_tools, tts_and_log  # noqa: F401
except ImportError:
    # voice-ops-local 처럼 이름에 하이펜이 들어 있으면 패키지로 불러올 수 없다.
    # 아래에서 형제 모듈을 직접 불러옵니다.
    pass

# 일반 스크립트 실행(python3 voice-ops-local/main.py)과 테스트에서의 경로 import 를
# 모두 지원하기 위해 현재 디렉터리를 import 경로에 넣어 둔다.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from audio_and_stt import (
    TranscriptionResult,
    create_mock_transcription,
    record_audio_with_enter,
    transcribe_audio_file,
)
from config import AssistantConfig, DEFAULT_LLM_BASE_URL, DEFAULT_LLM_MODEL
from llm_router import classify_user_intent, generate_spoken_response
from safe_tools import ToolResult, execute_allowed_tool
from tts_and_log import TtsResult, append_markdown_log, synthesize_speech_to_wav

# ---------------------------------------------------------------------------
# 상수 정의
# ---------------------------------------------------------------------------

#: 도구가 선택되지 않았을 때 안내 문구 (지원 쿼리 목록을 함께 알려 준다)
NO_TOOL_NOTICE = (
    "별도의 시스템 명령은 실행하지 않았습니다. "
    "현재는 GPU 상태, 디스크 여유 공간, 메모리 상태 조회를 지원할 수 있습니다. "
    "원하시는 항목을 말씀해 주시면 바로 확인해 드리겠습니다."
)

#: 마이크 녹음 파일 이름 (출력 디렉터리 아래에 생성된다)
DEFAULT_RECORDING_NAME = "recorded_input.wav"

#: 기본 음성 응답 파일 이름
DEFAULT_RESPONSE_WAV_NAME = "voice_response.wav"

#: 기본 마크다운 로그 파일 이름
DEFAULT_LOG_NAME = "voice_ops_log.md"

#: 도구 실행 결과에서 요약을 추출할 때 우선순위로 확인할 속성 이름
_TOOL_TEXT_FIELDS = ("summary", "message", "output", "stdout")

#: 전사 결과에서 문장을 추출할 때 우선순위로 확인할 속성 이름
_TRANSCRIPT_TEXT_FIELDS = ("text", "transcript", "utterance")


# ---------------------------------------------------------------------------
# 결과 자료구조
# ---------------------------------------------------------------------------


@dataclass
class PipelineResult:
    """한 번의 음성 운영 어시스턴트 실행에서 만들어진 모든 산출물을 담는 결과 객체."""

    user_text: str
    tool_name: str | None
    tool_summary: str
    answer_text: str
    wav_path: Path
    log_path: Path
    tts_backend: str
    used_llm: bool


# ---------------------------------------------------------------------------
# 내부 헬퍼
# ---------------------------------------------------------------------------


def _pick_text(source: object, candidates: tuple[str, ...], default: str) -> str:
    """형제 모듈의 결과 객체에서 첫 번째로 유효한 문자열 속성을 찾아 반환한다.

    반환 타입이 문자열인 경우가 있으면 그대로 사용하고, 객체인 경우는 후보 속성 이름을
    우선순위대로 하나씩 확인한다. 어느 것도 찾지 못하면 기본값을 돌려준다.
    """
    if isinstance(source, str):
        return source.strip() or default

    for name in candidates:
        value = getattr(source, name, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return default


def _pick_bool(source: object, candidates: tuple[str, ...], default: bool) -> bool:
    """결과 객체에서 첫 번째 불리언 속성을 찾아 반환한다. 없으면 기본값을 사용한다."""
    for name in candidates:
        value = getattr(source, name, None)
        if isinstance(value, bool):
            return value
    return default


def _build_config(args: argparse.Namespace) -> AssistantConfig:
    """명령행 인자를 어시스턴트 설정 객체로 변환한다."""
    return AssistantConfig(
        output_dir=Path(args.output_dir),
        llm_base_url=args.llm_url,
        llm_model=args.llm_model,
        use_llm=not args.no_llm,
    )


def _resolve_log_path(config: AssistantConfig) -> Path:
    """설정 객체가 로그 경로를 제공하면 사용하고, 없으면 출력 디렉터리 기준 경로를 만든다."""
    declared = getattr(config, "log_path", None) or getattr(config, "markdown_log_path", None)
    if declared is not None:
        return Path(declared)
    return Path(config.output_dir) / DEFAULT_LOG_NAME


def _transcribe_or_fallback(audio_path: Path) -> str:
    """기존 WAV 파일을 전사하고, 문장이 비어 있으면 기본 문장으로 대체한다."""
    if not audio_path.exists():
        raise FileNotFoundError(f"전사할 음성 파일을 찾을 수 없습니다: {audio_path}")

    transcription: TranscriptionResult = transcribe_audio_file(audio_path)
    user_text = _pick_text(transcription, _TRANSCRIPT_TEXT_FIELDS, "")

    if not user_text:
        print("[안내] 인식된 문장이 비어 있어 기본 문장을 사용합니다.")
        fallback = create_mock_transcription()
        user_text = _pick_text(fallback, _TRANSCRIPT_TEXT_FIELDS, "시스템 상태를 확인해 주세요.")

    return user_text


def _resolve_user_text(args: argparse.Namespace, config: AssistantConfig) -> str:
    """입력 소스(--text / --audio-file / 마이크 녹음)에 따라 사용자 문장을 확정한다."""
    if args.text:
        text = args.text.strip()
        if not text:
            raise ValueError("--text 인자가 비어 있습니다. 문장을 포함해서 다시 실행해 주세요.")
        return text

    if args.audio_file:
        return _transcribe_or_fallback(Path(args.audio_file))

    # 입력 플래그가 하나도 없으면 마이크 녹음으로 진행한다.
    output_dir = Path(config.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    recorded_path = output_dir / DEFAULT_RECORDING_NAME

    print("[입력] 마이크 녹음을 시작합니다. 녹음을 끝내려면 Enter 키를 누르세요.")
    print(f"[입력] 녹음 파일 저장 위치: {recorded_path}")
    record_audio_with_enter(recorded_path)

    return _transcribe_or_fallback(recorded_path)


def _build_markdown_entry(result: PipelineResult, timestamp: datetime) -> str:
    """한 번의 실행 기록을 마크다운 블록으로 변환한다."""
    lines = [
        f"## {timestamp:%Y-%m-%d %H:%M:%S} 실행 기록",
        "",
        f"- 사용자 입력: {result.user_text}",
        f"- 실행 도구: {result.tool_name or '(없음)'}",
        f"- 도구 요약: {result.tool_summary}",
        f"- 응답 문장: {result.answer_text}",
        f"- TTS 백엔드: {result.tts_backend}",
        f"- LLM 사용 여부: {'예' if result.used_llm else '아니오'}",
        f"- 음성 파일: {result.wav_path}",
        "",
    ]
    return "\n".join(lines)


def _print_result_summary(result: PipelineResult) -> None:
    """파이프라인 실행 결과를 화면에 보기 좋은 형태로 출력한다."""
    print()
    print("=" * 64)
    print("음성 운영 어시스턴트 실행 결과")
    print("=" * 64)
    print(f"[인식 문장]   {result.user_text}")
    print(f"[실행 도구]   {result.tool_name or '없음'}")
    print(f"[도구 요약]   {result.tool_summary}")
    print(f"[응답 문장]   {result.answer_text}")
    print(f"[TTS 백엔드]  {result.tts_backend}")
    print(f"[LLM 사용]    {'예' if result.used_llm else '아니오'}")
    print(f"[음성 파일]   {result.wav_path}")
    print(f"[로그 파일]   {result.log_path}")
    print("=" * 64)


# ---------------------------------------------------------------------------
# 핵심 파이프라인
# ---------------------------------------------------------------------------


def run_voice_ops_pipeline(user_text: str, config: AssistantConfig) -> PipelineResult:
    """사용자 문장을 받아 의도 분류부터 음성 합성, 로그 기록까지 수행한다.

    단계 구성:
        1) 의도 분류
        2) 허용된 도구 실행 (도구가 없으면 안내 문구 사용)
        3) 말할 응답 문장 생성
        4) WAV 음성 합성
        5) 마크다운 로그 기록
        6) 결과 객체 반환
    """
    cleaned_text = user_text.strip()
    if not cleaned_text:
        raise ValueError("인식된 문장이 비어 있어서 파이프라인을 진행할 수 없습니다.")

    # 1단계: 사용자 의도 분류 -------------------------------------------------
    print("[1/6] 사용자 의도를 분류합니다.")
    intent = classify_user_intent(
        user_text=cleaned_text,
        base_url=config.llm_base_url,
        model=config.llm_model,
        timeout_seconds=config.llm_timeout_seconds,
        use_llm=config.use_llm,
    )
    tool_name = intent.tool_name
    print(f"      - 분류 결과: 도구 '{tool_name or '(없음)'}'")

    # 2단계: 허용된 도구 실행 -------------------------------------------------
    tool_summary = NO_TOOL_NOTICE
    tool_result: ToolResult | None = None

    if tool_name:
        print(f"[2/6] '{tool_name}' 도구를 실행합니다.")
        tool_result = execute_allowed_tool(
            tool_name,
            timeout_seconds=config.command_timeout_seconds,
        )
        tool_summary = tool_result.summary_text
        print(f"      - 도구 요약: {tool_summary}")
    else:
        print("[2/6] 실행할 도구가 없어 안내 문구를 사용합니다.")

    # 3단계: 말할 응답 문장 생성 ----------------------------------------------
    print("[3/6] 사용자에게 전달할 응답 문장을 생성합니다.")
    spoken = generate_spoken_response(
        user_text=cleaned_text,
        tool_summary=tool_summary,
        base_url=config.llm_base_url,
        model=config.llm_model,
        timeout_seconds=config.llm_timeout_seconds,
        use_llm=config.use_llm,
    )
    answer_text = spoken.answer_text
    used_llm = spoken.used_llm
    print(f"      - 응답 문장: {answer_text}")

    # 4단계: 음성 합성 ---------------------------------------------------------
    wav_path = Path(config.tts_wav_path)
    print(f"[4/6] 음성을 합성합니다. ({wav_path})")
    tts_result: TtsResult = synthesize_speech_to_wav(
        answer_text,
        wav_path,
        sample_rate_hz=config.audio_sample_rate_hz,
    )
    tts_backend = tts_result.backend_name
    wav_path = tts_result.output_path
    print(f"      - TTS 백엔드: {tts_backend}")

    # 5단계: 마크다운 로그 기록 -------------------------------------------------
    log_path = _resolve_log_path(config)
    print("[5/6] 실행 기록을 마크다운 로그에 남깁니다.")
    append_markdown_log(
        log_file_path=log_path,
        user_text=cleaned_text,
        tool_name=tool_name,
        tool_summary=tool_summary,
        answer_text=answer_text,
        wav_path=wav_path,
        used_llm=used_llm,
    )
    print(f"      - 로그 파일: {log_path}")

    # 6단계: 결과 반환 ---------------------------------------------------------
    print("[6/6] 파이프라인 실행이 완료되었습니다.")
    return PipelineResult(
        user_text=cleaned_text,
        tool_name=tool_name,
        tool_summary=tool_summary,
        answer_text=answer_text,
        wav_path=wav_path,
        log_path=log_path,
        tts_backend=tts_backend,
        used_llm=used_llm,
    )


# ---------------------------------------------------------------------------
# 명령행 인자
# ---------------------------------------------------------------------------


def build_argument_parser() -> argparse.ArgumentParser:
    """명령행 인자 파서를 구성해 반환한다."""
    parser = argparse.ArgumentParser(
        prog="voice-ops-local",
        description=(
            "음성으로 시스템 상태를 질의하고, 필요한 도구 실행과 음성 응답까지 "
            "로컬에서 처리하는 어시스턴트 파이프라인입니다."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )

    parser.add_argument(
        "--text",
        type=str,
        default=None,
        help="마이크 녹음과 전사를 건너뛰고 이 문장으로 바로 파이프라인을 실행합니다.",
    )
    parser.add_argument(
        "--audio-file",
        type=Path,
        default=None,
        help="기존 WAV 파일을 faster-whisper 로 전사합니다.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output"),
        help="WAV 파일과 마크다운 로그를 저장할 디렉터리입니다.",
    )
    parser.add_argument(
        "--llm-url",
        type=str,
        default=DEFAULT_LLM_BASE_URL,
        help="LLM API 기본 주소입니다.",
    )
    parser.add_argument(
        "--llm-model",
        type=str,
        default=DEFAULT_LLM_MODEL,
        help="사용할 LLM 모델 이름입니다.",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="LLM API 호출을 끄고 키워드/템플릿 방식의 대체 응답만 사용합니다.",
    )

    return parser


# ---------------------------------------------------------------------------
# 진입점
# ---------------------------------------------------------------------------


def main() -> int:
    """명령행 진입점. 성공 0, 실패 1 을 반환한다."""
    args = build_argument_parser().parse_args()

    try:
        # 1) 설정 준비
        print("[설정] 어시스턴트 설정을 준비합니다.")
        config = _build_config(args)
        Path(config.output_dir).mkdir(parents=True, exist_ok=True)
        print(f"      - 출력 디렉터리: {Path(config.output_dir)}")
        print(f"      - LLM 주소: {args.llm_url} / 모델: {args.llm_model}")
        print(f"      - LLM 사용: {'아니오' if args.no_llm else '예'}")

        # 2) 음성/텍스트 입력
        print("[입력] 사용자 문장을 확보합니다.")
        user_text = _resolve_user_text(args, config)
        print(f"      - 확보된 문장: {user_text}")

        # 3) 파이프라인 실행
        print("[실행] 음성 운영 어시스턴트 파이프라인을 실행합니다.")
        result = run_voice_ops_pipeline(user_text, config)

    except KeyboardInterrupt:
        print("\n[중단] 사용자가 실행을 중단했습니다.", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"[오류] 파일을 찾을 수 없습니다: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"[오류] 입력 값 문제가 발생했습니다: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # 그 밖의 예상치 못한 오류
        print(f"[오류] 파이프라인 실행 중 문제가 발생했습니다: {exc}", file=sys.stderr)
        return 1

    # 4) 결과 출력
    _print_result_summary(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
