"""skill-eval-loop 공통 설정 및 상수 정의 모듈."""

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List

# 기본 디렉터리 경로 (이 파일 위치를 기준으로 계산합니다.)
PROJECT_ROOT: Path = Path(__file__).resolve().parent
DEFAULT_DATA_DIR: Path = PROJECT_ROOT / "data"
DEFAULT_REPORTS_DIR: Path = PROJECT_ROOT / "reports"
DEFAULT_DATASET_PATH: Path = DEFAULT_DATA_DIR / "eval_dataset.jsonl"
DEFAULT_REPORT_PATH: Path = DEFAULT_REPORTS_DIR / "eval_report.md"

# 로컬 OpenAI 호환 API 기본 설정
DEFAULT_API_BASE_URL: str = "http://127.0.0.1:5712/v1"
DEFAULT_MODEL_ID: str = "qwen4-35b-a3b-gsq-rco-q3_k_xl"
DEFAULT_REQUEST_TIMEOUT_SECONDS: float = 60.0
DEFAULT_TEMPERATURE: float = 0.0
DEFAULT_MAX_TOKENS: int = 256

# 승격 판정을 위한 임계값 상수
MIN_SCHEMA_PASS_RATE_GAIN: float = 0.05
MAX_LATENCY_REGRESSION_RATIO: float = 1.50

# 에이전트 도구 호출 응답이 반드시 지켜야 할 JSON 스키마 규격
REQUIRED_RESPONSE_FIELDS: List[str] = ["tool_name", "arguments", "confidence", "summary"]
ALLOWED_TOOL_NAMES: List[str] = [
    "search_code",
    "read_file",
    "run_tests",
    "git_diff",
    "ask_user",
]
EXPECTED_FIELD_TYPES: Dict[str, str] = {
    "tool_name": "str",
    "arguments": "dict",
    "confidence": "number",
    "summary": "str",
}

# 비교 대상 시스템 프롬프트 두 가지 버전
PROMPT_VERSION_A_NAME: str = "baseline_v1"
PROMPT_VERSION_A_TEXT: str = (
    "당신은 코딩 에이전트입니다. 사용자의 요청에 맞는 도구를 선택해 "
    "tool_name, arguments, confidence, summary를 JSON으로 알려주세요."
)

PROMPT_VERSION_B_NAME: str = "strict_schema_v2"
PROMPT_VERSION_B_TEXT: str = (
    "당신은 정밀한 코딩 에이전트 라우터입니다. "
    "반드시 마크다운 코드 펜스(```)나 추가 설명 없이 순수 JSON 객체 하나만 반환하세요. "
    "필수 키: "
    "tool_name(search_code, read_file, run_tests, git_diff, ask_user 중 하나), "
    "arguments(JSON 객체), "
    "confidence(0.0~1.0 숫자), "
    "summary(한국어 한 문장 문자열). "
    "예시: "
    "{\"tool_name\": \"read_file\", \"arguments\": {\"path\": \"main.py\"}, "
    "\"confidence\": 0.92, \"summary\": \"메인 실행 파일을 읽습니다.\"}"
)


@dataclass(frozen=True)
class EvalConfig:
    """평가 실행에 필요한 모든 설정값을 하나로 묶는 데이터 클래스."""

    api_base_url: str = DEFAULT_API_BASE_URL
    model_id: str = DEFAULT_MODEL_ID
    dataset_path: Path = DEFAULT_DATASET_PATH
    report_path: Path = DEFAULT_REPORT_PATH
    timeout_seconds: float = DEFAULT_REQUEST_TIMEOUT_SECONDS
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = DEFAULT_MAX_TOKENS
    use_mock: bool = False
    sample_limit: int = 20
