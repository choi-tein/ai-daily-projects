# bench-reviewer 사용 가이드

## 한 줄 요약

Git 저장소의 직전 커밋(`HEAD~1`)과 현재 커밋(`HEAD`)에서 같은 벤치마크 명령을 반복 실행해 실행 시간을 비교하고, 기준치(기본 10%) 이상 느려지면 `git diff`와 수치를 로컬 LLM에 보내 한국어 원인 분석 리포트를 만들어 주는 파이썬 CLI 도구입니다.

## 주요 파일 역할

- `pyproject.toml`: 파이썬 패키지 정보와 실행 명령 이름(`bench-reviewer`)을 정의합니다. 외부 라이브러리 없이 파이썬 표준 라이브러리만 사용합니다.
- `bench_reviewer/__init__.py`: 패키지 설명과 버전(`0.1.0`)을 담습니다.
- `bench_reviewer/config.py`: 반복 횟수, 회귀 임계치, 로컬 LLM 주소/모델 이름, 출력 파일 이름 같은 기본 상수와 `ReviewConfig` 설정 묶음을 정의합니다.
- `bench_reviewer/git_runner.py`: 커밋 해시 조회, `git diff` 추출, 임시 `git worktree`에서 현재 작업 트리를 건드리지 않고 벤치마크 명령을 반복 실행하고 정리하는 기능을 맡습니다.
- `bench_reviewer/metrics.py`: 실행 시간 목록에서 평균, 중앙값, 최솟값, 최댓값을 계산하고 두 커밋의 변화율과 회귀 여부를 판정해 JSON 파일로 저장합니다.
- `bench_reviewer/llm_analyzer.py`: 회귀가 감지되었을 때 분석 프롬프트를 조립하고, OpenAI 호환 로컬 LLM API(`/chat/completions`)를 호출해 결과를 마크다운 리포트로 저장합니다.
- `bench_reviewer/cli.py`: 명령행 인자를 해석하고 `검증 → 커밋 확인 → 벤치마크 실행 → 비교 및 JSON 저장 → LLM 분석 → 마크다운 저장` 순서로 전체 흐름을 실행합니다.
- `tests/test_bench_reviewer.py`: 통계 계산, 임시 Git 저장소 실행, 가짜 로컬 HTTP 서버를 이용한 LLM 호출, 전체 파이프라인 실행을 검증하는 단위 테스트입니다.

## 실행·테스트 명령어

### 1. 도움말 확인

```bash
python3 -m bench_reviewer.cli --help
```

### 2. 단위 테스트 및 문법 검사

```bash
python3 -m py_compile bench_reviewer/*.py tests/*.py
python3 -m unittest discover -s tests -v
```

### 3. 실제 Git 저장소에서 벤치마크 비교 실행

LLM 분석까지 포함해 실행하기:

```bash
python3 -m bench_reviewer.cli \
  --repo /경로/대상_저장소 \
  --cmd "python3 bench.py" \
  --base HEAD~1 \
  --target HEAD \
  --repeat 3 \
  --threshold 10.0 \
  --output-dir bench_reports
```

LLM 호출 없이 수치 비교 리포트만 빠르게 만들기:

```bash
python3 -m bench_reviewer.cli \
  --repo /경로/대상_저장소 \
  --cmd "python3 bench.py" \
  --skip-llm
```

실행이 끝나면 `bench_reports/benchmark_result.json`과 `bench_reports/analysis_report.md` 파일이 생성됩니다.

로컬 LLM 서버 주소와 모델 이름은 환경변수로도 바꿀 수 있습니다.

- `STRATA_URL`: 기본값 `http://127.0.0.1:5712/v1`
- `STRATA_MODEL`: 기본값 `qwen4-35b-a3b-gsq-rco-q3_k_xl`
- `STRATA_API_KEY`: 인증 토큰이 필요한 서버일 때만 설정

## 다음 단계

1. 실제 벤치마크 스크립트가 있는 Git 저장소에 대해 `--skip-llm` 없이 실행해 로컬 LLM의 한국어 원인 분석 품질을 확인합니다.
2. 실행 시간뿐 아니라 최대 메모리 사용량(RSS)과 GPU 메모리 사용량을 측정하도록 경량 Rust 실행기를 추가합니다.
3. `pre-push` 훅과 연결해 커밋이 올라가기 전에 자동으로 성능 회귀를 점검하도록 확장합니다.
4. 두 번째 프로젝트 아이디어인 `vram-router`가 필요해지면 별도 하위 폴더에서 Rust 프록시 초기 마일스톤을 시작합니다.
