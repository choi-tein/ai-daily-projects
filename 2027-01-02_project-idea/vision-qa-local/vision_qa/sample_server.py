"""로컬 데모 대시보드 웹 서버.

이 모듈은 외부 네트워크 연결 없이 127.0.0.1 로컬 환경에서만 동작하는
'로컬 AI QA 데모 대시보드' 페이지를 제공합니다.
로그인 영역과 문서 검색 영역을 갖춘 정적 페이지를 즉석에서 만들어 serving 하므로,
Playwright 기반 종단 간 테스트나 시뮬레이션 브라우저 드라이버 테스트를
항상 동일한 조건으로 실행할 수 있습니다.

사용 예시::

    from vision_qa.sample_server import LocalSampleWebServer

    with LocalSampleWebServer() as base_url:
        print(base_url)  # 예: http://127.0.0.1:52341

포트 번호는 기본값 0으로 전달하면 운영체제가 빈 포트를 자동으로 찾아 대입합니다.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Final

__all__ = [
    "SAMPLE_DOCUMENTS",
    "SampleDocument",
    "LocalSampleWebServer",
    "build_sample_dashboard_html",
]


@dataclass(frozen=True, slots=True)
class SampleDocument:
    """데모 페이지에서 검색 대상이 되는 단일 문서를 나타내는 자료형."""

    title: str
    tags: tuple[str, ...]


#: 검색 테스트에서 사용하는 데모 문서 목록.
SAMPLE_DOCUMENTS: Final[list[SampleDocument]] = [
    SampleDocument(
        title="RTX 4090 CUDA 양자화 가이드",
        tags=("CUDA", "양자화", "GGUF", "VRAM"),
    ),
    SampleDocument(
        title="로컬 VLM 기반 UI 테스트 자동화",
        tags=("VLM", "Playwright", "QA"),
    ),
    SampleDocument(
        title="OCR 전처리 및 추론 파이프라인 최적화",
        tags=("OCR", "배치", "지연시간"),
    ),
]

#: 응답해 주는 경로 목록. 이 외의 경로는 404 로 응답합니다.
_SERVED_PATHS: Final[frozenset[str]] = frozenset({"/", "/index.html"})

# HTML 템플릿. 중괄호가 많이 들어 가는 CSS/JS 를 f-string 으로 처리하면
# 가독성이 떨어지므로, 문서 목록만 자리표시자로 바꿔 끼우는 방식을 사용합니다.
_DASHBOARD_HTML_TEMPLATE: Final[str] = """<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>로컬 AI QA 데모 대시보드</title>
  <style>
    :root {
      color-scheme: light;
      --배경: #f4f6fb;
      --card: #ffffff;
      --text: #1f2933;
      --muted: #6b7280;
      --accent: #2563eb;
      --accent-dark: #1d4ed8;
      --border: #d7dce5;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 32px 16px;
      background: var(--배경);
      color: var(--text);
      font-family: "Apple SD Gothic Neo", "Malgun Gothic", sans-serif;
    }
    .dashboard { max-width: 720px; margin: 0 auto; }
    .dashboard h1 { font-size: 1.6rem; margin: 0 0 24px; }
    .panel {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px;
      margin-bottom: 20px;
    }
    .panel h2 { font-size: 1.1rem; margin: 0 0 12px; }
    label { display: block; font-size: 0.9rem; color: var(--muted); margin-bottom: 4px; }
    input {
      width: 100%;
      padding: 10px 12px;
      margin-bottom: 12px;
      border: 1px solid var(--border);
      border-radius: 8px;
      font-size: 1rem;
      color: var(--text);
    }
    button {
      background: var(--accent);
      color: #ffffff;
      border: none;
      border-radius: 8px;
      padding: 10px 18px;
      font-size: 1rem;
      cursor: pointer;
    }
    button:hover { background: var(--accent-dark); }
    #login-status,
    #search-results {
      margin-top: 12px;
      padding: 10px 12px;
      border-radius: 8px;
      background: #eef2ff;
      font-size: 0.95rem;
    }
    #search-results ul { margin: 0; padding-left: 20px; }
    #search-results li { margin-bottom: 6px; }
  </style>
</head>
<body>
  <main class="dashboard">
    <h1>로컬 AI QA 데모 대시보드</h1>

    <section class="panel" role="region" aria-label="로그인 영역">
      <h2>로그인</h2>
      <label for="username">아이디</label>
      <input
        id="username"
        data-testid="username-input"
        type="text"
        aria-label="사용자 아이디"
        placeholder="아이디 입력"
        autocomplete="off">
      <label for="password">비밀번호</label>
      <input
        id="password"
        data-testid="password-input"
        type="password"
        aria-label="비밀번호"
        placeholder="비밀번호 입력"
        autocomplete="off">
      <button
        id="login-btn"
        data-testid="login-submit-btn"
        type="button"
        role="button"
        aria-label="로그인 실행">로그인</button>
      <div id="login-status" data-testid="login-status" role="status">로그인 필요</div>
    </section>

    <section class="panel" role="region" aria-label="문서 검색 영역">
      <h2>문서 검색</h2>
      <label for="search-input">검색어</label>
      <input
        id="search-input"
        data-testid="search-query-input"
        type="text"
        aria-label="문서 검색어 입력"
        placeholder="검색어를 입력하세요"
        autocomplete="off">
      <!--
        주의: 검색 버튼의 id 는 UI 개편 후 'search-submit-v2' 로 변경되었습니다.
        구버전 셀렉터 실패 시 자동 복구 시나리오를 확인할 수 있습니다.
      -->
      <button
        id="search-submit-v2"
        data-testid="search-submit-btn"
        type="button"
        role="button"
        aria-label="문서 검색 실행">검색 실행</button>
      <div
        id="search-results"
        data-testid="search-result-panel"
        role="region"
        aria-label="검색 결과 패널">검색 전입니다.</div>
    </section>
  </main>

  <script>
    const SAMPLE_DOCUMENTS = __DOCUMENTS_JSON__;

    function readTrimmedValue(elementId) {
      const element = document.getElementById(elementId);
      if (element === null) {
        return "";
      }
      return element.value.trim();
    }

    function writeText(elementId, message) {
      const element = document.getElementById(elementId);
      if (element !== null) {
        element.textContent = message;
      }
    }

    function handleLoginClick() {
      const username = readTrimmedValue("username");
      const password = readTrimmedValue("password");
      if (username === "" || password === "") {
        writeText("login-status", "아이디와 비밀번호를 모두 입력해 주세요.");
        return;
      }
      writeText("login-status", "로그인 완료: " + username);
    }

    function filterDocuments(query) {
      const loweredQuery = query.toLowerCase();
      return SAMPLE_DOCUMENTS.filter(function (item) {
        const searchableText = [item.title].concat(item.tags).join(" ").toLowerCase();
        return searchableText.includes(loweredQuery);
      });
    }

    function handleSearchClick() {
      const query = readTrimmedValue("search-input");
      const matchedItems = filterDocuments(query);
      const panel = document.getElementById("search-results");
      if (panel === null) {
        return;
      }
      if (matchedItems.length === 0) {
        panel.textContent = "검색 결과가 없습니다.";
        return;
      }
      panel.textContent = "";
      const resultList = document.createElement("ul");
      for (const item of matchedItems) {
        const listItem = document.createElement("li");
        listItem.textContent = item.title;
        resultList.appendChild(listItem);
      }
      panel.appendChild(resultList);
    }

    document.getElementById("login-btn").addEventListener("click", handleLoginClick);
    document.getElementById("search-submit-v2").addEventListener("click", handleSearchClick);
  </script>
</body>
</html>
"""


def build_sample_dashboard_html() -> str:
    """데모 대시보드 전체를 담은 HTML5 문자열을 만들어 반환합니다.

    Returns:
        인라인 CSS 와 인라인 JavaScript 가 모두 포함된 완성된 HTML 문서 문자열.
    """
    document_payload = [
        {"title": item.title, "tags": list(item.tags)}
        for item in SAMPLE_DOCUMENTS
    ]
    documents_json = json.dumps(document_payload, ensure_ascii=False)
    return _DASHBOARD_HTML_TEMPLATE.replace("__DOCUMENTS_JSON__", documents_json)


#: 모듈을 처음 불러올 때 한 번만 만들어 재사용합니다.
_DASHBOARD_HTML: Final[str] = build_sample_dashboard_html()


class _DashboardRequestHandler(BaseHTTPRequestHandler):
    """데모 대시보드 페이지를 응답하는 요청 처리기."""

    server_version: Final[str] = "LocalSampleWebServer/1.0"
    sys_version: Final[str] = ""

    def do_GET(self) -> None:  # noqa: N802 - 표준 라이브러리 메서드 이름을 따릅니다.
        """GET 요청을 처리합니다. 대시보드 경로만 200 으로 응답합니다."""
        path = self.path.split("?", 1)[0]
        if path not in _SERVED_PATHS:
            self._send_text_response(
                status=HTTPStatus.NOT_FOUND,
                message="요청한 경로를 찾을 수 없습니다.",
            )
            return

        body = _DASHBOARD_HTML.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_text_response(self, status: HTTPStatus, message: str) -> None:
        """짧은 평문 메시지를 짧은 응답 본문으로 보냅니다."""
        body = message.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, message_format: str, *args: object) -> None:  # noqa: A002
        """기본 오류 출력 방식을 비활성화해 로그 소음을 없앱니다."""
        return


class LocalSampleWebServer:
    """로컬 데모 대시보드를 서빙하는 스레드 기반 웹 서버.

    ``with`` 문으로 사용하면 서버 종료 처리를 자동으로 수행합니다::

        with LocalSampleWebServer() as base_url:
            ...
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        """서버 객체를 초기화하지만 아직 포트를 열지 않습니다.

        Args:
            host: 바인딩할 호스트 주소. 기본값은 로컬 전용 주소입니다.
            port: 바인딩할 포트 번호. 0 이면 운영체제가 빈 포트를 자동 선택합니다.
        """
        self._host = host
        self._requested_port = port
        self._http_server: ThreadingHTTPServer | None = None
        self._worker_thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        """실제로 바인딩된 접근 주소를 반환합니다. 예: ``http://127.0.0.1:52341``."""
        if self._http_server is None:
            raise RuntimeError("아직 서버가 시작되지 않았습니다. start() 를 먼저 호출하세요.")
        host, port = self._http_server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> str:
        """백그라운드 스레드에서 서버를 시작하고 접근 주소를 반환합니다."""
        if self._http_server is not None:
            return self.base_url

        self._http_server = ThreadingHTTPServer(
            (self._host, self._requested_port),
            _DashboardRequestHandler,
        )
        self._http_server.daemon_threads = True

        self._worker_thread = threading.Thread(
            target=self._http_server.serve_forever,
            name="local-sample-web-server",
            daemon=True,
        )
        self._worker_thread.start()
        return self.base_url

    def stop(self) -> None:
        """서버를 멈추고 소리를 정리합니다. 이미 stopped 되어 있어도 안전합니다."""
        if self._http_server is None:
            return

        self._http_server.shutdown()
        self._http_server.server_close()
        self._http_server = None

        if self._worker_thread is not None:
            self._worker_thread.join(timeout=5.0)
            self._worker_thread = None

    def __enter__(self) -> str:
        """``with`` 문 진입 시 서버를 시작하고 접근 주소를 돌려줍니다."""
        return self.start()

    def __exit__(
        self,
        error_type: type[BaseException] | None,
        error_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """``with`` 문 종료 시 서버를 확실히 멈춥니다."""
        self.stop()


if __name__ == "__main__":
    with LocalSampleWebServer() as running_url:
        print(f"로컬 데모 대시보드가 실행 중입니다: {running_url}")
        print("종료하려면 Ctrl + C 를 누르세요.")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            print("서버를 종료합니다.")
