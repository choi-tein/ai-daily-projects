## 1. 수행한 작업

- 2026-12-29 프로젝트 아이디어 원문의 두 제안 중, **`paper-graph-local`(Python)** 와 **`delta-watch`(Rust)** 두 프로젝트를 각각 하위 폴더로 분리해 **첫 번째 마일스톤 범위까지** 구현했습니다.
- `paper-graph-local`는 PDF 1개를 읽어 페이지별 텍스트·섹션을 분리하고, 로컬 OpenAI 호환 LLM(또는 목 모드)로 핵심 개념·주장·한계점을 JSON으로 뽑아 SQLite 그래프와 마크다운 요약 노트로 저장하는 최소 파이프라인을 완성했습니다.
- `delta-watch`는 TOML에 적힌 URL 10곳을 동시성 제한으로 병렬 수집하고, `<script>`/`<style>`/공백을 제거한 본문 스냅샷을 SQLite에 저장한 뒤 이전 스냅샷과 비교해 변경이 있을 때만 unified diff JSON을 출력하는 최소 변경 감지기를 완성했습니다.
- 부속 산출물로 전체 가이드 `GUIDE.md`, 아이디어 원문 `PROJECT_IDEA.md`, 협업 규칙 `AGENTS.md`를 작성하고, 최상위 `.gitignore`에 `.venv/`, `venv/`, `node_modules/` 패턴을 추가했습니다.
- 코드 대다수는 로컬 Qwen4 워커에 위임해 생성했고, 문법 오류·타임아웃이 발생한 일부 파일(`llm_extractor.py`, `cli.py` 일부, `html_cleaner.rs`, `main.rs` 일부)은 규칙에 따라 직접 보완·재작성했습니다.

## 2. 아키텍처와 파일 구조

```
2026-12-29_project-idea/
├─ AGENTS.md                 # 에이전트 협업·작성 규칙
├─ GUIDE.md                  # 전체 가이드(구조도, 파일 역할, 실행·테스트 명령)
├─ PROJECT_IDEA.md           # 아이디어 원문(두 프로젝트 제안서)
│
├─ paper-graph-local/        # Python: 문서 구조화 + 로컬 지식 그래프
│  ├─ cli.py                 # 파이프라인 진입점(인자 파싱, 단계 orchestration)
│  ├─ config.py              # PipelineConfig, 기본 설정 생성·검증
│  ├─ pdf_parser.py          # pypdf 기반 페이지 텍스트/섹션 추출
│  ├─ llm_extractor.py       # 로컬 LLM 호출 → nodes/edges/evidence_page JSON
│  ├─ graph_store.py         # SQLite 저장소(documents/nodes/edges), 멱등 갱신
│  ├─ markdown_exporter.py   # JSON + 마크다운 요약 노트 출력
│  ├─ create_sample_pdf.py   # 외부 라이브러리 없이 2페이지 샘플 PDF 생성
│  ├─ requirements.txt       # pypdf, pytest 등 의존성
│  ├─ sample_data/sample_paper.pdf
│  ├─ sample_output/         # paper_graph.db / paper_graph.json / paper_summary.md
│  └─ tests/test_pipeline.py # 단위 + 통합 테스트
│
└─ delta-watch/              # Rust: 비동기 웹 수집 + 변경 감지
   ├─ Cargo.toml             # tokio, reqwest, scraper, similar, rusqlite 등
   ├─ Cargo.lock
   ├─ sources.toml           # 감시 대상 URL 10곳(주기·셀렉터·무시 패턴)
   └─ src/
      ├─ main.rs             # CLI 진입점(수집 → 저장 → diff → JSON 출력)
      ├─ config.rs           # TOML 설정 파싱·검증
      ├─ fetcher.rs          # Semaphore 기반 동시성 제한 병렬 HTTP 수집
      ├─ html_cleaner.rs     # script/style/공백 제거, 본문 정규화
      ├─ storage.rs          # SQLite snapshots 저장·조회
      └─ diff_engine.rs      # unified diff 생성 + JSON 리포트 저장
```

**실행 명령어**

```bash
# 1) paper-graph-local (Python)
cd paper-graph-local
python3 -m venv .venv                      # 최초 1회
.venv/bin/pip install -r requirements.txt   # 최초 1회
.venv/bin/python create_sample_pdf.py       # 샘플 PDF 재생성(선택)
.venv/bin/python cli.py --pdf sample_data/sample_paper.pdf --output-dir sample_output --mock
.venv/bin/pytest -v                         # 테스트 실행

# 2) delta-watch (Rust)
cd delta-watch
cargo test
cargo build --release
./target/release/delta-watch --config sources.toml
```

## 3. 빌드·테스트 통과 여부

| 항목 | 대상 | 결과 | 비고 |
|---|---|---|---|
| Python 문법 검사 (`py_compile`) | `paper-graph-local` 전체 8개 파일 | **통과** | 1차 `llm_extractor.py`는 따옴표/백틱 이스케이프 문제로 `SyntaxError` → 재작성 후 통과 |
| Python 테스트 (`pytest -v`) | `paper-graph-local` | **통과 (7 passed, 0.30s)** | 단위·통합 테스트 포함 |
| CLI 스모크 실행 (`--mock`) | `paper-graph-local` | **통과** | 문서 ID 1, 페이지 2, 섹션 6, 노드 6, 엣지 5 출력 + 3개 산출물 파일 생성 확인 |
| Rust 단위 테스트 (`cargo test`) | `delta-watch` | **통과 (13 passed / 0 failed)** | config / storage / diff_engine 테스트 |
| Rust 릴리즈 빌드 (`cargo build --release`) | `delta-watch` | **통과 (경고 존재)** | 미사용 필드, 테스트 전용 헬퍼 관련 경고만 발생 |
| E2E 스모크 테스트 | `delta-watch` + 로컬 HTTP 서버 | **통과** | 1회차 저장 → 2회차 동일 본문 무시 → 3회차 변경 감지 및 `unified_diff` JSON 출력 (`DELTA_WATCH_E2E_OK`) |
| 한자·일본어 문자 스캔 | 전체 코드·주석·독스트링·문서 | **통과 (TOTAL_HITS=0)** | 초기 8건 발견 후 한국어로 치환, 재스캔에서 0건 |
| 실제 LLM 연동(모드가 아닌 경로) | `paper-graph-local` | **미실행** | 서버 엔드포인트·모델명·키 설정이 없어 `--mock` 모드로만 검증 |
| 실전 논문 PDF 파싱 검증 | `paper-graph-local` | **미실행** | 자체 생성한 2페이지 샘플만 사용, 다단 레이아웃·표·수식 케이스 미검증 |
| 외부 사이트 대상 상주 폴링 | `delta-watch` | **미실행** | 로컬 서버 대상 스모크만 수행, 실외 URL 10곳 장기 운영 미검증 |
| Git 커밋 | 저장소 전체 | **미실행** | `.gitignore` 수정(M) 및 프로젝트 폴더 전체(`?? ./`)가 스테이징·커밋되지 않은 상태 |

## 4. 다음 마일스톤 및 확인 필요 사항

**다음 마일스톤 제안**

1. **`paper-graph-local` 실전 강화**: PyMuPDF/Docling 계열 파서로 교체해 다단 레이아웃·표·수식·캡션 영역을 분리하고, 표/다이어그램 이미지 해석용 로컬 VLM 호출 경로를 추가합니다. 이어서 유사 엔티티 병합(임베딩 기반 정규화)을 붙여 그래프 품질을 올립니다.
2. **`delta-watch` 노이즈 제거 정교화**: SimHash 거리 임계치 판정을 추가해 "줄 단위 변경" 이상부터만 diff 큐에 올리도록 하고, ETag / Last-Modified 조건부 요청·도메인별 속도 제한·지수 백오프를 구현합니다. RSS/Atom 및 JSON API 파서도 같은 단계에서 함께 붙이기 좋습니다.
3. **의미 변화 분석 브리지**: 걸러진 diff만 받아 로컬 LLM으로 "신규 기능 / 브레이킹 체인지 / 가격 변동" 판별 + 중요도 점수 + 3줄 한국어 요약을 생성하는 Python 워커를 붙여, 마크다운 브리핑 피드를 자동 발행합니다.

**사람이 직접 결정·확인해야 할 항목**

- **로컬 LLM 연동 정보**: `llm_extractor.py`를 목 모드가 아닌 실제 연동 방식으로 돌리려면 OpenAI 호환 서버의 base URL, 모델명, API 키, 타임아웃, 재시도 횟수를 확정해 주어야 합니다. (키를 코드에 넣지 말고 환경 변수 사용 권장)
- **추가 패키지 설치 승인**: 현재는 `pypdf`, `pytest`만 설치되어 있습니다. 레이아웃 파싱 고도화 시 `PyMuPDF` 또는 `Docling`, 그래프 확장 시 `NetworkX` / `Kuzu`, 임베딩 정규화 시 관련 패키지의 설치가 필요하며 네트워크·라이선스 확인이 필요합니다.
- **Rust 컴파일 경고 처리**: 미사용 필드 및 테스트 전용 헬퍼 경고를 무시할지, `#[allow(...)]`로 정리할지 결정이 필요합니다.
- **`sources.toml` 대상 URL 확정**: 기본 10곳이 실제 감시 의도와 맞는지, 그리고 robots.txt·이용약관·수집 주기 준수를 검토해야 합니다.
- **SimHash 미구현 확인**: 실행 로그상 라인 기반 unified diff만 확인되므로, 아이디어에 명시된 SimHash 임계치 기능이 필요 시점까지 반영되지 않았을 수 있습니다.
- **Git 커밋 및 브랜치 정책**: `.gitignore` 변경과 새 폴더 전체가 아직 커밋되지 않았습니다. 커밋 메시지와 브랜치 전략을 정해 반영해 주세요.
- **샘플 산출물 처리 정책**: `sample_output/`의 `paper_graph.db` 등 생성 산출물을 저장소에 둘지, `.gitignore`에서 제외할지 결정이 필요합니다.