# 2027-01-02 프로젝트 가이드: `quant-bench-cuda` & `vision-qa-local`

## 한 줄 요약

- **`quant-bench-cuda` (C++ / CUDA / NVML)**: 로컬 GGUF 모델 파일의 헤더를 직접 읽고, 컨텍스트 길이 2종(2K, 8K)에 대해 웜업 후 **Prefill 속도(tok/s)**, **Decode 속도(tok/s)**, **피크 VRAM(MB)** 을 `cudaEvent`와 `NVML`로 계측해 JSON 리포트로 남기는 단일 C++ 벤치마크 CLI입니다.
- **`vision-qa-local` (Python / Playwright / 로컬 VLM)**: 로컬 대시보드(로그인 → 검색 → 결과 검증 3단계)를 자동 실행하다가 **깨진 CSS 셀렉터**를 만나면, 실패 시점의 **스크린샷 + 접근성 트리**를 로컬 VLM API로 보내 대체 셀렉터를 찾고, 재실행 통과 여부와 **패치 Diff**를 마크다운 QA 리포트로 출력하는 자가 치유 테스트 에이전트입니다.

---

## 구상 및 설계 의도

두 프로젝트는 겉보기에는 "GPU 추론 성능 측정"과 "웹 UI 자동 테스트"로 전혀 다른 분야 같지만, OCR 파이프라인을 오래 다뤄 온 관점에서 보면 둘 다 **입력 수집 → 모델/연산 실행 → 정밀 계측/후처리 → 구조화 리포트 출력**이라는 친숙한 흐름을 새로운 CS·인프라 도메인으로 확장한 구조입니다.

### 프로젝트 1: `quant-bench-cuda`

#### ① 문제 → 핵심 발상
- **문제**: 새 LLM 모델이 나올 때마다 양자화 방식(`Q4_K_M`, `Q6_K`, `Q8_0` 등)과 컨텍스트 길이(2K vs 8K)에 따라 RTX 4090 24GB VRAM 안에서 속도와 메모리 사용량이 크게 달라집니다. 매번 수동으로 채팅창에 입력해 체감 속도를 보는 방식은 재현성이 떨어지고, 파이썬에서 `time.time()`으로 재면 CPU-GPU 비동기 실행 때문에 실제 GPU 커널 시간과 오차가 납니다.
- **핵심 발상**: 파이썬 오버헤드와 GIL(전역 인터프리터 락: 파이썬에서 한 번에 한 스레드만 바이트코드를 실행하게 제한하는 잠금 장치) 간섭이 없는 **C++ 네이티브 바이너리**에서 GPU가 직접 찍어 주는 타임스탬프인 **`cudaEvent`** 로 시간을 재고, 별도 백그라운드 스레드가 **`NVML`(NVIDIA Management Library)** 로 VRAM 사용량을 짧게 주기적 폴링(Polling: 일정 간격으로 상태를 물어보는 방식)해 순간 최고치(피크 VRAM)를 잡아냅니다.
- **OCR 경험과의 연결**:
  - **웜업(Warmup)**: OCR 추론 서버를 띄웠을 때 첫 번째 이미지만 CUDA 컨텍스트 초기화·커널 로딩 때문에 유독 느린 현상을 겪어 보셨을 것입니다. 웜업은 그 첫 실행 구간을 측정에서 빼고 정상 상태의 속도를 재기 위한 단계입니다.
  - **Prefill vs Decode**: OCR 모델에서 입력 이미지 전체를 CNN/ViT 백본에 한 번에 통과시켜 특징 맵을 뽑는 병렬 구간이 **Prefill**(긴 프롬프트 토큰을 한꺼번에 처리)과 닮았고, CRNN/Attention 디코더가 문자를 한 글자씩 차례로 예측하는 구간이 **Decode**(이전 토큰의 기억인 KV 캐시를 매번 다시 읽으며 토큰을 1개씩 생성)와 정확히 닮아 있습니다.

#### ② 모듈을 이렇게 나눈 이유
하나의 `main.cpp`에 파일 파싱, CUDA API, NVML 스레드, JSON 출력을 다 몰아넣으면 드라이버 환경이 바뀔 때마다 전체 코드가 깨집니다. 그래서 **하드웨어 의존성이 있는 경계**를 기준으로 4개 핵심 모듈로 분리했습니다.

- `gguf_reader`: 파일 시스템과 바이너리 포맷(GGUF 헤더) 해석만 담당합니다.
- `cuda_timer`: `cudaEvent_t` 생성·기록·동기화·해제만 책임지며, GPU가 없으면 CPU 시계(`std::chrono::steady_clock`)로 안전하게 대체합니다.
- `nvml_monitor`: NVML 초기화·해제와 백그라운드 폴링 스레드 생명주기만 책임집니다.
- `benchmark_runner`: 위 세 모듈을 조립해 웜업 → Prefill → Decode 측정 → JSON 직렬화를 수행합니다.

#### ③ 주요 기술·구현 선택과 대안(트레이드오프)
- **RAII 패턴으로 GPU/NVML 핸들 관리**:
  - *쉽게 풀기*: **RAII(Resource Acquisition Is Initialization)** 는 "자원을 생성자에서 얻고, 소멸자(`~클래스명()`)에서 반드시 해제한다"는 C++ 핵심 규칙입니다. OCR C++ 코드에서 `cudaMalloc`이나 TensorRT 버퍼 해제를 예외 경로에서 깜빡해 VRAM이 새는 사고를 막아 주는 가장 확실한 안전장치입니다.
  - *트레이드오프*: C 스타일 함수 호출보다 래퍼 클래스를 한 겹 더 쓰지만, 복사 생성자를 `= delete`로 막아 이중 해제(Double Free) 버그를 컴파일 타임에 차단할 수 있습니다.
- **헤더 의존성 격리 (`void*` 불투명 핸들 + 컴파일 매크로)**:
  - `cuda_timer.hpp`, `nvml_monitor.hpp` 공개 헤더에는 `<cuda_runtime.h>`나 `<nvml.h>`를 직접 포함하지 않고 `.cpp` 내부에만 두었습니다. 덕분에 CUDA가 없는 일반 노트북에서도 CMake가 자동으로 폴백 모드로 빌드할 수 있습니다.
- **백그라운드 스레드 + `std::atomic<double>` CAS(Compare-And-Swap) 루프**:
  - *쉽게 풀기*: 측정 스레드와 NVML 폴링 스레드가 동시에 `peak_vram_mb_` 값을 건드리면 데이터 레이스(경합 조건)가 생깁니다. 무거운 뮤텍스(`std::mutex`) 대신 CPU 원자 명령을 쓰는 `std::atomic`의 `compare_exchange_weak`로 잠금 없이 최댓값만 갱신해 측정 간섭을 최소화했습니다.
- **실측 + 안전 폴백(Graceful Fallback)**:
  - 실제로 이 머신에서는 CUDA 런타임(`cudaEvent`)은 정상 활성화되었지만, 커널 드라이버와 NVML 라이브러리 버전 불일치(`Driver/library version mismatch`)가 감지되었습니다. NVML 실패 시 프로그램이 죽지 않고 원인을 JSON `hardware.note`에 기록한 뒤 KV 캐시 수식 기반 추정 폴백으로 이어지도록 설계해 어떤 환경에서도 검증·실습이 가능합니다.
- **외부 JSON 라이브러리 대신 직접 직렬화**:
  - `nlohmann/json`을 추가할 수도 있었지만, 첫 마일스톤에서는 외부 패키지 다운로드 없이 `cmake`만으로 즉시 빌드되도록 표준 라이브러리(`std::ostringstream`) 기반 이스케이프 직렬화 함수를 작성했습니다.

#### ④ 첫 마일스톤에서 의도적으로 뺀 것과 다음 확장 지점
- **의도적으로 뺀 것**: `llama.cpp` 전체 추론 엔진 링크(수백 개 소스 컴파일 및 수 GB 실모델 가중치 다운로드), Python 품질 채점 워커, 파레토 차트(PNG) 생성, 추측 디코딩(Draft 모델 동시 로딩).
- **다음 확장 지점**:
  1. `benchmark_runner.cpp`의 워크로드 함수 자리에 `llama.cpp`의 `llama_decode()` 호출을 그대로 끼워 넣기(인터페이스 유지).
  2. NVML 폴링 스레드에 GPU 클럭(`nvmlDeviceGetClockInfo`), 전력(`nvmlDeviceGetPowerUsage`) 항목을 추가해 토큰/W 효율 계산.
  3. Python 분석 스크립트를 붙여 여러 양자화 결과 JSON을 모아 속도 vs VRAM vs 품질 파레토 차트 생성.

---

### 프로젝트 2: `vision-qa-local`

#### ① 문제 → 핵심 발상
- **문제**: 웹 서비스 UI 테스트(E2E 테스트)는 보통 `#legacy-search-btn-v1` 같은 고정 CSS 셀렉터에 의존합니다. 프론트엔드 버튼 ID나 클래스명이 조금만 바뀌어도 기능이 멀쩡한데 테스트가 깨져 유지보수 비용이 급증합니다.
- **핵심 발상**: 평소에는 빠른 셀렉터로 테스트를 진행하다가, **요소를 찾지 못하는 예외(`SelectorNotFoundError`)가 발생한 순간에만** 현재 화면의 **스크린샷(시각 정보)** 과 **축약 접근성 트리(구조 정보)** 를 로컬 VLM API로 넘겨 "원래 의도한 버튼"을 다시 찾아냅니다. 찾은 노드에서 깨지기 어려운 대체 셀렉터(`data-testid` → `role+name` → `aria-label` → `id` 우선순위)를 만들어 **자동 재실행 검증**까지 마친 뒤, 사람이 검토·승인할 수 있게 **Unified Diff 패치**와 마크다운 리포트를 남깁니다.
- **OCR 경험과의 연결**:
  - **스크린샷 + 접근성 트리 조합**: OCR에서 이미지 원본만 보거나 텍스트 박스 목록만 보는 것보다, **검출된 바운딩 박스 좌표 + 텍스트 메타데이터 + 화면 이미지**를 함께 활용해 문서의 핵심 항목(예: "합계 금액" 버튼/칸)을 찾는 KIE(핵심 정보 추출) 파이프라인과 완전히 같은 발상입니다.
  - **후처리 우선순위 규칙**: VLM이 예측한 결과를 그대로 믿고 무작정 클릭하지 않고, 실제 DOM 접근성 트리에 존재하는 `node_id`인지 검증한 뒤 `data-testid` 등 견고한 셀렉터로 정규화하는 과정은 OCR 후처리(사전 매칭·포맷 정규화)와 동일한 안전장치입니다.

#### ② 모듈을 이렇게 나눈 이유
브라우저 조작, 샘플 테스트 대상, AI 모델 호출, 패치/리포트 생성이 서로 뒤섞이지 않게 6개 모듈로 분리했습니다.

- `models.py`: 모든 모듈이 주고받는 표준 데이터 구조(`dataclass`) 정의.
- `sample_server.py`: 외부 인터넷 없이 127.0.0.1 임시 포트로 띄우는 로그인·검색 대시보드 테스트 서버.
- `browser_driver.py`: 브라우저 제어 공통 인터페이스(`BrowserDriver`)와 두 가지 구현체(`PlaywrightBrowserDriver`, `SimulatedBrowserDriver`).
- `vlm_client.py`: 로컬 OpenAI 호환 API 호출(멀티모달 → 텍스트 전용 재시도 → 로컬 휴리스틱 폴백).
- `self_healer.py`: 견고한 셀렉터 생성 우선순위, `difflib` 기반 패치 Diff, 마크다운 리포트 생성.
- `runner.py`: 1차 실행 → 실패 캡처 & VLM 복구 → 2차 재실행 검증 → 리포트 저장을 묶는 오케스트레이터.

#### ③ 주요 기술·구현 선택과 대안(트레이드오프)
- **드라이버 추상화 (`PlaywrightBrowserDriver` + `SimulatedBrowserDriver`)**:
  - *쉽게 풀기*: **의존성 역전(인터페이스 분리)** 기법입니다. `runner.py`는 실제 크로미움(Chromium)인지 시뮬레이터인지 몰라도 `fill_input`, `click_element`, `capture_screenshot`, `extract_accessibility_tree` 메서드만 호출합니다.
  - *트레이드오프*: Chromium이 설치되지 않은 환경에서도 `SimulatedBrowserDriver`가 실제 로컬 HTTP 서버에서 HTML을 받아 DOM을 파싱하고 Pillow로 PNG 스크린샷까지 그려 전체 파이프라인을 즉시 테스트할 수 있습니다. 추후 `pip install playwright && playwright install chromium`만 설치하면 코드 수정 없이 `--driver playwright`로 실제 브라우저 전환이 됩니다.
- **로컬 VLM API 3단계 폴백 전략**:
  - 1순위: 이미지(Base64 PNG) + 접근성 트리를 OpenAI 호환 `/v1/chat/completions`로 전송.
  - 2순위: 로컬 서버가 텍스트 전용 LLM이라 이미지 입력에 HTTP 400/422를 돌려주면, 접근성 트리 텍스트만으로 자동 1회 재시도(실제로 로컬 Strata API에서 이 경로로 0.95 신뢰도 복구 성공을 확인했습니다!).
  - 3순위: API 서버가 꺼져 있거나 `--mock-vlm` 모드일 때는 규칙 기반 로컬 휴리스틱 분석기로 폴백해 오프라인 단위 테스트가 항상 재현 가능하게 동작합니다.
- **접근성 트리(Accessibility Tree) 활용**:
  - *쉽게 풀기*: HTML 전체(DOM)에는 꾸미기용 `<div>`, `<style>`, `<script>`가 수천 줄 섞여 있어 토큰을 낭비합니다. **접근성 트리**는 원래 스크린 리더(시각장애인용 화면 낭독기)를 위해 브라우저가 추려 놓은 "역할(`role`), 이름(`name`/`aria-label`), 위치(`bbox`)" 요약본으로, VLM이 화면 요소를 정확히 가리키는 데 가장 효율적인 입력입니다.

#### ④ 첫 마일스톤에서 의도적으로 뺀 것과 다음 확장 지점
- **의도적으로 뺀 것**: 실제 Git 자동 커밋/PR 생성, 다크 모드/모바일 뷰포트 시각 회귀 픽셀 비교, 멀티 페이지 라우팅, 백엔드 서버 로그 자동 수집.
- **다음 확장 지점**:
  1. Playwright 설치 후 `--driver playwright`로 실제 Chromium 렌더링 스크린샷과 `page.get_by_role()` 실행 검증.
  2. 비전(이미지) 입력을 지원하는 로컬 VLM(예: Qwen2.5-VL, Gemma3 Vision)을 `LOCAL_VLM_URL`로 연결해 DOM 텍스트가 없는 아이콘 버튼까지 시각 좌표로 찾기.
  3. 1차 실행 스크린샷과 이전 정상 스크린샷을 OpenCV/Pillow SSIM(구조적 유사도)으로 비교해 레이아웃 깨짐 자동 감지.

---

## 프로젝트별 실행 흐름도

### 1. `quant-bench-cuda` 실행 흐름도

```mermaid
flowchart TD
    A["CLI 인자 파싱 (--model, --contexts, --warmup)"] --> B{"--create-sample-gguf 옵션?"}
    B -- "예" --> C["샘플 GGUF v3 바이너리 파일 생성"]
    B -- "아니오" --> D["GGUF 헤더 읽기 (매직/버전/텐서 수/양자화 추정)"]
    C --> D
    D --> E["하드웨어 계측기 초기화 (CudaEventTimer + NvmlVramMonitor)"]
    E --> F["컨텍스트 길이 순회 (2048 -> 8192)"]
    F --> G["웜업 루프 실행 (측정 제외)"]
    G --> H["NVML 백그라운드 폴링 스레드 시작"]
    H --> I["Prefill 측정 (cudaEvent 시작/종료 -> tok/s 계산)"]
    I --> J["Decode 측정 (토큰 순차 생성 -> tok/s 계산)"]
    J --> K["NVML 폴링 종료 및 피크 VRAM(MB) 수집"]
    K --> L{"남은 컨텍스트 길이 있음?"}
    L -- "예" --> F
    L -- "아니오" --> M["JSON 리포트 직렬화 출력 및 파일 저장"]
```

### 2. `vision-qa-local` 실행 흐름도

```mermaid
flowchart TD
    A["시나리오 JSON 로드 (3단계: 로그인/검색/결과검증)"] --> B["로컬 샘플 대시보드 서버 시작 (127.0.0.1)"]
    B --> C["1차 실행 시작 (BrowserDriver)"]
    C --> D["단계 순차 실행 (fill / click / assert_text)"]
    D --> E{"SelectorNotFoundError 발생?"}
    E -- "아니오 (통과)" --> F["성공 스크린샷 저장 후 다음 단계"]
    E -- "예 (깨진 셀렉터 감지)" --> G["실패 스크린샷(PNG) + 접근성 트리(JSON) 캡처"]
    G --> H["로컬 VLM API 호출 (멀티모달 -> 텍스트 재시도 -> 휴리스틱 폴백)"]
    H --> I["대체 셀렉터 생성 (data-testid > role+name > aria-label > id)"]
    I --> J["2차 재실행 (치유된 셀렉터 임시 적용 후 3단계 전체 검증)"]
    F --> K["Unified Diff 패치 생성 (difflib)"]
    J --> K
    K --> L["마크다운 QA 리포트 저장 (artifacts/qa_report.md)"]
```

---

## 이 프로젝트에서 익히는 CS·언어 기본기와 실무 활용처

| 프로젝트 | 핵심 CS / 언어 기본기 | 실무의 다른 영역에서의 쓰임새 |
| :--- | :--- | :--- |
| `quant-bench-cuda` | **바이너리 파싱 & 리틀 엔디안(Little-Endian)** (바이트 배열을 정수로 조립), **C++ RAII**, **비동기 GPU 이벤트 동기화(`cudaEventSynchronize`)**, **멀티스레딩 & `std::atomic` 락프리 갱신** | 네트워크 패킷/이미지 포맷 디코더 구현, 고성능 추론 서버 프로파일러, TensorRT/vLLM 서빙 벤치마크 자동화, 임베디드·게임 엔진 자원 관리 |
| `vision-qa-local` | **HTTP 로컬 서버 & 임시 포트(Port 0) 바인딩**, **인터페이스 추상화(전략 패턴)**, **접근성 트리/DOM 파싱**, **REST API 폴백 설계**, **`difflib` 기반 코드 패치 생성** | CI/CD 자동 회귀 테스트 에이전트, 웹 크롤링/RPA 자동화, 사내 백오피스 모니터링 봇, 자동 코드 수정(Self-Healing) 개발자 도구 |

---

## 주요 파일 역할

### `quant-bench-cuda/`
- `CMakeLists.txt`: CUDA 런타임(`libcudart`)과 NVML(`libnvidia-ml`)을 자동 탐지해 빌드·링크하고 `ctest` 테스트 타깃을 등록합니다.
- `include/bench_types.hpp`: 벤치마크 설정, GGUF 메타정보, 컨텍스트별 결과, 최종 리포트 구조체와 기본 상수를 정의합니다.
- `include/gguf_reader.hpp` / `src/gguf_reader.cpp`: GGUF v2/v3 헤더(`GGUF` 매직 바이트, 버전, 텐서 수, 메타데이터 수) 파싱과 데모용 샘플 GGUF 생성을 담당합니다.
- `include/cuda_timer.hpp` / `src/cuda_timer.cpp`: `cudaEvent_t` 기반 RAII 타이머와 CPU `steady_clock` 폴백을 구현합니다.
- `include/nvml_monitor.hpp` / `src/nvml_monitor.cpp`: NVML VRAM 조회 및 백그라운드 폴링 스레드(`std::thread` + `std::atomic`) 기반 피크 VRAM 추적기를 구현합니다.
- `include/benchmark_runner.hpp` / `src/benchmark_runner.cpp`: 2K/8K 웜업 → Prefill → Decode 측정 루프와 JSON 직렬화·파일 저장을 수행합니다.
- `src/main.cpp`: CLI 인자 파싱부터 JSON 저장까지 4단계 전체 실행 진입점입니다.
- `tests/test_quant_bench.cpp`: GGUF 파싱, 에러 예외 처리, 타이머/모니터 폴백, 2K vs 8K VRAM 증가 및 JSON 출력까지 6개 항목을 검증하는 C++ 테스트 바이너리입니다.

### `vision-qa-local/`
- `scenarios/login_search_scenario.json`: 2단계 검색 버튼 셀렉터가 `#legacy-search-btn-v1`로 의도적으로 깨져 있는 3단계 테스트 시나리오입니다.
- `run_demo.py`: 명령행 옵션을 받아 자가 치유 QA 전체 흐름을 실행하고 결과를 요약 출력하는 진입점입니다.
- `vision_qa/models.py`: 접근성 노드(`AccessibilityNode`), 시나리오 단계, 치유 제안, QA 리포트 `dataclass` 정의입니다.
- `vision_qa/sample_server.py`: 로그인 및 문서 검색 기능이 동작하는 내장 로컬 HTML/JS 테스트 웹 서버입니다.
- `vision_qa/browser_driver.py`: `BrowserDriver` 인터페이스, HTTP+HTML파서+Pillow 스크린샷 기반 `SimulatedBrowserDriver`, 실제 Chromium용 `PlaywrightBrowserDriver`를 제공합니다.
- `vision_qa/vlm_client.py`: 로컬 OpenAI 호환 API 호출(Base64 PNG + 접근성 트리)과 텍스트 재시도·규칙 기반 휴리스틱 폴백을 담당합니다.
- `vision_qa/self_healer.py`: 견고한 대체 셀렉터 생성, `difflib.unified_diff` 패치 생성, 마크다운 QA 리포트 렌더링을 담당합니다.
- `vision_qa/runner.py`: 1차 실행 → 실패 아티팩트 수집 → VLM 자가 치유 → 2차 재실행 검증 → 리포트 저장 전체 파이프라인을 실행합니다.
- `tests/test_vision_qa.py`: 로컬 서버, 드라이버, 모의 OpenAI HTTP 서버, 휴리스틱 폴백, 셀렉터 우선순위·Diff, 전체 E2E 흐름을 검증하는 6개 `unittest` 테스트 모음입니다.

---

## 실행 및 테스트 명령어

### 1. `quant-bench-cuda` 빌드·테스트·실행

```bash
cd /home/tein/ai-sandbox/2027-01-02_project-idea/quant-bench-cuda

# 1) CMake 설정 및 빌드
cmake -S . -B build
cmake --build build -j

# 2) C++ 단위 테스트 6개 실행
ctest --test-dir build --output-on-failure

# 3) 샘플 GGUF 파일을 생성하고 2K / 8K 벤치마크 실행 후 JSON 저장
./build/quant_bench \
  --create-sample-gguf \
  --model build/sample_qwen_7b_Q4_K_M.gguf \
  --contexts 2048,8192 \
  --warmup 2 \
  --decode-tokens 32 \
  --output build/bench_result.json

# (선택) 실제 보유한 로컬 GGUF 모델 파일로 실행할 때
./build/quant_bench --model /경로/모델_Q4_K_M.gguf --contexts 2048,8192 --output bench_real.json
```

### 2. `vision-qa-local` 테스트·데모 실행

```bash
cd /home/tein/ai-sandbox/2027-01-02_project-idea/vision-qa-local

# 1) 파이썬 단위 테스트 6개 실행 (외부 API 없이 오프라인 완결)
python3 -m unittest discover -s tests -v

# 2) 내장 휴리스틱 모드로 3단계 자가 치유 데모 실행
python3 run_demo.py --driver simulated --mock-vlm --artifacts-dir artifacts_demo

# 3) 로컬 Strata / VLM API(기본 http://127.0.0.1:5712/v1/chat/completions) 연동 라이브 데모 실행
python3 run_demo.py --driver simulated --artifacts-dir artifacts_live

# 4) 생성된 QA 리포트 확인
cat artifacts_live/qa_report.md
```

> **참고 (실제 Playwright Chromium 연결 시)**:
> 추후 별도 가상환경(`venv`)에서 `pip install playwright && playwright install chromium`을 설치한 뒤 `--driver playwright` 옵션을 주면 실제 헤드리스 Chromium 브라우저로 동일한 3단계 자가 치유 시나리오가 동작합니다.

---

## 다음 단계

1. **`quant-bench-cuda` 실전 확장**:
   - 시스템 재부팅 또는 NVIDIA 드라이버 정렬로 `nvidia-smi`(NVML)를 정상화한 뒤 `./build/quant_bench`를 다시 돌려 `"is_nvml_active": true` 상태에서 실제 GPU 피크 VRAM 폴링 수치를 확인해 보세요.
   - `llama.cpp` 공유 라이브러리를 CMake에 추가해 샘플 커널 대신 실제 GGUF 모델의 토큰 생성 루프를 연결하고, Python 분석 스크립트로 `Q4_K_M` vs `Q6_K` vs `Q8_0` 비교표를 자동 생성해 보세요.
2. **`vision-qa-local` 실전 확장**:
   - 비전 입력을 지원하는 로컬 VLM(예: Qwen2.5-VL) 엔드포인트를 `LOCAL_VLM_URL`로 연결해 스크린샷 이미지 기반 추론 정확도를 테스트해 보세요.
   - 생성된 `unified_diff_text`를 `--apply-patch` 옵션으로 실제 시나리오 JSON에 자동 반영하고 Git 브랜치에 커밋하는 워크플로우를 추가해 보세요.

---

## 30분 실습 미션 (직접 코드를 만져보며 익히기)

### `quant-bench-cuda` 실습 미션 2개

#### 미션 1 (입문 · 15~30분): 4K 컨텍스트 추가 & 양자화 형식에 따른 VRAM 차이 실험하기
- **목표**: 컨텍스트 길이와 양자화 비트 수에 따라 KV 캐시와 가중치 VRAM이 어떻게 변하는지 직접 확인합니다.
- **실습 단계**:
  1. 터미널에서 `--contexts 2048,4096,8192`를 주고 `--model build/sample_qwen_7b_Q8_0.gguf`와 `--model build/sample_qwen_7b_Q4_K_M.gguf`를 각각 실행해 JSON의 `peak_vram_mb` 차이를 비교해 보세요.
  2. `src/benchmark_runner.cpp`에서 양자화별 추정 가중치 크기 계산 함수(`estimate_weights_mb` 부근)를 찾아 `Q5_K_M`(예: `5600.0` MB) 분기를 직접 추가한 뒤, `cmake --build build` 후 `--model build/my_model_Q5_K_M.gguf`로 실행해 수치가 반영되는지 확인해 보세요.
- **체크포인트**: `gguf_reader.cpp`가 파일명에서 `Q5_K_M`을 어떻게 파싱해 `BenchmarkReport`까지 전달하는지 데이터 흐름을 따라갈 수 있으면 성공입니다.

#### 미션 2 (중급 · 25~30분): JSON 리포트에 "총 실행 시간(`total_elapsed_ms`)"과 "VRAM 여유율(`vram_utilization_pct`)" 필드 추가하기
- **목표**: C++ 구조체(`bench_types.hpp`) 수정 → 계산 로직(`benchmark_runner.cpp`) 추가 → 단위 테스트(`test_quant_bench.cpp`) 검증의 C++ 개발 사이클을 한 번 완주합니다.
- **실습 단계**:
  1. `include/bench_types.hpp`의 `ContextBenchResult` 구조체에 `double vram_utilization_pct = 0.0;` 필드를 추가하세요.
  2. `src/benchmark_runner.cpp`에서 `peak_vram_mb / report.total_vram_mb * 100.0`을 계산해 채우고, `format_report_as_json()` 출력에 `"vram_utilization_pct"` 키를 추가하세요.
  3. `tests/test_quant_bench.cpp`의 `test_benchmark_suite_2k_and_8k_json()`에 `check_contains(json_text, "vram_utilization_pct", ...)` 검증 한 줄을 추가하고 `cmake --build build && ctest --test-dir build --output-on-failure`로 통과시켜 보세요.

### `vision-qa-local` 실습 미션 2개

#### 미션 3 (입문 · 15~30분): 1단계 로그인 버튼 셀렉터도 일부러 깨뜨려 "2개 단계 동시 자가 치유" 실험하기
- **목표**: 다중 단계가 한꺼번에 깨졌을 때 자가 치유와 `unified_diff`가 어떻게 동작하는지 관찰합니다.
- **실습 단계**:
  1. `scenarios/login_search_scenario.json`을 복사해 `scenarios/two_broken_scenario.json`을 만드세요.
  2. `step_1_login`의 `"selector"`를 `"#old-login-btn-v1"`로 일부러 깨뜨린 뒤 `python3 run_demo.py --scenario scenarios/two_broken_scenario.json --driver simulated --mock-vlm --artifacts-dir artifacts_mission3`을 실행해 보세요.
  3. **관찰 포인트**: 현재 `runner.py`는 1차 실행에서 첫 번째 실패 단계(`step_1_login`)에서 멈추도록 설계되어 있습니다. 리포트(`artifacts_mission3/qa_report.md`)를 열어 1단계만 치유되고 2단계(`#legacy-search-btn-v1`)가 2차 실행에서 어떻게 반응하는지 확인하고, 왜 실무 E2E 테스트가 "첫 실패 시 중단(Fail-Fast)" vs "반복 치유 루프" 사이에서 트레이드오프를 고민하는지 생각해 보세요.

#### 미션 4 (중급 · 25~30분): 접근성 트리 스냅샷과 캡처된 PNG 스크린샷을 열어 보고 새 문서 검색 테스트 추가하기
- **목표**: 로컬 샘플 서버, 브라우저 드라이버, 시나리오 JSON이 어떻게 맞물려 있는지 직접 수정해 체감합니다.
- **실습 단계**:
  1. `artifacts_demo/pass1_step_2_search_document_a11y.json`을 열어 `node_id`, `role`, `test_id`, `bbox` 구조를 확인하고, `artifacts_demo/pass1_step_2_search_document_failed.png` 이미지를 열어 Pillow로 그려진 화면을 눈으로 확인하세요.
  2. `vision_qa/sample_server.py`의 `SAMPLE_DOCUMENTS`에 본인의 OCR 경험과 관련된 문서 1건(예: `"TensorRT 기반 OCR 배치 추론 튜닝"`)을 추가하세요.
  3. 새 시나리오 JSON에서 검색어를 `"OCR"`로, 3단계 `expected_text`를 `"TensorRT 기반 OCR 배치 추론 튜닝"`으로 바꿔 실행하고, `python3 -m unittest discover -s tests -v`가 깨지지 않는지 함께 확인해 보세요.
