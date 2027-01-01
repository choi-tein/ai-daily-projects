# 로컬 LLM 프로젝트 사용 가이드

이 작업 폴더에는 두 가지 프로젝트의 첫 번째 마일스톤이 각각 독립된 폴더로 구성되어 있습니다.

1. **`bench_reviewer/` (파이썬)**: Git 커밋 간 벤치마크 실행 시간을 비교하고, 느려졌을 때 `git diff`와 수치를 로컬 LLM에 보내 한국어 원인 분석 리포트를 만드는 CLI 도구
2. **`vram_router/` (러스트)**: 단일 GPU 로컬 LLM API 앞단에서 `/v1/chat/completions` 비스트리밍·SSE 스트리밍 요청을 중계하고, 동시 실행 수 제한·`X-Priority: high | low` 우선순위 대기열·요청별 JSON 로그를 제공하는 경량 프록시 서버

---

## 1. `bench_reviewer` (파이썬 자동 벤치마크·리뷰 에이전트)

### 한 줄 요약

Git 저장소의 직전 커밋(`HEAD~1`)과 현재 커밋(`HEAD`)에서 같은 벤치마크 명령을 반복 실행해 실행 시간을 비교하고, 기준치(기본 10%) 이상 느려지면 `git diff`와 수치를 로컬 LLM에 보내 한국어 원인 분석 리포트를 만들어 주는 파이썬 CLI 도구입니다.

### 구상 및 설계 의도

- **문제 → 핵심 발상**: 코드 수정 후 기능 테스트는 통과해도 속도가 조용히 느려지는 문제를 막고 싶었습니다. 그래서 **직전 커밋(`HEAD~1`)과 현재 커밋(`HEAD`)을 똑같은 조건에서 여러 번 돌려 비교하고, 10% 이상 느려졌을 때만 로컬 LLM을 호출**해 비용과 시간을 줄이는 구조로 구상했습니다.
- **모듈을 이렇게 나눈 이유**: Git 격리 실행(`git_runner.py`), 순수 수치 통계(`metrics.py`), LLM 통신(`llm_analyzer.py`), 실행 흐름 조립(`cli.py`)을 분리해 각 단계를 독립적으로 교체하거나 가짜 서버로 테스트할 수 있게 했습니다.
- **선택과 트레이드오프**: 현재 작업 중인 파일을 망가뜨리지 않도록 `git checkout` 대신 **임시 `git worktree`**를 사용했습니다. 외부 라이브러리 없이 표준 라이브러리만 써서 설치 부담을 없앴습니다.
- **의도적으로 뺀 것 & 확장 지점**: `perf`/flamegraph 수집이나 자동 패치 재검증은 다음 단계로 미뤘습니다. `metrics.py`가 JSON으로 정규화된 결과를 넘기므로, 메모리·GPU 지표만 추가하면 같은 LLM 분석기를 그대로 재사용할 수 있습니다.

### 실행 흐름도

```mermaid
flowchart LR
    A["CLI 인자 입력<br/>(cli.py)"] --> B["설정·저장소 검증<br/>(config.py)"]
    B --> C["임시 worktree 생성<br/>HEAD~1 / HEAD<br/>(git_runner.py)"]
    C --> D["벤치마크 반복 실행<br/>(기본 3회)"]
    D --> E["통계 비교·회귀 판정<br/>benchmark_result.json<br/>(metrics.py)"]
    E --> F{"임계치(10%) 초과?"}
    F -->|"예"| G["git diff + 수치 전달<br/>로컬 LLM 분석<br/>(llm_analyzer.py)"]
    F -->|"아니오 / --skip-llm"| H["리포트 요약 저장"]
    G --> H["analysis_report.md<br/>저장 및 정리"]
```

### 주요 파일 역할

- `pyproject.toml`: 파이썬 패키지 정보와 실행 명령 이름(`bench-reviewer`)을 정의합니다. 외부 라이브러리 없이 파이썬 표준 라이브러리만 사용합니다.
- `bench_reviewer/__init__.py`: 패키지 설명과 버전(`0.1.0`)을 담습니다.
- `bench_reviewer/config.py`: 반복 횟수, 회귀 임계치, 로컬 LLM 주소/모델 이름, 출력 파일 이름 같은 기본 상수와 `ReviewConfig` 설정 묶음을 정의합니다.
- `bench_reviewer/git_runner.py`: 커밋 해시 조회, `git diff` 추출, 임시 `git worktree`에서 현재 작업 트리를 건드리지 않고 벤치마크 명령을 반복 실행하고 정리하는 기능을 맡습니다.
- `bench_reviewer/metrics.py`: 실행 시간 목록에서 평균, 중앙값, 최솟값, 최댓값을 계산하고 두 커밋의 변화율과 회귀 여부를 판정해 JSON 파일로 저장합니다.
- `bench_reviewer/llm_analyzer.py`: 회귀가 감지되었을 때 분석 프롬프트를 조립하고, OpenAI 호환 로컬 LLM API(`/chat/completions`)를 호출해 결과를 마크다운 리포트로 저장합니다.
- `bench_reviewer/cli.py`: 명령행 인자를 해석하고 `검증 → 커밋 확인 → 벤치마크 실행 → 비교 및 JSON 저장 → LLM 분석 → 마크다운 저장` 순서로 전체 흐름을 실행합니다.
- `tests/test_bench_reviewer.py`: 통계 계산, 임시 Git 저장소 실행, 가짜 로컬 HTTP 서버를 이용한 LLM 호출, 전체 파이프라인 실행을 검증하는 단위 테스트입니다.

### 실행·테스트 명령어

```bash
# 도움말 확인
python3 -m bench_reviewer.cli --help

# 문법 검사 및 단위 테스트
python3 -m py_compile bench_reviewer/*.py tests/*.py
python3 -m unittest discover -s tests -v

# 실제 Git 저장소에서 벤치마크 비교 실행 (LLM 분석 포함)
python3 -m bench_reviewer.cli \
  --repo /경로/대상_저장소 \
  --cmd "python3 bench.py" \
  --base HEAD~1 \
  --target HEAD \
  --repeat 3 \
  --threshold 10.0 \
  --output-dir bench_reports

# LLM 호출 없이 수치 비교 리포트만 빠르게 생성
python3 -m bench_reviewer.cli \
  --repo /경로/대상_저장소 \
  --cmd "python3 bench.py" \
  --skip-llm
```

실행이 끝나면 `bench_reports/benchmark_result.json`과 `bench_reports/analysis_report.md` 파일이 생성됩니다.

로컬 LLM 서버 환경변수:
- `STRATA_URL`: 기본값 `http://127.0.0.1:5712/v1`
- `STRATA_MODEL`: 기본값 `qwen4-35b-a3b-gsq-rco-q3_k_xl`
- `STRATA_API_KEY`: 인증 토큰이 필요한 서버일 때만 설정

---

## 2. `vram_router` (러스트 우선순위 큐잉·SSE 중계 프록시)

### 한 줄 요약

`tokio` + `axum` + `reqwest` 기반으로 `/v1/chat/completions`(비스트리밍 및 SSE 스트리밍) 요청을 로컬 LLM 백엔드(vLLM, llama.cpp 등)로 투명하게 중계하면서, 동시 실행 세마포어와 `X-Priority: high | low` 우선순위 대기열, 요청별 처리 시간·토큰 수 JSON 로그를 남기는 단일 바이너리 프록시입니다.

### 구상 및 설계 의도

- **문제 → 핵심 발상**: 여러 에이전트가 단일 RTX 4090 로컬 LLM에 동시에 요청을 보내면 대기가 길어지거나 VRAM이 넘칠 수 있습니다. 그래서 모델 서버 앞단에 얇은 프록시를 두고, **동시 실행 수를 세마포어로 제한하면서 긴급한 요청(`high`)이 배치 요청(`low`)을 앞지르는 구조**로 단순화했습니다.
- **모듈을 이렇게 나눈 이유**: 설정(`config.rs`), 우선순위 대기열(`priority.rs`), 토큰·시간 로그(`logging.rs`), HTTP/SSE 중계(`proxy.rs`)를 분리했습니다. 덕분에 `proxy.rs`가 비동기 스트리밍에만 집중하고, 슬롯 반환은 Rust의 `Drop` 가드(`PriorityPermit`)에 맡겨 예외나 연결 끊김 시에도 슬롯이 새지 않도록 했습니다.
- **선택과 트레이드오프**: Python이 아닌 **Rust(`tokio` + `axum` + `reqwest`)**를 선택해 프록시 자체가 GPU/CPU 자원을 거의 쓰지 않도록 했습니다. SSE 스트리밍은 전체 응답을 모으지 않고 청크 단위로 즉시 넘겨 첫 토큰 지연을 최소화했습니다.
- **의도적으로 뺀 것 & 확장 지점**: NVML 실시간 VRAM 조회, 응답 캐시, 모델별 라우팅은 1차 범위에서 제외했습니다. 요청 파싱과 `PriorityScheduler` 사이에 분류기만 끼워 넣으면 동적 라우팅으로 바로 확장할 수 있습니다.

### 실행 흐름도

```mermaid
flowchart LR
    A["클라이언트 요청<br/>POST /v1/chat/completions"] --> B["헤더·본문 파싱<br/>X-Priority: high | low<br/>(proxy.rs)"]
    B --> C["우선순위 스케줄러<br/>동시 실행 슬롯 대기<br/>(priority.rs)"]
    C -->|"high 우선 배정"| D["로컬 LLM 백엔드 중계<br/>127.0.0.1:5712"]
    D --> E{"stream: true?"}
    E -->|"예 (SSE)"| F["실시간 스트림 청크 중계"]
    E -->|"아니오"| G["JSON 응답 그대로 반환"]
    F --> H["토큰 수·처리 시간<br/>JSON 로그 1줄 출력<br/>(logging.rs)"]
    G --> H
    H --> I["슬롯 자동 반환<br/>(PriorityPermit Drop)"]
```

### 주요 파일 역할

- `vram_router/Cargo.toml`: 러스트 패키지 설정 및 의존성(`axum`, `reqwest`, `tokio`, `tokio-stream`, `futures-util`, `serde`, `serde_json`, `bytes`)을 정의합니다.
- `vram_router/src/lib.rs`: 실행 파일(`main.rs`)과 통합 테스트(`tests/`)가 같은 모듈을 재사용할 수 있도록 핵심 모듈을 공개합니다.
- `vram_router/src/main.rs`: `설정 읽기 → HTTP 클라이언트 생성 → 우선순위 스케줄러 생성 → 라우터 바인딩 → 서버 실행` 순서의 실행 진입점입니다.
- `vram_router/src/config.rs`: 수신 주소, 백엔드 주소, 최대 동시 요청 수, 타임아웃 상수와 환경변수 로더(`load_config_from_env`)를 제공합니다.
- `vram_router/src/priority.rs`: `X-Priority` 헤더를 해석하고, 빈 슬롯이 생길 때 `high` 대기열을 `low` 대기열보다 먼저 깨우는 우선순위 스케줄러(`PriorityScheduler`)와 자동 반환 가드(`PriorityPermit`)를 구현합니다.
- `vram_router/src/logging.rs`: 비스트리밍 JSON 응답과 SSE 스트림 청크에서 토큰 사용량(`prompt_tokens`, `completion_tokens`, `total_tokens`)을 추출하고, 요청당 한 줄의 JSON 로그를 표준 출력으로 기록합니다.
- `vram_router/src/metrics.rs`: **(마일스톤 2 추가)** 누적 요청 수·성공/실패 수·우선순위별 건수·누적 토큰 수·평균 지연 시간(ms) 및 `nvidia-smi` 기반 GPU VRAM 상태를 수집하는 lock-free 집계기입니다.
- `vram_router/src/proxy.rs`: `/health`, **`/metrics`**, `/v1/chat/completions` 중계 핸들러(비스트리밍 버퍼 응답 및 SSE 실시간 스트리밍 중계)를 제공합니다.
- `vram_router/tests/proxy_integration_test.rs`: 가짜 백엔드 서버를 띄워 상태 확인, 비스트리밍 중계, SSE 스트리밍 중계, `high` 우선 처리 순서, 잘못된 JSON 요청 처리, 헤더·토큰 파싱을 검증하는 통합 테스트입니다.

### 환경변수 설정

- `VRAM_ROUTER_LISTEN_ADDR`: 프록시 수신 주소 (기본값 `127.0.0.1:8080`)
- `VRAM_ROUTER_BACKEND_URL`: 로컬 LLM 백엔드 기본 주소 (기본값 `http://127.0.0.1:8000`)
- `VRAM_ROUTER_MAX_CONCURRENT`: 최대 동시 처리 요청 수 (기본값 `2`, 1 이상)
- `VRAM_ROUTER_TIMEOUT_SECS`: 백엔드 요청 타임아웃 초 (기본값 `300`, 1 이상)

### 빌드·테스트·실행 명령어

```bash
cd vram_router

# 빌드
cargo build

# 단위·통합 테스트 실행
cargo test

# 프록시 서버 실행 예시 (로컬 백엔드가 5712 포트에서 실행 중일 때)
VRAM_ROUTER_LISTEN_ADDR=127.0.0.1:8080 \
VRAM_ROUTER_BACKEND_URL=http://127.0.0.1:5712 \
VRAM_ROUTER_MAX_CONCURRENT=2 \
cargo run
```

### 요청 예시

```bash
# 상태 확인 (활성 요청 수 및 high/low 대기 수 확인)
curl http://127.0.0.1:8080/health

# 높은 우선순위 비스트리밍 요청
curl http://127.0.0.1:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "X-Priority: high" \
  -d '{"model":"qwen4-35b-a3b-gsq-rco-q3_k_xl","messages":[{"role":"user","content":"안녕하세요"}]}'

# 낮은 우선순위 SSE 스트리밍 요청
curl -N http://127.0.0.1:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "X-Priority: low" \
  -d '{"model":"qwen4-35b-a3b-gsq-rco-q3_k_xl","stream":true,"messages":[{"role":"user","content":"짧게 인사해 주세요"}]}'
```

요청이 끝날 때마다 표준 출력으로 아래와 같은 한 줄짜리 JSON 로그가 출력됩니다.

```json
{"request_id":"req-1","timestamp_epoch_ms":1798254297248,"priority":"high","is_streaming":false,"status_code":200,"elapsed_ms":12,"prompt_tokens":12,"completion_tokens":8,"total_tokens":20,"error":null}
```

---

## 다음 단계

1. **`bench_reviewer`**: 실제 벤치마크 스크립트가 있는 Git 저장소에서 `--skip-llm` 없이 실행해 한국어 원인 분석 품질을 점검하고, 필요 시 RSS·GPU 메모리 측정용 Rust 실행기를 추가합니다.
2. **`vram_router`**: `/v1/models` 중계 및 `/metrics` 프로메테우스 형식 엔드포인트를 추가합니다.
3. **`vram_router`**: NVML 기반 실시간 GPU 여유 메모리 조회와 경량/고성능 모델 분기 라우팅, 반복 요청 캐시를 확장합니다.
4. **부하 테스트**: 파이썬(`asyncio` + `httpx`) 스크립트로 동시 요청을 보내 우선순위 대기열과 p95 지연 시간을 측정합니다.

---

## OCR 경험자 눈높이 해설 & CS 기본기

### `bench_reviewer` (Python)
- **OCR 경험과 연결하기**: OCR 모델을 업데이트하기 전에 같은 테스트 이미지 세트로 전/후 정확도·추론 속도를 비교해 퇴행을 막는 회귀 검증과 같습니다.
- **건져갈 CS/언어 기본기**:
  - **`git worktree`**: `.git` 기록은 공유하면서 작업 폴더만 하나 더 열어 기존 수정 파일을 보호하는 Git 기능.
  - **평균 vs 중앙값**: 가끔 튀는 느린 실행 한 번에 평균이 왜곡될 때 중앙값이 진짜 대표 속도를 보여 줍니다.

### `vram_router` (Rust)
- **OCR 경험과 연결하기**: GPU 메모리가 꽉 차지 않게 동시에 돌릴 추론 배치 개수를 제한하고, 실시간 요청을 배치 작업보다 먼저 처리하는 큐와 같습니다.
- **건져갈 CS/언어 기본기**:
  - **세마포어(Semaphore)**: 동시에 GPU를 쓸 수 있는 요청(슬롯) 개수를 제한하는 신호등.
  - **RAII / `Drop` 가드**: 에러나 연결 끊김으로 함수가 끝나도 슬롯을 자동으로 반납해 멈춤을 막는 패턴.
  - **SSE 스트리밍**: 전체 답이 끝날 때까지 기다리지 않고 조각이 생길 때마다 보내 주는 HTTP 방식.
