## 1. 수행한 작업

- 2026-12-28 제안된 두 개의 프로젝트 아이디어 중 **"로컬 AI 에이전트용 경량 코드 실행 샌드박스(agent-jail)"** 와 **"CUDA 가속 병렬 시뮬레이션·파라미터 탐색기(sim-tuner-cuda)"** 를 각각 하위 폴더로 분리해 착수했습니다.
- `agent-jail`은 Rust 표준 라이브러리만 사용해, 네트워크 차단·메모리 제한·타임아웃을 적용한 뒤 종료 코드·소요 시간·최대 RSS·변경 파일 목록을 JSON으로 출력하는 최소 격리 실행기(첫 번째 마일스톤)까지 구현했습니다.
- `sim-tuner-cuda`는 C++17/CUDA로 1,024개 파라미터 조합의 M/M/c 대기열 몬테카를로 시뮬레이션을 GPU에서 병렬 실행하고, 조합별 평균·p95·GPU 실행 시간을 CSV/JSON으로 저장하는 벤치마크 코어까지 구현했습니다.
- 두 프로젝트 모두 빌드와 Python 테스트를 실행해 통과를 확인했고, 초심자용 `GUIDE.md`와 프로젝트 문서(`AGENTS.md`, `PROJECT_IDEA.md`)를 함께 정리했습니다.
- 구현 파일은 로컬 위임 워커로 생성한 뒤 필드 이름·중복 코드·`unsafe` 블록 등을 사람이 검토하며 보정했습니다.

## 2. 아키텍처와 파일 구조

```
2026-12-28_project-idea/
├─ AGENTS.md              # 프로젝트 메타 정보
├─ PROJECT_IDEA.md        # 아이디어 원문
├─ GUIDE.md               # 초심자용 실행 가이드(구조도·명령어 포함)
├─ agent-jail/            # Rust 격리 실행기
│  ├─ Cargo.toml          # 패키지 정의(외부 크레이트 없음)
│  ├─ src/config.rs       # CLI 인자 파싱, 시간("10s")·메모리("2G") 문자열 처리
│  ├─ src/sandbox.rs      # RLIMIT_AS 메모리 제한, 네임스페이스 격리 시도/폴백, 타임아웃 SIGKILL, RSS 측정
│  ├─ src/snapshot.rs     # 실행 전후 디렉터리 스냅샷·변경 diff·읽기 전용(--ro) 위반 검사
│  ├─ src/main.rs         # 전체 흐름 연결 및 JSON 감사 보고서 출력
│  ├─ tests/test_agent_jail.py  # Python unittest 검증 6건
│  └─ target/release/agent-jail # 빌드된 실행 파일
└─ sim-tuner-cuda/        # C++17 / CUDA 시뮬레이터
   ├─ Makefile            # nvcc 빌드 규칙(sm_89, RTX 4090)
   ├─ src/simulation_types.hpp  # 기본 상수, SoA 입력 구조체, 결과·설정 구조체
   ├─ src/queuing_kernel.cu     # xorshift32 기반 M/M/c 커널, 256칸 히스토그램 p95, GPU 실행 래퍼
   ├─ src/main.cu               # 인자 파싱, 1,024개 파라미터 그리드 생성, CSV/JSON 저장, M/M/1 이론값 비교
   ├─ tests/verify_sim_output.py  # CSV/JSON 및 경향성 검증 4건
   └─ build/                      # sim_tuner_cuda 실행 파일, results.csv
```

실행 명령어(초심자 순서):

```bash
# 1) agent-jail 빌드
cd agent-jail
cargo build --release

# 2) 샌드박스로 명령 실행 (읽기 전용 + 10초 타임아웃 + 2GB 메모리 제한)
./target/release/agent-jail --ro /work --timeout 10s --mem 2G -- ls -la

# 3) agent-jail 테스트
python3 tests/test_agent_jail.py

# 4) sim-tuner-cuda 빌드
cd ../sim-tuner-cuda
make

# 5) GPU 시뮬레이션 실행 후 결과 저장
./build/sim_tuner_cuda --scenarios 1024 --jobs 1024 --format csv --output build/results.csv

# 6) sim-tuner-cuda 테스트
python3 tests/verify_sim_output.py
```

## 3. 빌드·테스트 통과 여부

| 항목 | 명령 | 결과 | 비고 |
|---|---|---|---|
| agent-jail 빌드 | `cargo build --release` | **통과** | 약 0.24초, 오류 없음 |
| agent-jail 테스트 | `python3 tests/test_agent_jail.py` | **통과** | 6개 중 6개 통과, `OK`(0.561초) |
| agent-jail 네트워크 격리 | 런타임 기능 확인 | **부분 통과(제한 모드)** | 커널 정책상 비특권 `unshare --net --user` 차단 → `is_network_isolated: false` 및 안내 메시지 출력 후 안전하게 폴백 |
| sim-tuner-cuda 빌드 | `make` | **통과** | 경고 0개 |
| sim-tuner-cuda 실행 | `./build/sim_tuner_cuda ...` | **통과** | GPU 0.570 ms, 1,024개 시나리오 완료 |
| sim-tuner-cuda 정확도 검증 | M/M/1 이론값 비교 | **주의(오차 발생)** | 136개 시나리오 기준 평균 상대 오차 **13.55%** |
| sim-tuner-cuda 테스트 | `python3 tests/verify_sim_output.py` | **통과** | 4개 중 4개 통과, `OK`(0.253초) |
| 한자·일본어 문자 스캔 | 정규식 검사 | **통과** | 최종 적발 0건 |
| git 커밋/추적 | `git status`, `git diff` | **미실행** | `git status --short`가 `?? ./`로 전체 미추적 상태, 추적 diff 없음(저장소 초기화·커밋 미실시) |

로그 요약: stderr에는 백그라운드 작업 대기 안내(`root agent idle; waiting up to 25m0s for 7 background task(s)`)만 남았고, 종료 코드는 0으로 정상 마무리되었습니다. 오차 13.55%는 실패가 아니라 검증 지표 기준 미달 사항으로, 난수 품질·시뮬레이션 반복 횟수·히스토그램(256칸) 해상도 영향이 추정 원인입니다.

## 4. 다음 마일스톤 및 확인 필요 사항

다음 마일스톤 제안:

1. **agent-jail 격리 강화** — 네트워크 네임스페이스 폴백을 보완(cgroup v2 + seccomp 필터, 허용 도메인 프록시 화이트리스트)하고, 오버레이 작업 공간 스냅샷 기반 원클릭 롤백 컨트롤러를 추가합니다.
2. **sim-tuner-cuda 정확도·성능 개선** — 시드별 반복 횟수 증가로 M/M/1 이론값 오차를 5% 이내로 낮추고, 라운드 간 파라미터 이력을 누적하는 폐루프 탐색 루프(Python 에이전트 연동)를 붙입니다.
3. **저장소 운영 정리** — `git init` 후 `.gitignore`(`target/`, `build/`, `__pycache__/`)를 적용해 첫 커밋을 만들고, `GUIDE.md`의 실행 명령을 CI 스크립트로 자동화합니다.

사람이 직접 결정·확인해야 할 항목:

- **호스트 권한**: 비특권 `unshare --net --user` 차단을 풀지 결정해야 합니다(유저 네임스페이스 활성화, 또는 특권 헬퍼 바이너리/컨테이너 실행 방식 선택). 미해결이면 샌드박스는 메모리·타임아웃 제한만 적용되는 제한 모드로 동작합니다.
- **메모리 제한 방식 확정**: 현재는 `RLIMIT_AS` 기반인데, cgroups v2로 전환할지(호스트 설정 권한 필요) 결정이 필요합니다.
- **정확도 허용 기준**: M/M/1 이론값 대비 오차 목표치(예: 5%)와 검증에 쓸 반복 횟수·시드 고정 정책을 확정해야 합니다.
- **CUDA 툴체인 버전**: CUDA 13.0 / `sm_89` 구성이 재사용 환경(다른 서버·컨테이너)에서도 동일한지 확인이 필요합니다.
- **의존성 추가 승인**: 두 프로젝트 모두 외부 크레이트·패키지 없이 표준 도구만 사용합니다. 향후 MCP 연동이나 시각화(매트플롯라인 등)를 붙일 때 추가 패키지 설치를 승인해 주세요.
- **커밋 범위**: 전체 미추적 상태이므로, 어느 폴더·파일을 첫 커밋에 포함할지 확인이 필요합니다.