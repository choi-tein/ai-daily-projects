# 2026-12-31 AI 에이전트 프로젝트 가이드

이 문서는 `PROJECT_IDEA.md`에 제안된 두 프로젝트 각각의 **첫 번째 마일스톤**을 초심자 눈높이에서 이해하고 직접 실행할 수 있도록 정리한 순수 한국어 안내서입니다.

- **`wt-swarm` (Rust)**: 여러 AI 코딩 에이전트나 테스트 명령을 서로 다른 Git worktree에 격리해 백그라운드로 실행하고, 상태와 최근 로그 20줄을 실시간 터미널 대시보드(TUI)로 감시하는 도구입니다.
- **`trace-vault-cpp` (C++)**: 로컬 LLM 추론 트레이스 JSONL 100만 건을 컬럼형 압축 세그먼트(`.tvault`)로 변환하고, `mmap` + 시간 범위/블룸 필터 프루닝으로 p50/p95/p99 TTFT를 50ms 이내에 집계하는 스토리지 엔진 벤치마크입니다.

---

## 1. 구상 및 설계 의도

### 프로젝트 1: `wt-swarm` (Rust)

#### ① 문제 → 핵심 발상
- **문제**: 하나의 Git 저장소에서 여러 에이전트나 스크립트를 동시에 실행하면 같은 파일을 덮어쓰거나 브랜치가 뒤섞이고, 어느 작업이 끝났거나 실패했는지 터미널 탭을 오가며 확인하기 어렵습니다.
- **핵심 발상**: Git의 기본 기능인 `git worktree`로 작업별 격리 폴더와 전용 브랜치를 자동 생성하고, `wt-swarm` 자기 자신을 숨김 워커(`run-worker`)로 백그라운드 실행해 로그와 종료 상태를 `.wt-swarm/` 아래에 일관되게 기록한 뒤 `ratatui` TUI로 한 화면에서 보여줍니다.

#### ② 모듈을 이렇게 나눈 이유
- `src/config.rs`: 경로 규칙, 상수(`MAX_LOG_LINES = 20`, `REFRESH_INTERVAL_MS = 250`), 상태 열거형(`TaskStatus`), 작업 기록(`TaskRecord`), 이름 검증 함수를 한곳에 모아 다른 모듈이 같은 규칙을 공유하게 했습니다.
- `src/worktree.rs`: Git 저장소 루트 탐색, worktree/브랜치 생성·정리, `tasks.json` 원자적 저장(임시 파일 작성 후 이름 변경)만 전담해 Git 조작과 상태 영속화를 분리했습니다.
- `src/runner.rs`: 백그라운드 워커 프로세스 생성, 표준 출력/에러 로그 파일 리다이렉션, 최근 N줄 로그 읽기를 담당해 실행 로직과 화면 표시를 분리했습니다.
- `src/tui.rs`: `DashboardState`와 `render_dashboard`를 분리해 실제 터미널이 없는 환경에서도 `TestBackend`로 화면 렌더링이 깨지지 않는지 자동 검증할 수 있게 했습니다.
- `src/main.rs`: `clap` 기반 CLI 인자 해석과 각 모듈을 순서대로 연결하는 진입점 역할만 수행합니다.

#### ③ 주요 기술·구현 선택과 대안(트레이드오프)
- **Git CLI 호출 vs `git2` 라이브러리**: `git2`(libgit2)는 C 라이브러리 빌드 의존성과 API 복잡도가 높습니다. 첫 마일스톤에서는 시스템의 `git` CLI를 `std::process::Command`로 감싸 의존성을 줄이고, 초심자가 실제로 실행되는 명령을 직관적으로 이해할 수 있게 선택했습니다.
- **숨김 `run-worker` 셀프 스폰 vs `tokio` 데몬**: 상시 데몬 서버는 소켓 프로토콜과 수명주기 관리가 복잡해집니다. 현재 바이너리가 `run-worker`로 자신을 백그라운드 실행하고 종료 시 `tasks.json`만 갱신하는 방식은 CLI 종료 후에도 작업이 안정적으로 이어지고 구현이 매우 단순합니다.
- **원자적 JSON 저장 vs SQLite**: 작업 수가 수~수십 개 수준인 첫 마일스톤에서는 사람이 직접 열어 확인할 수 있는 `tasks.json`(임시 파일 → rename)이 디버깅과 구조 파악에 훨씬 유리합니다.

#### ④ 첫 마일스톤에서 의도적으로 뺀 것과 다음 확장 지점
- **의도적으로 뺀 것**: 공용 빌드 캐시 심볼릭 링크 자동 연결, CPU/RAM/GPU(NVML) 실시간 모니터링, diff 요약 및 자동 병합 게이트, 로컬 LLM 작업 분해 어댑터.
- **다음 확장 지점**: `worktree.rs`에 캐시 심볼릭 링크 연결 함수 추가, `tui.rs`에 `d`(diff 확인)·`m`(병합)·`x`(삭제) 단축키 추가, `runner.rs`에 타임아웃/중단 시그널 및 리소스 수집기 추가.

---

### 프로젝트 2: `trace-vault-cpp` (C++)

#### ① 문제 → 핵심 발상
- **문제**: 로컬 LLM 추론 로그(TTFT, TPS, 토큰 수, 모델명, 스킬명 등)를 일반 JSONL 텍스트로 쌓으면 필드 이름과 숫자가 매 줄 반복되어 용량이 빠르게 커지고, 특정 기간이나 스킬만 집계할 때도 파일 전체를 처음부터 다시 파싱해야 합니다.
- **핵심 발상**: 데이터를 행 단위가 아닌 **컬럼형(SoA: Structure of Arrays)**으로 묶어 세그먼트별로 저장합니다. 타임스탬프와 수치는 **Delta + ZigZag + Varint**, 문자열(모델명/스킬명)은 **사전 인코딩(Dictionary) + 블룸 필터**로 변환한 뒤 블록 압축합니다. 조회 시에는 `mmap`으로 파일 끝 인덱스를 먼저 읽고, 시간 범위와 블룸 필터로 불필요한 세그먼트를 건너뛴 뒤 필요한 컬럼만 선택적으로 해제해 집계합니다.

#### ② 모듈을 이렇게 나눈 이유
- `src/types.hpp`: 파일 매직 바이트, 기본 세그먼트 크기(`100,000`행), 256비트 블룸 필터, 메타데이터/필터/결과 구조체를 공통 계약으로 정의했습니다.
- `src/codec.hpp` / `src/codec.cpp`: ZigZag, Varint, Delta 인코딩과 zlib 블록 압축을 단일 인터페이스로 격리해, 추후 압축 알고리즘을 Zstd나 LZ4로 교체할 때 이 파일만 수정하면 되도록 설계했습니다.
- `src/segment_writer.hpp` / `src/segment_writer.cpp`: 경량 JSONL 파서와 세그먼트 버퍼 플러시 로직을 담당해 파일 쓰기 레이아웃을 한 파일 안에서 끝까지 추적할 수 있게 했습니다.
- `src/segment_reader.hpp` / `src/segment_reader.cpp`: POSIX `mmap`을 RAII 구조체(`MappedFile`)로 안전하게 감싸고, 세그먼트 프루닝·선택적 컬럼 디코딩·`std::nth_element` 기반 백분위수 계산을 수행합니다.
- `src/sample_generator.hpp` / `src/sample_generator.cpp`: 고정 시드(`20261231`)로 재현 가능한 JSONL을 빠르게 생성하고, 마지막 10% 구간에만 `rare-audit` 스킬을 배치해 블룸 필터 스킵 효과를 눈으로 확인할 수 있게 했습니다.
- `src/main.cpp`: `generate`, `ingest`, `query`, `bench` 서브커맨드를 제공하는 CLI 벤치마크 진입점입니다.

#### ③ 주요 기술·구현 선택과 대안(트레이드오프)
- **zlib(레벨 1) vs Zstd/LZ4**: 현재 환경에 `libzstd`/`liblz4` 개발 헤더가 없어 외부 설치 없이 바로 빌드·링크되는 `zlib 1.3`을 사용했습니다. 그래도 Delta + ZigZag + Varint + 사전 인코딩 덕분에 100만 건 JSONL(143.36MB)을 8.68MB(**16.5배 압축**)로 줄이고 초당 약 140만 건 속도로 적재할 수 있습니다.
- **단일 `.tvault` 파일(푸터 인덱스) vs 다중 세그먼트 파일**: 첫 마일스톤에서는 파일 관리와 벤치마크를 단순하게 하기 위해 모든 세그먼트와 인덱스 푸터를 단일 파일에 담았습니다. 파일 끝 트레일러에서 푸터 오프셋만 읽으면 즉시 전체 세그먼트 메타데이터에 접근할 수 있습니다.
- **경량 JSONL 파서 vs 외부 JSON 라이브러리**: `nlohmann/json` 같은 의존성을 추가하는 대신 필수 키 7개만 직접 파싱해 컴파일 속도와 처리량을 모두 확보했습니다.
- **`std::nth_element` vs 전체 정렬**: p50/p95/p99를 구할 때 전체 배열을 정렬(`O(N log N)`)하지 않고 평균 `O(N)`인 `std::nth_element`를 사용해 대량 매칭 시에도 지연을 낮췄습니다.

#### ④ 첫 마일스톤에서 의도적으로 뺀 것과 다음 확장 지점
- **의도적으로 뺀 것**: Unix 소켓/HTTP 실시간 수집 서버, Zstd/LZ4 플러그인 연결, 프롬프트 해시 기반 반복 탐지, 오래된 세그먼트 자동 롤업(다운샘플링), DuckDB/Arrow 연동.
- **다음 확장 지점**: `codec.cpp`에 `libzstd` 백엔드 추가, `segment_writer.cpp`에 실시간 스트리밍 수집기와 `fdatasync` 내구성 제어 추가, `segment_reader.cpp`에 다중 세그먼트 병렬 집계 및 Python 분석 스크립트 연동.

---

## 2. 실행 흐름도

### `wt-swarm` 실행 흐름도

```mermaid
flowchart TD
    A["사용자 CLI 실행 (wt-swarm)"] --> B{"서브커맨드 선택"}
    B -->|"new task-name --cmd ..."| C["Git 저장소 루트 탐색 (find_repo_root)"]
    C --> D["브랜치 및 worktree 생성 (create_worktree)"]
    D --> E["숨김 run-worker 백그라운드 실행 (spawn_background_task)"]
    E --> F["tasks.json에 running 상태 저장"]
    F --> G["run-worker가 sh -c 명령 실행 및 로그 파일 기록"]
    G --> H["종료 코드와 함께 done/failed 상태 갱신"]
    B -->|"list"| I["tasks.json 읽어 상태/시간/브랜치 표 출력"]
    B -->|"logs task-name"| J["최근 로그 최대 20줄 출력"]
    B -->|"tui"| K["실시간 대시보드 루프 (250ms 주기 갱신)"]
    K --> H
    B -->|"remove task-name"| L["worktree·브랜치·기록 정리"]
```

### `trace-vault-cpp` 실행 흐름도

```mermaid
flowchart TD
    A["CLI 실행 (trace_vault bench/generate/ingest/query)"] --> B["샘플 JSONL 생성 (100만 건, 143.36MB)"]
    B --> C["JSONL 라인 파싱 및 컬럼형 버퍼 적재 (SoA)"]
    C --> D["10만 건마다 세그먼트 플러시 (Delta/Varint/사전 + zlib)"]
    D --> E["블룸 필터·최소/최대 시간 인덱스 푸터 기록 (.tvault, 8.68MB)"]
    E --> F["조회 시 mmap 매핑 및 인덱스 푸터 읽기"]
    F --> G{"시간 범위·블룸 필터 검사"}
    G -->|"조건 불일치"| H["세그먼트 스킵 (프루닝)"]
    G -->|"가능성 있음"| I["필요한 컬럼만 선택 압축 해제 (ttft, tps 등)"]
    I --> J["조건 일치 행 수집 및 nth_element로 p50/p95/p99 계산"]
    J --> K["집계 결과 및 소요 시간(ms) 출력"]
```

---

## 3. 주요 파일 역할

### `wt-swarm/`
| 파일 | 역할 |
| --- | --- |
| `wt-swarm/Cargo.toml` | Rust 패키지 및 의존성(`anyhow`, `chrono`, `clap`, `crossterm`, `ratatui`, `serde`, `serde_json`) 정의 |
| `wt-swarm/src/config.rs` | 공통 상수, `TaskStatus`, `TaskRecord`, `SwarmPaths`, 작업 이름 검증 및 유닛 테스트 |
| `wt-swarm/src/worktree.rs` | Git 저장소 루트 탐색, `git worktree` 생성·제거, `tasks.json` 원자적 저장/조회 |
| `wt-swarm/src/runner.rs` | 백그라운드 워커 스폰, 로그 리다이렉션, 최근 20줄 로그 읽기 및 유닛 테스트 |
| `wt-swarm/src/tui.rs` | `ratatui` 실시간 대시보드 렌더링 및 `TestBackend` 유닛 테스트 |
| `wt-swarm/src/main.rs` | `clap` CLI 진입점 (`new`, `list`, `logs`, `tui`, `remove`, 내부 `run-worker`) |

### `trace-vault-cpp/`
| 파일 | 역할 |
| --- | --- |
| `trace-vault-cpp/CMakeLists.txt` | C++20 + `zlib` 기반 실행 파일(`trace_vault`) 및 테스트(`trace_vault_tests`) 빌드 설정 |
| `trace-vault-cpp/src/types.hpp` | 파일 포맷 상수, 256비트 블룸 필터, 메타데이터/필터/결과 구조체 |
| `trace-vault-cpp/src/codec.hpp`, `src/codec.cpp` | ZigZag, Varint, Delta 인코딩/디코딩 및 `zlib` 블록 압축 래퍼 |
| `trace-vault-cpp/src/segment_writer.hpp`, `src/segment_writer.cpp` | 경량 JSONL 파서, SoA 세그먼트 버퍼, `.tvault` 파일 라이터 |
| `trace-vault-cpp/src/segment_reader.hpp`, `src/segment_reader.cpp` | POSIX `mmap` 리더, 시간 범위·블룸 필터 프루닝, 선택적 컬럼 해제 및 백분위수 집계 |
| `trace-vault-cpp/src/sample_generator.hpp`, `src/sample_generator.cpp` | 재현 가능한 샘플 LLM 트레이스 JSONL 생성기 |
| `trace-vault-cpp/src/main.cpp` | `generate`, `ingest`, `query`, `bench` CLI 진입점 |
| `trace-vault-cpp/tests/test_trace_vault.cpp` | 인코딩 왕복, 블룸 필터, JSONL 파서, 엔드투엔드 적재·조회 검증 유닛 테스트 |

---

## 4. 실행 및 테스트 명령어

### `wt-swarm` (Rust)
```bash
cd /home/tein/ai-sandbox/2026-12-31_project-idea/wt-swarm

# 유닛 테스트 (18개)
cargo test

# 릴리즈 빌드
cargo build --release

# 임의의 Git 저장소에서 사용 예시
./target/release/wt-swarm new demo-task --cmd "echo '작업 시작' && sleep 1 && echo '완료'"
./target/release/wt-swarm list
./target/release/wt-swarm logs demo-task
./target/release/wt-swarm tui        # q 또는 Esc로 종료, j/k 또는 방향키 이동
./target/release/wt-swarm remove demo-task
```

### `trace-vault-cpp` (C++)
```bash
cd /home/tein/ai-sandbox/2026-12-31_project-idea/trace-vault-cpp

# 빌드 및 유닛 테스트
cmake -B build -S .
cmake --build build -j4
ctest --test-dir build --output-on-failure

# 100만 건 엔드투엔드 벤치마크 실행 (생성 -> 압축 적재 -> 시간 창/스킬 질의 -> 블룸 필터 시연)
./build/trace_vault bench --count 1000000 --skill code-gen --dir /tmp/trace_vault_bench
```

#### 실제 측정된 벤치마크 결과 (100만 건)
- 샘플 JSONL 생성: `143.36 MB` (`95.24 ms`)
- 컬럼형 압축 변환: `8.68 MB` (**`16.5x` 압축률**), `713.27 ms` (`1,401,988 rows/sec`)
- 시간 창(마지막 30%) + `code-gen` 질의: 세그먼트 `4 / 10` 스캔(시간 스킵 `6`개), `56,627`건 매칭, `p50=214.77ms`, `p95=336.50ms`, `p99=347.26ms`, 평균 TPS `77.48`, **소요 시간 `13.77 ms`** (50ms 목표 달성)
- 희귀 스킬(`rare-audit`) 질의: 세그먼트 `1 / 10` 스캔(블룸 스킵 `9`개), `16,795`건 매칭, **소요 시간 `3.18 ms`** (50ms 목표 달성)

---

## 5. 다음 단계
1. **`wt-swarm` 확장**: 공용 빌드 캐시 심볼릭 링크 연결, `diff` 요약 보기 및 본 브랜치 병합 단축키, NVML 기반 GPU VRAM/CPU/RAM 모니터링 패널을 추가합니다.
2. **`trace-vault-cpp` 확장**: `libzstd` 개발 패키지를 설치해 `codec.cpp`의 압축 백엔드를 Zstd로 확장하고, 로컬 추론 서버에서 실시간으로 이벤트를 받아 적재하는 Unix 소켓/HTTP 수집 계층과 Python 분석 스크립트를 연결합니다.

---

## OCR 경험자 눈높이 해설 & CS 기본기

### `trace-vault-cpp` (C++)
- **OCR 경험과 연결하기**: OCR API를 운영할 때 요청당 전처리/추론/후처리 시간을 쌓아 병목 구간을 찾는 프로파일링 로그와 같습니다.
- **건져갈 CS/언어 기본기**:
  - **TTFT / TPS / p95**: 첫 글자 지연, 초당 생성 속도, 그리고 극단적 느림을 숨기지 않는 95백분위 지표.
  - **압축 저장 포맷**: 수십 GB로 쌓이는 로그를 그대로 두지 않고 인코딩·세그먼트로 나눠 보관 비용을 줄이는 설계.

### `wt-swarm` (Rust)
- **OCR 경험과 연결하기**: 모델 A와 모델 B의 전처리 실험을 같은 폴더에 덮어쓰지 않고 실험 폴더별로 분리해 동시에 돌리는 것과 같습니다.
- **건져갈 CS/언어 기본기**:
  - **`git worktree` 격리**: 저장소 기록은 공유하면서 작업 디렉터리만 여러 개로 분리해 파일 충돌을 원천 차단.
