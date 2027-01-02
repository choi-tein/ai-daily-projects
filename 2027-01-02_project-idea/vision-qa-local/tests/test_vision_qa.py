"""시각 기반 자기 치유 QA 파이프라인의 로컬 검증 테스트 모음."""

import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from vision_qa.browser_driver import SelectorNotFoundError, SimulatedBrowserDriver
from vision_qa.models import AccessibilityNode, BoundingBox, HealingSuggestion
from vision_qa.runner import run_self_healing_qa
from vision_qa.sample_server import LocalSampleWebServer
from vision_qa.self_healer import build_robust_selector, generate_scenario_patch_diff
from vision_qa.vlm_client import LocalVlmClient

SCENARIO_PATH = PROJECT_ROOT / "scenarios" / "login_search_scenario.json"
BROKEN_SELECTOR = "#legacy-search-btn-v1"
TARGET_INTENT = "문서 검색을 실행하는 검색 버튼"
EXPECTED_ROLE = "button"


def _find_node(nodes, node_id):
    """식별자 값에 일치하는 접근성 노드를 돌려준다."""
    for node in nodes:
        if node.node_id == node_id:
            return node
    raise AssertionError("접근성 트리에서 노드를 찾지 못했습니다: " + str(node_id))


class _MockOpenAiHandler(BaseHTTPRequestHandler):
    """OpenAI 채팅 완성 응답을 흉내 내는 초소형 서버 처리기."""

    response_payload = "{}"

    def do_POST(self):
        """요청 본문을 읽고 지정된 가짜 응답을 그대로 내려준다."""
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        body = json.dumps(
            {
                "id": "mock-chatcmpl-0001",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": self.response_payload},
                        "finish_reason": "stop",
                    }
                ],
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        """테스트 실행 로그를 조용히 만든다."""
        return


class TestVisionQaLocal(unittest.TestCase):
    """로컬 서버, 모의 브라우저, 시각 모델 대체 경로를 함께 검증한다."""

    def test_sample_web_server_serves_dashboard(self):
        """샘플 서버가 대시보드 마크업과 새로운 식별자를 함께 내려주는지 확인한다."""
        with LocalSampleWebServer() as base_url:
            with urllib.request.urlopen(base_url, timeout=10) as response:
                status_code = response.getcode()
                html = response.read().decode("utf-8")

        self.assertEqual(status_code, 200)
        for marker in (
            'data-testid="login-submit-btn"',
            'data-testid="search-submit-btn"',
            'data-testid="search-result-panel"',
        ):
            self.assertIn(marker, html)
        self.assertNotIn("legacy-search-btn-v1", html)

    def test_simulated_driver_a11y_and_screenshot(self):
        """모의 드라이버가 접근성 트리와 스크린샷을 만들고 낡은 선택자를 거절하는지 확인한다."""
        with LocalSampleWebServer() as base_url:
            driver = SimulatedBrowserDriver()
            try:
                driver.open_url(base_url)
                nodes = driver.extract_accessibility_tree()
                self.assertGreaterEqual(len(nodes), 5)
                with tempfile.TemporaryDirectory() as tmp_dir:
                    shot_path = Path(tmp_dir) / "dashboard.png"
                    driver.capture_screenshot(shot_path)
                    self.assertTrue(shot_path.exists())
                    self.assertGreater(shot_path.stat().st_size, 200)
                with self.assertRaises(SelectorNotFoundError):
                    driver.click_element(BROKEN_SELECTOR)
            finally:
                driver.close()

    def test_vlm_client_with_mock_openai_http_server(self):
        """가짜 OpenAI 엔드포인트를 호출하면 원본 응답을 그대로 사용한다."""
        with LocalSampleWebServer() as base_url, tempfile.TemporaryDirectory() as tmp_dir:
            driver = SimulatedBrowserDriver()
            try:
                driver.open_url(base_url)
                nodes = driver.extract_accessibility_tree()
            finally:
                driver.close()
            search_node = next(node for node in nodes if node.test_id == "search-submit-btn")
            shot_path = Path(tmp_dir) / "dashboard.png"
            SimulatedBrowserDriver().capture_screenshot(shot_path)

            server = ThreadingHTTPServer(("127.0.0.1", 0), _MockOpenAiHandler)
            port = server.server_address[1]
            _MockOpenAiHandler.response_payload = json.dumps(
                {
                    "matched_node_id": search_node.node_id,
                    "confidence": 0.94,
                    "reason": "검색 버튼 위치 확인",
                },
                ensure_ascii=False,
            )
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                client = LocalVlmClient(
                    api_url=f"http://127.0.0.1:{port}/v1/chat/completions",
                    use_mock_only=False,
                )
                result = client.locate_target_element(
                    screenshot_path=shot_path,
                    a11y_nodes=nodes,
                    broken_selector=BROKEN_SELECTOR,
                    target_intent=TARGET_INTENT,
                    expected_role=EXPECTED_ROLE,
                )
                self.assertEqual(result.backend_used, "local_vlm_api")
                self.assertEqual(result.matched_node_id, search_node.node_id)
                self.assertGreater(result.confidence, 0.9)
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=5)

    def test_vlm_client_heuristic_fallback(self):
        """외부 모델이 없을 때 휴리스틱 대체가 검색 버튼을 정확히 고른다."""
        with LocalSampleWebServer() as base_url, tempfile.TemporaryDirectory() as tmp_dir:
            driver = SimulatedBrowserDriver()
            try:
                driver.open_url(base_url)
                nodes = driver.extract_accessibility_tree()
            finally:
                driver.close()
            shot_path = Path(tmp_dir) / "dashboard.png"
            SimulatedBrowserDriver().capture_screenshot(shot_path)

            client = LocalVlmClient(use_mock_only=True)
            result = client.locate_target_element(
                screenshot_path=shot_path,
                a11y_nodes=nodes,
                broken_selector=BROKEN_SELECTOR,
                target_intent=TARGET_INTENT,
                expected_role=EXPECTED_ROLE,
            )
            self.assertEqual(result.backend_used, "local_heuristic_fallback")
            matched = _find_node(nodes, result.matched_node_id)
            self.assertEqual(matched.test_id, "search-submit-btn")

    def test_self_healer_selector_priority_and_diff(self):
        """선택자 우선순위 규칙과 시나리오 패치 생성 결과를 확인한다."""
        with_test_id = AccessibilityNode(
            node_id="node-search-001",
            tag="button",
            role=EXPECTED_ROLE,
            name="검색 실행",
            test_id="search-submit-btn",
            aria_label="검색 실행",
            bbox=BoundingBox(x=12, y=48, width=96, height=36),
        )
        without_test_id = AccessibilityNode(
            node_id="node-search-002",
            tag="button",
            role=EXPECTED_ROLE,
            name="검색 실행",
            test_id="",
            aria_label="검색 실행",
            bbox=BoundingBox(x=12, y=48, width=96, height=36),
        )

        primary_selector, primary_strategy = build_robust_selector(with_test_id)
        self.assertEqual(primary_strategy, "data-testid")
        self.assertIn("search-submit-btn", primary_selector)

        fallback_selector, fallback_strategy = build_robust_selector(without_test_id)
        self.assertEqual(fallback_strategy, "role_and_name")
        self.assertIn("button", fallback_selector)

        suggestion = HealingSuggestion(
            step_id="step_2_search_document",
            broken_selector=BROKEN_SELECTOR,
            suggested_selector=primary_selector,
            selector_strategy=primary_strategy,
            matched_node_id=with_test_id.node_id,
            confidence=0.95,
            rationale="검색 버튼 위치 확인",
            vlm_backend="local_heuristic_fallback",
        )
        diff_text = generate_scenario_patch_diff(
            scenario_file_path=SCENARIO_PATH,
            healing_suggestions=[suggestion],
        )
        self.assertIn("-      \"selector\": \"#legacy-search-btn-v1\"", diff_text)
        self.assertIn(
            "+      \"selector\": \"button[data-testid='search-submit-btn']\"",
            diff_text,
        )

    def test_end_to_end_self_healing_qa_run(self):
        """처음에는 실패하고 치유 후 통과하는 전체 흐름을 검증한다."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            report = run_self_healing_qa(
                scenario_path=SCENARIO_PATH,
                artifacts_dir=Path(tmp_dir),
                driver_mode="simulated",
                use_mock_vlm=True,
            )

            self.assertFalse(report.is_initial_run_passed)
            self.assertEqual(len(report.healing_suggestions), 1)
            self.assertTrue(report.is_final_run_passed)
            self.assertTrue(report.unified_diff_text.strip())
            markdown_path = Path(report.report_markdown_path)
            self.assertTrue(markdown_path.exists())
            markdown_text = markdown_path.read_text(encoding="utf-8")
            self.assertIn("자가 치유", markdown_text)
            self.assertIn("diff", markdown_text.lower())


if __name__ == "__main__":
    unittest.main()
