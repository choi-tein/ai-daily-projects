## 1. 수행한 작업

- `PROJECT_IDEA.md`에 제안된 두 가지 아이디어 중 **첫 번째 마일스톤 범위**를 각각 별도 폴더로 구현했습니다.
- `ast-pulse-cpp/`: 지정 디렉터리의 C++·Python 소스를 멀티스레드로 스캔해 함수·클래스 정의와 호출 관계를 수집하고, JSON으로 내보내며 `--impact <symbol>` 옵션으로 참조 파일·라인을 출력하는 C++17 CLI를 구성했습니다.
- `skill-eval-loop/`: 샘플 에이전트 로그 20건(성공·실패 혼합)을 JSONL 평가셋으로 정규화하고, 두 가지 시스템 프롬프트 버전을 비교해 JSON 스키마 통과율·평균 응답 시간·실패 요인을 마크다운 리포트로 정리하는 Python 파이프라인을 구성했습니다.
- 외부 의존성 없이 표준 라이브러리·표준 C++만으로 동작하도록 제약Conditions을 적용했고, 상시 구동 데몬·그래프 영속화·QLoRA 학습은 이번 범위에 포함하지 않았습니다.
- 최종 산출물로 통합 가이드 `GUIDE.md`와 두 프로젝트의 검증 스크립트·평가 리포트 2종을 함께 생성했습니다.

## 2. 아키텍처와 파일 구조

### 최상위 문서

| 파일 | 역할 |
| --- | --- |
| `PROJECT_IDEA.md` | 원본 아이디어 원문(두 프로젝트의 전체 구상) |
| `GUIDE.md` | 초심자용 통합 가이드(설계 의도, 실행 흐름도, 파일별 설명) |
| `AGENTS.md` | 에이전트 작업 규칙·역할 정의 |

### `ast-pulse-cpp/` (C++ 코드 그래프 CLI)

| 경로 | 역할 |
| --- | --- |
| `CMakeLists.txt` | 빌드 정의. `-Wall -Wextra -Wpedantic` 경고 옵션 포함 |
| `src/graph_types.hpp` | 심볼·엣지·영향도 결과 등 자료구조 정의 |
| `src/source_parser.hpp/.cpp` | 소스 파일을 읽고 함수·클래스 정의와 호출 관계를 추출(경량 파서) |
| `src/code_indexer.hpp/.cpp` | 스레드 풀 기반 파일 스캔, 그래프 조립, JSON 출력, 영향도 조회 |
| `src/main.cpp` | 명령행 인수 파싱(`--dir`, `--out`, `--impact`, `--threads`) 및 실행 진입점 |
| `tests/sample_repo/` | 검증용 픽스처 저장소(`app.cpp`, `prompt_utils.hpp/.cpp`, `agent_helper.py`) |
| `tests/verify_ast_pulse.py` | 빌드 결과와 JSON 출력, 영향도 조회를 검증하는 테스트(4개 항목) |

### `skill-eval-loop/` (프롬프트 A/B 평가 파이프라인)

| 경로 | 역할 |
| --- | --- |
| `config.py` | API 엔드포인트·모델명·프롬프트 버전 등 설정 총괄 관리 |
| `sample_logs.py` | 샘플 에이전트 입출력 로그 20건 제공(성공·실패 혼합) |
| `log_normalizer.py` | 원본 로그를 표준 JSONL 평가 포맷으로 정규화 |
| `schema_validator.py` | 응답의 JSON 스키마 준수 여부와 실패 태그 판정 |
| `eval_runner.py` | 프롬프트 버전별로 동일 문항을 실행하고 점수·지연 시간 채점 |
| `report_generator.py` | 버전 비교 결과를 마크다운 리포트로 변환 |
| `main.py` | 실행 진입점(`--mock`, `--limit`, `--report`) |
| `data/eval_dataset.jsonl` | 정규화된 평가셋 데이터 |
| `reports/eval_report.md` | 모의 실행 결과 리포트 |
| `reports/live_smoke_report.md` | 실제 API 소규모 스모크 결과 리포트 |
| `tests/test_skill_eval.py` | 모듈 단위 테스트(`unittest`, 4개 항목) |

### 실행 명령어 (순서대로 실행)

```bash
# 1) ast-pulse-cpp 빌드
cmake -S ast-pulse-cpp -B ast-pulse-cpp/build && cmake --build ast-pulse-cpp/build -j 4

# 2) 샘플 저장소 인덱싱 + 영향도 조회
./ast-pulse-cpp/build/ast_pulse --dir ast-pulse-cpp/tests/sample_repo \
  --out ast-pulse-cpp/code_graph.json --impact build_prompt --threads 2

# 3) ast-pulse-cpp 검증 테스트
python3 -m unittest discover -s ast-pulse-cpp/tests -p 'verify_*.py' -v

# 4) skill-eval-loop 모의 실행 (외부 API 없이)
python3 skill-eval-loop/main.py --mock

# 5) skill-eval-loop 실제 API 소규모 스모크
python3 skill-eval-loop/main.py --limit 4 --report skill-eval-loop/reports/live_smoke_report.md

# 6) skill-eval-loop 단위 테스트
python3 -m unittest discover -s skill-eval-loop/tests -p 'test_*.py' -v
```

## 3. 빌드·테스트 통과 여부

### 통과 항목

| 항목 | 명령/조건 | 결과 |
| --- | --- | --- |
| `ast-pulse-cpp` 컴파일 빌드 | `cmake --build -j 4` | **통과** (오류·경고 없음, `-Wall -Wextra -Wpedantic`) |
| `ast-pulse-cpp` 검증 테스트 | `unittest discover ... verify_*.py` | **통과 4/4** (약 0.006~0.007초) |
| `--impact` 조회 성능 | `--impact build_prompt` | **통과** (3마이크로초, 목표 1초 대비 크게 충족) |
| `skill-eval-loop` 단위 테스트 | `unittest discover ... test_*.py` | **통과 4/4** (약 0.002초) |
| 모의 평가 실행 20건 | `main.py --mock` | **통과** `baseline_v1` 65.0% (324.5ms) vs `strict_schema_v2` 95.0% (448.8ms) |
| 언어 규칙 스캔(한자·일본어) | 정규식 스캔 | **통과** 최초 7건 발견 후 수정, 재스캔 결과 일치 항목 0건 |

### 제한·미실행 항목 (오류가 아닌 범위 밖)

| 항목 | 상태 | 사유 |
| --- | --- | --- |
| SQLite 출력·영속화 | **미실행(미구현)** | 환경에 `sqlite3.h` 개발 헤더가 없어 JSON 출력으로 대체 |
| tree-sitter 기반 정밀 파싱 | **미실행(미구현)** | `tree_sitter/api.h` 헤더가 없어 표준 C++17 경량 파서로 대체 |
| inotify 파일 감시 데몬, Unix 소켓·JSON-RPC 서버, MCP 연동 | **미실행** | 첫 번째 마일스톤 범위(일회성 CLI)에 포함되지 않음 |
| QLoRA 어댑터 학습·게이트키퍼 승격 | **미실행** | `skill-eval-loop`는 프롬프트 비교 단계까지만 구현 |

### 확인이 필요한 실행 결과 (원인 미확정)

- **실제 API 스모크 4건에서 `baseline_v1` 통과율 0.0% (832.4ms)**: 같은 조건에서 `strict_schema_v2`는 75.0% (521.6ms)로 개선되었으나, 기준 버전이 전 문항에서 실패한 원인은 확정되지 않았습니다. API 응답 포맷 차이, 베이스라인 프롬프트의 출력 형식 지시 부족, 또는 스모크 건수(4건)가 적어 표본 편향이 가능성이 있습니다.
- **생성 파일 보정 이력**: 위임 생성된 소스 파일들에서 컴파일 오류, 파일 끝부분 잔여 줄, 문자열 따옴표 누락, 식별자·키 이름 불일치, 한자 표현이 발견되어 수정 후 빌드·테스트를 통과했습니다. 같은 원인 재발 가능성을 대비해 후속 생성 코드도 동일하게 검사할 필요가 있습니다.
- **저장소 상태**: `git status --short`가 `?? ./`로만 출력됩니다. 즉 현재 디렉터리 전체가 추적되지 않는 상태이며 커밋 기록이 없습니다.
- **stderr 로그**: `root agent idle; waiting up to 25m0s for 2 background task(s)`로 종료했고 종료 코드는 0입니다. 백그라운드 작업 2건의 최종 완료 여부는 로그만으로 확인되지 않았습니다.

## 4. 다음 마일스톤 및 확인 필요 사항

### 바로 이어서 진행할 마일스톤

1. **`ast-pulse-cpp` 영속화와 증분 갱신** — 현재 JSON 출력 결과를 SQLite 또는 단일 스냅샷 파일로 저장하고, 파일 해시를 비교해 변경된 파일만 재파싱하는 증분 모드를 추가합니다. 이어서 `--impact` 결과를 1~2홉 역방향 탐색으로 확장해 테스트 파일까지 함께 도출하는 기능을 붙입니다.
2. **`skill-eval-loop` 평가셋 확대와 회귀 게이트** — 평가 데이터를 20건에서 100건 이상으로 늘리고, 프롬프트 후보 중 기존 최고 버전보다 통과율이 올라가며 지연 시간이 허용 범위인 경우에만 `current-best`로 승격하는 판정 로직과 점수 추이 기록을 추가합니다.
3. **두 프로젝트 연결** — `ast-pulse-cpp`의 영향도·호출 그래프 결과를 에이전트 컨텍스트로 사용할 때의 토큰 효율을 `skill-eval-loop`로 채점하는 실험을 붙여, 컨텍스트 압축이 실제 통과율·지연 시간에 어떤 영향을 주는지 정량 확인합니다.

### 사람이 결정·확인해야 할 항목

- **API 접근 정보**: `skill-eval-loop` 실제 실행에 필요한 엔드포인트 URL, 모델명, 키 및 키 주입 방식(환경 변수 또는 설정 파일)을 확정해야 합니다. 키를 저장소 커밋에 포함하지 않도록 주의하세요.
- **의존성 설치 여부**: SQLite 영속화와 tree-sitter 정밀 파싱을 도입하려면 `libsqlite3-dev`, `libtree-sitter-dev`(또는 `clang`/`libclang-dev`) 설치가 필요하며, 설치 가능 여부와 범위를 결정해야 합니다.
- **`baseline_v1` 0.0% 원인 조사**: 스모크 건수를 늘려 재실행하고, 실패 응답 원문과 스키마 검증 실패 태그를 로그로 남겨 기준 버전 실패가 코드 문제인지 프롬프트 문제인지 구분해야 합니다.
- **형식 규칙 자동 검사 도입**: 위임 생성 파일에서 반복된 한자·일본어 문자 혼입과 따옴표 누락을 잡아주는 사전 검사(정규식 스캔 + 문법 검사)를 빌드·테스트 파이프라인에 상시 포함할지 결정해야 합니다.
- **저장소 버전 관리 시작**: 아직 커밋이 없으므로 초기 커밋 시점과 브랜치 전략, `.gitignore`(예: `ast-pulse-cpp/build/`, 로컬 설정 파일) 범위를 정해야 합니다.