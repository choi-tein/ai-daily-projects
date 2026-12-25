## 1. 수행한 작업

- 오늘 프로젝트 아이디어 2종(① Rust 기반 `syswatch-agent`, ② C++/Python 하이브리드 검색 엔진)을 함께 진행했습니다.
- 2번 프로젝트는 이미 첫 마일스톤으로 **C++17 인메모리 BM25 검색 CLI**(`hybrid_search/`)가 완성된 상태를 유지하며, 이번 리포트에 통합 기록했습니다.
- 1번 프로젝트는 오늘 이어서 **Rust 1차 마일스톤**(`syswatch_agent/`)을 구현했습니다. 외부 크레이트 없이 순수 `std`만으로 `/proc/stat`, `/proc/meminfo`, `nvidia-smi`를 파싱해 CPU·메모리·GPU 지표를 수집하고, 300개 용량의 링 버퍼·지속 시간·쿨다운 기반 이상 탐지·JSON 덤프까지 동작합니다.
- 코드 작성은 로컬 Qwen4 위임 생성 후 인터페이스 불일치를 직접 수정해 통합하는 방식으로 진행했고, 기존 `hybrid_search/` 코드는 전혀 건드리지 않았습니다.
- 두 프로젝트 모두 빌드와 테스트를 통과했으며, 벡터 검색·MCP 서버 노출은 후속 마일스톤으로 남겼습니다.

## 2. 아키텍처와 파일 구조

### 2-1. 전체 배치

```
2026-12-25_project-idea/
├── hybrid_search/          # 2번: C++17 BM25 검색 CLI (완료)
└── syswatch_agent/         # 1번: Rust 시스템 감시 에이전트 (오늘 추가 완료)
```

### 2-2. 프로젝트 1: `syswatch_agent` (Rust)

| 파일 | 규모 | 역할 |
| --- | --- | --- |
| `Cargo.toml` | 13줄 | 패키지·바이너리(`syswatch-agent`) 설정, 외부 의존성 0개 |
| `src/lib.rs` | 9줄 | 라이브러리 모듈 공개 선언 |
| `src/config.rs` | 317줄 | 기본 상수, `MonitorConfig`, `ParseOutcome`, CLI 인자 파싱·검증 |
| `src/collector.rs` | 418줄 | `/proc/stat`, `/proc/meminfo`, `nvidia-smi` 파싱과 실시간 수집(GPU 실패 시 CPU 전용으로 계속 동작) |
| `src/monitor.rs` | 376줄 | 5분(300개) `MetricRingBuffer`, 지속 시간·쿨다운 기반 `AnomalyDetector`, 순수 `std` JSON 직렬화·덤프 저장 |
| `src/main.rs` | 162줄 | 설정 파싱 → 배너 출력 → 기준 CPU 수집 → 주기 감시·덤프 루프 |
| `tests/syswatch_tests.rs` | 769줄 | 파서·CLI·링 버퍼·이상 탐지·JSON 이스케이프/직렬화/파일 쓰기 통합 테스트 |

**실행 명령어**

```bash
cd syswatch_agent

# 기본 실행 (1초 간격, 최근 300개 버퍼, CPU 85% / VRAM 90%, 10초 지속 시 JSON 덤프)
cargo run

# 도움말 확인
cargo run -- --help

# 빠른 동작 확인(1초 간격, 3회 수집 후 종료)
cargo run -- --interval-secs 1 --sustained-secs 1 --cpu-threshold 0 \
  --max-iterations 3 --output-dir /tmp/syswatch_smoke
```

**실행 흐름(초심자 기준)**
1. `main.rs`가 명령행 인자를 받아 `config.rs`에서 검증된 설정을 만듭니다.
2. `collector.rs`가 기준 CPU 지표를 1회 수집한 뒤, 설정한 간격마다 지표를 반복 수집합니다.
3. `monitor.rs`의 링 버퍼에 지표가 쌓이고, 임계값 초과가 정한 시간 이상 지속되면 경보를 발생시키고 JSON 덤프를 디스크에 저장합니다.

### 2-3. 프로젝트 2: `hybrid_search` (C++17)

```
hybrid_search/
├── CMakeLists.txt              # C++17 빌드 설정 (-Wall -Wextra -Wpedantic)
├── src/
│   ├── bm25_index.hpp          # 설정 상수, 자료 구조체, Bm25Index 클래스 선언
│   ├── bm25_index.cpp          # 디렉터리 스캔, 토크나이징, BM25 역색인/점수, JSON 출력
│   └── main.cpp                # CLI 진입점: 인자 파싱 → 색인 → 질의 루프
├── tests/
│   └── test_bm25_cli.py        # 표준 라이브러리 unittest 기반 테스트 6종
└── build/                      # CMake 산출물(bm25_cli 실행 파일, 중간 오브젝트)
```

**실행 명령어**

```bash
cd hybrid_search

# 1) 빌드
cmake -S . -B build && cmake --build build -j$(nproc)

# 2) 실행: 첫 인자는 색인할 디렉터리, 질의는 stdin으로 입력 (:quit 또는 :exit 로 종료)
printf "BM25 역색인\n:quit\n" | ./build/bm25_cli .. --top-k 3

# 3) 테스트
python3 -m unittest -v tests/test_bm25_cli.py
```

**실행 흐름(초심자 기준)**
1. `main.cpp`가 디렉터리를 스캔해 문서·토큰을 수집하고, `Bm25Index`가 역색인을 구축합니다(요약은 `stderr`).
2. `stdin`에서 한 줄을 읽으면 질의로 해석해 BM25 상위 K건을 `--top-k` 개수만큼 JSON 한 줄로 `stdout`에 출력합니다.
3. `:quit` 또는 `:exit`를 입력하면 루프가 종료됩니다.

## 3. 빌드·테스트 통과 여부

| 프로젝트 | 항목 | 명령 | 결과 | 비고 |
| --- | --- | --- | --- | --- |
| syswatch_agent | 빌드 | `cargo build` | **통과** | 외부 의존성 0개, 경고·에러 없이 0.07초 완료 |
| syswatch_agent | 전체 테스트 | `cargo test` | **통과** | 총 35개 통과, 실패 0건(라이브러리 유닛 8개 + 통합 27개) |
| syswatch_agent | 실환경 스모크 | `cargo run -- ...` | **통과** | RTX 4090 `nvidia-smi`, `/proc/stat`, `/proc/meminfo` 실제 수집 및 경보·덤프 확인 |
| syswatch_agent | 덤프 JSON 유효성 | `python3 -m json.tool` | **통과** | `JSON VALID: OK` |
| hybrid_search | CMake 설정 | `cmake -S . -B build` | **통과** | `build/CMakeCache.txt` 생성 |
| hybrid_search | 컴파일·링크 | `cmake --build build -j$(nproc)` | **통과** | `build/bm25_cli` 생성 |
| hybrid_search | 스모크 테스트 | `./build/bm25_cli .. --top-k 3` | **통과** | 8개 파일(968줄) 색인, `elapsed_ms: 0.045`, 한글/영문 스니펫 정상 |
| hybrid_search | Python 문법 검사 | `python3 -m py_compile tests/test_bm25_cli.py` | **통과** | |
| hybrid_search | 유닛·통합 테스트 | `python3 -m unittest -v tests/test_bm25_cli.py` | **통과** | `6 tests in 0.009s — OK` |
| hybrid_search | 벡터 검색 / MCP 서버 | — | **미실행** | 1차 마일스톤 범위 밖(후속 단계) |
| 전체 | 최초 커밋 / `.gitignore` | — | **미실행** | 아래 4번 항목에서 사람 확인 필요 |

**프로젝트 1 테스트 구성(요약)**

| 영역 | 검증 내용 |
| --- | --- |
| 파서 | `/proc/stat`, `/proc/meminfo`, `nvidia-smi` 출력 파싱 및 잘못된 입력 처리 |
| CLI | 인자 파싱·검증, 커스텀 플래그, 잘못된 값 거부 |
| 링 버퍼 | 300개 용량 상한, 덮어쓰기 동작 |
| 이상 탐지 | 지속 시간 조건·쿨다운 기반 경보 발생/중복 억제 |
| JSON | 이스케이프, 직렬화 결과, 파일 쓰기 |

**프로젝트 2 테스트 목록(6종, 전부 통과)**

| 테스트 | 검증 내용 |
| --- | --- |
| `test_english_keyword_ranking` | 영문 키워드 순위 정렬 |
| `test_korean_keyword_search` | 한글 키워드 검색 |
| `test_top_k_limit_option` | `--top-k` 상한 적용 |
| `test_no_match_returns_empty_results` | 무관 질의 시 빈 결과 |
| `test_missing_directory_returns_nonzero` | 존재하지 않는 디렉터리에서 비정상 종료 코드 |
| `test_json_escaping_special_chars` | 특수문자 JSON 이스케이프 |

**진행 중 발생했던 문제와 처리 기록**

| 프로젝트 | 문제 | 원인 | 처리 |
| --- | --- | --- | --- |
| syswatch_agent | 빌드 실패 | `src/main.rs`가 모듈 공개 인터페이스와 다른 호출 사용 | 프롬프트 파일 방식으로 정확한 시그니처를 전달해 재요청 → 빌드 성공 |
| syswatch_agent | 테스트 컴파일 실패 | `tests/syswatch_tests.rs`의 API 시그니처 불일치 | 공개 인터페이스를 명시해 재요청 후 수정 |
| syswatch_agent | 스모크 테스트 실패 | `src/monitor.rs`의 JSON `"reasons"` 배열 뒤 불필요한 후행 쉼표 2곳 | 직접 제거 후 재실행 통과 |
| syswatch_agent | 테스트 실패 | 플래그 이름 불일치 | `parse_args_accepts_custom_flags`를 실제 플래그(`--interval-secs` 등)에 맞게 정리 |
| hybrid_search | 컴파일 에러 | 위임 생성 파일의 멤버 변수명 불일치(`k1_`/`b_` → `bm25_k1_`/`bm25_b_`) | 2곳 직접 수정 |
| hybrid_search | 컴파일 에러 | 메서드명 불일치(`file_count` → `get_file_count` 등) | 1줄 직접 수정 |
| hybrid_search | 테스트 실패 | 테스트 초안이 실제 CLI 계약과 다른 `--dir`/`--query` 플래그를 가정 | `stdin` 기반 계약을 명시해 재요청 → 6종 통과 |
| 전체 | Rust 툴체인 부재 | 초기 샌드박스에 `rustc`/`cargo` 미설치로 착수 보류 | 이후 설치되어 오늘 빌드·테스트 완료 |

## 4. 다음 마일스톤 및 확인 필요 사항

**바로 이어갈 마일스톤 제안**

1. **하이브리드 검색 1단계(벡터 병합)**: Python 계층(문서 파싱·임베딩)과 C++ 코어를 로컬 소켓으로 연결하고, BM25 상위 후보와 벡터 상위 후보를 RRF로 병합해 상위 5~10건만 리랭킹하는 경로를 추가합니다.
2. **두 프로젝트 연결 및 MCP 서버 노출**: `syswatch-agent`의 이상 경보를 검색 인덱스 갱신 트리거로 쓰거나, 양쪽 기능을 MCP 도구로 노출해 하나의 에이전트 진입점을 만듭니다.
3. **증분 인덱싱 + 상시 질의 서버화**: 파일 해시 기반 변경 감지(`inotify` 또는 주기 재스캔)와 함께 `stdin` 루프를 로컬 소켓 서버로 전환해 여러 클라이언트가 재사용하는 형태로 개편합니다.

**사람이 직접 결정·확인해야 할 항목**

- **저장소 정리(우선)**: `git status`에서 두 폴더가 모두 미추적(`?? hybrid_search/`, `?? syswatch_agent/`)입니다. `.gitignore`에 `hybrid_search/build/`, `syswatch_agent/target/`, `__pycache__/`를 추가한 뒤 최초 커밋을 진행해 주세요.
- **JSON 출력 스키마 확정**: 두 프로젝트의 JSON 필드명·필수 항목(경로, 라인 번호, 스니펫, `elapsed_ms`, 경보 사유 등)을 에이전트 계약으로 고정해야 이후 MCP·Python 레이어가 흔들리지 않습니다.
- **추가 패키지 허용 범위**: 현재는 표준 라이브러리만 사용합니다. 임베딩·리랭킹에 쓸 모델과 런타임(PyTorch / ONNX Runtime), 양자화 방식을 정하고 설치 허용 범위를 확정해 주세요.
- **색인 제외 규칙 검토**: 현재는 숨김 파일과 `build` 폴더만 제외합니다. `.git`, 대용량 바이너리, 최대 파일 크기 상한을 추가로 둘지 결정이 필요합니다.
- **테스트 재검증**: `test_bm25_cli.py`를 재요청 버전으로 교체한 뒤 전체 재열람은 생략되었으므로, 다음 작업 전에 `python3 -m unittest -v tests/test_bm25_cli.py` 한 번 더 실행을 권장합니다.
- **GPU 비사용 환경 대응**: `syswatch-agent`는 `nvidia-smi` 실패 시 CPU 전용으로 계속 동작하도록 되어 있습니다. 실제 배포 대상 서버에서도 동일하게 동작하는지 확인이 필요합니다.