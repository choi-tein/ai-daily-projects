## 1. 수행한 작업

- `PROJECT_IDEA.md`에 제안된 두 프로젝트(`wt-swarm`, `trace-vault-cpp`)를 각각 별도 하위 폴더로 나누어 **첫 번째 마일스톤 범위까지** 구현했습니다.
- `wt-swarm`(Rust): `new <task-name>`으로 독립 git worktree와 브랜치를 만들고, 지정 명령을 백그라운드로 실행한 뒤 TUI에 상태(running/done/failed)·실행 시간·최근 로그 20줄을 실시간 표시하는 단일 바이너리 CLI·대시보드를 완성했습니다.
- `trace-vault-cpp`(C++): 샘플 JSONL 100만 건을 컬럼형 압축 세그먼트(`.tvault`)로 변환하고, 시간 범위·스킬명 조건으로 p50/p95 TTFT를 50ms 이내에 집계하는 CLI 벤치마크를 구현했습니다.
- 코드 작성은 일부 파일은 직접, 나머지는 위임 모델로 생성한 뒤 인터페이스·바이너리 포맷 불일치를 정리해 통합했고, 단위 테스트·빌드·벤치마크까지 검증했습니다.
- 문서로 `GUIDE.md`(초심자용 실행 안내)를 작성하고, 전 파일 한자·일본어 문자 정규식 스캔을 통과했습니다.

## 2. 아키텍처와 파일 구조

### 최상위 문서

| 파일 | 역할 |
|---|---|
| `PROJECT_IDEA.md` | 원본 아이디어 원문 (두 프로젝트의 전체 설계·마일스톤) |
| `GUIDE.md` | 초심자용 한국어 실행·개념 안내 문서 |
| `AGENTS.md` | 에이전트 작업 규칙·환경 메모 |

### `wt-swarm/` (Rust, git worktree 오케스트레이터)

```
wt-swarm/
├── Cargo.toml          # 의존성(ratatui, tokio, git 관련 crate) 및 빌드 정의
├── Cargo.lock          # 고정 버전
└── src/
    ├── main.rs         # CLI 진입점: new / list / logs / tui / remove 라우팅
    ├── config.rs       # 작업 설정(이름, 실행 명령, 저장 경로) 로드·저장
    ├── worktree.rs     # git worktree·브랜치 생성/열거/안전 정리
    ├── runner.rs       # 백그라운드 프로세스 실행, 로그 캡처, 상태·종료 코드 기록
    └── tui.rs          # ratatui 대시보드(작업 목록, 상태, 실행 시간, 최근 로그 20줄)
```

### `trace-vault-cpp/` (C++17, 컬럼형 압축 트레이스 스토리지)

```
trace-vault-cpp/
├── CMakeLists.txt              # 빌드·테스트(ctest) 정의
├── src/
│   ├── types.hpp               # 트레이스 레코드, 질의 조건 등 공통 자료형
│   ├── codec.hpp / codec.cpp   # 가변정수 인코딩, 비트 패킹, 압축/압축 해제
│   ├── segment_writer.hpp/.cpp # 컬럼형 세그먼트 기록 및 불변 파일 플러시
│   ├── segment_reader.hpp/.cpp # mmap 기반 읽기, 시간 범위·블룸 필터 스킵
│   ├── sample_generator.hpp/.cpp # 샘플 JSONL 트레이스 이벤트 생성
│   └── main.cpp                # 변환/조회/벤치마크 CLI
└── tests/
    └── test_trace_vault.cpp    # 인코딩·세그먼트 왕복·질의 단위 테스트
```

### 데이터 흐름 요약

- **wt-swarm**: `main.rs`(CLI 파싱) → `config.rs`(작업 정의 확인) → `worktree.rs`(격리 디렉터리·브랜치 확보) → `runner.rs`(명령 실행, 로그/종료 코드 수집) → `tui.rs`(상태 집계·표시) → 작업 종료 후 `worktree.rs`로 정리.
- **trace-vault-cpp**: `sample_generator`로 JSONL 생성 → `segment_writer`가 컬럼으로 재배열해 `codec` 압축 후 `.tvault` 기록 → `segment_reader`가 헤더(시간 범위·블룸)로 불필요한 세그먼트를 건너뛰고 필요한 컬럼만 매핑해 TTFT 백분위수를 집계.

### 실행 명령어

```bash
# wt-swarm (Rust)
cd wt-swarm
cargo test
cargo build --release
./target/release/wt-swarm new demo-task --cmd "echo '작업 시작' && sleep 1 && echo '완료'"
./target/release/wt-swarm list
./target/release/wt-swarm logs demo-task
./target/release/wt-swarm tui          # 실제 대시보드 확인(터미널에서 실행)
./target/release/wt-swarm remove demo-task

# trace-vault-cpp (C++)
cd trace-vault-cpp
cmake -B build -S . && cmake --build build -j4
ctest --test-dir build --output-on-failure
./build/trace_vault bench --count 1000000 --skill code-gen --dir /tmp/trace_vault_bench
```

## 3. 빌드·테스트 통과 여부

| 항목 | 대상 | 결과 | 비고 |
|---|---|---|---|
| 단위 테스트 | `wt-swarm` (`cargo test`) | **통과** | 18개 전부 성공, 실패 0 |
| 릴리스 빌드 | `wt-swarm` (`cargo build --release`) | **통과** | 단일 실행 파일 산출 |
| E2E 스모크 테스트 | `wt-swarm` (`new` → `list` → `logs` → `remove`) | **통과** | 임시 git 저장소에서 `done`/`failed` 종료 코드 기록 확인 |
| C++ 빌드 | `trace-vault-cpp` (`cmake --build`) | **통과** | 경고 없이 빌드 |
| 단위 테스트 | `trace-vault-cpp` (`ctest`) | **통과** | `trace_vault_unit_tests` 100% 통과 |
| 성능 벤치마크 | 100만 건 변환·질의 | **통과** | 아래 수치 참고 |
| TUI 대화형 동작 | `wt-swarm tui` | **미실행(자동 검증 안 됨)** | 자동화 테스트 대상이 아니므로 사용자 확인 필요 |
| GPU(NVML) 리소스 모니터 | 전체 설계의 3번 요소 | **미실행** | 첫 마일스톤 범위에 포함되지 않아 미구현 |
| 버전 관리 기록 | 저장소 커밋 | **미실행** | `git status --short`가 `?? ./`로 전체 미추적 상태, 추적 diff 없음 |

### 벤치마크 결과 요약 (`trace-vault-cpp`)

- 원본 샘플 JSONL: **143.36 MB** (생성 소요 95.24 ms)
- 컬럼형 압축 `.tvault`: **8.68 MB**, 변환 713.27 ms → **압축률 16.5배**, 처리량 약 1,401,988 rows/sec
- 마지막 시간 구간(30%) + `code-gen` 조건 질의: 세그먼트 10개 중 4개만 스캔(시간 스킵 6개), 매칭 56,627건, `p50=214.77 ms`, `p95=336.50 ms`, `p99=347.26 ms`, 평균 TPS `77.48`, **질의 13.77 ms** → 50 ms 목표 달성
- 희귀 스킬(`rare-audit`) 질의: 세그먼트 1개만 스캔(블룸 스킵 9개), 매칭 16,795건, **질의 3.18 ms** → 50 ms 목표 달성

### 환경 제약으로 인한 차이점

- `libzstd` / `liblz4` 개발과 헤더가 현재 환경에 없어, 압축은 설치된 **zlib 1.3**으로 구현했습니다. 압축 로직은 `codec.cpp` 하나로 분리해 두었으므로 추후 해당 파일만 교체하면 Zstd 전환이 가능합니다.
- 위임 생성 코드에는 한자 주석이 포함되어 있어 정규식 `[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]`로 9줄을 찾아 한국어로 교체했고, 문서 작성 후 재스캔 결과 일치 건수 0을 확인했습니다.

## 4. 다음 마일스톤 및 확인 필요 사항

### 바로 이어서 진행할 마일스톤

1. **`wt-swarm` 충돌 감지·병합 게이트**: 작업별 수정 파일 집합을 비교해 사전 충돌을 경고하고, 테스트 통과 시 `git diff --stat` 출력과 승인 단축키 기반의 본 브랜치 병합/폐기 흐름을 추가합니다.
2. **`wt-swarm` 리소스 모니터·데몬 분리**: 워크트리별 CPU/RAM과 NVML 기반 VRAM 사용량을 TUI에 노출하고, 장시간 실행과 원격 세션 끊김에 대비해 실행부를 백그라운드 데몬과 클라이언트로 나눕니다.
3. **`trace-vault-cpp` 세그먼트 자동 롤업 및 Zstd 전환**: Zstd 압축 백엔드로 교체해 압축률을 재측정하고, 오래된 세그먼트의 일·시간 단위 다운샘플링 롤업과 지연 회귀 경보를 추가합니다.

### 사람이 직접 결정·확인해야 할 항목

- **압축 라이브러리 선택**: `libzstd`(압축률 우위)와 `liblz4`(속도 우위) 중 어느 기준으로 전환할지 결정하고, 필요한 개발 헤더 패키지를 설치해야 합니다.
- **TUI 실사용 확인**: `wt-swarm tui`를 실제 터미널에서 실행해 한글 로그 정렬, 리사이즈 대응, 단축키 동작을 눈으로 확인해야 합니다(자동 테스트로 커버되지 않는 영역).
- **GPU 연동 범위**: RTX 4090 VRAM 추적을 넣을 경우 NVML 바인딩 추가와 드라이버·라이브러리 의존성 발생 여부를 먼저 확인해야 합니다.
- **로컬 LLM 어댑터**: 변경 요약·작업 분해용 Python 보조 스크립트를 붙일 때 사용할 모델과 API 키(또는 로컬 엔드포인트), 토큰 예산을 정해야 합니다.
- **저장소 관리**: 현재 모든 파일이 추적되지 않은 상태이므로, `.gitignore`(빌드 산출물·`.tvault`·임시 worktree 경로)를 정의하고 첫 커밋과 브랜치 전략을 결정해야 합니다.
- **벤치마크 조건 재현**: 위 벤치마크는 샘플 데이터 기준이며, 실제 운영 트레이스 스키마(필드 종류·크기)가 확정되면 압축률과 질의 시간 수치를 다시 측정할 필요가 있습니다.