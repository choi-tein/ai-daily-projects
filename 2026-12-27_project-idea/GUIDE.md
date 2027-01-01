# 2026-12-27 프로젝트 첫 번째 마일스톤 안내서

이 문서는 `PROJECT_IDEA.md`에 제안된 **두 가지 프로젝트 각각의 첫 번째 마일스톤**을 초심자가 쉽게 이해하고 바로 실행해 볼 수 있도록 정리한 순수 한국어 가이드입니다.

---

## 1. 한 줄 요약

- **`media-digest-gpu` (C++17)**: 로컬 MP4 파일을 읽어 **16kHz 모노 WAV 오디오 청크**, **장면 변화 대표 키프레임 PNG**, **타임스탬프 목록(`manifest.json`)**을 추출하는 최소 전처리기입니다.
- **`duck-analyst` (Python + DuckDB + 로컬 LLM)**: 폴더의 **CSV/Parquet 파일 스키마와 상위 3개 샘플 행**을 자동 추출해 로컬 OpenAI 호환 LLM API에 전달하고, 생성된 **읽기 전용 DuckDB SQL**을 안전하게 실행해 **결과 표·재현용 SQL·핵심 수치 3줄 요약 마크다운 리포트**를 저장하는 분석 도구입니다.

---

## 1-1. 구상 및 설계 의도

### `media-digest-gpu` (C++17 영상·음성 전처리)
- **문제 → 핵심 발상**: 긴 영상을 통째로 LLM/VLM에 넣으면 너무 느리고 비쌉니다. 그래서 **화면이 크게 바뀐 순간의 대표 키프레임과 짧은 오디오 청크(WAV), 그리고 둘을 연결하는 `manifest.json`만 먼저 뽑아내는 전처리 계층**으로 구상했습니다.
- **모듈을 이렇게 나눈 이유**: 컨테이너 헤더 읽기(`mp4_parser`), 장면 변화 계산(`scene_detector`), 결과물 저장(`media_writers`), 전체 오케스트레이션(`main.cpp`)을 분리해 각 알고리즘을 독립적으로 단위 테스트할 수 있게 했습니다.
- **선택과 트레이드오프**: 무거운 컴퓨터 비전 라이브러리 대신 **밝기 256단계 히스토그램 L1 차이**를 사용해 계산을 가볍고 예측 가능하게 만들었습니다. `ffmpeg`가 없는 환경에서도 파이프라인 전체를 검증할 수 있도록 `--demo` 합성 MP4 모드를 함께 넣었습니다.
- **의도적으로 뺀 것 & 확장 지점**: NVDEC 하드웨어 디코딩과 Whisper/VLM 호출은 다음 마일스톤으로 미뤘습니다. 출력 계약(`manifest.json`)이 고정되어 있어, 이후 Python ASR/VLM 에이전트가 이 파일만 읽어 요약과 챕터링을 붙일 수 있습니다.

### `duck-analyst` (Python + DuckDB 데이터 분석)
- **문제 → 핵심 발상**: CSV/Parquet 파일 전체를 LLM 프롬프트에 넣으면 토큰 한도를 넘고 계산도 틀리기 쉽습니다. 그래서 **LLM에게는 스키마와 샘플 3행만 보여주고, 실제 계산은 DuckDB가 읽기 전용 SQL로 정확하게 수행**하게 역할을 나눴습니다.
- **모듈을 이렇게 나눈 이유**: 스키마 추출(`schema_profiler.py`), SQL 안전 검증·실행(`sql_executor.py`), LLM 통신(`llm_client.py`), 리포트 생성(`report_writer.py`)을 분리하고 `--mock-sql` 옵션을 두어 LLM 없이도 보안 차단과 결과 변환을 테스트할 수 있게 했습니다.
- **선택과 트레이드오프**: **읽기 전용 SQL 검증**을 실행 전에 강제해 LLM이 `DROP`/`DELETE`/`COPY` 같은 위험한 쿼리를 만들어도 차단되도록 했습니다. SQLite 대신 **DuckDB**를 골라 별도 DB 적재 없이 CSV/Parquet을 인메모리 `TEMP VIEW`로 바로 조회합니다.
- **의도적으로 뺀 것 & 확장 지점**: 다중 턴 질문 재시도, 차트 이미지 생성, 대시보드 UI는 제외했습니다. 실패한 SQL 에러 메시지를 LLM에 1회 돌려주는 자동 복구 루프만 붙이면 실사용 안정성이 크게 올라갑니다.

---

## 2. 실행 흐름도

### 2-1. `media-digest-gpu` 실행 흐름도

```mermaid
flowchart TD
    A["시작: CLI 인자 파싱 (--input 또는 --demo)"] --> B["출력 디렉터리 준비"]
    B --> C{"시연 모드(--demo) 여부"}
    C -- "예" --> D["합성 MP4 파일 생성 (demo_input.mp4)"]
    C -- "아니오" --> E["입력 MP4 파일 지정"]
    D --> F["ISOBMFF 박스 파싱 (ftyp, moov, mvhd, trak)"]
    E --> F
    F --> G{"디코딩 백엔드 선택"}
    G -- "시연 모드" --> H["합성 RGB24 프레임 및 16kHz 오디오 생성"]
    G -- "ffmpeg 설치됨" --> I["ffmpeg 파이프로 프레임 및 오디오 디코딩"]
    G -- "ffmpeg 미설치" --> J["안내 출력 후 합성 스트림으로 대체 검증"]
    H --> K["밝기 히스토그램 L1 차이 계산 및 키프레임 선택"]
    I --> K
    J --> K
    K --> L["대표 키프레임 PNG 저장 (zlib 압축)"]
    L --> M["16kHz 모노 WAV 청크 분할 저장"]
    M --> N["manifest.json 타임스탬프 목록 저장"]
```

### 2-2. `duck-analyst` 실행 흐름도

```mermaid
flowchart TD
    A["시작: CLI 인자 파싱 (--data-dir, --question, --output)"] --> B["CSV 및 Parquet 파일 자동 스캔"]
    B --> C["DuckDB로 스키마, 행 수, 상위 3개 샘플 행 추출"]
    C --> D["LLM 프롬프트용 스키마 요약 문자열 생성"]
    D --> E{"오프라인 테스트(--mock-sql) 여부"}
    E -- "예" --> F["지정된 SQL 문자열 사용"]
    E -- "아니오" --> G["로컬 OpenAI 호환 LLM API로 SQL 생성"]
    F --> H["읽기 전용 SQL 안전성 검증 (위험 키워드 차단)"]
    G --> H
    H --> I["DuckDB 인메모리 TEMP VIEW 등록 및 쿼리 실행"]
    I --> J["조회 결과를 마크다운 표로 변환"]
    J --> K["핵심 수치 3줄 요약 생성 (LLM 또는 기본 요약)"]
    K --> L["최종 마크다운 리포트 파일 저장"]
```

---

## 3. 주요 파일 역할

### `media-digest-gpu/` (C++17, CMake, zlib)

| 파일 경로 | 역할 설명 |
| --- | --- |
| `media-digest-gpu/CMakeLists.txt` | C++17 빌드 설정, `zlib` 연결, 실행 파일과 단위 테스트 타깃 정의 |
| `media-digest-gpu/src/config.hpp` | 기본 상수(샘플레이트, 임계치 등)와 설정·프레임·키프레임·오디오 청크·MP4 요약 구조체 정의 |
| `media-digest-gpu/src/scene_detector.hpp` / `.cpp` | 프레임의 밝기 256단계 히스토그램 계산, 정규화 L1 차이 계산, 장면 변화 대표 키프레임 선택 |
| `media-digest-gpu/src/media_writers.hpp` / `.cpp` | `zlib` 기반 RGB PNG 저장, 16kHz 모노 16비트 PCM WAV 청크 저장, `manifest.json` 생성 |
| `media-digest-gpu/src/mp4_parser.hpp` / `.cpp` | MP4 박스(`ftyp`/`moov`/`mvhd`/`trak`/`mdia`/`mdhd`/`hdlr`) 파싱, 테스트용 합성 MP4 생성, `ffmpeg` 파이프 연동 |
| `media-digest-gpu/src/main.cpp` | CLI 옵션 파싱부터 MP4 검사, 디코딩, 키프레임/WAV/`manifest.json` 저장까지 전체 흐름 제어 |
| `media-digest-gpu/tests/test_media_digest.cpp` | 히스토그램 장면 감지, PNG 시그니처, WAV 청크 분할, MP4 왕복 검사 및 매니페스트 단위 테스트 |

### `duck-analyst/` (Python 3.11+, DuckDB, PyArrow, urllib)

| 파일 경로 | 역할 설명 |
| --- | --- |
| `duck-analyst/pyproject.toml` | 패키지 메타데이터, 의존성(`duckdb`, `pyarrow`, `pytest`, `ruff`), 기본 설정 |
| `duck-analyst/duck_analyst/schema_profiler.py` | 지정 폴더의 CSV/Parquet 파일 스캔, 안전한 테이블명 변환, 컬럼·행 수·상위 3개 샘플 행 추출 |
| `duck-analyst/duck_analyst/llm_client.py` | 표준 라이브러리 `urllib` 기반 로컬 OpenAI 호환 LLM 호출, SQL 코드 펜스 추출, 핵심 3줄 요약 정제 |
| `duck-analyst/duck_analyst/sql_executor.py` | 주석/문자열 제거 후 읽기 전용 SQL 검증, 위험 명령어 차단, DuckDB TEMP VIEW 실행, 마크다운 표 변환 |
| `duck-analyst/duck_analyst/report_writer.py` | 질문·핵심 수치 3줄 요약·결과 표·재현용 SQL·스키마 요약 마크다운 리포트 생성 및 저장 |
| `duck-analyst/duck_analyst/cli.py` | 전체 분석 파이프라인을 순서대로 실행하는 명령줄 진입점 (`--mock-sql` 오프라인 테스트 지원) |
| `duck-analyst/sample_data/` | 즉시 실행해 볼 수 있는 샘플 데이터 (`server_metrics.csv`, `benchmark_runs.parquet`) |
| `duck-analyst/reports/sample_analysis.md` | 로컬 Qwen4 API로 실제 생성·검증한 샘플 분석 리포트 |
| `duck-analyst/tests/test_duck_analyst.py` | 스키마 프로파일링, SQL 안전성 차단, 행 수 제한, 마크다운 변환, CLI 종단 간 테스트 |

---

## 4. 실행 및 테스트 명령어

### 4-1. `media-digest-gpu` 빌드·테스트·시연 실행

```bash
cd /home/tein/ai-sandbox/2026-12-27_project-idea/media-digest-gpu

# 1. 빌드
cmake -S . -B build
cmake --build build -j

# 2. 단위 테스트 실행
ctest --test-dir build --output-on-failure

# 3. 시연 모드 실행 (합성 MP4 생성 -> 키프레임 PNG, WAV 청크, manifest.json 출력)
./build/media_digest --demo --output ./demo_output

# 4. 실제 MP4 파일 지정 실행 (시스템에 ffmpeg가 설치된 경우 실제 디코딩 사용)
./build/media_digest --input /경로/영상.mp4 --output ./output --threshold 0.25 --chunk-sec 5.0
```

> 참고: 현재 실행 환경에는 `ffmpeg`가 설치되어 있지 않습니다. 그래서 `--input`으로 일반 MP4 파일을 넘기면 실제 MP4 박스 메타데이터는 그대로 분석하고, 디코딩 단계는 안내 메시지를 출력한 뒤 합성 프레임/오디오로 대체 검증합니다.

### 4-2. `duck-analyst` 린트·테스트·실행

```bash
cd /home/tein/ai-sandbox/2026-12-27_project-idea/duck-analyst

# 1. 문법 및 린트 검사
.venv/bin/python -m py_compile duck_analyst/*.py tests/*.py
.venv/bin/ruff check duck_analyst/ tests/

# 2. 단위 테스트 실행
.venv/bin/python -m pytest -q

# 3. 로컬 OpenAI 호환 LLM API(기본: http://127.0.0.1:5712/v1) 연동 실행
.venv/bin/python -m duck_analyst.cli \
  --data-dir ./sample_data \
  --question "서비스별 총 요청 수와 평균 지연시간, 총 GPU 비용을 요청 수 내림차순으로 보여주세요." \
  --output ./reports/sample_analysis.md

# 4. LLM 없이 SQL을 직접 지정해 오프라인 검증
.venv/bin/python -m duck_analyst.cli \
  --data-dir ./sample_data \
  --question "가장 요청 수가 많은 서비스 상위 2개는?" \
  --output ./reports/mock_analysis.md \
  --mock-sql "SELECT service_name, request_count FROM server_metrics ORDER BY request_count DESC LIMIT 2"
```

---

## 5. 다음 단계

### `media-digest-gpu`
1. 시스템에 FFmpeg 개발 라이브러리(`libavformat`, `libavcodec`, `libswscale`, `libswresample`)와 CUDA/NVDEC를 연결해 실제 H.264/HEVC GPU 하드웨어 디코딩으로 전환합니다.
2. 오디오 에너지(RMS) 기반 무음 구간(VAD) 1차 제거를 추가해 발화가 없는 구간을 건너뜁니다.
3. 추출된 WAV 청크와 대표 PNG 키프레임을 Python 기반 로컬 ASR(`faster-whisper`) 및 요약·챕터링 에이전트로 넘기는 공유 메모리/IPC 파이프라인을 붙입니다.

### `duck-analyst`
1. SQL 실행 오류가 발생했을 때 에러 메시지를 LLM에 돌려줘 최대 2회 스스로 SQL을 고치는 자기 수정 루프를 추가합니다.
2. 합계·건수 정합성 검사와 이상치 탐색을 위한 추가 질의(드릴다운) 단계를 붙입니다.
3. `matplotlib` 차트 PNG 자동 생성과 정기 분석 리포트 스케줄링 기능을 확장합니다.

---

## OCR 경험자 눈높이 해설 & CS 기본기

### `media-digest-gpu` (C++17)
- **OCR 경험과 연결하기**: 문서 전체를 고해상도로 모델에 넣기 전에 여백·중복 페이지를 걸러 내는 **이미지 전처리 단계**와 같은 발상입니다.
- **건져갈 CS/언어 기본기**:
  - **컨테이너 포맷(MP4 박스)**: 영상·음성 데이터가 `ftyp`, `moov`, `trak` 같은 상자(헤더+본문)로 묶여 저장된다는 개념.
  - **히스토그램 L1 차이**: 두 화면의 밝기 분포 차이만으로 무거운 딥러닝 없이 장면 변화를 싸게 감지하는 기법.

### `duck-analyst` (Python + DuckDB)
- **OCR 경험과 연결하기**: 인식된 텍스트를 바로 믿지 않고 정규식·사전 규칙으로 검증하는 후처리와 똑같은 안전사고 방지 패턴입니다.
- **건져갈 CS/언어 기본기**:
  - **화이트리스트/읽기 전용 검증**: 위험 명령(`DROP`, `DELETE`)을 실행 전에 차단하는 최소 권한 사고방식.
  - **인메모리 SQL(DuckDB)**: 별도 DB 서버를 띄우지 않고 CSV/Parquet을 바로 SQL로 계산하는 분석 엔진.
