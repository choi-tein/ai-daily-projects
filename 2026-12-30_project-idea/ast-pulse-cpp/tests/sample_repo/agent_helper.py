class ReportFormatter:
    """간단한 평가 리포트 포매터 예제."""

    def format_line(self, label: str, value: str) -> str:
        return f"- {label}: {value}"


def build_prompt(user_query: str) -> str:
    """사용자 질문을 에이전트 입력 문자열로 변환합니다."""
    cleaned = user_query.strip()
    return f"[질문] {cleaned}"


def run_demo() -> str:
    """샘플 프롬프트를 생성하고 포맷팅된 결과를 반환합니다."""
    formatter = ReportFormatter()
    prompt_text = build_prompt("영향도 분석 테스트")
    return formatter.format_line("프롬프트", prompt_text)
