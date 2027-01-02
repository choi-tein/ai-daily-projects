#!/usr/bin/env bash
set -euo pipefail

# .env가 있으면 로드 (없으면 기본값 사용)
if [[ -f "$(dirname "$0")/../.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$(dirname "$0")/../.env"
  set +a
fi

VLLM_PORT="${VLLM_PORT:-8000}"
BASE_URL="http://localhost:${VLLM_PORT}"
MODEL_NAME="${MODEL_NAME:-Qwen/Qwen2.5-7B-Instruct}"

echo "[1/3] Checking /health ..."
curl -sf "${BASE_URL}/health" && echo "vLLM OK"

echo "[2/3] Checking /v1/models ..."
if command -v jq >/dev/null 2>&1; then
  curl -sf "${BASE_URL}/v1/models" | jq .
else
  curl -sf "${BASE_URL}/v1/models"
  echo
fi

echo "[3/3] Sending single /v1/chat/completions request (model=${MODEL_NAME}) ..."
RESPONSE="$(curl -sf -X POST "${BASE_URL}/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d "{
    \"model\": \"${MODEL_NAME}\",
    \"messages\": [
      {\"role\": \"user\", \"content\": \"PagedAttention을 한 문장으로 설명해줘.\"}
    ],
    \"max_tokens\": 128,
    \"temperature\": 0.0
  }")"

if command -v jq >/dev/null 2>&1; then
  echo "${RESPONSE}" | jq '.choices[0].message.content, .usage'
else
  echo "${RESPONSE}"
fi

echo "Smoke test passed."
