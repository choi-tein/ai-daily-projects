# 프로젝트 초심자 가이드

## 한 줄 요약

이 저장소는 로컬 AI 에이전트가 코드를 안전하게 실행하도록 돕는 Rust 샌드박스(`agent-jail`)와, RTX 4090 GPU에서 1,024개의 대기열 시나리오를 한 번에 시뮬레이션하는 CUDA 벤치마크 코어(`sim-tuner-cuda`)의 첫 번째 마일스톤을 담고 있습니다.

---

## 0-1. 구상 및 설계 의도

### `agent-jail` (Rust 경량 실행 샌드박스)
- **문제 → 핵심 발상**: AI 에이전트가 셸 명령을 직접 실행하면 실수로 중요한 파일을 지우거나 자원을 독점할 위험이 있습니다. 무거운 Docker 컨테이너를 매번 띄우는 대신 **실행 전후 스냅샷 비교 + 메모리/시간 제한 + JSON 감사 보고서**로 빠르고 투명한 안전장치를 구상했습니다.
- **모듈을 이렇게 나눈 이유**: 정책/인자 파싱(`config.rs`), 파일 해시 스냅샷·차이 계산(`snapshot.rs`), 프로세스 격리·강제 종료(`sandbox.rs`), 전체 조립(`main.rs`)을 분리해 각 보안 계층의 책임을 명확히 했습니다.
- **선택과 트레이드오프**: 외부 의존성 없는 Rust `std` 중심으로 작성해 빌드 부담을 없앴고, 커널 정책 때문에 비특권 사용자 네임스페이스가 막힌 환경에서는 조용히 실패하지 않고 **제한 모드로 내려가되 그 사실을 JSON 보고서에 명시**하도록 설계했습니다.
- **의도적으로 뺀 것 & 확장 지점**: OverlayFS 실제 롤백과 cgroups v2, TOML 정책 파일은 후속 마일스톤으로 미뤘습니다. `main.rs`의 입출력이 JSON으로 고정되어 있어 Python MCP 도구 어댑터로 감싸 바로 호출할 수 있습니다.

### `sim-tuner-cuda` (C++/CUDA 대기열 시뮬레이터)
- **문제 → 핵심 발상**: CPU에서 대기열 시뮬레이션 1,024개 조합을 하나씩 돌리면 시간이 오래 걸립니다. 각 조합이 서로 독립적이라는 점에 착안해 **GPU 스레드 1개가 시나리오 1개를 통째로 맡아 병렬로 돌리는 구조**로 단순화했습니다.
- **모듈을 이렇게 나눈 이유**: 데이터 구조(`simulation_types.hpp`), GPU 커널·래퍼(`queuing_kernel.cu`), CLI·검증·파일 저장(`main.cu`)을 분리해 호스트 코드와 CUDA 커널 경계를 깔끔하게 유지했습니다.
- **선택과 트레이드오프**: 객체 배열(AoS) 대신 **배열 구조(SoA)**를 써서 GPU 메모리 접근 효율을 높였고, 모든 지연 시간을 정렬하는 대신 **256칸 히스토그램**으로 95백분위 값을 근사해 메모리와 시간을 크게 아꼈습니다. M/M/1 이론값과의 오차를 자동으로 찍어 커널 계산이 맞는지 스스로 검증합니다.
- **의도적으로 뺀 것 & 확장 지점**: 다중 반복 평균(분산 축소), `pybind11` 바인딩, 자동 파라미터 탐색 루프는 1차 범위에서 뺐습니다. CSV/JSON 출력이 준비돼 있어 Python 최적화 에이전트와 바로 연결할 수 있습니다.

---

## 1. 실행 흐름도 (Mermaid)

### 1-1. `agent-jail` (로컬 AI 에이전트용 경량 샌드박스)

```mermaid
flowchart TD
    A["사용자 또는 AI 에이전트가 CLI 명령 실행"] --> B["명령행 인자 파싱 (경로, 시간 제한, 메모리 제한)"]
    B --> C["실행 전 작업 디렉터리 스냅샷 생성"]
    C --> D["자식 프로세스 실행 (메모리 제한 및 네트워크 격리 시도)"]
    D --> E{"제한 시간 초과 여부"}
    E -- "예" --> F["SIGKILL로 강제 종료 (종료 코드 137)"]
    E -- "아니오" --> G["정상 종료 및 최대 메모리(RSS) 수집"]
    F --> H["실행 후 작업 디렉터리 스냅샷 생성"]
    G --> H
    H --> I["파일 변경 내역(생성, 수정, 삭제) 비교"]
    I --> J["읽기 전용(--ro) 경로 위반 여부 검사"]
    J --> K["JSON 감사 보고서 표준 출력"]
```

### 1-2. `sim-tuner-cuda` (CUDA 병렬 M/M/c 대기열 시뮬레이터)

```mermaid
flowchart TD
    A["CLI 실행 (시나리오 수, 작업 수, 출력 형식 지정)"] --> B["명령행 인자 파싱 및 검증"]
    B --> C["배열 구조(SoA) 파라미터 그리드 생성 (1,024개 조합)"]
    C --> D["GPU 메모리 할당 및 입력 배열 복사 (H2D)"]
    D --> E["CUDA 커널 병렬 실행 (스레드 1개당 시나리오 1개)"]
    E --> F["시나리오별 평균, 95백분위, 최대 대기 시간 계산"]
    F --> G["결과 배열을 호스트 메모리로 복사 (D2H) 및 실행 시간(ms) 측정"]
    G --> H["CSV 또는 JSON 파일로 결과 저장"]
    H --> I["단일 서버(M/M/1) 이론값과 상대 오차 검증 출력"]
```

---

## 2. 주요 파일 역할

### `agent-jail` (Rust, 표준 라이브러리 전용)

- `agent-jail/Cargo.toml`: 외부 의존성 없이 표준 라이브러리만으로 빠르게 빌드하는 패키지 설정 파일입니다.
- `agent-jail/src/config.rs`: `--ro`, `--rw`, `--workdir`, `--timeout`, `--mem`, `--allow-net`, `--no-net` 같은 옵션을 해석하고, 시간(`500ms`, `10s`)과 메모리(`512M`, `2G`) 문자열을 숫자로 바꿉니다.
- `agent-jail/src/snapshot.rs`: 작업 폴더를 재귀적으로 훑어 파일 크기, 수정 시각, FNV-1a 해시를 기록하고, 실행 전후를 비교해 생성·수정·삭제된 파일과 읽기 전용 경로 위반 목록을 찾습니다.
- `agent-jail/src/sandbox.rs`: 자식 프로세스에 가상 메모리 상한(`RLIMIT_AS`)을 걸고, 커널이 허용하는 환경에서는 사용자·네트워크 네임스페이스 격리를 시도하며, 제한 시간 초과 시 강제 종료하고 최대 메모리(`RSS`)를 측정합니다.
- `agent-jail/src/main.rs`: 인자 파싱 → 사전 스냅샷 → 샌드박스 실행 → 사후 스냅샷 → 차이 계산 → JSON 보고서 출력까지의 전체 흐름을 연결합니다.
- `agent-jail/tests/test_agent_jail.py`: 기본 명령 실행, 파일 변경 감지, 읽기 전용 위반 탐지, 타임아웃 강제 종료, 잘못된 인자 처리, 종료 코드 전달을 검증하는 Python 단위 테스트입니다.

### `sim-tuner-cuda` (C++17 / CUDA 13.0)

- `sim-tuner-cuda/Makefile`: RTX 4090(`sm_89`)을 기본 대상으로 `nvcc` 빌드를 수행하는 빌드 스크립트입니다.
- `sim-tuner-cuda/src/simulation_types.hpp`: 기본 상수, 배열 구조(SoA) 입력 구조체, 시나리오 결과 구조체, 실행 설정 구조체를 정의합니다.
- `sim-tuner-cuda/src/queuing_kernel.cu`: 각 GPU 스레드가 난수 생성기(`xorshift32`)로 독립적인 M/M/c 대기열 시뮬레이션을 수행하고, 256칸 히스토그램으로 95백분위 대기 시간을 추정하는 CUDA 커널과 호스트 래퍼 함수를 담고 있습니다.
- `sim-tuner-cuda/src/main.cu`: 인자 파싱, 1,024개 파라미터 그리드 생성, GPU 실행 호출, CSV/JSON 저장, M/M/1 이론값 비교 검증을 순서대로 실행합니다.
- `sim-tuner-cuda/tests/verify_sim_output.py`: CSV 1,024행 검증, JSON 스키마 검증, 이용률 증가에 따른 대기 시간 증가 확인, 잘못된 인자 실패 처리를 검증하는 Python 테스트입니다.

---

## 3. 실행 및 테스트 명령어

### `agent-jail`

```bash
cd agent-jail
cargo build --release

# 예시 실행 (현재 폴더의 /tmp/work를 읽기 전용 기준으로 두고 echo 실행)
./target/release/agent-jail --ro /tmp --timeout 10s --mem 2G -- echo hello_sandbox

# 단위 테스트 실행 (6개 테스트)
python3 tests/test_agent_jail.py
```

### `sim-tuner-cuda`

```bash
cd sim-tuner-cuda
make

# 1,024개 시나리오, 시나리오당 1,024개 작업 CSV 실행
./build/sim_tuner_cuda --scenarios 1024 --jobs 1024 --format csv --output build/results.csv

# JSON 형식으로 실행
./build/sim_tuner_cuda --scenarios 1024 --jobs 1024 --format json --output build/results.json

# 검증 테스트 실행 (4개 테스트)
python3 tests/verify_sim_output.py
```

---

## 4. 참고 사항 및 다음 단계

### 현재 환경 참고
- `agent-jail`: Ubuntu 커널 정책으로 비특권 사용자 네임스페이스(`unshare --net --user`)가 제한된 환경에서는 자동으로 제한 모드로 동작하며, JSON 보고서의 `is_network_isolated`와 `network_isolation_note` 필드로 이 상태를 투명하게 알려줍니다.
- `sim-tuner-cuda`: RTX 4090에서 1,024개 시나리오 × 1,024개 작업(총 약 105만 건 작업)을 **0.570밀리초** 만에 완료했고, 단일 서버(M/M/1) 이론값과의 평균 상대 오차는 **13.55%** 수준으로 정상 수렴을 확인했습니다.

### 다음 단계 아이디어
- **`agent-jail` 확장**
  - TOML/JSON 정책 파일 파서와 허용 명령·경로 화이트리스트 추가
  - cgroups v2 메모리 제한 및 OverlayFS 기반 실제 롤백 기능 연동
  - Python MCP 도구 어댑터를 붙여 로컬 에이전트에서 `run_sandboxed`로 직접 호출
- **`sim-tuner-cuda` 확장**
  - 시나리오별 다중 반복(replication)과 워프 수준 리덕션으로 몬테카를로 분산 축소
  - pybind11 바인딩을 추가해 Python에서 CUDA 코어를 직접 호출
  - 이전 라운드 결과를 분석해 다음 파라미터 후보를 제안하는 폐루프 AI 탐색 루프 및 시각화 차트 연동
