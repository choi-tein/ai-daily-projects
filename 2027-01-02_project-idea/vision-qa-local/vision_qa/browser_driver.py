"""시각 정보와 접근성 정보를 함께 사용하는 로컬 품질 보증 도구의 브라우저 조작 장치 모음.

이 파일은 시나리오를 실행할 때 화면을 열고, 요소를 찾고, 글자를 쓰고, 클릭하고,
그림을 찍는 역할을 하는 '브라우저 조작 장치' 를 정의합니다.

두 가지 조작 장치를 제공합니다.

    * ``SimulatedBrowserDriver``
        playwright 나 chromium 이 전혀 설치되지 않은 환경에서도 데모를 돌려 볼 수
        있습니다. ``urllib`` 로 진짜 HTML 문서를 가져오고, ``html.parser`` 로 태그를
        해석한 뒤, Pillow 로 진짜 PNG 그림 파일까지 만들어 냅니다. 로그인과 검색
        상태 변화도 실제로 처리하여 접근성 트리에 바로 반영합니다.

    * ``PlaywrightBrowserDriver``
        playwright 와 chromium 이 설치되어 있으면 진짜 브라우저를 사용해 화면을
        조작합니다. playwright 는 이 클래스 안에서만 나중에 불러오므로, 설치되어
        있지 않은 환경에서도 이 모듈 자체는 문제없이 열립니다.

``create_browser_driver`` 함수로 원하시는 방식을 골라 조작 장치를 만들 수 있습니다.
"""

from __future__ import annotations

import re
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Final

from PIL import Image, ImageDraw, ImageFont

from vision_qa.models import AccessibilityNode, BoundingBox

# 샘플 서버가 함께 있는 경우 진짜 문서 목록을 쓰고, 없는 경우를 대비해 빈 목록으로 대체합니다.
try:
    from vision_qa.sample_server import SAMPLE_DOCUMENTS
except ImportError:
    SAMPLE_DOCUMENTS = []


__all__ = [
    "BrowserDriver",
    "SelectorNotFoundError",
    "SimulatedBrowserDriver",
    "PlaywrightBrowserDriver",
    "create_browser_driver",
]


# ---------------------------------------------------------------------------
# 상수 정의
# ---------------------------------------------------------------------------

#: 모의 스크린샷의 가로 폭 (픽셀).
CANVAS_WIDTH: Final[int] = 960

#: 모의 스크린샷의 세로 폭 (픽셀).
CANVAS_HEIGHT: Final[int] = 640

#: 맨 위 머리띠 영역의 높이 (픽셀).
HEADER_HEIGHT: Final[int] = 56

#: 로그인 카드를 그릴 사각형 영역.
LOGIN_CARD_BOX: Final[BoundingBox] = BoundingBox(32, 104, 432, 360)

#: 검색 카드를 그릴 사각형 영역.
SEARCH_CARD_BOX: Final[BoundingBox] = BoundingBox(496, 104, 432, 480)

#: 어느 영역에도 속하지 않는 요소를 쌓아 그릴 시작 세로 좌표.
OTHER_START_Y: Final[int] = 476

#: 스크린샷 바탕 색.
BACKGROUND_COLOR: Final[tuple[int, int, int]] = (244, 246, 250)

#: 머리띠 배경 색.
HEADER_COLOR: Final[tuple[int, int, int]] = (30, 41, 59)

#: 머리띠 글자 색.
HEADER_TEXT_COLOR: Final[tuple[int, int, int]] = (248, 250, 252)

#: 카드 바탕 색.
CARD_COLOR: Final[tuple[int, int, int]] = (255, 255, 255)

#: 카드 테두리 색.
CARD_BORDER: Final[tuple[int, int, int]] = (203, 213, 225)

#: 카드 제목 글자 색.
TITLE_COLOR: Final[tuple[int, int, int]] = (51, 65, 85)

#: 요소 사각형 채움 색.
NODE_FILL: Final[tuple[int, int, int]] = (241, 245, 249)

#: 요소 사각형 테두리 색.
NODE_BORDER: Final[tuple[int, int, int]] = (148, 163, 184)

#: 요소 안 글자 색.
TEXT_COLOR: Final[tuple[int, int, int]] = (15, 23, 42)

#: 로그인 영역을 알아보는 데 쓰는 키워드 전체.
LOGIN_KEYWORDS: Final[tuple[str, ...]] = (
    "login",
    "signin",
    "sign-in",
    "username",
    "user",
    "account",
    "email",
    "password",
    "pass",
    "아이디",
    "사용자",
    "계정",
    "로그인",
    "비밀번호",
    "이메일",
)

#: 검색 영역을 알아보는 데 쓰는 키워드 전체.
SEARCH_KEYWORDS: Final[tuple[str, ...]] = (
    "search",
    "query",
    "find",
    "lookup",
    "result",
    "keyword",
    "retrieve",
    "검색",
    "조회",
    "결과",
)

#: 한국어를 그릴 수 있어 보이는 글꼴 파일 경로 후보들.
_FONT_CANDIDATES: Final[tuple[str, ...]] = (
    "C:/Windows/Fonts/malgun.ttf",
    "C:/Windows/Fonts/malgunbd.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothicCoding.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJKkr-Regular.otf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)

#: ``role=역할[name='이름']`` 형태의 선택자를 알아보는 정규식.
_ROLE_SELECTOR_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"role\s*=\s*([A-Za-z0-9_-]+)\s*(?:\[\s*name\s*=\s*['\"](.+?)['\"]\s*\])?"
)

#: ``태그[속성='값']`` 형태의 선택자를 알아보는 정규식.
_ATTRIBUTE_SELECTOR_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"([A-Za-z0-9_-]+)?\[\s*([\w-]+)\s*=\s*['\"](.+?)['\"]\s*\]"
)

#: playwright 로 조작 가능한 요소들을 한 번에 추려 내는 자바스크립트 코드.
_ACCESSIBILITY_QUERY_JS: Final[str] = """
() => {
    const interactiveTags = new Set(['a', 'button', 'input', 'select', 'textarea', 'option']);
    const results = [];
    const elements = document.querySelectorAll('body *');
    for (const element of elements) {
        const tag = element.tagName.toLowerCase();
        const explicitRole = (element.getAttribute('role') || '').trim();
        const isInteractive =
            interactiveTags.has(tag) ||
            explicitRole !== '' ||
            element.hasAttribute('onclick') ||
            element.tabIndex >= 0;
        if (!isInteractive) {
            continue;
        }
        const rect = element.getBoundingClientRect();
        const ariaLabel = element.getAttribute('aria-label') || '';
        const placeholder = element.getAttribute('placeholder') || '';
        let name = ariaLabel;
        if (!name) {
            name = (element.value || '').toString().trim();
        }
        if (!name) {
            name = (element.textContent || '').trim().slice(0, 120);
        }
        results.push({
            tag: tag,
            role: explicitRole || tag,
            name: name,
            text: (element.textContent || '').trim().slice(0, 240),
            id: element.id || '',
            testId: element.getAttribute('data-testid') || '',
            ariaLabel: ariaLabel,
            placeholder: placeholder,
            cssClasses: Array.from(element.classList),
            bbox: {
                x: Math.max(0, Math.round(rect.left + window.scrollX)),
                y: Math.max(0, Math.round(rect.top + window.scrollY)),
                width: Math.round(rect.width),
                height: Math.round(rect.height),
            },
            visible: rect.width > 0 && rect.height > 0,
        });
    }
    return results;
}
"""


# ---------------------------------------------------------------------------
# 사용자 지정 오류
# ---------------------------------------------------------------------------


class SelectorNotFoundError(RuntimeError):
    """페이지에서 선택자가 가리키는 요소를 찾지 못했을 때 던지는 오류.

    Attributes:
        selector: 찾지 못한 선택자 문자열.
        page_url: 요소를 찾던 페이지 주소.
    """

    def __init__(self, selector: str, page_url: str, message: str = "") -> None:
        """오류 객체를 만들고 선택자와 페이지 주소를 함께 기억시킵니다.

        Args:
            selector: 찾지 못한 선택자.
            page_url: 요소를 찾던 페이지 주소.
            message: 사람이 읽을 수 있는 오류 메시지. 비어 있으면 기본 메시지를 씁니다.
        """
        if not message:
            message = (
                f"선택자 '{selector}' 에 해당하는 요소를 "
                f"페이지 '{page_url}' 에서 찾지 못했습니다."
            )
        super().__init__(message)
        self.selector = selector
        self.page_url = page_url


# ---------------------------------------------------------------------------
# html 해석 도우미
# ---------------------------------------------------------------------------


class _DashboardHtmlParser(HTMLParser):
    """관심 있는 태그만 골라 기록하는 단순한 html 해석기.

    Attributes:
        records: 해석한 요소들을 순서대로 담은 딕셔너리 목록.
    """

    #: 기록으로 남길 태그 이름 전체.
    TRACKED_TAGS: Final[frozenset[str]] = frozenset(
        {"input", "button", "div", "h1", "h2", "p", "section", "form"}
    )

    #: 닫는 태그가 없는 빈 태그 이름 전체.
    VOID_TAGS: Final[frozenset[str]] = frozenset(
        {"input", "img", "br", "hr", "meta", "link"}
    )

    def __init__(self) -> None:
        """해석기를 만들고 저장용 목록과 열림 스택을 비웁니다."""
        super().__init__()
        self.records: list[dict[str, Any]] = []
        self._open_stack: list[int] = []

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        """시작 태그를 만나면 관심 있는 태그만 골라 기록에 남깁니다."""
        tag_lower = tag.lower()
        if tag_lower not in self.TRACKED_TAGS:
            return

        attribute_map: dict[str, str] = {
            name.lower(): (value if value is not None else "")
            for name, value in attrs
        }
        record: dict[str, Any] = {
            "tag": tag_lower,
            "attrs": attribute_map,
            "text": "",
        }
        self.records.append(record)

        # 빈 태그가 아니면 열림 스택에 넣어 안쪽 글자를 모을 수 있게 합니다.
        if tag_lower not in self.VOID_TAGS:
            self._open_stack.append(len(self.records) - 1)

    def handle_endtag(self, tag: str) -> None:
        """닫는 태그를 만나면 열려 있던 같은 태그를 기록에서 정리합니다."""
        tag_lower = tag.lower()
        if tag_lower in self.VOID_TAGS or tag_lower not in self.TRACKED_TAGS:
            return

        # 가장 안쪽의 같은 태그부터 스택에서 제거합니다.
        for position in range(len(self._open_stack) - 1, -1, -1):
            record_index = self._open_stack[position]
            if self.records[record_index]["tag"] == tag_lower:
                del self._open_stack[position:]
                break

    def handle_data(self, data: str) -> None:
        """태그 안의 글자를 가장 안쪽 열린 요소의 글자로 모읍니다."""
        if not self._open_stack:
            return
        record_index = self._open_stack[-1]
        self.records[record_index]["text"] += data


def _parse_html_records(html_text: str) -> list[dict[str, Any]]:
    """html 문서 문자열을 해석해 요소 기록 목록을 돌려줍니다.

    Args:
        html_text: 가져온 html 문서 문자열.

    Returns:
        관심 있는 태그들의 기록 목록.
    """
    parser = _DashboardHtmlParser()
    parser.feed(html_text)
    parser.close()
    return parser.records


def _structural_identity(record: dict[str, Any]) -> str:
    """요소의 id, 테스트 식별자, 클래스, 접근성 이름 등을 이어 붙인 문자열을 만듭니다.

    Args:
        record: 해석기에서 남긴 요소 기록.

    Returns:
        영역이나 역할을 판단할 때 쓰는 소문자 정체 문자열.
    """
    attrs = record["attrs"]
    parts = [
        attrs.get("id", ""),
        attrs.get("data-testid", ""),
        attrs.get("class", ""),
        attrs.get("aria-label", ""),
        attrs.get("placeholder", ""),
        attrs.get("name", ""),
    ]
    return " ".join(parts).lower()


def _resolve_role(record: dict[str, Any]) -> str:
    """태그와 속성을 보고 접근성 역할을 결정합니다.

    Args:
        record: 해석기에서 남긴 요소 기록.

    Returns:
        ``button``, ``textbox``, ``status`` 처럼 결정한 역할 문자열.
    """
    attrs = record["attrs"]
    tag = record["tag"]

    explicit_role = attrs.get("role", "").strip()
    if explicit_role:
        return explicit_role

    if tag == "button":
        return "button"

    if tag == "input":
        input_type = attrs.get("type", "text").strip().lower()
        if input_type in {"submit", "button", "reset", "image"}:
            return "button"
        if input_type == "search":
            return "searchbox"
        if input_type == "checkbox":
            return "checkbox"
        if input_type == "radio":
            return "radio"
        return "textbox"

    if tag == "section":
        return "region"
    if tag == "form":
        return "form"
    if tag in {"h1", "h2", "h3", "h4"}:
        return "heading"
    if tag == "p":
        return "paragraph"

    if tag == "div":
        structural = _structural_identity(record)
        status_words = ("status", "result", "panel", "상태", "결과")
        if any(word in structural for word in status_words):
            return "status"
        return "generic"

    return "generic"


def _detect_region(record: dict[str, Any]) -> str:
    """요소가 로그인 영역인지 검색 영역인지 판단합니다.

    Args:
        record: 해석기에서 남긴 요소 기록.

    Returns:
        ``"login"``, ``"search"``, ``"heading"``, ``"other"`` 중 하나.
    """
    tag = record["tag"]
    if tag in {"h1", "h2", "h3", "h4"}:
        return "heading"

    # 먼저 구조적인 정체성(id, 클래스 등)으로 판단하고, 그다음이 표시 글자입니다.
    structural = _structural_identity(record)
    if any(word in structural for word in SEARCH_KEYWORDS):
        return "search"
    if any(word in structural for word in LOGIN_KEYWORDS):
        return "login"

    text = " ".join(record.get("text", "").split()).lower()
    if any(word in text for word in SEARCH_KEYWORDS):
        return "search"
    if any(word in text for word in LOGIN_KEYWORDS):
        return "login"

    return "other"


def _element_height(node: AccessibilityNode, region: str) -> int:
    """역할과 영역을 보고 요소의 세로 크기를 정합니다.

    Args:
        node: 크기를 정할 접근성 노드.
        region: 노드가 속한 영역 이름.

    Returns:
        요소의 세로 크기 (픽셀).
    """
    if node.role == "status":
        return 220 if region == "search" else 120
    if node.role == "heading":
        return 28
    return 40


def _is_visual_element(node: AccessibilityNode) -> bool:
    """그림에 그리고 카드 안에 배치할 요소인지 판단합니다.

    Args:
        node: 판단할 접근성 노드.

    Returns:
        조작할 수 있거나 상태 패널이면 ``True``.
    """
    return node.is_interactive or node.role == "status"


# ---------------------------------------------------------------------------
# 글꼴 그리고 그림 그리기 도우미
# ---------------------------------------------------------------------------


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """한국어 글자까지 그릴 수 있는 글꼴을 찾아 적용합니다.

    시스템에 맞는 글꼴이 하나도 없으면 파이썬 기본 글꼴로 대체합니다.

    Args:
        size: 원하는 글자 크기 (픽셀).

    Returns:
        사용할 수 있는 글꼴 객체.
    """
    for font_path in _FONT_CANDIDATES:
        try:
            return ImageFont.truetype(font_path, size)
        except (OSError, IOError):
            continue
    return ImageFont.load_default()


def _font_supports_korean(font: object) -> bool:
    """현재 글꼴이 한국어를 그릴 수 있는지 추립니다.

    Args:
        font: 확인할 글꼴 객체.

    Returns:
        진짜 글꼴 파일이면 ``True``, 기본 점fffffff 글꼴이면 ``False``.
    """
    return isinstance(font, ImageFont.FreeTypeFont)


def _sanitize_text(text: str, supports_korean: bool) -> str:
    """글꼴이 한국어를 그리지 못하면 안전하지 않은 글자를 바꿔 오류를 막습니다.

    Args:
        text: 그리고 싶은 원본 글자.
        supports_korean: 글꼴이 한국어를 suport하는지 여부.

    Returns:
        그림 그리기에 안전한 글자.
    """
    if supports_korean:
        return text
    return text.encode("ascii", "replace").decode("ascii")


def _draw_text(
    draw: ImageDraw.ImageDraw,
    position: tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    color: tuple[int, int, int],
    supports_korean: bool,
) -> None:
    """글꼴 유무에 맞게 글자를 그림에 그립니다."""
    draw.text(position, _sanitize_text(text, supports_korean), fill=color, font=font)


# ---------------------------------------------------------------------------
# 브라우저 조작 장치 기본 규칙
# ---------------------------------------------------------------------------


class BrowserDriver(ABC):
    """브라우저를 조작하는 장치들이 모두 지켜야 하는 기본 규칙."""

    @property
    @abstractmethod
    def driver_name(self) -> str:
        """조작 장치의 이름을 돌려줍니다."""

    @abstractmethod
    def open_url(self, url: str) -> None:
        """주어진 주소의 화면을 엽니다."""

    @abstractmethod
    def fill_input(self, selector: str, value: str) -> None:
        """선택자가 가리키는 입력창에 글자를 채웁니다."""

    @abstractmethod
    def click_element(self, selector: str) -> None:
        """선택자가 가리키는 요소를 클릭합니다."""

    @abstractmethod
    def get_element_text(self, selector: str) -> str:
        """선택자가 가리키는 요소의 글자를 돌려줍니다."""

    @abstractmethod
    def capture_screenshot(self, output_path: Path) -> Path:
        """현재 화면의 그림을 파일로 저장하고 그 경로를 돌려줍니다."""

    @abstractmethod
    def extract_accessibility_tree(self) -> list[AccessibilityNode]:
        """조작할 수 있는 요소들의 접근성 정보를 목록으로 돌려줍니다."""

    @abstractmethod
    def get_console_errors(self) -> list[str]:
        """콘솔에 남은 오류 메시지 목록을 돌려줍니다."""

    @abstractmethod
    def close(self) -> None:
        """조작 장치를 종료하고 자원을 정리합니다."""


# ---------------------------------------------------------------------------
# 모의 브라우저 조작 장치
# ---------------------------------------------------------------------------


class SimulatedBrowserDriver(BrowserDriver):
    """실제 브라우저를 쓰지 않고도 데모를 돌려 주는 모의 조작 장치.

    ``urllib`` 로 진짜 html 문서를 가져오고, ``html.parser`` 로 태그를 해석하고,
    Pillow 로 진짜 png 그림 파일을 그려 냅니다. 로그인과 검색 동작도 실제로
    처리하여 접근성 트리에 바로 반영합니다.
    """

    def __init__(self) -> None:
        """모의 조작 장치를 만들고 내부 상태를 모두 비웁니다."""
        self._page_url = ""
        self._nodes: list[AccessibilityNode] = []
        self._node_region: dict[str, str] = {}
        self._laid_out_nodes: list[AccessibilityNode] = []
        self._input_values: dict[str, str] = {}
        self._login_status = ""
        self._search_results: list[Any] = []
        self._console_errors: list[str] = []

    @property
    def driver_name(self) -> str:
        """모의 조작 장치의 이름을 돌려줍니다."""
        return "simulated_local"

    # -- 화면 열기와 상태 초기화 ------------------------------------------

    def open_url(self, url: str) -> None:
        """주소를 열어 html 을 가져오고 요소 트리까지 만듭니다."""
        self._reset_state()
        self._page_url = url
        html_text = self._fetch_html(url)
        records = _parse_html_records(html_text)
        self._build_nodes(records)

    def _fetch_html(self, url: str) -> str:
        """주소에 http 로 접속해 html 문서를 문자열로 돌려줍니다."""
        try:
            with urllib.request.urlopen(url, timeout=5.0) as response:
                raw_bytes = response.read()
        except (urllib.error.URLError, OSError, ValueError) as fetch_error:
            message = f"화면을 불러오지 못했습니다: {url} / 오류: {fetch_error}"
            self._console_errors.append(message)
            raise RuntimeError(message) from fetch_error
        return raw_bytes.decode("utf-8", errors="replace")

    def _reset_state(self) -> None:
        """페이지와 함께 변하던 모든 상태를 초기화합니다."""
        self._page_url = ""
        self._nodes = []
        self._node_region = {}
        self._laid_out_nodes = []
        self._input_values = {}
        self._login_status = ""
        self._search_results = []
        self._console_errors = []

    # -- 요소 트리 만들기 --------------------------------------------------

    def _build_nodes(self, records: list[dict[str, Any]]) -> None:
        """해석된 요소 기록을 접근성 노드로 바꾸고 화면 배치를 정합니다."""
        self._nodes = []
        self._node_region = {}
        heading_nodes: list[AccessibilityNode] = []
        login_nodes: list[AccessibilityNode] = []
        search_nodes: list[AccessibilityNode] = []
        other_nodes: list[AccessibilityNode] = []

        for index, record in enumerate(records):
            node = self._create_node(record, index)
            region = _detect_region(record)
            self._nodes.append(node)
            self._node_region[node.node_id] = region

            if node.role == "heading":
                heading_nodes.append(node)
            elif _is_visual_element(node) and region == "login":
                login_nodes.append(node)
            elif _is_visual_element(node) and region == "search":
                search_nodes.append(node)
            elif _is_visual_element(node) and region == "other":
                other_nodes.append(node)

        self._layout(heading_nodes, login_nodes, search_nodes, other_nodes)
        self._laid_out_nodes = heading_nodes + login_nodes + search_nodes + other_nodes

    def _create_node(self, record: dict[str, Any], index: int) -> AccessibilityNode:
        """요소 기록 하나로부터 접근성 노드를 만들어 반환합니다."""
        attrs = record["attrs"]
        tag = record["tag"]
        text = " ".join(record["text"].split())
        role = _resolve_role(record)
        aria_label = attrs.get("aria-label", "").strip()
        placeholder = attrs.get("placeholder", "").strip()
        name = aria_label or text or placeholder

        return AccessibilityNode(
            node_id=f"node-{index:03d}",
            tag=tag,
            role=role,
            name=name,
            text=text,
            element_id=attrs.get("id", "").strip(),
            test_id=attrs.get("data-testid", "").strip(),
            aria_label=aria_label,
            placeholder=placeholder,
            css_classes=[item for item in attrs.get("class", "").split() if item],
            bbox=BoundingBox(0, 0, 400, 40),
            is_visible=True,
        )

    # -- 화면 배치 --------------------------------------------------------

    def _layout(
        self,
        heading_nodes: list[AccessibilityNode],
        login_nodes: list[AccessibilityNode],
        search_nodes: list[AccessibilityNode],
        other_nodes: list[AccessibilityNode],
    ) -> None:
        """영역별로 요소들을 깔끔하게 쌓아 위치를 정합니다."""
        self._layout_headings(heading_nodes)
        self._stack_in_card(login_nodes, LOGIN_CARD_BOX, "login")
        self._stack_in_card(search_nodes, SEARCH_CARD_BOX, "search")
        self._stack_other(other_nodes)

    def _layout_headings(self, nodes: list[AccessibilityNode]) -> None:
        """제목 요소들을 화면 맨 위에 쌓습니다."""
        current_y = HEADER_HEIGHT + 12
        for node in nodes:
            node.bbox = BoundingBox(32, current_y, CANVAS_WIDTH - 64, 28)
            current_y += 28 + 8

    def _stack_in_card(
        self,
        nodes: list[AccessibilityNode],
        card: BoundingBox,
        region: str,
    ) -> None:
        """카드 안에 요소들을 위쪽에서 아래로 정돈하여 쌓습니다."""
        current_y = card.y + 48
        width = card.width - 48
        for node in nodes:
            height = _element_height(node, region)
            node.bbox = BoundingBox(card.x + 24, current_y, width, height)
            current_y += height + 14

    def _stack_other(self, nodes: list[AccessibilityNode]) -> None:
        """어느 영역에도 속하지 않는 요소들을 화면 아래쪽에 쌓습니다."""
        current_y = OTHER_START_Y
        for node in nodes:
            node.bbox = BoundingBox(32, current_y, 432, 40)
            current_y += 40 + 12

    # -- 선택자 찾기 ------------------------------------------------------

    def find_node_by_selector(self, selector: str) -> AccessibilityNode | None:
        """선택자와 일치하는 접근성 노드를 찾아 반환합니다.

        다음 형태 선택자를 지원합니다.

        * ``#식별자``
        * ``.클래스``
        * ``[data-testid='값']`` 또는 ``태그[data-testid='값']``
        * ``[aria-label='값']`` 또는 ``태그[aria-label='값']``
        * ``role=역할[name='이름']``

        Args:
            selector: 찾고 싶은 선택자 문자열.

        Returns:
            선택자와 맞는 노드가 있으면 그 노드, 없으면 ``None``.
        """
        wanted = selector.strip()
        if not wanted:
            return None

        for node in self._nodes:
            if self._matches_selector(node, wanted):
                return node
        return None

    def _require_node(self, selector: str) -> AccessibilityNode:
        """선택자에 맞는 노드를 찾되, 없으면 오류를 던집니다."""
        node = self.find_node_by_selector(selector)
        if node is None:
            raise SelectorNotFoundError(selector, self._page_url)
        return node

    def _matches_selector(self, node: AccessibilityNode, selector: str) -> bool:
        """하나의 노드가 선택자와 맞는지 판단합니다."""
        if self._match_role_selector(node, selector):
            return True
        if self._match_attribute_selector(node, selector):
            return True
        if selector.startswith("#"):
            return node.element_id == selector[1:].strip()
        if selector.startswith("."):
            return selector[1:].strip() in node.css_classes
        return node.tag == selector.strip().lower()

    def _match_role_selector(
        self, node: AccessibilityNode, selector: str
    ) -> bool:
        """``role=역할[name='이름']`` 형태의 선택자와 맞는지 판단합니다."""
        match = _ROLE_SELECTOR_PATTERN.fullmatch(selector)
        if match is None:
            return False

        wanted_role = match.group(1).lower()
        if node.role.lower() != wanted_role:
            return False

        wanted_name = match.group(2)
        if wanted_name is None:
            return True

        target = wanted_name.strip().lower()
        candidates = [node.name, node.text, node.aria_label, node.placeholder]
        return any(
            candidate and target in candidate.lower() for candidate in candidates
        )

    def _match_attribute_selector(
        self, node: AccessibilityNode, selector: str
    ) -> bool:
        """``태그[속성='값']`` 형태의 선택자와 맞는지 판단합니다."""
        match = _ATTRIBUTE_SELECTOR_PATTERN.fullmatch(selector)
        if match is None:
            return False

        wanted_tag = (match.group(1) or "").lower()
        if wanted_tag and node.tag != wanted_tag:
            return False

        attribute_name = match.group(2).lower()
        attribute_value = match.group(3)
        return self._attribute_matches(node, attribute_name, attribute_value)

    def _attribute_matches(
        self, node: AccessibilityNode, attribute_name: str, attribute_value: str
    ) -> bool:
        """속성 이름에 따라 노드의 알맞은 항목과 값이 같은지 비교합니다."""
        if attribute_name == "data-testid":
            return node.test_id == attribute_value
        if attribute_name == "aria-label":
            return node.aria_label == attribute_value
        if attribute_name == "id":
            return node.element_id == attribute_value
        if attribute_name == "class":
            return attribute_value in node.css_classes
        if attribute_name == "name":
            return node.name == attribute_value
        if attribute_name == "placeholder":
            return node.placeholder == attribute_value
        return False

    # -- 조작 동작 --------------------------------------------------------

    def fill_input(self, selector: str, value: str) -> None:
        """입력창 선택자를 찾아 그 요소에 값을 기억합니다."""
        node = self._require_node(selector)
        self._input_values[node.node_id] = value

    def click_element(self, selector: str) -> None:
        """버튼 선택자를 찾아 로그인 또는 검색 동작을 수행합니다."""
        node = self._require_node(selector)

        explicit_login = (
            node.test_id == "login-submit-btn" or node.element_id == "login-btn"
        )
        explicit_search = (
            node.test_id == "search-submit-btn"
            or node.element_id == "search-submit-v2"
        )

        if explicit_login or self._looks_like_login_button(node):
            self._perform_login()
        elif explicit_search or self._looks_like_search_button(node):
            self._perform_search()

    def get_element_text(self, selector: str) -> str:
        """요소의 글자를 돌려줍니다. 입력창이라면 현재 값을 돌려줍니다."""
        node = self._require_node(selector)
        if node.role in {"textbox", "searchbox"}:
            return self._input_values.get(node.node_id, node.text)
        return node.text

    # -- 로그인과 검색 상태 변화 ------------------------------------------

    def _looks_like_login_button(self, node: AccessibilityNode) -> bool:
        """이 버튼이 로그인 버튼처럼 보이는지 판단합니다."""
        if node.role != "button":
            return False

        region = self._node_region.get(node.node_id, "")
        if region == "login":
            return True

        identity = self._identity_of(node)
        if any(word in identity for word in ("login", "signin", "sign-in")):
            return True

        return "로그인" in node.text or "로그인" in node.name

    def _looks_like_search_button(self, node: AccessibilityNode) -> bool:
        """이 버튼이 검색 버튼처럼 보이는지 판단합니다."""
        if node.role != "button":
            return False

        region = self._node_region.get(node.node_id, "")
        if region == "search":
            return True

        identity = self._identity_of(node)
        if any(word in identity for word in ("search", "query", "find", "lookup")):
            return True

        return "검색" in node.text or "검색" in node.name

    def _identity_of(self, node: AccessibilityNode) -> str:
        """노드를 구분할 수 있는 문자열을 이어 붙입니다."""
        parts = [
            node.element_id,
            node.test_id,
            node.aria_label,
            node.placeholder,
            node.name,
            " ".join(node.css_classes),
        ]
        return " ".join(parts).lower()

    def _perform_login(self) -> None:
        """로그인 버튼을 눌렀을 때의 상태 변화를 반영합니다."""
        username = self._find_username_value()
        if username:
            message = f"로그인 완료: {username}"
        else:
            message = "로그인 완료"

        self._login_status = message
        status_node = self._find_status_node("login")
        if status_node is not None:
            status_node.text = message

    def _perform_search(self) -> None:
        """검색 버튼을 눌렀을 때의 상태 변화를 반영합니다."""
        query = self._find_search_query()
        matched_documents = self._filter_documents(query)
        self._search_results = matched_documents

        result_text = self._format_search_results(query, matched_documents)
        status_node = self._find_status_node("search")
        if status_node is not None:
            status_node.text = result_text

    def _find_username_value(self) -> str:
        """사용자 이름 입력창에 들어 있는 값을 찾습니다."""
        fallback_value = ""
        for node in self._nodes:
            if node.role != "textbox":
                continue

            identity = self._identity_of(node)
            if "pass" in identity:
                continue

            value = self._input_values.get(node.node_id, "")
            region = self._node_region.get(node.node_id, "")
            if region == "login" and not fallback_value:
                fallback_value = value

            user_words = ("user", "account", "email", "login", "signin", "sign-in")
            if any(word in identity for word in user_words):
                return value

        return fallback_value

    def _find_search_query(self) -> str:
        """검색 입력창에 들어 있는 값을 찾습니다."""
        for node in self._nodes:
            if node.role not in {"textbox", "searchbox"}:
                continue

            identity = self._identity_of(node)
            region = self._node_region.get(node.node_id, "")
            if region == "search" or any(
                word in identity for word in ("search", "query", "keyword", "find")
            ):
                return self._input_values.get(node.node_id, "")

        return ""

    def _find_status_node(self, kind: str) -> AccessibilityNode | None:
        """로그인 상태나 검색 결과 패널 노드를 찾습니다."""
        for node in self._nodes:
            region = self._node_region.get(node.node_id, "")
            identity = self._identity_of(node)

            if kind == "login":
                if node.test_id == "login-status" or (
                    node.role == "status" and (region == "login" or "login" in identity)
                ):
                    return node
            if kind == "search":
                if node.test_id == "search-result-panel" or node.element_id == "search-results":
                    return node
                if node.role in {"status", "region"} and ("result" in identity or "search-result" in identity):
                    return node

        return None

    def _filter_documents(self, query: str) -> list[Any]:
        """검색어와 맞는 문서만 골라냅니다."""
        search_term = query.strip().lower()
        if not search_term:
            return list(SAMPLE_DOCUMENTS)

        matched: list[Any] = []
        for document in SAMPLE_DOCUMENTS:
            if search_term in self._document_to_text(document).lower():
                matched.append(document)
        return matched

    def _document_to_text(self, document: Any) -> str:
        """문서 하나에서 검색에 쓸 수 있는 글자 전체를 뽑아냅니다."""
        if isinstance(document, str):
            return document

        if isinstance(document, dict):
            parts = [
                str(value)
                for value in document.values()
                if isinstance(value, (str, int, float))
            ]
            return " ".join(parts)

        title = getattr(document, "title", None)
        body = getattr(document, "body", None) or getattr(document, "content", None)
        if isinstance(title, str) and isinstance(body, str):
            return f"{title} {body}"
        if isinstance(title, str):
            return title
        if isinstance(body, str):
            return body

        return str(document)

    def _format_search_results(self, query: str, documents: list[Any]) -> str:
        """검색 결과를 패널에 보여 줄 문자열로 만듭니다."""
        if not query.strip():
            return f"전체 문서 {len(documents)}건"

        summaries = [self._document_summary(document) for document in documents]
        if not summaries:
            return f"'{query}' 검색 결과 없음"

        lines = [f"'{query}' 검색 결과 {len(summaries)}건"]
        lines.extend(f"- {summary}" for summary in summaries)
        return "\n".join(lines)

    def _document_summary(self, document: Any) -> str:
        """문서 하나를 짧은 한 줄 요약으로 바꿔 줍니다."""
        if isinstance(document, str):
            return document

        if isinstance(document, dict):
            for key in ("title", "name", "heading", "subject"):
                value = document.get(key)
                if isinstance(value, str) and value:
                    return value
            for value in document.values():
                if isinstance(value, (str, int, float)) and value:
                    return str(value)
            return str(document)

        title = getattr(document, "title", None)
        if isinstance(title, str) and title:
            return title

        return str(document)

    # -- 접근성 트리, 콘솔, 종료 ------------------------------------------

    def extract_accessibility_tree(self) -> list[AccessibilityNode]:
        """조작할 수 있거나 중요한 영역의 노드만 골라 돌려줍니다."""
        landmark_roles = {
            "region",
            "status",
            "form",
            "banner",
            "main",
            "navigation",
            "heading",
        }
        return [
            node
            for node in self._nodes
            if node.is_interactive or node.role in landmark_roles
        ]

    def get_console_errors(self) -> list[str]:
        """수집해 둔 오류 메시지 목록을 돌려줍니다."""
        return list(self._console_errors)

    def close(self) -> None:
        """모든 상태를 정리합니다."""
        self._reset_state()

    # -- 그림 찍기 --------------------------------------------------------

    def capture_screenshot(self, output_path: Path) -> Path:
        """현재 화면을 png 그림 파일로 그리고 저장합니다."""
        output_path.parent.mkdir(parents=True, exist_ok=True)

        image = Image.new("RGB", (CANVAS_WIDTH, CANVAS_HEIGHT), BACKGROUND_COLOR)
        draw = ImageDraw.Draw(image)
        title_font = _load_font(18)
        body_font = _load_font(13)
        supports_korean = _font_supports_korean(title_font)

        # 머리띠
        draw.rectangle(
            [0, 0, CANVAS_WIDTH, HEADER_HEIGHT], fill=HEADER_COLOR
        )
        _draw_text(
            draw,
            (20, 16),
            "Local Vision QA Dashboard",
            title_font,
            HEADER_TEXT_COLOR,
            supports_korean,
        )

        # 카드 바탕과 제목
        login_title = "로그인" if supports_korean else "Login"
        search_title = "검색" if supports_korean else "Search"
        self._draw_card(draw, LOGIN_CARD_BOX, login_title, body_font, supports_korean)
        self._draw_card(
            draw, SEARCH_CARD_BOX, search_title, body_font, supports_korean
        )

        # 배치된 요소들
        for node in self._laid_out_nodes:
            self._draw_node(draw, node, body_font, supports_korean)

        image.save(output_path, format="PNG")
        return output_path

    def _draw_card(
        self,
        draw: ImageDraw.ImageDraw,
        card: BoundingBox,
        title: str,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        supports_korean: bool,
    ) -> None:
        """카드 모양의 큰 바탕과 제목을 그립니다."""
        draw.rectangle(
            [card.x, card.y, card.x + card.width, card.y + card.height],
            fill=CARD_COLOR,
            outline=CARD_BORDER,
            width=2,
        )
        _draw_text(
            draw, (card.x + 24, card.y + 14), title, font, TITLE_COLOR, supports_korean
        )

    def _draw_node(
        self,
        draw: ImageDraw.ImageDraw,
        node: AccessibilityNode,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        supports_korean: bool,
    ) -> None:
        """요소 하나를 사각형과 글자로 그림에 그립니다."""
        box = node.bbox
        draw.rectangle(
            [box.x, box.y, box.x + box.width, box.y + box.height],
            fill=NODE_FILL,
            outline=NODE_BORDER,
            width=1,
        )

        label = self._node_display_label(node)
        text_x = box.x + 10

        if node.role in {"textbox", "searchbox"}:
            value = self._input_values.get(node.node_id, "")
            shown = value if value else node.placeholder
            text = f"{label}: {shown}" if shown else label
            _draw_text(
                draw, (text_x, box.y + 12), text, font, TEXT_COLOR, supports_korean
            )
        elif node.role == "button":
            _draw_text(
                draw,
                (text_x, box.y + 12),
                node.text or label,
                font,
                TEXT_COLOR,
                supports_korean,
            )
        elif node.role == "status":
            self._draw_multiline(
                draw,
                (text_x, box.y + 12),
                node.text or label,
                font,
                TEXT_COLOR,
                supports_korean,
                box.width - 20,
            )
        else:
            _draw_text(
                draw,
                (text_x, box.y + 12),
                label or node.text,
                font,
                TEXT_COLOR,
                supports_korean,
            )

    def _node_display_label(self, node: AccessibilityNode) -> str:
        """요소를 부를 때 쓸 이름 하나를 고릅니다."""
        return (
            node.test_id
            or node.element_id
            or node.aria_label
            or node.name
            or node.placeholder
            or node.tag
        )

    def _draw_multiline(
        self,
        draw: ImageDraw.ImageDraw,
        position: tuple[int, int],
        text: str,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        color: tuple[int, int, int],
        supports_korean: bool,
        max_width: int,
    ) -> None:
        """긴 글자를 여러 줄로 나눠서 그립니다."""
        safe_text = _sanitize_text(text, supports_korean)
        text_x, text_y = position
        line_y = text_y
        for line in self._wrap_text(safe_text, font, max_width):
            draw.text((text_x, line_y), line, fill=color, font=font)
            line_y += 16

    def _wrap_text(
        self,
        text: str,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        max_width: int,
    ) -> list[str]:
        """주어진 폭에 맞게 글자를 여러 줄로 나눕니다."""
        lines: list[str] = []
        for paragraph in text.split("\n"):
            current_line = ""
            for character in paragraph:
                candidate = current_line + character
                if (
                    self._measure_text(font, candidate) > max_width
                    and current_line
                ):
                    lines.append(current_line)
                    current_line = character
                else:
                    current_line = candidate
            lines.append(current_line)
        return lines

    def _measure_text(
        self,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        text: str,
    ) -> float:
        """글자의 대략적인 너비를 픽셀로 측정합니다."""
        get_length = getattr(font, "getlength", None)
        if callable(get_length):
            try:
                return float(get_length(text))
            except (TypeError, ValueError):
                pass
        return len(text) * 7.0


# ---------------------------------------------------------------------------
# playwright 브라우저 조작 장치
# ---------------------------------------------------------------------------


class PlaywrightBrowserDriver(BrowserDriver):
    """playwright 의 chromium 브라우저를 사용해 화면을 직접 조작하는 장치.

    playwright 는 이 클래스 안에서만 나중에 불러오므로, playwright 가 설치되어
    있지 않은 환경에서도 이 모듈 자체는 문제없이 열립니다.
    """

    def __init__(self, headless: bool = True, timeout_ms: int = 3000) -> None:
        """playwright 를 불러오고 chromium 브라우저를 시작합니다.

        Args:
            headless: 화면 없이 동작할지 여부.
            timeout_ms: 요소 등을 기다리는 최대 시간 (밀리초).

        Raises:
            RuntimeError: playwright 를 불러올 수 없거나 chromium 을 시작하지
                못하면 발생합니다.
        """
        try:
            from playwright.sync_api import (
                TimeoutError as PlaywrightTimeoutError,
                sync_playwright,
            )
        except ImportError as import_error:
            raise RuntimeError(
                "playwright 를 사용할 수 없습니다. 아래 명령으로 설치해 주세요: "
                "pip install playwright && playwright install chromium"
            ) from import_error

        self._playwright_timeout_error: type[Exception] = PlaywrightTimeoutError
        self._headless = headless
        self._timeout_ms = timeout_ms
        self._console_errors: list[str] = []
        self._current_url = ""
        self._playwright: Any = None
        self._browser: Any = None
        self._page: Any = None

        try:
            self._playwright = sync_playwright().start()
            self._browser = self._playwright.chromium.launch(headless=headless)
            self._page = self._browser.new_page()
            self._page.set_default_timeout(timeout_ms)
            self._page.on("console", self._handle_console_message)
            self._page.on("pageerror", self._handle_page_error)
        except Exception as launch_error:
            self._safe_close()
            raise RuntimeError(
                "chromium 브라우저를 시작하지 못했습니다. "
                "'playwright install chromium' 명령으로 브라우저를 설치했는지 "
                f"확인해 주세요. 세부 오류: {launch_error}"
            ) from launch_error

    @property
    def driver_name(self) -> str:
        """조작 장치 이름을 돌려줍니다."""
        return "playwright_chromium"

    def open_url(self, url: str) -> None:
        """주소를 열어 화면을 보여줍니다."""
        self._current_url = url
        try:
            self._page.goto(url, timeout=self._timeout_ms)
        except Exception as navigation_error:
            raise RuntimeError(
                f"화면을 열지 못했습니다: {url} / 오류: {navigation_error}"
            ) from navigation_error

    def fill_input(self, selector: str, value: str) -> None:
        """선택자가 가리키는 입력창에 글자를 채웁니다."""
        try:
            self._resolve_locator(selector).fill(value)
        except self._playwright_timeout_error as timeout_error:
            raise self._selector_not_found_error(selector) from timeout_error

    def click_element(self, selector: str) -> None:
        """선택자가 가리키는 요소를 클릭합니다."""
        try:
            self._resolve_locator(selector).click()
        except self._playwright_timeout_error as timeout_error:
            raise self._selector_not_found_error(selector) from timeout_error

    def get_element_text(self, selector: str) -> str:
        """선택자가 가리키는 요소의 글자를 돌려줍니다."""
        try:
            return self._resolve_locator(selector).inner_text()
        except self._playwright_timeout_error as timeout_error:
            raise self._selector_not_found_error(selector) from timeout_error

    def capture_screenshot(self, output_path: Path) -> Path:
        """현재 화면 전체를 png 파일로 저장합니다."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        self._page.screenshot(path=str(output_path), full_page=True)
        return output_path

    def extract_accessibility_tree(self) -> list[AccessibilityNode]:
        """브라우저 안의 조작 가능한 요소들을 접근성 노드로 바꿔 돌려줍니다."""
        raw_items = self._page.evaluate(_ACCESSIBILITY_QUERY_JS)
        nodes: list[AccessibilityNode] = []
        for index, raw_item in enumerate(raw_items):
            nodes.append(self._node_from_playwright(raw_item, index))
        return nodes

    def get_console_errors(self) -> list[str]:
        """콘솔에 모인 오류 메시지 목록을 돌려줍니다."""
        return list(self._console_errors)

    def close(self) -> None:
        """브라우저와 playwright 를 종료합니다."""
        self._safe_close()

    # -- 내부 도우미 ------------------------------------------------------

    def _resolve_locator(self, selector: str) -> Any:
        """선택자를 playwright 의 locator 객체로 바꿔 줍니다."""
        cleaned = selector.strip()
        role_match = _ROLE_SELECTOR_PATTERN.fullmatch(cleaned)
        if role_match is not None:
            role_name = role_match.group(1)
            accessible_name = role_match.group(2)
            if accessible_name is not None:
                return self._page.get_by_role(role_name, name=accessible_name)
            return self._page.get_by_role(role_name)
        return self._page.locator(cleaned)

    def _selector_not_found_error(self, selector: str) -> SelectorNotFoundError:
        """선택자를 찾지 못했을 때 쓸 오류 객체를 만듭니다."""
        return SelectorNotFoundError(selector, self._current_url)

    def _handle_console_message(self, message: Any) -> None:
        """콘솔 메시지 가운데 오류인 것만 골라 기억해 둡니다."""
        try:
            if message.type == "error":
                self._console_errors.append(message.text)
        except Exception:
            # 콘솔 객체 구조에 의존하지 않고 조용히 넘어갑니다.
            pass

    def _handle_page_error(self, error: Any) -> None:
        """페이지에서 발생한 자바스크립트 오류를 기억해 둡니다."""
        self._console_errors.append(str(error))

    def _safe_close(self) -> None:
        """열어 둔 페이지, 브라우저, playwright 를 안전하게 종료합니다."""
        if self._page is not None:
            try:
                self._page.close()
            except Exception:
                pass
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass

        self._page = None
        self._browser = None
        self._playwright = None

    def _node_from_playwright(
        self, raw_item: dict[str, Any], index: int
    ) -> AccessibilityNode:
        """playwright 가 돌려준 요소 정보 딕셔너리를 접근성 노드로 바꿉니다."""
        box_data = raw_item.get("bbox", {})
        bounding_box = BoundingBox(
            int(box_data.get("x", 0)),
            int(box_data.get("y", 0)),
            int(box_data.get("width", 0)),
            int(box_data.get("height", 0)),
        )
        return AccessibilityNode(
            node_id=f"playwright-node-{index:03d}",
            tag=raw_item.get("tag", ""),
            role=raw_item.get("role", ""),
            name=raw_item.get("name", ""),
            text=raw_item.get("text", ""),
            element_id=raw_item.get("id", ""),
            test_id=raw_item.get("testId", ""),
            aria_label=raw_item.get("ariaLabel", ""),
            placeholder=raw_item.get("placeholder", ""),
            css_classes=list(raw_item.get("cssClasses", [])),
            bbox=bounding_box,
            is_visible=bool(raw_item.get("visible", True)),
        )


# ---------------------------------------------------------------------------
# 조작 장치 만들기
# ---------------------------------------------------------------------------


def create_browser_driver(
    driver_mode: str = "auto", headless: bool = True
) -> BrowserDriver:
    """원하시는 방식에 따라 브라우저 조작 장치를 만들어 줍니다.

    Args:
        driver_mode: ``"simulated"``, ``"playwright"``, ``"auto"`` 중 하나.
        headless: playwright 를 쓸 때 화면 없이 동작할지 여부.

    Returns:
        만들어진 브라우저 조작 장치.

    Raises:
        ValueError: 지원하지 않는 모드 이름이 주어지면 발생합니다.
    """
    normalized_mode = driver_mode.strip().lower()

    if normalized_mode == "simulated":
        return SimulatedBrowserDriver()

    if normalized_mode == "playwright":
        return PlaywrightBrowserDriver(headless=headless)

    if normalized_mode == "auto":
        # playwright 나 chromium 을 쓸 수 있으면 그쪽을, 못 쓰면 모의 장치를 씁니다.
        try:
            return PlaywrightBrowserDriver(headless=headless)
        except Exception:
            return SimulatedBrowserDriver()

    raise ValueError(
        f"지원하지 않는 브라우저 모드입니다: {driver_mode} "
        f"(사용 가능: simulated, playwright, auto)"
    )
