# 로컬 데이터 분석 리포트

- **생성 시각**: 2026-12-28 10:28:00
- **사용 모델**: `qwen4-35b-a3b-gsq-rco-q3_k_xl`

## 1. 분석 질문

> 서비스별 총 요청 수와 평균 지연시간, 총 GPU 비용을 요청 수 내림차순으로 보여주세요.

## 2. 핵심 수치 3줄 요약

- **api-gateway**: 총 요청 수 496,400건으로 3개 서비스 중 최다이며, 평균 지연시간 43.95ms·총 GPU 비용 74.2 USD로 지연시간과 비용은 모두 최저 수준입니다.
- **sql-agent**: 총 요청 수 88,600건, 평균 지연시간 144.325ms, 총 GPU 비용 167.3 USD로 요청 수는 2위이나 지연시간과 비용은 중간 수준입니다.
- **asr-worker**: 총 요청 수 36,000건으로 가장 적지만, 평균 지연시간 309.2ms와 총 GPU 비용 253.9 USD로 두 지표 모두 최고치를 기록해 요청 수 대비 비용·지연 부담이 가장 큽니다.

## 3. 조회 결과 표

| service_name | total_request_count | avg_latency_ms | total_gpu_cost_usd |
| --- | --- | --- | --- |
| api-gateway | 496400 | 43.95 | 74.2 |
| sql-agent | 88600 | 144.325 | 167.3 |
| asr-worker | 36000 | 309.2 | 253.9 |

## 4. 재현 가능한 조회 문장 (SQL)

아래 SQL을 그대로 복사해 DuckDB에서 같은 결과를 다시 확인할 수 있습니다.

```sql
SELECT
    service_name,
    SUM(request_count)      AS total_request_count,
    AVG(avg_latency_ms)     AS avg_latency_ms,
    SUM(gpu_cost_usd)       AS total_gpu_cost_usd
FROM server_metrics
GROUP BY service_name
ORDER BY total_request_count DESC
```

## 5. 스캔한 데이터셋 구조 요약

- **`benchmark_runs`** (`parquet`, 12행): `log_date` (DATE), `service_name` (VARCHAR), `region` (VARCHAR), `request_count` (BIGINT), `avg_latency_ms` (DOUBLE), `estimated_total_cost_usd` (DOUBLE)
- **`server_metrics`** (`csv`, 12행): `log_date` (DATE), `service_name` (VARCHAR), `region` (VARCHAR), `request_count` (BIGINT), `avg_latency_ms` (DOUBLE), `error_rate` (DOUBLE), `gpu_cost_usd` (DOUBLE)

---

_이 문서는 `duck-analyst`가 자동으로 작성했습니다._
