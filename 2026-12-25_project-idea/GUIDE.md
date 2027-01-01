# 2026-12-25 프로젝트 초심자 가이드

오늘 생성된 폴더(`2026-12-25_project-idea/`)에는 두 가지 독립 프로젝트의 **첫 번째 마일스톤**이 들어 있습니다.  
Rust나 C++ 배경지식이 많지 않아도 **어디부터 보고 어떻게 실행하는지** 바로 알 수 있도록 정리했습니다.

---

## 1. 한눈에 보는 두 프로젝트

| 프로젝트 | 언어 / 빌드 | 쉬운 비유 | 현재 완성된 범위 |
| --- | --- | --- | --- |
| **`syswatch_agent/`** | Rust (`cargo`, 외부 의존성 0개) | **서버 체온계** | 1초마다 CPU·RAM·GPU(VRAM) 상태를 메모리 링 버퍼(최근 300개)에 저장하고, 기준치를 일정 시간 넘기면 경보와 JSON 덤프를 저장 |
| **`hybrid_search/`** | C++17 (`cmake`) + Python 테스트 | **빠른 사서 도감** | 폴더의 텍스트 파일을 읽어 BM25 역색인을 만들고, 표준 입력(`stdin`)으로 질의를 받아 상위 결과를 JSON 한 줄로 출력 |

> **먼저 보기 좋은 순서**: `hybrid_search/tests/test_bm25_cli.py` (Python 테스트라 C++를 몰라도 동작 규칙이 바로 보임) → `PROJECT_DECISIONS.md` (확정된 JSON 스키마와 규칙) → `REPORT.md` (빌드·테스트 결과 요약)

---

## 1-1. 구상 및 설계 의도

### `syswatch_agent` (Rust 시스템 감시)
- **문제 → 핵심 발상**: 서버가 느려지거나 GPU 메모리가 꽉 찼을 때 사후에 원인을 알기 어렵습니다. 그래서 디스크에 로그를 계속 쌓는 대신 **최근 5분(300개)만 메모리 링 버퍼에 들고 있다가, 임계치를 일정 시간 넘겼을 때만 한 번 JSON 덤프를 남기는 방식**으로 단순화했습니다.
- **모듈을 이렇게 나눈 이유**: 수집(`collector.rs` — OS 파일/`nvidia-smi` 읽기), 판단·보관(`monitor.rs` — 링 버퍼·지속 시간 판정·JSON 저장), 옵션(`config.rs`), 실행 루프(`main.rs`)를 분리해, OS 수집 로직 없이도 `monitor.rs`의 이상 탐지 규칙을 단위 테스트할 수 있게 했습니다.
- **선택과 트레이드오프**: 외부 크레이트 0개(순수 `std`)를 택해 빌드 속도와 재현성을 극대화했습니다. 대신 JSON 직렬화를 직접 구현해야 해서 배열 쉼표 같은 실수를 테스트로 철저히 막아야 하는 트레이드오프가 있습니다.
- **의도적으로 뺀 것 & 확장 지점**: 데몬화·알림 전송·프로세스별 상세 스냅샷은 제외하고, `stdout` 경고와 JSON 덤프 스키마만 먼저 고정했습니다. 나중에 덤프 생성 지점에 Slack/웹훅이나 MCP 도구를 그대로 붙일 수 있습니다.

### `hybrid_search` (C++17 BM25 검색)
- **문제 → 핵심 발상**: 폴더 전체를 매번 정규식으로 훑으면 파일이 늘수록 느려집니다. 단어마다 어느 문서·줄에 나오는지 미리 표로 만들어 두는 **인메모리 BM25 역색인**으로 밀리초 미만의 키워드 검색을 먼저 확보했습니다.
- **모듈을 이렇게 나눈 이유**: 색인·점수 계산 핵심 로직(`bm25_index.hpp`/`.cpp`)과 입출력 루프(`main.cpp`)를 분리했고, 요약 로그는 `stderr`, 검색 결과 JSON은 `stdout`으로 나눠 파이프(`| jq`)나 Python 래퍼가 결과를 깨짐 없이 파싱할 수 있게 했습니다.
- **선택과 트레이드오프**: C++ 코어는 외부 의존성 없는 표준 라이브러리만 써서 컴파일을 단순하게 유지했고, 동작 검증은 초심자도 읽기 쉬운 Python `unittest`로 작성해 **CLI 계약 자체를 테스트가 설명하도록** 설계했습니다.
- **의도적으로 뺀 것 & 확장 지점**: 벡터 임베딩·리랭킹·증분 감시는 첫 마일스톤에서 뺐습니다. `PROJECT_DECISIONS.md`의 JSON 스키마를 고정해 두었으므로, 이후 Python 벡터 검색 결과를 RRF로 합치는 단계를 덧붙이기 쉽습니다.

---

## 2. 주요 파일의 역할

```text
2026-12-25_project-idea/
├── PROJECT_IDEA.md          # Google Drive에서 받아온 원본 아이디어
├── PROJECT_DECISIONS.md     # 확정된 JSON 스키마, 패키지/색인 규칙
├── REPORT.md                # 자동 생성된 작업 요약 리포트
├── GUIDE.md                 # 지금 보고 계신 초심자용 한국어 가이드
├── hybrid_search/           # C++17 BM25 검색 CLI
│   ├── CMakeLists.txt       # 빌드 설정
│   ├── src/bm25_index.hpp   # 구조체·클래스 선언
│   ├── src/bm25_index.cpp   # 파일 스캔, 토크나이징, BM25 점수 계산
│   ├── src/main.cpp         # 실행 진입점 (색인 → 질의 루프)
│   └── tests/test_bm25_cli.py  # 동작 검증용 Python 테스트 6종
└── syswatch_agent/          # Rust 시스템 감시 에이전트
    ├── Cargo.toml           # Rust 프로젝트 설정 (외부 크레이트 없음)
    ├── src/config.rs        # CLI 옵션 파싱 및 기본값
    ├── src/collector.rs     # /proc/stat, /proc/meminfo, nvidia-smi 수집
    ├── src/monitor.rs       # 링 버퍼, 이상 감지, JSON 덤프 저장
    ├── src/main.rs          # 실행 진입점 (주기적 수집 루프)
    └── tests/syswatch_tests.rs # 통합 테스트 27종
```

---

## 3. 직접 실행 및 테스트 해보기

### A. `hybrid_search` (C++17 BM25 검색)
```bash
cd ~/ai-sandbox/2026-12-25_project-idea/hybrid_search

# 빌드
cmake -S . -B build && cmake --build build -j$(nproc)

# 검색 실행 (종료는 :quit 또는 :exit)
printf "BM25 역색인\n:quit\n" | ./build/bm25_cli .. --top-k 3

# 테스트 실행 (6개 통과 확인)
python3 -m unittest -v tests/test_bm25_cli.py
```
- **포인트**: 색인 요약 로그는 `stderr`로, 검색 결과 JSON은 `stdout`으로 분리되어 있어 다른 도구와 파이프(`| jq`)로 연결하기 쉽습니다.

### B. `syswatch_agent` (Rust 시스템 감시)
```bash
# rustup 버전 cargo가 잡히는지 확인 (1.101.0)
source ~/.cargo/env
cd ~/ai-sandbox/2026-12-25_project-idea/syswatch_agent

# 도움말 보기
cargo run -- --help

# 빠른 테스트 실행 (1초 간격, 3회만 수집 후 종료)
cargo run -- --interval-secs 1 --sustained-secs 1 --cpu-threshold 0 --max-iterations 3 --output-dir /tmp/syswatch_smoke

# 전체 테스트 실행 (총 35개 통과 확인)
cargo test
```
- **포인트**: 테스트 명령어의 `--cpu-threshold 0`은 일부러 경고를 띄워보기 위한 옵션입니다. 평소 감시할 때는 옵션 없이 `cargo run`으로 실행하면 CPU 85% 또는 VRAM 90%를 10초 이상 넘길 때만 JSON 덤프가 생깁니다.

---

## 4. 확인 완료된 상태 (최종 검토 기준)

- `.gitignore` 및 GitHub(`choi-tein/ai-daily-projects`, `main`) 반영 완료
- JSON 출력 스키마 계약 고정 완료 (`PROJECT_DECISIONS.md`)
- `PyTorch`, `ONNX Runtime` 모두 사용 허용 확정
- 색인 제외 규칙 확정: 숨김 파일/폴더(`.*`, `.git/`), `build/`, `target/`, `__pycache__/`, 바이너리 파일, 1MB 이상 파일 제외
- 배포 환경 기준: NVIDIA GPU(RTX 4090) 로컬 Ubuntu 서버 (GPU 비사용 환경 검증은 생략)
- `hybrid_search` 빌드·스모크·Python 테스트 6종 통과 / `syswatch_agent` 빌드·테스트 35종·실환경 스모크 통과

---

## 5. 마일스톤 2 업데이트 (`hybrid_search/hybrid_rrf.py`)

`PROJECT_DECISIONS.md`에 확정한 JSON 스키마와 색인 제외 규칙(숨김/`.git`, `build/`, `target/`, 바이너리, 1MB 이상 제외)을 그대로 지키는 **하이브리드 RRF 병합 레이어**를 추가했습니다.

- `hybrid_search/hybrid_rrf.py`: C++ `bm25_cli` 키워드 결과 + 문자 n-gram/단어 코사인 유사도 벡터 결과를 **RRF(Reciprocal Rank Fusion)**로 병합
- `hybrid_search/tests/test_hybrid_rrf.py`: RRF 교집합 우선 정렬, 한글 부분 일치, 숨김/바이너리 제외, 스키마 검증 테스트 4종

```bash
cd ~/ai-sandbox/2026-12-25_project-idea/hybrid_search
python3 hybrid_rrf.py .. "BM25 하이브리드" --top-k 5
python3 -m unittest discover -s tests -v
```

---

## 6. 다음 단계 추천

1. **`hybrid_search` 확장**: `run_vector_search()` 부분을 `PyTorch` 또는 `ONNX Runtime` 임베딩 백엔드로 교체해 의미 검색 정확도 향상
2. **두 프로젝트 연결**: `syswatch_agent`와 `hybrid_search`를 하나의 MCP 도구 서버로 묶어 로컬 에이전트에서 바로 조회
3. **자동 정리 습관**: 테스트 때 만든 `/tmp/syswatch_smoke` 폴더는 필요 없으면 `rm -rf /tmp/syswatch_smoke`로 지우셔도 됩니다.

---

## OCR 경험자 눈높이 해설 & CS 기본기

### `syswatch_agent` (Rust)
- **OCR 경험과 연결하기**: OCR 서버가 배치 추론 중 OOM으로 죽기 직전의 VRAM·CPU 기록을 남겨 두는 **블랙박스 로그**와 같습니다.
- **건져갈 CS/언어 기본기**:
  - **Linux `/proc` 파일시스템**: OS가 CPU·메모리 상태를 텍스트 파일처럼 보여 주는 창구.
  - **링 버퍼**: 크기를 고정하고 오래된 값부터 덮어쓰는 큐 (메모리 누수 방지, 삽입 `O(1)`).
  - **Rust `Result` / `Option`**: 실패 가능성을 컴파일 시점에 강제 확인해 예외 누락을 막는 타입.

### `hybrid_search` (C++17 + Python)
- **OCR 경험과 연결하기**: OCR 후처리에서 문자 사전(lexicon)으로 단어를 빠르게 찾고, 모델 신뢰도와 규칙 점수를 합쳐 최종 후보를 고르는 과정과 같습니다.
- **건져갈 CS/언어 기본기**:
  - **역색인(Inverted Index)**: 책 뒤의 찾아보기처럼 `단어 → 위치` 표를 미리 만들어 검색을 빠르게 하는 자료구조.
  - **RRF(Reciprocal Rank Fusion)**: 서로 다른 점수 체계(키워드 vs 벡터)를 순위(`rank`)만으로 안전하게 합치는 공식.
  - **`stdout` vs `stderr` 분리**: 데이터(JSON)와 사람용 로그를 갈라야 파이프(`| jq`) 연결이 깨지지 않습니다.
