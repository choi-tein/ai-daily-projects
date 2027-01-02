"""로컬 시각 언어 모델 서버로 끊긴 선택자의 대상을 되찾는 클라이언트.

그림 파일과 접근성 트리 요약을 함께 보내 대상 노드 하나를 고르게 하고,
서버를 쓰지 못하거나 답을 정확히 해석하지 못하면 규칙만으로 대체 대상을 찾습니다.
"""

from __future__ import annotations

import base64
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import requests

from vision_qa.models import AccessibilityNode

__all__ = [
    "FENCE",
    "DEFAULT_VLM_API_URL",
    "DEFAULT_VLM_MODEL",
    "DEFAULT_VLM_TIMEOUT_SECONDS",
    "BACKEND_API",
    "BACKEND_RULE",
    "VlmLocateResult",
    "LocalVlmClient",
]

#: 코드 블록 표시에 쓰는 기호를 문자 조합으로 만들어 직접 적지 않게 했습니다.
FENCE = chr(96) * 3

DEFAULT_VLM_API_URL = os.environ.get(
    "LOCAL_VLM_URL", "http://127.0.0.1:5712/v1/chat/completions"
)
DEFAULT_VLM_MODEL = os.environ.get(
    "LOCAL_VLM_MODEL", "qwen4-35b-a3b-gsq-rco-q3_k_xl"
)
DEFAULT_VLM_TIMEOUT_SECONDS = 25.0

BACKEND_API = "local_vlm_api"
BACKEND_RULE = "local_heuristic_fallback"

MIN_CONFIDENCE = 0.60
MAX_CONFIDENCE = 0.95

IMAGE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

INTENT_HINT_GROUPS = (
    ("검색", "search", "submit", "전송", "보내기"),
    ("로그인", "login", "signin", "sign in", "접속"),
    ("버튼", "button", "btn", "클릭"),
    ("결과", "result", "panel", "목록", "표시"),
    ("입력", "input", "query", "기입", "상자"),
)


@dataclass
class VlmLocateResult:
    """대상을 찾는 작업을 마친 뒤 남기는 결과 자료구조."""

    matched_node_id: str
    confidence: float
    reason: str
    backend_used: str
    raw_response: str = ""

    def __post_init__(self) -> None:
        """값을 다듬고 비어 있는 식별자가 들어오면 오류를 던집니다."""
        self.matched_node_id = str(self.matched_node_id).strip()
        self.confidence = max(0.0, min(1.0, float(self.confidence)))
        self.backend_used = str(self.backend_used).strip() or BACKEND_RULE
        if not self.matched_node_id:
            raise ValueError("찾은 노드 식별자(matched_node_id)가 비어 있습니다.")


class LocalVlmClient:
    """로컬 시각 언어 모델 서버를 호출해 대상 노드를 찾는 장치."""

    def __init__(
        self,
        api_url: str | None = None,
        model_name: str | None = None,
        timeout_seconds: float = DEFAULT_VLM_TIMEOUT_SECONDS,
        use_mock_only: bool = False,
        api_key: str = "",
    ) -> None:
        """서버 주소와 사용할 모델 이름을 정합니다."""
        self.api_url = (api_url or DEFAULT_VLM_API_URL).strip()
        self.model_name = (model_name or DEFAULT_VLM_MODEL).strip()
        self.timeout_seconds = float(timeout_seconds)
        self.use_mock_only = bool(use_mock_only)
        self.api_key = (api_key or "").strip()

    @staticmethod
    def encode_image_as_data_url(screenshot_path: Path) -> str:
        """그림 파일을 읽어 데이터 주소 문자열로 바꿔 줍니다.

        Raises:
            OSError: 파일을 읽을 수 없으면 발생합니다.
        """
        file_path = Path(screenshot_path)
        raw_bytes = file_path.read_bytes()
        if not raw_bytes:
            raise OSError(f"그림 파일 내용이 비어 있습니다: {file_path}")
        mime_type = IMAGE_MIME_TYPES.get(file_path.suffix.lower(), "image/png")
        encoded = base64.b64encode(raw_bytes).decode("ascii")
        return f"data:{mime_type};base64,{encoded}"

    @staticmethod
    def build_compact_a11y_summary(nodes: list[AccessibilityNode]) -> list[dict[str, object]]:
        """접근성 트리를 모델에 보내기 좋은 짧은 표로 압축합니다."""
        summary: list[dict[str, object]] = []
        for node in nodes:
            box = node.bbox
            summary.append(
                {
                    "node_id": node.node_id,
                    "role": node.role or node.tag,
                    "name": node.name[:80],
                    "text": node.text[:80],
                    "aria_label": node.aria_label[:60],
                    "placeholder": node.placeholder[:60],
                    "element_id": node.element_id,
                    "test_id": node.test_id,
                    "box": [box.x, box.y, box.width, box.height],
                    "visible": bool(node.is_visible),
                }
            )
        return summary

    @staticmethod
    def parse_vlm_json_reply(content_text: str) -> dict[str, object] | None:
        """모델이 낸 답에서 json 객체 하나를 꺼내 사전으로 돌려줍니다."""
        text = (content_text or "").replace(FENCE, " ").strip()
        if not text:
            return None
        candidates: list[str] = []
        greedy = re.search(r"\{[\s\S]*\}", text)
        if greedy:
            candidates.append(greedy.group(0))
        for match in re.finditer(r"\{[\s\S]*?\}", text):
            candidates.append(match.group(0))
        for candidate in candidates:
            try:
                parsed = json.loads(candidate)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                return parsed
        return None

    def locate_target_element(
        self,
        screenshot_path: Path,
        a11y_nodes: list[AccessibilityNode],
        broken_selector: str,
        target_intent: str,
        expected_role: str = "",
    ) -> VlmLocateResult:
        """그림과 접근성 정보를 함께 써서 대상 노드 하나를 고릅니다."""
        nodes = list(a11y_nodes or [])
        if not nodes:
            return self._locate_with_local_heuristic([], broken_selector, target_intent, expected_role)
        if not self.use_mock_only:
            reply_text = ""
            try:
                reply_text = self._request_target(
                    screenshot_path, nodes, broken_selector, target_intent, expected_role
                )
            except Exception:
                reply_text = ""
            parsed = self.parse_vlm_json_reply(reply_text)
            if parsed:
                picked_id = str(parsed.get("matched_node_id") or "").strip()
                known_ids = {node.node_id for node in nodes}
                if picked_id in known_ids:
                    return VlmLocateResult(
                        matched_node_id=picked_id,
                        confidence=max(MIN_CONFIDENCE, min(MAX_CONFIDENCE, float(parsed.get("confidence") or MIN_CONFIDENCE))),
                        reason=str(parsed.get("reason") or "시각 모델이 의도에 가장 맞는 노드로 고랐다.").strip(),
                        backend_used=BACKEND_API,
                        raw_response=reply_text[:4000],
                    )
        return self._locate_with_local_heuristic(nodes, broken_selector, target_intent, expected_role)

    def _request_target(
        self,
        screenshot_path: Path,
        nodes: list[AccessibilityNode],
        broken_selector: str,
        target_intent: str,
        expected_role: str,
    ) -> str:
        """서버에 요청을 보내고 본문 답 문자열을 돌려줍니다."""
        summary = self.build_compact_a11y_summary(nodes)
        instruction = self._build_instruction(broken_selector, target_intent, expected_role, summary)
        content_parts: list[dict[str, object]] = [{"type": "text", "text": instruction}]
        try:
            data_url = self.encode_image_as_data_url(Path(screenshot_path))
        except OSError:
            data_url = ""
        if data_url:
            content_parts.append({"type": "image_url", "image_url": {"url": data_url}})
        payload = {
            "model": self.model_name,
            "temperature": 0.0,
            "max_tokens": 320,
            "messages": [{"role": "user", "content": content_parts}],
        }
        status_code, body_text = self._call_api(payload)
        if status_code in (400, 422) or not body_text.strip():
            text_payload = {
                "model": self.model_name,
                "temperature": 0.0,
                "max_tokens": 320,
                "messages": [{"role": "user", "content": instruction}],
            }
            status_code, body_text = self._call_api(text_payload)
        if status_code != 200 or not body_text.strip():
            raise RuntimeError(f"시각 모델 서버가 답을 주지 못했습니다. 상태 코드 {status_code}")
        return body_text

    def _call_api(self, payload: dict[str, object]) -> tuple[int, str]:
        """하나의 요청을 보내고 상태 코드와 본문 답 문자열을 함께 돌려줍니다."""
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        response = requests.post(
            self.api_url,
            headers=headers,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            timeout=self.timeout_seconds,
        )
        raw_body = response.text or ""
        parsed_body: object = None
        if raw_body.strip():
            try:
                parsed_body = json.loads(raw_body)
            except ValueError:
                parsed_body = None
        content = ""
        if isinstance(parsed_body, dict):
            choices = parsed_body.get("choices")
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                message = choices[0].get("message")
                if isinstance(message, dict):
                    content = str(message.get("content") or "")
        return int(response.status_code), content or raw_body

    def _build_instruction(
        self,
        broken_selector: str,
        target_intent: str,
        expected_role: str,
        summary: list[dict[str, object]],
    ) -> str:
        """서버에 보낼 지시 문장을 만듭니다."""
        lines = [
            "너는 화면 자동화 검사 도구다.",
            "그림과 접근성 트리 요약을 보고 아래 지시에 맞는 노드를 정확히 하나 고른다.",
            f"끊긴 선택자: {broken_selector}",
            f"찾으려는 의도: {target_intent}",
        ]
        if expected_role:
            lines.append(f"기대하는 역할: {expected_role}")
        lines.append("접근성 트리 요약: " + json.dumps(summary, ensure_ascii=False))
        lines.append("다른 문장 없이 json 객체 하나만 낸다.")
        lines.append('{"matched_node_id": "노드 식별자", "confidence": 0.0, "reason": "한국어 한 문장"}')
        return "\n".join(lines)

    def _locate_with_local_heuristic(
        self,
        a11y_nodes: list[AccessibilityNode],
        broken_selector: str,
        target_intent: str,
        expected_role: str,
    ) -> VlmLocateResult:
        """규칙만으로 점수를 매겨 가장 유력한 노드를 고릅니다.

        Raises:
            RuntimeError: 접근성 정보가 없거나 후보를 찾지 못하면 발생합니다.
        """
        nodes = list(a11y_nodes or [])
        if not nodes:
            raise RuntimeError("접근성 트리 정보가 비어 있어서 대상 노드를 규칙으로 찾을 수 없습니다.")
        wanted_role = (expected_role or "").strip().lower()
        combined_text = f"{target_intent or ''} {broken_selector or ''}".lower()
        hint_tokens = [word for group in INTENT_HINT_GROUPS for word in group if word in combined_text]
        selector_tokens = [
            part for part in re.split(r"[^0-9A-Za-z가-힣]+", broken_selector or "") if len(part) >= 3
        ]
        best_node: AccessibilityNode | None = None
        best_score = 0.0
        best_reasons: list[str] = []
        for node in nodes:
            haystack = " ".join(
                [node.name, node.text, node.aria_label, node.placeholder, node.element_id, node.test_id]
            ).lower()
            score = 0.0
            reasons: list[str] = []
            if wanted_role and wanted_role in (node.role or node.tag).strip().lower():
                score += 0.25
                reasons.append(f"역할이 {node.role or node.tag}")
            matched_hints = [token for token in hint_tokens if token in haystack]
            if matched_hints:
                score += min(0.45, 0.15 * len(matched_hints))
                reasons.append("의도 단어 " + ", ".join(matched_hints) + " 일치")
            matched_selector = [token for token in selector_tokens if token.lower() in haystack]
            if matched_selector:
                score += 0.20
                reasons.append("끊긴 선택자 조각 " + ", ".join(matched_selector) + " 일치")
            if node.is_visible:
                score += 0.05
            if node.is_interactive:
                score += 0.05
            if score > best_score:
                best_node = node
                best_score = score
                best_reasons = reasons
        if best_node is None or best_score <= 0.0:
            raise RuntimeError(
                f"'{target_intent}' 지시에 맞는 후보 노드를 규칙으로 찾지 못했습니다. "
                f"접근성 트리 노드 {len(nodes)}개를 모두 확인했다."
            )
        confidence = max(MIN_CONFIDENCE, min(MAX_CONFIDENCE, MIN_CONFIDENCE + best_score * 0.55))
        reason_text = " + ".join(best_reasons) if best_reasons else "이름과 표시 글자가 지시와 가장 비슷하다"
        return VlmLocateResult(
            matched_node_id=best_node.node_id,
            confidence=confidence,
            reason=f"규칙 평가에서 '{target_intent}' 지시와 가장 잘 맞았다 ({reason_text}).",
            backend_used=BACKEND_RULE,
        )
