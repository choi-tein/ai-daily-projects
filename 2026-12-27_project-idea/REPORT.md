## 1. 수행한 작업

- 2026-12-27 자 아이디어 문서(`PROJECT_IDEA.md`)에서 제안된 두 프로젝트의 **첫 번째 마일스톤만** 각각 독립 폴더로 분리해 구현했습니다.
- `media-digest-gpu`(C++17): MP4 파일을 직접 파싱해 오디오 트랙을 16kHz 모노 WAV 청크로 분리 저장하고, 프레임 밝기·히스토그램 차이가 임계치를 넘는 시점의 대표 PNG 키프레임과 타임스탬프 목록(`manifest.json`)을 만드는 전처리기와 단위 테스트를 구성했습니다.
- `duck-analyst`(Python 3.11): 지정 폴더의 CSV/Parquet에서 스키마와 상위 3개 행을 추출해 로컬 OpenAI 호환 LLM API에 넘기고, 생성된 읽기 전용 DuckDB SQL을 실행한 뒤 결과 표·재현용 SQL·핵심 수치 3줄 요약을 마크다운으로 저장하는 최소 분석 루프를 구현했습니다.
- 두 프로젝트에 대한 통합 실행 가이드 `GUIDE.md`, 에이전트 작업 규칙 `AGENTS.md`를 함께 작성했고, C++ 쪽은 헤더 구조에 맞춰 생성 코드를 정리·수정해 빌드와 테스트를 통과시켰습니다.
- 현재 저장소 전체가 아직 커밋되지 않은 상태(`git status`에 미추적 파일만 표시)이며, 실행 검증까지 완료된 초기 구조 단계입니다.

## 2. 아키텍처와 파일 구조

### 최상위

| 경로 | 역할 |
|---|---|
| `PROJECT_IDEA.md` | 아이디어 원문 (두 프로젝트의 목표·아키텍처·첫 마일스톤) |
| `GUIDE.md` | 두 프로젝트 통합 실행 가이드, 실행 흐름도, 명령어 모음 |
| `AGENTS.md` | 에이전트 작업 규칙·컨벤션 |
| `REPORT.md` | 이번 작업 결과 리포트 |

### media-digest-gpu (C++17 / CMake / zlib)

| 경로 | 역할 |
|---|---|
| `CMakeLists.txt` | 코어 라이브러리, 실행 파일, 테스트 타깃 및 `ctest` 등록 |
| `src/config.hpp` | 전처리 설정 구조체(`DigestConfig`) |
| `src/mp4_parser.hpp/.cpp` | MP4 박스 파싱, 오디오·비디오 트랙 추출, 샘플 데이터 구조체(`VideoFrame`) 정의 |
| `src/scene_detector.hpp/.cpp` | 프레임 간 밝기·히스토그램 차이 계산으로 키프레임 판정 |
| `src/media_writers.hpp/.cpp` | PCM을 WAV로 저장, PNG 인코딩(zlib), `manifest.json` 출력 |
| `src/main.cpp` | CLI 진입점. 입력 파일 또는 `--demo` 합성 스트림을 읽어 산출물 생성 |
| `tests/test_media_digest.cpp` | 파서·감지·라이터 단위 테스트 |
| `build/` | 컴파일 산출물(`media_digest`, `libmedia_digest_core.a`, `test_media_digest`) |
| `demo_output/` | 시연 결과(입력 mp4, 키프레임 PNG 4장, WAV 2개, `manifest.json`) |

### duck-analyst (Python 3.11 / DuckDB / PyArrow)

| 경로 | 역할 |
|---|---|
| `pyproject.toml` | 패키지·도구(ruff, pytest) 설정 |
| `duck_analyst/schema_profiler.py` | CSV/Parquet 디렉터리 스캔, 컬럼 타입·결측률·상위 3행 추출 |
| `duck_analyst/llm_client.py` | 로컬 OpenAI 호환 LLM API 호출 (`urllib` 사용, 외부 의존성 최소화) |
| `duck_analyst/sql_executor.py` | 읽기 전용 DuckDB 연결, 실행 제한 및 결과 반환 |
| `duck_analyst/report_writer.py` | 결과 표 + 재현용 SQL + 핵심 수치 3줄 요약 마크다운 생성 |
| `duck_analyst/cli.py` | 프로파일 → LLM → SQL 실행 → 리포트 저장 루프 조합 |
| `sample_data/` | `server_metrics.csv`, `benchmark_runs.parquet` 예시 데이터 |
| `tests/test_duck_analyst.py` | 프로파일링·실행 제한·리포트 형식 테스트 |
| `reports/sample_analysis.md` | 실제 실행으로 생성된 예시 리포트 |

### 실행 명령어 (초심자 순서 그대로)

```bash
# 1) C++ 프로젝트 빌드 + 테스트 + 시연
cd media-digest-gpu
cmake -S . -B build && cmake --build build -j
ctest --test-dir build --output-on-failure
./build/media_digest --demo --output ./demo_output

# 2) Python 프로젝트 검사 + 테스트 + 분석 실행
cd ../duck-analyst
.venv/bin/ruff check duck_analyst/ tests/
.venv/bin/python -m pytest -q
.venv/bin/python -m duck_analyst.cli \
  --data-dir ./sample_data \
  --question "서비스별 총 요청 수와 평균 지연시간, 총 GPU 비용을 요청 수 내림차순으로 보여주세요." \
  --output ./reports/sample_analysis.md
```

실행 흐름 요약:
`MP4 파일 → 트랙 분리 → 프레임 차이 판정 → WAV/PNG/manifest` /
`데이터 폴더 → 스키마 프로파일 → LLM SQL 생성 → DuckDB 읽기 전용 실행 → 마크다운 리포트`

## 3. 빌드·테스트 통과 여부

| 항목 | 대상 | 결과 | 비고 |
|---|---|---|---|
| C++ 빌드 | `media_digest_core`, `media_digest`, `test_media_digest` | 통과 | 3개 타깃 모두 컴파일·링크 성공 |
| C++ 단위 테스트 | `ctest --test-dir build` | 통과 | 1/1 통과, `100% tests passed`, 0.01s |
| C++ 시연 실행 | `./build/media_digest --demo` | 통과 | `demo_input.mp4`(578B), 키프레임 PNG 4장, WAV 157K/32K, `manifest.json` 생성 확인 |
| Python 정적 검사 | `ruff check duck_analyst/ tests/` | 통과 | `All checks passed!` |
| Python 단위 테스트 | `pytest -q` | 통과 | 13 passed in 0.17s |
| Python 실제 실행 | `duck_analyst.cli` 로컬 API 연동 | 통과 | SQL 자동 생성·읽기 전용 실행·한국어 3줄 요약까지 확인, `reports/sample_analysis.md` 생성 |
| 한자·일본어 문자 스캔 | 생성 파일 21개 | 통과 | 정규식 `[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]` 재스캔 결과 0건 |
| 커밋/추적 상태 | git 저장소 | 미실행 | `git status --short`가 `?? ./`로 전체 미추적, 추적 diff 없음 |

중간에 발생했고 현재 해결된 이슈:
- 자동 생성된 C++ `.cpp` 파일들이 헤더를 참조하지 않아 `media_digest` 네임스페이스와 구조체 이름(`VideoFrame`, `DigestConfig`)이 어긋나 컴파일 실패 → 헤더에 맞춰 네임스페이스와 타입을 정리해 재빌드 후 통과.
- Python 생성 코드 일부가 코드 펜스 줄에서 잘리고 중복 클래스가 포함되어 있던 문제 → 해당 부분을 직접 완성하고 `ruff --fix`로 정리해 통과.

환경상 남은 제약(실패가 아닌 제한 사항):
- 이 환경에 `ffmpeg`가 설치되어 있지 않아 `--demo` 합성 스트림 경로와 대체 합성 스트림 모드로 검증했습니다. `ffmpeg`가 있는 환경에서는 파이프 디코딩이 자동으로 사용되도록 코드가 준비되어 있습니다.
- GPU 하드웨어 디코딩(NVDEC)은 이번 마일스톤 범위가 아니어서 아직 포함되지 않았습니다.

## 4. 다음 마일스톤 및 확인 필요 사항

### 바로 이어서 진행할 마일스톤

1. **media-digest-gpu 2단계 — 실제 디코딩·VAD 결합**
   - `ffmpeg` 기반 파이프 디코딩 경로를 실영상으로 검증하고, 오디오 에너지 기반 무음 구간 1차 제거와 키프레임 선택 로직을 연결해 "발화가 있는 구간만 큐에 올리는" 최소 파이프라인을 만듭니다. 이후 NVDEC 하드웨어 디코딩과 링 버퍼로 확장합니다.
2. **duck-analyst 2단계 — 자기 검증 루프와 차트**
   - SQL 실행 에러 시 자동 재시도(최대 1~2회), 합계·건수 정합성 체크, 이상치 드릴다운 질의를 추가하고 Matplotlib PNG 차트를 리포트에 동봉합니다. 행 수 상한·실행 시간 제한 값도 설정 파일로 노출합니다.
3. **두 프로젝트 연결 및 저장소 정비**
   - `duck-analyst`에 `media-digest-gpu`의 `manifest.json`을 입력으로 받는 샘플 질의 예시를 추가하고, `.gitignore`(`build/`, `.venv/`, `.pytest_cache/`, `.ruff_cache/`, `demo_output/`, `__pycache__/`)를 만들어 최초 커밋을 진행합니다.

### 사람이 직접 결정·확인해야 할 항목

- **LLM API 접속 정보**: 로컬 API 주소(`http://127.0.0.1:5712/v1`)와 모델 이름이 환경마다 다릅니다. 외부 API를 쓸 경우 키 관리 방식(환경 변수 파일 경로)을 결정해야 합니다.
- **추가 패키지 설치 승인**: Matplotlib, 그리고 필요 시 Polars·faster-whisper는 현재 가상환경에 없습니다. 설치 허용 여부와 버전 고정 범위를 정해야 합니다.
- **ffmpeg 설치 및 라이선스 확인**: 실영상 검증을 위해 서버에 `ffmpeg` 설치가 필요합니다(라이선스·버전 선택 필요).
- **C++ 테스트 커버리지 확대**: 현재 단위 테스트 1개만 있어 MP4 박스 경계 케이스, 빈 오디오 트랙, 임계치 동작에 대한 테스트를 추가할지 결정이 필요합니다.
- **민감 데이터 정책**: 로컬 로그·벤치마크를 LLM에 보낼 때 마스킹할 컬럼과 샘플 행 최대 개수를 정책으로 확정해야 합니다.
- **커밋 승인**: 아직 모든 파일이 미추적 상태이므로, 초기 구조 커밋 시점과 브랜치 전략을 직접 확정해 주세요.