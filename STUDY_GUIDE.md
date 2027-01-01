# AI Daily Projects 학습 요약 가이드 (`2026-12-25` ~ `2027-01-01`)

8일 동안 만들어진 **총 16개 프로젝트**를 초심자도 흐름대로 공부하고 익힐 수 있게 주제·언어·난이도 순으로 정리한 통합 학습서입니다.

---

## 1. 한눈에 보는 전체 지도 (16개 프로젝트)

| 날짜 | 프로젝트 | 언어 | 핵심 개념 | M2 추가 모듈 |
| --- | --- | --- | --- | --- |
| `12-25` | `syswatch_agent` | Rust | `/proc` 파싱, 링 버퍼, 임계치 경보 | `analyze_dumps.py` |
| `12-25` | `hybrid_search` | C++17 / Python | BM25 역색인, RRF 하이브리드 검색 | `hybrid_rrf.py` |
| `12-26` | `bench_reviewer` | Python | `git worktree` 격리 벤치마크, LLM 회귀 분석 | `history_compare.py` |
| `12-26` | `vram_router` | Rust | `tokio`/`axum` 비동기 프록시, 우선순위 큐, SSE | `src/metrics.rs` (`GET /metrics`) |
| `12-27` | `media-digest-gpu` | C++17 | MP4 박스 파싱, 히스토그램 장면 감지, WAV/PNG | `summarize_manifest.py` |
| `12-27` | `duck-analyst` | Python | DuckDB 인메모리 SQL, 읽기 전용 안전 검증 | `--max-retries` 자동 재시도 |
| `12-28` | `agent-jail` | Rust | 실행 전후 스냅샷, 자원 제한, 권한 정책 | `src/policy.rs` |
| `12-28` | `sim-tuner-cuda` | C++/CUDA | SoA 메모리 구조, GPU 병렬 시뮬레이션 | `analyze_pareto.py` |
| `12-29` | `paper-graph-local` | Python | PDF 구조 추출, SQLite 지식 그래프 | `query_graph.py` |
| `12-29` | `delta-watch` | Rust | 병렬 HTTP 수집, HTML 정리, SimHash | 64비트 SimHash 노이즈 필터 |
| `12-30` | `ast-pulse-cpp` | C++ / Python | 심볼·호출 그래프 증분 파싱 | `format_impact_context.py` |
| `12-30` | `skill-eval-loop` | Python | 에이전트 실패 로그 회귀 평가 루프 | `compare_eval_reports.py` |
| `12-31` | `trace-vault-cpp` | C++ | LLM 추론 트레이스 압축 저장 | `summarize_traces.py` |
| `12-31` | `wt-swarm` | Rust | `git worktree` 병렬 에이전트 격리 | `swarm_status_summary.py` |
| `01-01` | `snap-dedup` | Rust | 콘텐츠 정의 청킹(CDC) 중복 제거 | `verify_dedup_stats.py` |
| `01-01` | `voice-ops-local` | Python | 로컬 음성 명령 라우팅 및 안전 도구 | `session_stats.py` |

---

## 2. 초심자 추천 학습 순서

```mermaid
flowchart LR
    A["1단계: Python 흐름 익히기<br/>(duck-analyst, bench_reviewer, paper-graph-local)"] --> B["2단계: Rust 안전·동시성<br/>(syswatch_agent, agent-jail, delta-watch, vram_router)"]
    B --> C["3단계: C++ / CUDA 성능<br/>(hybrid_search, media-digest-gpu, sim-tuner-cuda)"]
    C --> D["4단계: 에이전트 인프라 확장<br/>(wt-swarm, skill-eval-loop, ast-pulse-cpp, trace-vault-cpp)"]
```

### 1단계 — Python으로 "데이터 → LLM → 검증" 패턴 익히기
가장 읽기 쉬운 코드부터 시작해 AI 에이전트 앱의 기본 뼈대를 익힙니다.
- **`duck-analyst`**: LLM에 전체 데이터를 주지 않고 **스키마만 주고 SQL로 계산**하게 하는 실무 정석 패턴
  - 핵심 파일: `sql_executor.py`(보안 검증), `cli.py`(`_execute_with_retry` 자동 재시도)
- **`bench_reviewer`**: `git checkout` 대신 **`git worktree`**로 작업 폴더를 보호하며 성능을 비교하는 패턴
- **`paper-graph-local`**: 문서를 단순 텍스트가 아닌 **SQLite 노드/엣지 그래프**로 저장하고 `query_graph.py`로 다중 홉 탐색하는 패턴

### 2단계 — Rust로 "안전하고 가벼운 상주 시스템" 익히기
`Cargo.toml`과 `src/main.rs` → 테스트 코드 순서로 읽으면 문법 부담이 훨씬 줄어듭니다.
- **`syswatch_agent`**: 외부 의존성 0개(`std` 전용), **링 버퍼**(메모리 고정)와 **지속 시간 조건**으로 가짜 경보를 막는 설계
- **`agent-jail`**: 실행 전후 해시 스냅샷 + **`policy.rs` 화이트리스트**로 위험 명령을 사전 차단하는 패턴
- **`delta-watch`**: `tokio::sync::Semaphore`로 동시 요청 수를 제한하고 **64비트 SimHash**로 광고/날짜 노이즈를 거르는 기법
- **`vram_router`**: 비동기 SSE 스트리밍 중계, **`Drop` 가드(`PriorityPermit`)**로 슬롯 누수 방지, `metrics.rs` 원자적 카운터

### 3단계 — C++ / CUDA로 "속도와 메모리 구조" 익히기
C++는 구현보다 **입출력 계약과 Python 테스트/래퍼**를 먼저 읽는 것이 핵심입니다.
- **`hybrid_search`**: `stderr`(로그)와 `stdout`(JSON) 분리, **BM25 + 벡터 검색을 RRF로 병합**하는 표준 RAG 기법 (`hybrid_rrf.py`)
- **`media-digest-gpu`**: 바이너리 컨테이너(MP4) 헤더 파싱과 **밝기 히스토그램 L1 차이** 기반 키프레임 추출
- **`sim-tuner-cuda`**: 객체 배열(AoS) 대신 **배열 구조(SoA)**로 GPU 메모리 효율을 높이고 256칸 히스토그램으로 p95를 근사하는 기법

### 4단계 — AI 에이전트 인프라 확장
- **`wt-swarm`**, **`skill-eval-loop`**, **`ast-pulse-cpp`**, **`trace-vault-cpp`**, **`snap-dedup`**, **`voice-ops-local`**: 멀티 에이전트 작업 격리, 실패 로그 회귀 평가, 코드 영향 범위 압축, 트레이스 통계, 청크 중복 제거, 로컬 음성 명령을 각각 독립된 최소 구현으로 체험할 수 있습니다.

---

## 3. 공통으로 꼭 익혀둘 5가지 설계 원칙

1. **표준 출력(`stdout`)은 데이터(JSON), 로그(`stderr`)는 사람용 메시지**로 분리한다.
2. **외부 입력·LLM 출력은 항상 검증**(읽기 전용 SQL 검사, 정책 화이트리스트, 경로 탈출 방지) 후 실행한다.
3. **큰 작업은 한 번에 만들지 않고 계약(JSON 스키마)을 먼저 고정**해 모듈을 독립적으로 교체·테스트한다.
4. **외부 서버/GPU가 없어도 돌아가는 모드(`--mock`, `--demo`)**를 두어 테스트를 빠르게 유지한다.
5. **요약/검색 계층(`INDEX.md`, `hybrid_rrf.py`)을 따로 두어** 프로젝트가 쌓여도 빠르게 다시 찾는다.

---

## 4. 바로 따라 해볼 실습 명령어 3개

```bash
# 1) 하이브리드 검색(BM25 + 벡터 RRF) 직접 실행
cd ~/ai-sandbox/2026-12-25_project-idea/hybrid_search
python3 hybrid_rrf.py .. "BM25 하이브리드" --top-k 5

# 2) 지식 그래프 SQLite 다중 홉 조회
cd ~/ai-sandbox/2026-12-29_project-idea/paper-graph-local
python3 query_graph.py sample_output/paper_graph.db "" --hops 1

# 3) 현재 저장소 worktree 상태 한눈에 보기
cd ~/ai-sandbox/2026-12-31_project-idea/wt-swarm
python3 swarm_status_summary.py ~/ai-sandbox
```
