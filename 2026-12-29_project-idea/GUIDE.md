# AI 에이전트 프로젝트 첫 번째 마일스톤 실행 가이드

이 폴더에는 `PROJECT_IDEA.md`에 제안된 두 프로젝트의 **첫 번째 마일스톤**이 서로 다른 하위 폴더로 분리되어 구현되어 있습니다.

- `paper-graph-local/`: PDF 문서 1개를 분석해 핵심 개념·주장·한계점과 관계를 SQLite 그래프, JSON, 마크다운 요약 노트로 저장하는 Python CLI
- `delta-watch/`: TOML 설정 파일의 URL 목록을 동시성 제한 아래 병렬 수집해 본문 노이즈를 제거하고, 바뀐 줄이 있을 때만 unified diff JSON 파일을 출력하는 Rust CLI

---

## 1. 한 줄 요약

| 프로젝트 | 언어 | 한 줄 요약 |
| --- | --- | --- |
| `paper-graph-local` | Python 3.11+ | PDF에서 페이지·섹션을 추출하고 로컬 LLM API(또는 테스트용 목 추출기)로 지식 그래프를 만들어 SQLite·JSON·마크다운으로 저장합니다. |
| `delta-watch` | Rust (2021) | 여러 웹 페이지를 병렬로 수집해 `<script>`·`<style>`·공백을 정리한 뒤, SQLite 이전 스냅샷 대비 바뀐 줄이 있을 때만 JSON diff 리포트를 생성합니다. |

---

## 1-1. 구상 및 설계 의도

### `paper-graph-local` (Python PDF 지식 그래프 추출)
- **문제 → 핵심 발상**: 논문이나 기술 문서를 단순 텍스트 청크로만 쪼개면 "어떤 개념이 어떤 주장을 뒷받침하고 한계가 무엇인지" 연결 관계가 사라집니다. 그래서 **PDF에서 페이지·섹션 구조를 먼저 뽑고, LLM으로 노드·엣지(근거 페이지 포함) JSON을 만들어 SQLite 그래프와 마크다운으로 동시에 남기는 구조**로 구상했습니다.
- **모듈을 이렇게 나눈 이유**: 설정(`config.py`), PDF 파싱(`pdf_parser.py`), LLM 추출(`llm_extractor.py`), 그래프 저장(`graph_store.py`), 마크다운 출력(`markdown_exporter.py`), 실행 진입점(`cli.py`)을 분리하고 `--mock` 추출기를 두어 로컬 LLM 없이도 파이프라인 전체를 테스트할 수 있게 했습니다.
- **선택과 트레이드오프**: 별도 그래프 DB 서버를 띄우는 대신 **SQLite**(`documents`/`nodes`/`edges` 테이블)를 써서 파일 하나로 백업·재현이 가능하게 했고, 같은 PDF를 다시 돌려도 중복이 생기지 않도록 멱등 갱신 구조를 넣었습니다.
- **의도적으로 뺀 것 & 확장 지점**: VLM 표/그림 인식, 다중 문서 엔티티 병합, Obsidian 양방향 링크는 다음 단계로 미뤘습니다. `graph_store.py`만 교체하거나 확장하면 Kuzu/NetworkX 그래프 탐색으로 자연스럽게 이어집니다.

### `delta-watch` (Rust 비동기 웹 변경 감지)
- **문제 → 핵심 발상**: 웹 페이지를 단순 문자열 diff로 비교하면 광고·스크립트·공백 변화 때문에 진짜 중요한 업데이트를 놓치게 됩니다. 그래서 **동시성 제한 병렬 수집 → HTML 노이즈 제거·SHA-256 해시 비교 → 실제로 본문이 바뀐 경우에만 unified diff JSON을 남기는 파이프라인**으로 단순화했습니다.
- **모듈을 이렇게 나눈 이유**: 설정(`config.rs`), 병렬 HTTP 수집(`fetcher.rs`), HTML 정리(`html_cleaner.rs`), 스냅샷 저장(`storage.rs`), diff 출력(`diff_engine.rs`), 조립(`main.rs`)을 분리해 네트워크 없이도 HTML 정리와 diff 로직을 단위 테스트할 수 있게 했습니다.
- **선택과 트레이드오프**: Python 대신 **Rust(`tokio` + `Semaphore`)**로 도메인·동시 요청 수를 안전하게 제어하면서 메모리 부담을 줄였고, 최초 수집 때는 기준 스냅샷만 저장하고 diff 파일을 내지 않아 불필요한 알림 노이즈를 없앴습니다.
- **의도적으로 뺀 것 & 확장 지점**: SimHash 근사 비교, `ETag`/`Last-Modified` 조건부 요청, Python LLM 3줄 브리핑 워커는 후속 마일스톤으로 미뤘습니다. 변경 시 출력되는 JSON diff 파일이 곧바로 LLM 요약 워커의 입력 계약이 됩니다.

---

## 2. 프로젝트별 실행 흐름도

### 2-1. `paper-graph-local` 실행 흐름

```mermaid
flowchart TD
    A["CLI 실행 (cli.py)"] --> B["설정 생성 및 입력 검증 (config.py)"]
    B --> C["PDF 페이지·섹션 추출 (pdf_parser.py)"]
    C --> D{"--mock 옵션 사용 여부"}
    D -- "예 (오프라인 테스트)" --> E["섹션 기반 목 그래프 생성"]
    D -- "아니오 (실제 추론)" --> F["로컬 OpenAI 호환 LLM API 호출"]
    F --> G["JSON 펜스 제거 및 스키마 검증"]
    E --> H["SQLite 그래프 저장 (graph_store.py)"]
    G --> H
    H --> I["JSON 및 마크다운 요약 노트 저장 (markdown_exporter.py)"]
    I --> J["문서 ID·노드·엣지 개수 요약 출력"]
```

### 2-2. `delta-watch` 실행 흐름

```mermaid
flowchart TD
    A["바이너리 실행 (main.rs)"] --> B["TOML 설정 로드 및 검증 (config.rs)"]
    B --> C["SQLite 스냅샷 저장소 열기 (storage.rs)"]
    C --> D["Semaphore 동시성 제한 병렬 수집 (fetcher.rs)"]
    D --> E{"HTTP 수집 성공 여부"}
    E -- "실패" --> F["경고 로그 출력 후 다음 URL 계속"]
    E -- "성공" --> G["script/style/공백 제거 및 SHA-256 계산 (html_cleaner.rs)"]
    G --> H["SQLite에서 직전 스냅샷 조회"]
    H --> I{"이전 스냅샷 존재 여부"}
    I -- "없음 (최초 수집)" --> J["기준 스냅샷만 저장 (JSON 미출력)"]
    I -- "있음" --> K{"해시 및 unified diff 변경 여부"}
    K -- "동일함" --> L["변화 없음으로 집계 (JSON 미출력)"]
    K -- "변경됨" --> M["새 스냅샷 저장 및 JSON diff 출력 (diff_engine.rs)"]
```

---

## 3. 주요 파일 역할

### `paper-graph-local/`

- `config.py`: 기본 LLM 주소·모델·타임아웃·파일명 상수와 설정 검증(`validate_config`)
- `pdf_parser.py`: `pypdf`로 페이지별 텍스트를 추출하고 번호형·표준 학술 섹션 제목을 분리
- `llm_extractor.py`: OpenAI 호환 `/chat/completions` 호출, 응답 JSON 검증, 오프라인 테스트용 목(`--mock`) 추출기
- `graph_store.py`: SQLite에 `documents`, `nodes`, `edges` 테이블을 만들고 같은 PDF 재실행 시 중복 없이 갱신
- `markdown_exporter.py`: 읽기 쉬운 JSON 그래프 파일(`paper_graph.json`)과 마크다운 요약 노트(`paper_summary.md`) 저장
- `cli.py`: 전체 파이프라인을 순서대로 실행하고 결과 요약을 출력하는 진입점
- `create_sample_pdf.py`: 외부 라이브러리 없이 2페이지 샘플 기술 문서 PDF를 만드는 보조 스크립트
- `tests/test_pipeline.py`: 설정 검증, PDF 파싱, JSON 파싱, SQLite 중복 방지, 마크다운 출력, 종단간 `--mock` 실행 테스트

### `delta-watch/`

- `Cargo.toml`: `tokio`, `reqwest`(rustls), `scraper`, `rusqlite`(bundled), `similar`, `serde`, `toml`, `sha2`, `chrono`, `anyhow`, `ego-tree` 의존성 정의
- `sources.toml`: 기본 동시성(`max_concurrency = 4`), 타임아웃, SQLite 경로, 출력 폴더, 수집 대상 URL 10곳 설정
- `src/config.rs`: TOML 파일 로드 및 동시성·URL 스킴(`http://`, `https://`) 검증 + 단위 테스트
- `src/html_cleaner.rs`: `<script>`, `<style>`, `<noscript>`, `<svg>`, `<template>` 제거, 공백 정규화, SHA-256 해시 계산 + 단위 테스트
- `src/diff_engine.rs`: `similar` 기반 unified diff 생성, 변경 줄 수 계산, UTF-8 JSON 리포트 파일 저장 + 단위 테스트
- `src/storage.rs`: SQLite `snapshots` 테이블 초기화, 직전 스냅샷 조회, 새 스냅샷 저장 + 단위 테스트
- `src/fetcher.rs`: `tokio::sync::Semaphore`로 동시 요청 수를 제한해 병렬 HTTP GET 수행
- `src/main.rs`: 설정 로드 → 병렬 수집 → 정규화 → 비교 → 저장/JSON 출력을 순서대로 묶는 진입점

---

## 4. 실행 및 테스트 명령어

### `paper-graph-local` 실행·테스트

```bash
cd paper-graph-local

# 1. 단위·통합 테스트 실행
.venv/bin/pytest -v

# 2. 샘플 PDF 생성 (이미 생성되어 있음)
.venv/bin/python create_sample_pdf.py

# 3. 오프라인 목 모드로 파이프라인 전체 실행
.venv/bin/python cli.py --pdf sample_data/sample_paper.pdf --output-dir sample_output --mock

# 4. 로컬 OpenAI 호환 LLM 서버와 연결해 실제 추출 실행
.venv/bin/python cli.py --pdf sample_data/sample_paper.pdf --output-dir real_output \
  --llm-url http://127.0.0.1:5712/v1 --llm-model qwen4-35b-a3b-gsq-rco-q3_k_xl
```

실행이 끝나면 `sample_output/` 폴더에 `paper_graph.db`, `paper_graph.json`, `paper_summary.md` 파일이 생성됩니다.

### `delta-watch` 빌드·테스트·실행

```bash
cd delta-watch

# 1. 단위 테스트 실행
cargo test

# 2. 릴리즈 바이너리 빌드
cargo build --release

# 3. 기본 설정(sources.toml, URL 10곳)으로 1회 수집 실행
./target/release/delta-watch --config sources.toml
```

- 첫 실행에서는 기준 스냅샷만 SQLite(`delta_watch.db`)에 저장하고 `diffs/` 폴더에 JSON을 만들지 않습니다.
- 두 번째 실행부터 본문 줄이 실제로 바뀐 URL에 대해서만 `diffs/<소스이름>_<시각>.json` 파일이 생성됩니다.

---

## 5. 다음 단계 제안

### `paper-graph-local` 다음 마일스톤
- 표·다이어그램 페이지를 이미지로 렌더링해 로컬 VLM으로 추가 해석하기
- 서로 다른 논문 사이에서 같은 개념 노드를 자동으로 병합하는 엔티티 정규화 추가하기
- 특정 질문을 받아 SQLite 그래프 경로와 `evidence_page` 근거를 함께 반환하는 질의 명령 추가하기

### `delta-watch` 다음 마일스톤
- `ETag` / `Last-Modified` 조건부 요청(`HTTP 304`)을 추가해 트래픽과 파싱 비용 줄이기
- URL별 CSS 셀렉터 지정 및 날짜·조회수 같은 무시 패턴(정규식) 필터 추가하기
- 생성된 JSON diff만 Python 워커를 통해 로컬 LLM에 넘겨 3줄 한국어 브리핑 마크다운으로 요약하기

---

## OCR 경험자 눈높이 해설 & CS 기본기

### `paper-graph-local` (Python)
- **OCR 경험과 연결하기**: 문서에서 글자 박스만 뽑는 데서 끝나지 않고, 레이아웃 분석으로 표·제목·본문의 **연결 관계**까지 복원하는 단계와 닮았습니다.
- **건져갈 CS/언어 기본기**:
  - **노드/엣지 그래프**: 개체(개념)와 관계(근거/한계)를 테이블 2개로 저장하면 다중 홉(A→B→C) 탐색이 가능해집니다.
  - **멱등성(Idempotency)**: 같은 PDF를 두 번 돌려도 중복 데이터가 쌓이지 않고 같은 결과가 유지되는 성질.

### `delta-watch` (Rust)
- **OCR 경험과 연결하기**: 스캔 이미지에서 먼지·배경 노이즈를 먼저 지운 뒤 글자가 실제로 바뀌었는지 비교하는 전처리와 같습니다.
- **건져갈 CS/언어 기본기**:
  - **SimHash & 해밍 거리**: 완전히 같지 않아도 "비슷한 문서"끼리 가까운 64비트 숫자가 되게 만들어 거짓 알림을 줄이는 기법.
  - **비동기 동시성(`tokio` + `Semaphore`)**: 네트워크 응답을 기다리는 동안 CPU가 놀지 않게 하되, 동시 요청 수는 상한으로 제어.
