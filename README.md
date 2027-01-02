# AI Serving Platform — Week 1 (Phase 1-1)

온프레미스 RTX 4090(24GB VRAM) 환경에서 **vLLM 추론 서버 + 관측 스택(DCGM Exporter, Prometheus, Grafana)** 을 구축하고 기준선(Baseline)을 측정하는 프로젝트입니다.

## Quickstart

```bash
# 1. GPU 및 NVIDIA Container Toolkit 확인
nvidia-smi
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi

# 2. 환경 변수 확인 (gated 모델 사용 시 HF_TOKEN 입력)
vi .env

# 3. 스택 기동
docker compose up -d
docker compose ps
docker compose logs -f vllm

# 4. 단건 스모크 테스트
./scripts/smoke_test.sh
```

## 핵심 TODO (직접 구현·튜닝할 영역)

1. **TODO 1** (`docker-compose.yml`, `.env`): BF16/FP16 vs AWQ 모델 및 `--gpu-memory-utilization`, `--max-model-len`, `--max-num-seqs`, `--enable-prefix-caching` 튜닝
2. **TODO 2** (`configs/prometheus/prometheus.yml`, `configs/grafana/dashboards/vllm-baseline.json`): `vllm:8000`, `dcgm-exporter:9400` 5초 스크레이프 설정 및 Grafana 4개 핵심 패널(GPU VRAM/Util, KV Cache, Running/Waiting, TTFT/TPOT) 구성
3. **TODO 3** (`scripts/bench_baseline.py`): 비동기 SSE 스트리밍으로 동시성 `[1, 4, 8, 16]` 각 20회 요청의 TTFT/TPOT/처리량을 측정하고 `benchmarks/results/week01_baseline.jsonl` 에 저장
