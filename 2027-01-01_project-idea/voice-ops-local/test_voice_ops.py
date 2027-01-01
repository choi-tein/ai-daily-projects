"""voice-ops-local 핵심 모듈과 전체 파이프라인을 검증하는 단위 테스트."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

# 하위 폴더에서 unittest를 실행해도 형제 모듈을 찾을 수 있도록 경로를 추가한다.
PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from config import AssistantConfig
from llm_router import (
    classify_intent_by_keywords,
    classify_user_intent,
    generate_spoken_response,
    remove_code_fences,
)
from main import run_voice_ops_pipeline
from safe_tools import check_disk_usage, check_memory_status, execute_allowed_tool
from tts_and_log import append_markdown_log, synthesize_speech_to_wav


class SafeToolsTests(unittest.TestCase):
    """허용된 읽기 전용 시스템 도구와 차단 동작을 검증한다."""

    def test_check_disk_usage_returns_gib_summary(self) -> None:
        result = check_disk_usage("/")
        self.assertTrue(result.is_success)
        self.assertEqual(result.tool_name, "disk_usage")
        self.assertIn("GiB", result.summary_text)

    def test_check_memory_status_parses_synthetic_meminfo(self) -> None:
        sample_meminfo = (
            "MemTotal:       16777216 kB\n"
            "MemFree:         4194304 kB\n"
            "MemAvailable:    8388608 kB\n"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            meminfo_path = Path(temp_dir) / "meminfo"
            meminfo_path.write_text(sample_meminfo, encoding="utf-8")

            result = check_memory_status(str(meminfo_path))

        self.assertTrue(result.is_success)
        self.assertEqual(result.tool_name, "memory_status")
        self.assertIn("16.0", result.summary_text)
        self.assertIn("8.0", result.summary_text)

    def test_execute_allowed_tool_rejects_unlisted_tool(self) -> None:
        result = execute_allowed_tool("rm_rf")
        self.assertFalse(result.is_success)
        self.assertEqual(result.tool_name, "rm_rf")
        self.assertIn("허용", result.summary_text)


class LlmRouterTests(unittest.TestCase):
    """키워드 폴백, JSON 코드 블록 제거, LLM 모킹 경로를 검증한다."""

    def test_classify_intent_by_keywords_maps_supported_queries(self) -> None:
        self.assertEqual(classify_intent_by_keywords("GPU 사용률 알려줘").tool_name, "gpu_status")
        self.assertEqual(classify_intent_by_keywords("Check disk usage").tool_name, "disk_usage")
        self.assertEqual(classify_intent_by_keywords("메모리 여유 어때?").tool_name, "memory_status")
        self.assertIsNone(classify_intent_by_keywords("오늘 날씨 어때?").tool_name)

    def test_remove_code_fences_strips_json_fence(self) -> None:
        fence = "`" * 3
        wrapped = f'{fence}json\n{{"tool_name": "gpu_status", "reason": "GPU 질문"}}\n{fence}'
        cleaned = remove_code_fences(wrapped)
        self.assertEqual(cleaned, '{"tool_name": "gpu_status", "reason": "GPU 질문"}')

    def test_classify_user_intent_uses_keyword_fallback_when_llm_disabled(self) -> None:
        decision = classify_user_intent(
            user_text="디스크 공간 확인해 줘",
            base_url="http://127.0.0.1:5712/v1",
            model="test-model",
            use_llm=False,
        )
        self.assertEqual(decision.tool_name, "disk_usage")
        self.assertFalse(decision.used_llm)

    @patch("llm_router.call_openai_compatible_chat")
    def test_classify_user_intent_parses_mocked_llm_json(self, mock_chat) -> None:
        mock_chat.return_value = '{"tool_name": "memory_status", "reason": "메모리 조회 요청"}'
        decision = classify_user_intent(
            user_text="램이 얼마나 남았어?",
            base_url="http://127.0.0.1:5712/v1",
            model="test-model",
            use_llm=True,
        )
        self.assertEqual(decision.tool_name, "memory_status")
        self.assertTrue(decision.used_llm)

    def test_generate_spoken_response_without_llm_returns_tool_summary(self) -> None:
        summary = "디스크 여유 공간이 120.0 GiB 남았습니다."
        spoken = generate_spoken_response(
            user_text="디스크 확인",
            tool_summary=summary,
            base_url="http://127.0.0.1:5712/v1",
            model="test-model",
            use_llm=False,
        )
        self.assertEqual(spoken.answer_text, summary)
        self.assertFalse(spoken.used_llm)


class TtsAndPipelineTests(unittest.TestCase):
    """WAV 생성, 마크다운 로그 누적, 전체 파이프라인 실행을 검증한다."""

    @patch("tts_and_log.shutil.which", return_value=None)
    def test_synthesize_speech_to_wav_creates_valid_fallback_wav(self, _mock_which) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            wav_path = Path(temp_dir) / "response.wav"
            result = synthesize_speech_to_wav("테스트 응답입니다.", wav_path)

            self.assertTrue(result.is_fallback_tone)
            self.assertEqual(result.backend_name, "builtin-wav-tone")
            self.assertTrue(wav_path.exists())
            with wave.open(str(wav_path), "rb") as wav_file:
                self.assertEqual(wav_file.getnchannels(), 1)
                self.assertEqual(wav_file.getsampwidth(), 2)
                self.assertGreater(wav_file.getnframes(), 0)

    def test_append_markdown_log_writes_header_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "voice_ops_log.md"
            wav_path = Path(temp_dir) / "reply.wav"
            append_markdown_log(log_path, "첫 질문", "disk_usage", "요약1", "답변1", wav_path, False)
            append_markdown_log(log_path, "둘째 질문", "gpu_status", "요약2", "답변2", wav_path, True)

            content = log_path.read_text(encoding="utf-8")
            self.assertEqual(content.count("# voice-ops-local 실행 로그"), 1)
            self.assertIn("첫 질문", content)
            self.assertIn("둘째 질문", content)

    def test_run_voice_ops_pipeline_end_to_end_without_llm(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config = AssistantConfig(output_dir=Path(temp_dir), use_llm=False)
            result = run_voice_ops_pipeline("디스크 여유 공간 알려줘", config)

            self.assertEqual(result.tool_name, "disk_usage")
            self.assertFalse(result.used_llm)
            self.assertTrue(result.wav_path.exists())
            self.assertTrue(result.log_path.exists())
            self.assertIn("디스크 여유 공간 알려줘", result.log_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
