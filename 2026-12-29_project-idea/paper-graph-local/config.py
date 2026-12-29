"""paper-graph-local 파이프라인의 기본값, 설정 데이터클래스, 검증 로직 모듈.

왜 이 코드를 별도 파일로 분리했는지:
LLM 호출, PDF 텍스트 추출, SQLite/Markdown 저장 코드는 전부 "설정"에만 의존한다.
설정을 한 곳에 모아두면 기본값을 바꾸거나 환경 변수 이름을 바꿀 때 이 파일만 고치면 된다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# --- 기본값 상수 -----------------------------------------------------------
# 로컬에서 띄운 OpenAI 호환 서버 주소. 환경 변수로 덮어쓸 수 없다.
DEFAULT_LLM_BASE_URL: str = 'http://127.0.0.1:5712/v1'
# 기본 모델 이름. 서버에 다른 모델만 올려둔다면 STRATA_MODEL 로 교체한다.
DEFAULT_LLM_MODEL: str = 'qwen4-35b-a3b-gsq-rco-q3_k_xl'
# 응답이 매우 느려도 무한정 기다리지 않도록 하는 시간 제한(초).
DEFAULT_REQUEST_TIMEOUT_SECONDS: float = 120.0
# 청크당 최대 글자 수. LLM 컨텍스트 길이를 초과하지 않도록 잘라내는 기준이다.
DEFAULT_MAX_CHARS_PER_CHUNK: int = 12000
# 결과물 파일 이름. 출력 디렉터리 inside 이 이름으로 저장된다.
DEFAULT_SQLITE_FILENAME: str = 'paper_graph.db'
DEFAULT_MARKDOWN_FILENAME: str = 'paper_summary.md'
DEFAULT_GRAPH_JSON_FILENAME: str = 'paper_graph.json'
# 노드 종류 whitelist. LLM이 임의 이름을 만들어 내는 것을 막는 용도다.
VALID_NODE_TYPES: tuple[str, ...] = ('concept', 'claim', 'limitation')


@dataclass
class PipelineConfig:
    """한 번의 파이프라인 실행에 필요한 모든 값을 담는 통 하나."""

    pdf_path: Path
    output_dir: Path
    llm_base_url: str
    llm_model: str
    llm_api_key: str | None = None
    request_timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS
    max_chars_per_chunk: int = DEFAULT_MAX_CHARS_PER_CHUNK
    use_mock_llm: bool = False

    def resolve_output_path(self, filename: str) -> Path:
        """출력 파일 이름을 출력 디렉터리와 합쳐 실제 저장 경로를 만든다.

        저장 코드가 매번 경로를 반복해서 합치지 않도록 여기서 한 번만 계산한다.
        """
        return self.output_dir / filename


def read_env_value(env_name: str, fallback: str) -> str:
    """환경 변수를 읽고, 비어 있거나 없으면 기본값을 돌려준다."""
    raw_value = os.getenv(env_name)
    if raw_value is None:
        return fallback
    stripped_value = raw_value.strip()
    return stripped_value if stripped_value else fallback


def build_default_config(
    pdf_path: Path,
    output_dir: Path,
    use_mock_llm: bool = False,
) -> PipelineConfig:
    """CLI 인자로 받은 경로와 환경 변수를 조합해 기본 설정을 만든다.

    환경 변수 우선순위: STRATA_URL / STRATA_MODEL / STRATA_API_KEY.
    use_mock_llm 이 True 면 실제 HTTP 요청 없이 테스트용 더미를 사용한다.
    """
    return PipelineConfig(
        pdf_path=pdf_path,
        output_dir=output_dir,
        llm_base_url=read_env_value('STRATA_URL', DEFAULT_LLM_BASE_URL),
        llm_model=read_env_value('STRATA_MODEL', DEFAULT_LLM_MODEL),
        llm_api_key=read_env_value('STRATA_API_KEY', ''),
        request_timeout_seconds=DEFAULT_REQUEST_TIMEOUT_SECONDS,
        max_chars_per_chunk=DEFAULT_MAX_CHARS_PER_CHUNK,
        use_mock_llm=use_mock_llm,
    )


def validate_config(config: PipelineConfig) -> None:
    """설정이 실행 가능한 상태인지 확인하고, 문제가 있으면 설명과 함께 예외를 던진다.

    왜 사전에 검증하는가:
    PDF 파싱이나 LLM 호출까지 진행한 뒤에 에러가 나면 긴 시간이 낭비되므로,
    작업을 시작하기 전에 실패할 조건을 모두 걸러낸다.
    """
    if not config.pdf_path.exists():
        raise FileNotFoundError(
            f'PDF 파일을 찾을 수 없습니다: {config.pdf_path} '
            '경로가 맞는지 확인하고, 파일이 실제로 존재하는지 먼저 확인하세요.'
        )
    if not config.pdf_path.is_file():
        raise FileNotFoundError(
            f'pdf_path 는 파일이어야 합니다(디렉터리 아님): {config.pdf_path} '
            '구체적인 PDF 파일 경로를 지정하세요.'
        )
    if config.pdf_path.suffix.lower() != '.pdf':
        raise ValueError(
            f'확장자가 .pdf 가 아닙니다: {config.pdf_path.name} '
            '텍스트 추출기는 PDF 만 지원합니다. PDF 파일을 넘기거나 확장자를 확인하세요.'
        )
    if config.request_timeout_seconds <= 0:
        raise ValueError(
            f'request_timeout_seconds 는 0보다 커야 합니다: {config.request_timeout_seconds} '
            '예: 120.0 같은 양수를 지정하세요.'
        )
    if config.max_chars_per_chunk <= 0:
        raise ValueError(
            f'max_chars_per_chunk 는 0보다 커야 합니다: {config.max_chars_per_chunk} '
            '예: 12000 과 같은 양수를 지정하세요.'
        )
    # 목(mock) 모드가 아니면 실제로 서버에 요청을 보내므로 주소와 모델 이름이 필수다.
    if not config.use_mock_llm:
        if not config.llm_base_url.strip():
            raise ValueError(
                'llm_base_url 이 비어 있습니다. '
                'STRATA_URL 환경 변수에 서버 주소를 넣거나 기본값을 사용하세요.'
            )
        if not config.llm_model.strip():
            raise ValueError(
                'llm_model 이 비어 있습니다. '
                'STRATA_MODEL 환경 변수에 모델 이름을 넣거나 기본값을 사용하세요.'
            )
