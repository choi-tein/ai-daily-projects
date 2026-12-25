# 프로젝트 결정 사항 및 JSON 계약 (`2026-12-25_project-idea`)

다음 마일스톤 및 후속 자동화 에이전트가 참고할 확정 규칙입니다.

## 1. 추가 패키지 허용 범위
- **허용**: `PyTorch`, `ONNX Runtime` **모두 사용 가능** (임베딩·리랭킹 모델 구현 시 목적에 맞게 선택)
- 표준 라이브러리 외 패키지가 필요한 경우 `requirements.txt` 또는 `Cargo.toml`에 버전을 명시합니다.

## 2. 색인 제외 규칙 (`hybrid_search`)
- 숨김 파일 및 폴더 (`.*`, 특히 `.git/`)
- 빌드 산출물 폴더 (`build/`, `target/`, `__pycache__/`)
- 바이너리 파일 (텍스트가 아닌 실행 파일, 이미지, 압축 파일 등)
- **파일 크기 상한**: **1MB 이상** 파일은 색인에서 제외

## 3. 실행 환경 가정 (`syswatch_agent`)
- 현재 배포 대상은 **NVIDIA GPU(RTX 4090)가 있는 로컬 Ubuntu 서버**입니다.
- **GPU 비사용 환경 대응 검증은 생략(무시)**해도 됩니다.

## 4. JSON 출력 스키마 계약

### A. `hybrid_search` (`bm25_cli` — `stdout` 한 줄당 1 JSON)

```json
{
  "query": "BM25",
  "elapsed_ms": 0.046,
  "indexed_documents": 2404,
  "results": [
    {
      "file_path": "/path/to/file.py",
      "line_number": 81,
      "score": 5.0981,
      "snippet": "matched line snippet"
    }
  ]
}
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `query` | `string` | 필수 | 사용자가 입력한 검색 질의 |
| `elapsed_ms` | `number` | 필수 | 검색 소요 시간(ms) |
| `indexed_documents` | `integer` | 필수 | 현재 색인된 전체 청크/문서 수 |
| `results` | `array` | 필수 | 상위 K개 검색 결과 목록 |
| `results[].file_path` | `string` | 필수 | 매칭된 파일 경로 |
| `results[].line_number` | `integer` | 필수 | 매칭된 라인 번호 (1-based) |
| `results[].score` | `number` | 필수 | BM25 (또는 하이브리드) 점수 |
| `results[].snippet` | `string` | 필수 | 매칭된 텍스트 스니펫 |

### B. `syswatch_agent` (`syswatch_dump_<ts>.json`)

```json
{
  "event": {
    "timestamp_unix_secs": 1798167989,
    "sustained_secs": 10,
    "cpu_usage_percent": 90.12,
    "vram_usage_percent": 92.50,
    "reasons": ["CPU 사용률 기준 초과"]
  },
  "snapshot_count": 300,
  "snapshots": [
    {
      "timestamp_unix_secs": 1798167989,
      "cpu_usage_percent": 90.12,
      "memory": {
        "total_kib": 65536000,
        "available_kib": 36600000,
        "used_kib": 28936000,
        "used_percent": 44.15
      },
      "gpu": {
        "name": "NVIDIA GeForce RTX 4090",
        "memory_used_mib": 21100.00,
        "memory_total_mib": 24564.00,
        "memory_used_percent": 85.90,
        "utilization_percent": 12.00
      },
      "gpu_error": null
    }
  ]
}
```

| 필드 | 타입 | 필수 | 설명 |
| --- | --- | --- | --- |
| `event.timestamp_unix_secs` | `integer` | 필수 | 경보 발생 시각 (Unix 초) |
| `event.sustained_secs` | `integer` | 필수 | 임계값 초과 지속 시간(초) |
| `event.cpu_usage_percent` | `number` | 필수 | 경보 시점 CPU 사용률(%) |
| `event.vram_usage_percent` | `number \| null` | 필수 | 경보 시점 VRAM 사용률(%) |
| `event.reasons` | `string[]` | 필수 | 경보 발생 사유 목록 |
| `snapshot_count` | `integer` | 필수 | 덤프에 포함된 스냅샷 개수 |
| `snapshots` | `array` | 필수 | 최근 메모리 링 버퍼 시계열 스냅샷 목록 |
| `snapshots[].memory` | `object` | 필수 | RAM 정보 (`total_kib`, `available_kib`, `used_kib`, `used_percent`) |
| `snapshots[].gpu` | `object \| null` | 필수 | GPU 정보 (`name`, `memory_used_mib`, `memory_total_mib`, `memory_used_percent`, `utilization_percent`) |
| `snapshots[].gpu_error` | `string \| null` | 필수 | `nvidia-smi` 실패 시 에러 메시지 |
