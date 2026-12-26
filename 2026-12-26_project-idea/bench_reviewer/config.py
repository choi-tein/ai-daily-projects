"""벤치마크 리뷰 에이전트의 기본 상수와 설정 데이터 클래스."""

from dataclasses import dataclass
from pathlib import Path

# 벤치마크 반복 실행 및 회귀 판정 기본값
DEFAULT_REPEAT_COUNT: int = 3
DEFAULT_REGRESSION_THRESHOLD_PERCENT: float = 10.0
DEFAULT_COMMAND_TIMEOUT_SECONDS: float = 300.0
DEFAULT_MAX_DIFF_CHARS: int = 8000

# 로컬 OpenAI 호환 LLM API 기본값 (Strata 서버 기준)
DEFAULT_LLM_BASE_URL: str = "http://127.0.0.1:5712/v1"
DEFAULT_LLM_MODEL: str = "qwen4-35b-a3b-gsq-rco-q3_k_xl"
DEFAULT_LLM_TIMEOUT_SECONDS: float = 120.0

# 기본 출력 파일 이름
DEFAULT_OUTPUT_DIR_NAME: str = "bench_reports"
DEFAULT_REPORT_JSON_NAME: str = "benchmark_result.json"
DEFAULT_REPORT_MD_NAME: str = "analysis_report.md"


@dataclass(frozen=True)
class ReviewConfig:
    """벤치마크 비교 및 LLM 분석 실행에 필요한 전체 설정을 담는다."""

    repo_path: Path
    benchmark_command: str
    base_ref: str = "HEAD~1"
    target_ref: str = "HEAD"
    repeat_count: int = DEFAULT_REPEAT_COUNT
    regression_threshold_percent: float = DEFAULT_REGRESSION_THRESHOLD_PERCENT
    output_dir: Path = Path(DEFAULT_OUTPUT_DIR_NAME)
    llm_base_url: str = DEFAULT_LLM_BASE_URL
    llm_model: str = DEFAULT_LLM_MODEL
    llm_api_key: str = ""
    llm_timeout_seconds: float = DEFAULT_LLM_TIMEOUT_SECONDS
    command_timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS
    skip_llm: bool = False
