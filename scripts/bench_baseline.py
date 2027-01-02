"""Week 1 Baseline Streaming Benchmark (TODO 3).

목표:
- httpx 또는 aiohttp를 사용해 OpenAI 호환 /v1/chat/completions SSE(stream: true) 응답을 비동기 수신
- 요청별 TTFT(ms), TPOT(ms), 생성 토큰 수, Output Tokens/s, 성공/실패 여부 측정
- 동시성 c = [1, 4, 8, 16] 조건으로 각 20회 요청 전송
- 결과를 benchmarks/results/week01_baseline.jsonl 에 저장
"""

from __future__ import annotations

import asyncio
from pathlib import Path

BASE_URL = "http://localhost:8000/v1/chat/completions"
MODEL_NAME = "Qwen/Qwen2.5-7B-Instruct"
CONCURRENCY_LEVELS = [1, 4, 8, 16]
REQUESTS_PER_LEVEL = 20
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "benchmarks" / "results" / "week01_baseline.jsonl"


async def send_streaming_request() -> dict:
    """단일 SSE 스트리밍 요청을 보내고 TTFT / TPOT / 토큰 수를 반환한다."""
    # TODO 3: 비동기 HTTP 클라이언트(httpx.AsyncClient 또는 aiohttp)로 구현하세요.
    # 힌트:
    # 1. t_start = time.perf_counter()
    # 2. stream=True 로 POST 요청 후 "data: " 라인 파싱 ("[DONE]" 종료)
    # 3. 첫 토큰 delta.content 수신 시각을 t_first_token 으로 기록 -> TTFT = (t_first_token - t_start) * 1000
    # 4. 마지막 토큰 수신 시각 t_end -> TPOT = (t_end - t_first_token) / (output_tokens - 1) * 1000
    raise NotImplementedError("TODO 3: SSE 스트리밍 단일 요청 측정을 구현하세요.")


async def run_benchmark() -> None:
    """동시성 레벨별로 부하를 가하고 결과를 JSONL로 저장한다."""
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    # TODO 3: CONCURRENCY_LEVELS 마다 asyncio.Semaphore(c) 등으로 동시성 제어하여
    # REQUESTS_PER_LEVEL 회 실행 후 JSONL 저장 및 p50 / p99 요약 출력
    raise NotImplementedError("TODO 3: 동시성별 벤치마크 루프 및 JSONL 저장을 구현하세요.")


if __name__ == "__main__":
    asyncio.run(run_benchmark())
