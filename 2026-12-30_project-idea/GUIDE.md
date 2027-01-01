# 2026-12-30 프로젝트 가이드

## 한 줄 요약

이 저장소는 AI 코딩 에이전트의 효율과 신뢰도를 높이는 두 가지 로컬 도구의 첫 번째 마일스톤을 담고 있습니다.

1. **ast-pulse-cpp**: C++17 단일 실행 파일로 C++/Python 소스 코드를 병렬 분석해 함수·클래스 정의와 호출 관계를 JSON으로 내보내고, 특정 심볼을 참조하는 위치를 밀리초 단위로 찾아주는 명령줄 도구입니다.
2. **skill-eval-loop**: 에이전트 입출력 로그 20건을 JSONL 평가셋으로 정규화한 뒤, 두 가지 시스템 프롬프트 버전을 같은 문항으로 비교 실행해 스키마 통과율·도구 일치율·지연 시간을 마크다운 리포트로 생성하는 파이프라인입니다.

---

## 구상 및 설계 의도

### 1. ast-pulse-cpp

#### ① 문제 → 핵심 발상
대규모 코드 저장소에서 AI 에이전트가 파일을 통째로 읽으면 컨텍스트 토큰이 크게 낭비되고, 다른 파일에서 호출 중인 함수를 놓쳐 빌드 오류를 내기 쉽습니다.
핵심 발상은 **저장소 전체를 멀티스레드로 한 번 훑어 역방향 호출 색인(reverse_index)을 메모리에 만든 뒤**, 특정 심볼이 수정될 때 영향받는 파일과 줄 번호만 즉시 조회해 반환하는 것입니다.

#### ② 모듈을 이렇게 나눈 이유
- `src/graph_types.hpp`: 모든 모듈이 공유하는 데이터 구조(`SymbolDefinition`, `CallReference`, `CodeGraph`, `ImpactHit`)와 기본 상수를 한곳에 모아 계약을 명확히 했습니다.
- `src/source_parser.hpp` / `src/source_parser.cpp`: 파일 하나를 읽어 주석과 문자열을 걸러내고 정의와 호출만 뽑는 **단일 파일 파싱** 역할에 집중합니다.
- `src/code_indexer.hpp` / `src/code_indexer.cpp`: 디렉터리 탐색, 스레드 풀 병렬 실행, 역방향 색인 생성, JSON 내보내기 등 **저장소 단위 조립**을 담당합니다.
- `src/main.cpp`: 명령줄 인자 검증 → 파일 수집 → 그래프 생성 → JSON 저장 → 영향 범위 조회 순서가 위에서 아래로 한눈에 보이도록 구성했습니다.

#### ③ 주요 기술·구현 선택과 대안(트레이드오프)
- **표준 C++17 경량 파서 vs tree-sitter/libclang**: 현재 환경에 외부 파서 개발 헤더(`tree_sitter/api.h`, `libclang`)가 없어, 의존성 없이 바로 빌드되는 주석·문자열 인식형 경량 파서를 먼저 구현했습니다. 매크로나 복잡한 템플릿 해석 정밀도는 낮지만, 초심자가 읽기 쉽고 빌드·실행 속도가 매우 빠릅니다.
- **JSON 내보내기 vs SQLite 저장**: 현재 환경에 `sqlite3.h` 개발 헤더가 설치되어 있지 않아 첫 마일스톤에서는 읽기 쉽고 이식성이 높은 예쁜 출력(pretty-printed) JSON으로 저장했습니다.
- **원자적 작업 분배(`std::atomic`) + 파일별 결과 슬롯**: 스레드마다 미리 확보된 결과 벡터의 서로 다른 칸에 기록하므로 파싱 도중 뮤텍스(잠금) 대기가 발생하지 않습니다.

#### ④ 첫 마일스톤에서 의도적으로 뺀 것과 다음 확장 지점
- **의도적으로 뺀 것**: `inotify` 기반 실시간 파일 감시 데몬, 디스크 스냅샷 캐시, Unix 소켓/HTTP JSON-RPC 서버, 토큰 예산 최적화 패커, SQLite 저장소.
- **다음 확장 지점**: `libsqlite3-dev` 연동으로 SQLite 영속화 추가, `tree-sitter` 또는 `compile_commands.json` 기반 `libclang` 파서로 교체해 정밀도 향상, Python MCP 래퍼 연결.

---

### 2. skill-eval-loop

#### ① 문제 → 핵심 발상
로컬 LLM 에이전트를 운영하다 보면 마크다운 코드 블록이 섞여 나오거나 필수 JSON 키가 빠지는 등의 반복 실패가 발생합니다.
핵심 발상은 **성공과 실패가 섞인 실제 로그를 공통 평가셋(JSONL)으로 정규화한 뒤**, 개선 전/후 프롬프트를 동일한 문항에 실행해 정량 지표로 비교하고 승격 여부를 판단하는 것입니다.

#### ② 모듈을 이렇게 나눈 이유
- `config.py`: API 주소, 모델 이름, 타임아웃, 승격 임계값, JSON 스키마 규격, 비교할 두 프롬프트 문구를 상수와 데이터 클래스로 분리해 수정 지점을 한곳으로 모았습니다.
- `sample_logs.py`: 정상 사례 10건과 다양한 실패 유형(코드 펜스 누출, 문법 오류, 필드 누락, 타입 오류, 범위 초과, 잘못된 도구명) 10건이 담긴 재현 가능한 표본 로그를 제공합니다.
- `log_normalizer.py`: 원시 로그에 실패 태그(`failure_tag`)를 붙여 표준 JSONL 파일로 저장하고 다시 읽어오는 역할을 맡습니다.
- `schema_validator.py`: 모델 응답을 엄격하게 검사해 `is_valid`, `error_tag`, `is_tool_match`, 한국어 오류 설명을 돌려줍니다(불리언 값이 숫자로 통과하는 파이썬 특유의 함정도 차단합니다).
- `eval_runner.py`: 로컬 OpenAI 호환 API 호출과 오프라인 모의 실행(`--mock`)을 모두 지원하며 버전별 통계를 집계합니다.
- `report_generator.py`: 두 버전의 차이와 승격 판정(승격 추천/보류/주의), 실패 유형별 변화표를 초심자도 읽기 쉬운 한국어 마크다운 보고서로 만듭니다.
- `main.py`: 4단계 전체 실행 흐름을 순서대로 연결하는 진입점입니다.

#### ③ 주요 기술·구현 선택과 대안(트레이드오프)
- **파이썬 표준 라이브러리(`urllib.request`, `unittest`) vs 외부 프레임워크(`openai`, `pydantic`, `pytest`)**: 현재 환경에 추가 패키지 없이 바로 실행할 수 있도록 표준 라이브러리만 사용했습니다. 스키마 검증 로직이 직접 코드로 드러나 있어 초심자가 동작 원리를 이해하기 쉽습니다.
- **모의 실행 모드(`--mock`) 병행 지원**: GPU 서버가 꺼져 있거나 빠른 회귀 테스트가 필요할 때도 파이프라인 전체를 1초 안에 검증할 수 있습니다.

#### ④ 첫 마일스톤에서 의도적으로 뺀 것과 다음 확장 지점
- **의도적으로 뺀 것**: 실패 사례 기반 자동 합성 테스트셋 생성기, `unsloth`/`peft` 기반 QLoRA 학습 자동화, 멀티스레드/비동기 병렬 추론, 모델 레지스트리 자동 승격, `systemd`/cron 야간 예약.
- **다음 확장 지점**: `unsloth` 기반 4비트 QLoRA 어댑터 학습 단계 연결, 프롬프트 변형 자동 생성, 누적 평가 점수 추이 시각화.

---

## 실행 흐름도

### ast-pulse-cpp 실행 흐름

```mermaid
flowchart TD
    A["CLI 실행 (ast_pulse --dir --out --impact --threads)"] --> B["명령줄 인자 검증 및 디렉터리 확인"]
    B --> C["재귀 파일 수집 (C++, Python 대상)"]
    C --> D["멀티스레드 병렬 파싱 (source_parser)"]
    D --> E["심볼 정의와 호출 참조 병합 (CodeGraph)"]
    E --> F["역방향 색인 생성 (reverse_index)"]
    F --> G["JSON 그래프 파일 저장 (--out 경로)"]
    G --> H{"--impact 심볼 지정 여부"}
    H -- 예 --> I["역방향 색인 조회 및 호출 파일/줄 번호 출력"]
    H -- 아니오 --> J["요약 통계 출력 후 종료"]
    I --> J
```

### skill-eval-loop 실행 흐름

```mermaid
flowchart TD
    A["CLI 실행 (python3 main.py)"] --> B["샘플 에이전트 로그 20건 불러오기"]
    B --> C["실패 태깅 및 JSONL 평가셋 저장 (eval_dataset.jsonl)"]
    C --> D{"실행 모드 선택 (--mock 여부)"}
    D -- "모의 실행" --> E["결정적 모의 응답 생성 (baseline_v1 / strict_schema_v2)"]
    D -- "실제 API" --> F["로컬 OpenAI 호환 API 호출 (/v1/chat/completions)"]
    E --> G["엄격한 JSON 스키마 검증 (schema_validator)"]
    F --> G
    G --> H["통과율, 도구 일치율, 평균 지연 시간 집계"]
    H --> I["승격 판정 및 마크다운 보고서 저장 (eval_report.md)"]
```

---

## 주요 파일 역할

### ast-pulse-cpp/
| 파일 | 역할 |
| --- | --- |
| `CMakeLists.txt` | C++17 및 경고 옵션(`-Wall -Wextra -Wpedantic`), 스레드 라이브러리 연결 설정 |
| `src/graph_types.hpp` | 심볼 정의, 호출 참조, 코드 그래프, 영향 조회 결과 구조체 및 기본 상수 |
| `src/source_parser.hpp`, `src/source_parser.cpp` | 언어 판별, 주석/문자열 제거, C++/Python 정의 및 호출 추출기 |
| `src/code_indexer.hpp`, `src/code_indexer.cpp` | 파일 수집, 멀티스레드 병렬 파싱, 역방향 색인 생성, JSON 저장 |
| `src/main.cpp` | 명령줄 인자 파싱과 전체 실행 흐름 제어 |
| `tests/sample_repo/` | 즉시 테스트해 볼 수 있는 C++/Python 샘플 코드 4개 |
| `tests/verify_ast_pulse.py` | JSON 출력, `--impact` 정확도·속도(1초 이내), 에러 처리를 확인하는 자동 검증 스크립트 |

### skill-eval-loop/
| 파일 | 역할 |
| --- | --- |
| `config.py` | API 주소, 모델 ID, 스키마 규격, 승격 임계값, 프롬프트 A/B 정의 |
| `sample_logs.py` | 성공/실패가 섞인 샘플 에이전트 입출력 로그 20건 |
| `log_normalizer.py` | 실패 유형 태깅 및 JSONL 저장·로딩 모듈 |
| `schema_validator.py` | JSON 파싱, 필수 키, 자료형, 도구 허용 목록, 신뢰도 범위 검증기 |
| `eval_runner.py` | 로컬 API 호출, 오프라인 모의 응답 생성, 지표 집계기 |
| `report_generator.py` | 승격 판정 및 한국어 마크다운 비교 리포트 생성기 |
| `main.py` | 로그 준비 → 정규화 → A/B 평가 → 리포트 저장 진입점 |
| `tests/test_skill_eval.py` | 정규화, 스키마 검증, 모의 전체 파이프라인 단위 테스트 |
| `data/eval_dataset.jsonl` | 정규화된 20건 평가셋 산출물 |
| `reports/eval_report.md` | 모의 실행 비교 평가 리포트 산출물 |
| `reports/live_smoke_report.md` | 실제 로컬 Qwen4 API 4건 스모크 테스트 리포트 |

---

## 실행 및 테스트 명령어

### 1. ast-pulse-cpp 빌드·실행·테스트

```bash
# 빌드
cmake -S ast-pulse-cpp -B ast-pulse-cpp/build
cmake --build ast-pulse-cpp/build -j 4

# 샘플 저장소 분석 및 영향 범위 조회
./ast-pulse-cpp/build/ast_pulse \
  --dir ast-pulse-cpp/tests/sample_repo \
  --out ast-pulse-cpp/code_graph.json \
  --impact build_prompt \
  --threads 2

# 자동 검증 테스트 실행
python3 -m unittest discover -s ast-pulse-cpp/tests -p 'verify_*.py' -v
```

### 2. skill-eval-loop 실행·테스트

```bash
# 모의 실행 (API 서버 없이 빠른 파이프라인 검증)
python3 skill-eval-loop/main.py --mock

# 실제 로컬 OpenAI 호환 API로 20건 전체 비교 평가
python3 skill-eval-loop/main.py --api-url http://127.0.0.1:5712/v1

# 빠른 스모크 테스트 (앞 4건만 실제 API 호출)
python3 skill-eval-loop/main.py --limit 4 --report skill-eval-loop/reports/live_smoke_report.md

# 단위 테스트 실행
python3 -m unittest discover -s skill-eval-loop/tests -p 'test_*.py' -v
```

---

## 다음 단계

1. **ast-pulse-cpp**: `libsqlite3-dev`를 설치해 JSON 외에 SQLite 내보내기를 추가하고, `tree-sitter` 파서를 연결해 복잡한 C++ 문법(템플릿, 오버로딩)의 정확도를 높여 보세요.
2. **ast-pulse-cpp**: Python MCP 서버 또는 에이전트 스킬 래퍼를 만들어 `--impact` 결과를 에이전트가 자동으로 호출하게 연결해 보세요.
3. **skill-eval-loop**: 실제 사용 중 쌓인 실패 로그를 `sample_logs.py` 대신 외부 JSONL 파일에서 바로 불러오도록 확장하고, 실패 사례 기반 변형 문항 생성기를 붙여 보세요.
4. **skill-eval-loop**: 야간 `cron` 예약으로 프롬프트 변형과 QLoRA 어댑터 학습 결과를 자동 평가하고, 기준 버전을 통과한 후보만 승격 리포트로 알려주는 루프를 완성해 보세요.

---

## OCR 경험자 눈높이 해설 & CS 기본기

### `ast-pulse-cpp` (C++ / Python)
- **OCR 경험과 연결하기**: 문서 전체 이미지를 다 보지 않고 글자가 있는 영역(ROI)만 잘라내 추론 비용을 아끼는 것과 같습니다.
- **건져갈 CS/언어 기본기**:
  - **호출 그래프(Call Graph)**: 어떤 함수가 어떤 함수를 부르는지 연결한 지도로, 수정 시 연쇄 에러 범위를 미리 파악할 수 있습니다.
  - **컨텍스트 압축**: LLM에게 파일 전체 대신 영향받는 핵심 심볼만 넘겨 토큰과 실수를 동시에 줄이는 전략.

### `skill-eval-loop` (Python)
- **OCR 경험과 연결하기**: OCR 오인식 사례만 따로 모아 **회귀 테스트 데이터셋**을 만들고, 새 모델이 기존에 맞히던 글자를 망가뜨리지 않았는지 재는 과정과 같습니다.
- **건져갈 CS/언어 기본기**:
  - **정량 평가 루프**: "느낌상 좋아졌다"가 아니라 고정된 평가셋의 통과율과 지연 시간으로 개선 여부를 객관적으로 판정.
