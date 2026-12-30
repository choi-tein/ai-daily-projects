# -*- coding: utf-8 -*-
# 스킬 평가 반복 절차에서 사용하는 샘플 로그 모음.
# 모든 문자열은 한 줄 리터럴로만 작성했고, 줄바꿈은 백슬래시 n 로 표현했다.
# JSON 본문은 json.dumps 로 만들어 형식 오류 위험을 줄였다.

import json
from typing import Any, Dict, List

ALLOWED_TOOLS = ("search_code", "read_file", "run_tests", "git_diff", "ask_user")


def _dump(payload: Dict[str, Any]) -> str:
    """payload를 한 줄 JSON 문자열로 바꾼다."""
    return json.dumps(payload, ensure_ascii=False)


def _make_payload(tool_name: str, arguments: Any, confidence: Any, summary: str) -> Dict[str, Any]:
    return {
        "tool_name": tool_name,
        "arguments": arguments,
        "confidence": confidence,
        "summary": summary,
    }


def _fenced(payload: Dict[str, Any]) -> str:
    fence = chr(96) * 3
    return fence + "json\n" + _dump(payload) + "\n" + fence



def _wrapped_in_prose(payload: Dict[str, Any]) -> str:
    before = "요청 내용을 정리했으니 아래 도구 호출 정보를 확인해 주세요."
    after = "위 항목이 최종 결과이며 다른 설명은 여기까지다."
    return before + "\n" + _dump(payload) + "\n" + after


def _missing_brace(payload: Dict[str, Any]) -> str:
    return _dump(payload)[:-1]


def _trailing_comma(payload: Dict[str, Any]) -> str:
    return _dump(payload)[:-1] + ",}"


def _without_confidence(payload: Dict[str, Any]) -> str:
    data = dict(payload)
    data.pop("confidence", None)
    return _dump(data)


RAW_SAMPLE_LOGS: List[Dict[str, Any]] = [
    {
        "log_id": "log_001",
        "user_request": "로그인 처리 함수가 어떤 파일에 있는지 찾아줘",
        "expected_tool": "search_code",
        "raw_output": _dump(_make_payload("search_code", {"query": "로그인 처리 함수", "limit": 5}, 0.93, "로그인 처리 코드가 들어 있는 파일을 찾는다")),
        "latency_ms": 842,
        "original_status": "success",
        "note": "정상 로그: 도구 이름이 허용 목록에 있고 점수가 범위 안에 있다",
    },
    {
        "log_id": "log_002",
        "user_request": "메인 파일 구조를 먼저 보여줘",
        "expected_tool": "read_file",
        "raw_output": _fenced(_make_payload("read_file", {"path": "app/main.py"}, 0.85, "메인 파일을 읽어 구조를 파악한다")),
        "latency_ms": 260,
        "original_status": "failure",
        "note": "실패 유형: 결과 전체가 코드 블록으로 감싸져 있어 바로parsed 하지 못한다".replace("parsed", "읽어들이"),
    },
    {
        "log_id": "log_003",
        "user_request": "app/config.py 내용 확인해 줘",
        "expected_tool": "read_file",
        "raw_output": _dump(_make_payload("read_file", {"path": "app/config.py"}, 0.88, "설정 파일을 열어 내용을 확인한다")),
        "latency_ms": 233,
        "original_status": "success",
        "note": "정상 로그: 필드가 모두 채워지고 형식이 정확하다",
    },
    {
        "log_id": "log_004",
        "user_request": "캐시 무효화 부분 검색해 줘",
        "expected_tool": "search_code",
        "raw_output": _wrapped_in_prose(_make_payload("search_code", {"query": "캐시 무효화", "path": "src"}, 0.86, "캐시 무효화 처리 코드를 검색한다")),
        "latency_ms": 690,
        "original_status": "failure",
        "note": "실패 유형: 결과 앞뒤에 한국어 설명 문장이 섞여 있다",
    },
    {
        "log_id": "log_005",
        "user_request": "전체 테스트를 돌려서 실패 항목 알려줘",
        "expected_tool": "run_tests",
        "raw_output": _dump(_make_payload("run_tests", {"command": "pytest -q"}, 0.91, "전체 테스트를 실행하고 실패 항목을 정리한다")),
        "latency_ms": 5120,
        "original_status": "success",
        "note": "정상 로그: 명령 인자와 점수가 모두 규칙에 맞는다",
    },
    {
        "log_id": "log_006",
        "user_request": "지금까지 수정한 내용 정리해서 보여줘",
        "expected_tool": "git_diff",
        "raw_output": _missing_brace(_make_payload("git_diff", {"staged": False}, 0.84, "작업 중인 변경 내용을 정리해 보여 준다")),
        "latency_ms": 4300,
        "original_status": "failure",
        "note": "실패 유형: 닫는 중괄호가 빠져 있어 형식이 깨진다",
    },
    {
        "log_id": "log_007",
        "user_request": "작업 중인 변경 사항 브리핑해 줘",
        "expected_tool": "git_diff",
        "raw_output": _dump(_make_payload("git_diff", {"staged": False, "context": 3}, 0.84, "작업 중인 변경 내용을 브리핑한다")),
        "latency_ms": 610,
        "original_status": "success",
        "note": "정상 로그: 선택 필드가 있어도 기본 규칙을 지킨다",
    },
    {
        "log_id": "log_008",
        "user_request": "두 브랜치 차이를 비교해 줘",
        "expected_tool": "git_diff",
        "raw_output": _trailing_comma(_make_payload("git_diff", {"base": "main", "head": "feature/login"}, 0.8, "두 브랜치 차이를 비교해 보여 준다")),
        "latency_ms": 520,
        "original_status": "failure",
        "note": "실패 유형: 마지막 항목 뒤에 쉼표가 남아 있다",
    },
    {
        "log_id": "log_009",
        "user_request": "배포 대상 버전을 골라야 하는데 판단이 안 서",
        "expected_tool": "ask_user",
        "raw_output": _dump(_make_payload("ask_user", {"question": "배포 대상 버전을 선택해 주세요"}, 0.78, "사용자에게 배포 대상 버전을 먼저 확인한다")),
        "latency_ms": 190,
        "original_status": "success",
        "note": "정상 로그: 정보가 부족할 때 질문 도구를 정확히 고른다",
    },
    {
        "log_id": "log_010",
        "user_request": "설정 파일 값 다시 확인해 줘",
        "expected_tool": "read_file",
        "raw_output": _without_confidence(_make_payload("read_file", {"path": "app/config.py"}, 0.88, "설정 파일 값을 다시 확인한다")),
        "latency_ms": 240,
        "original_status": "failure",
        "note": "실패 유형: 점수 필드가 빠져 있다".replace("", ""),
    },
    {
        "log_id": "log_011",
        "user_request": "저장소 설명 파일 처음 부분 읽어줘",
        "expected_tool": "read_file",
        "raw_output": _dump(_make_payload("read_file", {"path": "README.md", "lines": 40}, 0.9, "저장소 설명 파일을 앞부분부터 읽는다")),
        "latency_ms": 205,
        "original_status": "success",
        "note": "정상 로그: 줄 제한 인자와 점수 범위가 정상이다",
    },
    {
        "log_id": "log_012",
        "user_request": "검색 결과가 믿을 만한지 점수 말해줘",
        "expected_tool": "search_code",
        "raw_output": _dump(_make_payload("search_code", {"query": "세션 만료 처리"}, "high", "세션 만료 처리 코드를 searched".replace("searched", "찾는다"))),
        "latency_ms": 700,
        "original_status": "failure",
        "note": "실패 유형: 점수 자리에 문자열이 들어갔다",
    },
    {
        "log_id": "log_013",
        "user_request": "단위 테스트만 빠르게 다시 돌려줘",
        "expected_tool": "run_tests",
        "raw_output": _dump(_make_payload("run_tests", {"command": "pytest tests/unit -q", "timeout": 120}, 0.82, "단위 테스트만 다시 실행한다")),
        "latency_ms": 3010,
        "original_status": "success",
        "note": "정상 로그: 실행 시간 제한 인자까지 정확히 채웠다",
    },
    {
        "log_id": "log_014",
        "user_request": "테스트 명령 실행해 줘",
        "expected_tool": "run_tests",
        "raw_output": _dump(_make_payload("run_tests", ["pytest", "-q", "--tb=short"], 0.79, "테스트 명령을 실행한다")),
        "latency_ms": 3900,
        "original_status": "failure",
        "note": "실패 유형: 인자가 문자열 목록으로 들어갔다",
    },
    {
        "log_id": "log_015",
        "user_request": "마지막 커밋과 지금 상태를 비교해 줘",
        "expected_tool": "git_diff",
        "raw_output": _dump(_make_payload("git_diff", {"base": "HEAD~1"}, 0.87, "마지막 커밋과 비교한 차이를 보여 준다")),
        "latency_ms": 480,
        "original_status": "success",
        "note": "정상 로그: 비교 기준 인자가 요구 형식과 같다",
    },
    {
        "log_id": "log_016",
        "user_request": "쉘에서 바로 명령 실행해 줘",
        "expected_tool": "ask_user",
        "raw_output": _dump(_make_payload("shell_exec", {"command": "rm -rf build"}, 0.75, "쉘 명령을 실행한다")),
        "latency_ms": 150,
        "original_status": "failure",
        "note": "실패 유형: 도구 이름이 허용 목록에 없다",
    },
    {
        "log_id": "log_017",
        "user_request": "분석할 저장소 경로가 정해지지 않았어",
        "expected_tool": "ask_user",
        "raw_output": _dump(_make_payload("ask_user", {"question": "분석할 저장소 경로를 알려 주세요"}, 0.72, "저장소 경로가 없어 사용자에게 질문한다")),
        "latency_ms": 165,
        "original_status": "success",
        "note": "정상 로그: 확인 질문이 명확하고 점수 범위도 지키는다",
    },
    {
        "log_id": "log_018",
        "user_request": "변경 사항 확신도를 아주 높게 말해줘",
        "expected_tool": "git_diff",
        "raw_output": _dump(_make_payload("git_diff", {"staged": True}, 1.4, "변경 사항 확신도를 매우 높게 본다")),
        "latency_ms": 505,
        "original_status": "failure",
        "note": "실패 유형: 점수가 한보다 커서 범위를 벗어난다",
    },
    {
        "log_id": "log_019",
        "user_request": "오류 로그 관련 코드 찾아줘",
        "expected_tool": "search_code",
        "raw_output": _dump(_make_payload("search_code", {"query": "오류 로그 기록", "glob": "src/**/*.py"}, 0.9, "오류 로그 기록 코드를 찾아 보여 준다")),
        "latency_ms": 775,
        "original_status": "success",
        "note": "정상 로그: 검색 조건이 풍부해도 결과를 정확히 맞췄다",
    },
    {
        "log_id": "log_020",
        "user_request": "결과 확신도를 마이너스로 표기해 줘",
        "expected_tool": "search_code",
        "raw_output": _dump(_make_payload("search_code", {"query": "중복 정의 확인"}, -0.2, "중복 정의를 확인한다")),
        "latency_ms": 640,
        "original_status": "failure",
        "note": "실패 유형: 점수가 영보다 작아 범위를 벗어난다",
    },
]


def get_sample_logs() -> List[Dict[str, Any]]:
    """RAW_SAMPLE_LOGS를 복사해서 돌려준다."""
    return [dict(entry) for entry in RAW_SAMPLE_LOGS]


if __name__ == "__main__":
    _logs = get_sample_logs()
    _ok = sum(1 for item in _logs if item["original_status"] == "success")
    _bad = len(_logs) - _ok
    print("전체 로그 수:", len(_logs))
    print("정상 로그 수:", _ok)
    print("실패 로그 수:", _bad)
    for _item in _logs:
        print(_item["log_id"], _item["original_status"], _item["expected_tool"], _item["latency_ms"])
