"""로컬 OpenAI 호환 LLM API 클라이언트와 응답 정제 도우미 모듈."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

DEFAULT_API_BASE_URL = "http://127.0.0.1:5712/v1"
DEFAULT_MODEL_NAME = "qwen4-35b-a3b-gsq-rco-q3_k_xl"
DEFAULT_TIMEOUT_SECONDS = 120.0

_FENCE_BLOCK_PATTERN = re.compile(r"```(?:sql|duckdb)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_BULLET_PREFIX_PATTERN = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")


@dataclass(frozen=True)
class LLMConfig:
    """로컬 OpenAI 호환 LLM API 접속 설정."""

    base_url: str = DEFAULT_API_BASE_URL
    model: str = DEFAULT_MODEL_NAME
    api_key: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


def extract_sql_block(raw_text: str) -> str:
    """LLM 응답 문자열에서 마크다운 코드 펜스를 제거하고 순수 SQL만 추출합니다."""
    text = raw_text.strip()
    if not text:
        return ""

    match = _FENCE_BLOCK_PATTERN.search(text)
    if match:
        return match.group(1).strip()

    # 펜스가 없더라도 앞뒤에 붙은 설명 문장을 제외하고 SQL 문장만 남깁니다.
    cleaned_lines: list[str] = []
    for line in text.splitlines():
        if line.strip().startswith("```"):
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def extract_summary_lines(raw_text: str, max_lines: int = 3) -> list[str]:
    """LLM 요약 응답에서 불릿 기호를 제거하고 최대 max_lines줄의 핵심 요약을 반환합니다."""
    summary_lines: list[str] = []
    for line in raw_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("```"):
            continue
        normalized = _BULLET_PREFIX_PATTERN.sub("", stripped).strip()
        if not normalized:
            continue
        summary_lines.append(normalized)
        if len(summary_lines) >= max_lines:
            break
    return summary_lines


class LocalLLMClient:
    """표준 라이브러리(urllib)만으로 동작하는 OpenAI 호환 로컬 LLM 클라이언트."""

    def __init__(self, config: LLMConfig) -> None:
        self.config = config

    def chat(self, system_prompt: str, user_prompt: str, temperature: float = 0.1) -> str:
        """chat/completions 엔드포인트를 호출해 첫 번째 응답 텍스트를 반환합니다."""
        endpoint = f"{self.config.base_url.rstrip('/')}/chat/completions"
        payload = {
            "model": self.config.model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        request = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )

        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout_seconds) as response:
                body_text = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(
                f"로컬 LLM API HTTP 오류({exc.code})가 발생했습니다: {detail}"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"로컬 LLM API({endpoint})에 연결할 수 없습니다: {exc.reason}"
            ) from exc

        try:
            data = json.loads(body_text)
            return str(data["choices"][0]["message"]["content"])
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"로컬 LLM 응답 JSON을 해석할 수 없습니다: {exc}") from exc

    def generate_duckdb_sql(self, question: str, schema_context: str) -> str:
        """스키마와 샘플 행을 바탕으로 읽기 전용 DuckDB SQL 1개를 생성합니다."""
        system_prompt = (
            "당신은 DuckDB SQL 분석 전문가입니다. "
            "반드시 제공된 테이블 이름과 컬럼 이름만 사용해 단일 읽기 전용 SELECT 또는 WITH 쿼리만 작성하세요. "
            "설명 없이 ```sql 코드 블록 하나만 출력하세요."
        )
        user_prompt = (
            f"### 데이터셋 스키마 및 샘플 행\n{schema_context}\n\n"
            f"### 분석 질문\n{question}\n\n"
            "위 질문에 정확히 답하는 DuckDB 읽기 전용 SQL 쿼리 1개만 작성하세요."
        )
        raw_response = self.chat(system_prompt=system_prompt, user_prompt=user_prompt, temperature=0.1)
        return extract_sql_block(raw_response)

    def summarize_key_metrics(
        self,
        question: str,
        sql_query: str,
        result_markdown_table: str,
    ) -> list[str]:
        """쿼리 결과 표를 바탕으로 핵심 수치 3줄 요약을 생성합니다."""
        system_prompt = (
            "당신은 데이터 분석 리포트 작성자입니다. "
            "결과 표에 실제로 존재하는 수치만 근거로 삼아 순수 한국어로 정확히 3줄의 핵심 수치를 불릿으로 작성하세요."
        )
        user_prompt = (
            f"### 분석 질문\n{question}\n\n"
            f"### 실행된 SQL\n```sql\n{sql_query}\n```\n\n"
            f"### 조회 결과 표\n{result_markdown_table}\n\n"
            "핵심 수치 3줄만 간결하게 정리하세요."
        )
        raw_response = self.chat(system_prompt=system_prompt, user_prompt=user_prompt, temperature=0.2)
        return extract_summary_lines(raw_response, max_lines=3)
