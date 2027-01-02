## 1. 수행한 작업

- 2027-01-02 자 프로젝트 아이디어 원문의 두 제안 중 **`quant-bench-cuda`(C++/CUDA 로컬 LLM 추론 벤치마크)**와 **`vision-qa-local`(로컬 VLM 기반 자가 치유 웹/UI QA 에이전트)** 두 프로젝트로 진행하는 것이 아니라 **두 프로젝트**를 각각 독립 폴더로 나눠 첫 번째 마일스톤 범위로 구현했습니다.
- `quant-bench-cuda`는 단일 C++ CLI로 GGUF 파일을 열고, 웜업 후 컨텍스트 길이 2종(2K/8K)에 대해 prefill·decode 속도를 `cudaEvent`로 측정하고 NVML로 VRAM을 조회해 JSON으로 저장하는 최소 벤치마크 하네스를 만들었습니다.
- `vision-qa-local`은 Playwright 인터페이스를 감싼 드라이버(실제 브라우저/시뮬레이터 2종)와 로컬 VLM 클라이언트, 셀렉터 자동 치유기, 재실행 검증기, 마크다운 리포트 생성기로 3단계(로그인·검색·결과 확인) 시나리오 자가 치유 데모를 구현했습니다.
- CMake 빌드, 단위 테스트(C++ 6개, Python 6개), E2E 데모 실행, 전체 파일 한자·일본어 문자 스캔까지 검증하고, 한국어 통합 가이드 `GUIDE.md`(설계 의도, Mermaid 흐름도, CS 개념 해설, 30분 실습 미션)를 함께 작성했습니다.
- 현재 git 상태는 `?? ./`(전체 미추적)로, **아직 어떤 커밋도 생성되지 않은 초기 스냅샷 단계**입니다.

## 2. 아키텍처와 파일 구조

```
2027-01-02_project-idea/
├─ PROJECT_IDEA.md          # 원문 아이디어(요구사항 근거)
├─ GUIDE.md                 # 한국어 통합 가이드 (개념 해설 + Mermaid 흐름도 + 실습)
├─ AGENTS.md                # 에이전트 작업 규칙
├─ quant-bench-cuda/        # ① C++/CUDA 벤치마크 CLI
│  ├─ CMakeLists.txt        # 빌드 정의 (libcudart, libnvidia-ml 링크)
│  ├─ include/
│  │  ├─ bench_types.hpp    # 벤치 결과/설정 데이터 구조
│  │  ├─ gguf_reader.hpp    # GGUF 메타데이터 파싱 인터페이스
│  │  ├─ cuda_timer.hpp     # cudaEvent 기반 ms 계측 래퍼
│  │  ├─ nvml_monitor.hpp   # NVML 폴링 / VRAM 조회 인터페이스
│  │  └─ benchmark_runner.hpp # 실행 루프 오케스트레이션
│  ├─ src/                  # 위 헤더의 구현 + main.cpp(CLI 진입점)
│  └─ tests/test_quant_bench.cpp  # 단위 테스트 6개
└─ vision-qa-local/         # ② Python 로컬 VLM 자가 치유 QA
   ├─ requirements.txt      # 의존성 목록
   ├─ run_demo.py           # 데모 진입점 (--driver / --mock-vlm 옵션)
   ├─ scenarios/login_search_scenario.json  # 3단계 테스트 시나리오
   ├─ vision_qa/
   │  ├─ models.py          # 스텝/진단/패치 데이터 모델
   │  ├─ sample_server.py   # 데모용 내장 웹 서버
   │  ├─ browser_driver.py  # Playwright 또는 시뮬레이터 드라이버
   │  ├─ vlm_client.py      # 로컬 VLM(OpenAI 호환) 호출 클라이언트
   │  ├─ self_healer.py     # 스크린샷+접근성 트리 기반 셀렉터 치유
   │  └─ runner.py          # 1차 실행 → 실패 감지 → 치유 → 재실행
   ├─ tests/test_vision_qa.py          # 단위 테스트 6개
   ├─ artifacts_demo/       # 모의 VLM 모드 산출물
   └─ artifacts_live/       # 실제 로컬 VLM API 모드 산출물
```

### 실행 명령어

```bash
# ① C++ 벤치마크 빌드 / 테스트 / 2K·8K JSON 실행
cd quant-bench-cuda
cmake -S . -B build && cmake --build build -j
ctest --test-dir build --output-on-failure
./build/quant_bench --create-sample-gguf --model build/sample_qwen_7b_Q4_K_M.gguf \
  --contexts 2048,8192 --warmup 2 --decode-tokens 32 --output build/bench_result.json

# ② Python QA 에이전트 단위 테스트 / 데모
cd vision-qa-local
python3 -m unittest discover -s tests -v
python3 run_demo.py --driver simulated --mock-vlm --artifacts-dir artifacts_demo   # 오프라인 데모
python3 run_demo.py --driver simulated --artifacts-dir artifacts_live              # 실제 로컬 VLM API 연동
```

## 3. 빌드·테스트 통과 여부

| 항목 | 대상 | 결과 | 비고 |
|---|---|---|---|
| C++ 빌드 | `quant-bench-cuda` (CMake + `g++ -Wall -Wextra`) | **통과** | 경고 0건, `libcudart`·`libnvidia-ml` 링크 확인 |
| C++ 단위 테스트 | `ctest` / `quant_bench_unit_tests` | **통과** | 6개 항목, 약 0.97초 |
| C++ CLI 실측 실행 | 2K/8K prefill·decode JSON 출력 | **통과(조건부)** | `timing_backend: "cuda_event"`, 2K prefill 0.35ms / 8K prefill 1.27ms |
| NVML 텔레메트리 | VRAM·클럭·전력 조회 | **부분 실패 → 폴백 동작** | 드라이버 버전 불일치로 초기화 실패, 안내 메시지 출력 후 추정 폴백으로 안전 처리 |
| Python 문법 검사 | 전체 `.py` 파일 `py_compile` | **통과** | |
| Python 단위 테스트 | `unittest discover` | **통과** | 6/6, 3.062초 |
| E2E 데모(모의 VLM) | `run_demo.py --driver simulated --mock-vlm` | **통과** | 셀렉터 치유·3단계 재실행 통과·마크다운 리포트·unified diff 출력 |
| E2E 데모(실제 로컬 VLM) | 로컬 API `http://127.0.0.1:5712/v1` | **통과** | `local_vlm_api` 모드, 신뢰도 0.95, 깨진 셀렉터 `#legacy-search-btn-v1` → `button[data-testid='search-submit-btn']` 복구 |
| 한자·일본어 문자 스캔 | 전체 30개 파일 | **통과** | 1차 스캔에서 16개 라인의 한자 검출 → 한국어로 치환, 최종 `0건` |
| 실제 Chromium/Playwright 실행 | 헤드리스 브라우저 구동 | **미실행** | 데모는 시뮬레이터 드라이버로 검증, 실브라우저 경로는 미확보 |
| 실제 GGUF 가중치 로드 벤치 | 실모델 추론 계측 | **미실행** | `--create-sample-gguf`로 생성한 샘플 파일 기반 (합성 샘플 사용) |
| git 커밋/이력 관리 | 리포지토리 | **미실행** | `git status`가 `?? ./`로 전체 미추적 상태 |

**원인 요약**
- NVML: NVIDIA 드라이버와 NVML 라이브러리 버전 불일치로 초기화가 실패했습니다. 코드는 크래시 없이 경고 후 추정값으로 대체하므로 벤치marrow 흐름은 유지되지만, VRAM 수치는 실측 신뢰도가 낮습니다.
- 실브라우저·실모델 미검증: 샌드박스에 실제 Chromium 런타임과 대형 GGUF 모델 가중치가 없어, 마일스톤 최소 범위로 정의된 시뮬레이션/합성 경로까지만 검증했습니다.

## 4. 다음 마일스톤 및 확인 필요 사항

### 바로 이어서 진행할 마일스톤
1. **`quant-bench-cuda` 실측 신뢰도 확보** — 실제 GGUF 모델 로딩, 양자화 포맷·배치 크기·드래프트 비율 순회 매트릭스 매니저 추가, NVML 폴링 안정화(버전 확인 로직·재시도·폴백 표기 명확화)로 VRAM 피크 실측치를 확보합니다.
2. **`vision-qa-local` 실브라우저 전환** — Playwright Chromium 헤드리스(필요 시 Xvfb) 드라이버를 기본 경로로 활성화하고, 단계별 스크린샷·접근성 트리·콘솔 에러 수집을 실제 렌더링 기준으로 검증해 회귀 테스트로 굳힙니다.
3. **분석·리포트 자동화** — C++ 벤치 JSON과 Python QA 리포트를 합쳐 속도/품질/VRAM 파레토 프런티어 표와 차트를 생성하는 리포트 계층을 붙이고, 야간 배치(cron) 실행 스크립트를 추가합니다.

### 사람이 결정·확인해야 할 항목
- **NVML 드라이버 불일치 해결**: 드라이버 버전과 NVML 라이브러리 버전을 맞출지, 아니면 추정 폴백을 계속 쓸지 결정 필요(권장: 버전 일치로 실측값 확보).
- **추가 패키지 설치 승인**: `playwright`(+ 브라우저 다운로드), `Pillow`, `matplotlib`, `pytest` 등 `requirements.txt` 항목의 실제 설치 및 라이선스 확인.
- **로컬 VLM 엔드포인트·키 관리**: `http://127.0.0.1:5712/v1` 서버 상시 가동 여부, 모델 선택(7B~11B 양자화), 인증 토큰을 환경변수로 관리할지 확인.
- **테스트 대상 GGUF 모델 경로와 라이선스**: 벤치에 쓸 실제 모델 파일과 배포 가능 여부를 직접 지정해야 합니다.
- **git 이력 초기화**: 현재 전체가 미추적 상태이므로 `.gitignore`(build/, 아티팩트 PNG 등)를 정한 뒤 첫 커밋을 진행할지 결정 필요.
- **아티팩트 저장 정책**: `artifacts_demo`/`artifacts_live`의 스크린샷을 리포지토리에 둘지, 외부 경로로 분리할지 결정.