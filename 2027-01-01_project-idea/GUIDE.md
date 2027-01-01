# 2027-01-01 프로젝트 첫 번째 마일스톤 초심자 가이드

## 한 줄 요약

이 저장소에는 완전히 오프라인으로 동작하는 로컬 음성 서버 제어 어시스턴트 **`voice-ops-local`(Python)**과 FastCDC·BLAKE3·Zstd 기반 중복 제거 스냅샷 백업 도구 **`snap-dedup`(Rust)**의 첫 번째 마일스톤이 서로 다른 하위 폴더로 분리되어 구현되어 있습니다.

---

## 구상 및 설계 의도

### ① 문제 → 핵심 발상

- **`voice-ops-local`**
  - **문제**: 작업 도중 손을 떼거나 원격 환경에서 GPU·디스크·메모리 상태를 빠르게 확인하고 싶지만, 클라우드 음성 비서는 지연 시간, 비용, 보안 부담이 있습니다.
  - **핵심 발상**: 마이크 녹음 → 로컬 음성 인식(`faster-whisper`) → 로컬 LLM 의도 분류 → **허용 목록 기반 읽기 전용 명령 실행** → 짧은 구어체 응답 생성 → 로컬 음성 파일(WAV) 및 마크다운 로그 저장으로 이어지는 안전한 최소 루프를 Python으로 먼저 완성합니다. 외부 의존성이 없는 환경에서도 `--text`, `--no-llm`, 내장 WAV 알림음 폴백으로 전체 흐름을 바로 검증할 수 있습니다.
- **`snap-dedup`**
  - **문제**: AI 실험 체크포인트, 데이터셋, 작업 트리를 통째로 압축 백업하면 파일 일부만 바뀌어도 거의 같은 데이터가 매번 중복 저장되어 디스크가 금방 가득 찹니다.
  - **핵심 발상**: 파일을 고정 크기가 아니라 **내용 기반 가변 길이 청크(FastCDC)**로 쪼개고, 각 청크의 **BLAKE3 해시**를 파일 이름으로 삼는 내용 기반 저장소(CAS)를 만듭니다. 이미 저장소에 있는 청크는 건너뛰고 새 청크만 **Zstd**로 압축 저장하며, 복원할 때는 청크 단위 해시와 파일 전체 해시를 모두 다시 검증해 무결성을 보장합니다.

### ② 모듈을 이렇게 나눈 이유

- **`voice-ops-local/`** (단계별 파이프라인 분리)
  - `config.py`: LLM 주소, 모델 이름, 타임아웃, 오디오 샘플레이트, 출력 경로 같은 의미 있는 숫자와 설정을 한곳에 모아 코드 수정을 쉽게 만듭니다.
  - `audio_and_stt.py`: `arecord` 기반 Enter 녹음과 `faster-whisper` 음성 인식을 분리해, 마이크나 GPU가 없는 테스트 환경에서도 나머지 코드를 그대로 가져와 실행할 수 있습니다.
  - `safe_tools.py`: 실행 가능한 읽기 전용 명령(`gpu_status`, `disk_usage`, `memory_status`)만 허용 목록에 등록하고, 임의의 셸 명령 실행 위험을 원천 차단합니다.
  - `llm_router.py`: 로컬 OpenAI 호환 API 호출, 코드 블록 제거, JSON 검증, 키워드 폴백을 한곳에 모아 LLM 응답 장애가 전체 루프를 멈추지 않도록 보호합니다.
  - `tts_and_log.py`: 외부 TTS(`espeak-ng`/`espeak`) 연동, 내장 사인파 WAV 알림음 생성, 마크다운 실행 로그 누적을 담당합니다.
  - `main.py`: 위 모듈을 위에서 아래로 6단계(의도 분류 → 도구 실행 → 응답 생성 → 음성 합성 → 로그 기록 → 결과 출력)로 연결해 전체 흐름이 한눈에 보이게 합니다.
- **`snap-dedup/src/`** (알고리즘 · 저장소 · 흐름 · CLI 분리)
  - `chunker.rs`: FastCDC 분할 규칙(최소 4KiB / 평균 16KiB / 최대 64KiB)과 BLAKE3 해시 계산만 순수 함수로 분리해 중복 제거 성질을 단독 테스트하기 쉽게 만듭니다.
  - `storage.rs`: `<repo>/chunks/<해시>.zst`와 `<repo>/snapshots/<스냅샷ID>.json` 파일 구조, Zstd 압축·해제, 복원 시 청크 무결성 검증을 담당합니다.
  - `engine.rs`: 폴더 재귀 탐색(심볼릭 링크 제외, 정렬로 결정성 확보), 중복 제거율 계산, 복원 후 파일 전체 해시 대조 로직을 묶어 CLI 없이도 통합 테스트할 수 있게 합니다.
  - `main.rs`: `clap` 명령행 인자 해석과 초심자 친화적 한국어 결과 출력만 담당합니다.

### ③ 주요 기술·구현 선택과 대안(트레이드오프)

| 프로젝트 | 선택한 방식 | 고려한 대안 | 선택 이유 및 트레이드오프 |
| --- | --- | --- | --- |
| `voice-ops-local` | Python 표준 라이브러리(`urllib.request`, `wave`, `unittest`) 중심 | `openai`, `pydantic`, `pytest` 필수 설치 | 별도 패키지 설치 없이 바로 실행·테스트할 수 있습니다. 대신 `faster-whisper`와 외부 TTS는 선택 의존성으로 두고 미설치 시 명확한 안내 또는 내장 WAV 알림음으로 대체합니다. |
| `voice-ops-local` | 허용 목록(Allowlist) 기반 도구 실행 + 키워드 폴백 | LLM이 직접 셸 명령 생성 | 보안 사고를 막고, 로컬 LLM이 꺼져 있거나 JSON 형식이 깨져도 핵심 조회 기능이 안정적으로 동작합니다. |
| `snap-dedup` | FastCDC 가변 길이 청킹 | 고정 크기(예: 16KiB) 청킹 | 파일 앞부분에 바이트가 삽입되어도 뒤쪽 청크 경계가 밀리지 않아 중복 제거율이 훨씬 잘 유지됩니다. 대신 청킹 연산량이 조금 더 늘어납니다. |
| `snap-dedup` | BLAKE3 + Zstd(레벨 3) + JSON 매니페스트 | SHA-256 + gzip + 바이너리 인덱스 | BLAKE3는 매우 빠르고 안전하며, Zstd는 압축 속도와 효율의 균형이 좋습니다. JSON 매니페스트는 용량이 조금 크지만 초심자가 직접 열어 구조를 눈으로 확인하고 디버깅하기 쉽습니다. |

### ④ 첫 마일스톤에서 의도적으로 뺀 것과 다음 확장 지점

- **`voice-ops-local`**
  - 이번에 뺀 것: 상시 웨이크워드 감지, Rust VAD 오디오 캡처 데몬, 파일 변경/서비스 재시작 같은 위험 작업의 음성 재확인 절차, 문장 단위 실시간 TTS 스트리밍, WebRTC 원격 클라이언트.
  - 다음 확장 지점: `audio_and_stt.py` 앞단에 저지연 VAD 스트림을 연결하고, `safe_tools.py`에 쓰기 작업 확인 단계와 `AI_Daily_Feed` 메모 저장 도구를 추가하면 됩니다.
- **`snap-dedup`**
  - 이번에 뺀 것: `rayon` 멀티코어 병렬 워커, `.gitignore` 제외 규칙, 보존 정책 기반 미참조 청크 가비지 컬렉션(GC), AEAD 암호화, S3/WebDAV 원격 미러링, Python 리포트 에이전트.
  - 다음 확장 지점: `engine.rs`의 파일 처리 루프를 병렬화하고, `storage.rs`에 참조 카운트/GC 및 암호화 계층을 얹으면 운영 수준으로 확장할 수 있습니다.

---

## 프로젝트별 실행 흐름도

### `voice-ops-local` 실행 흐름

```mermaid
flowchart TD
    A["사용자 입력 (Enter 녹음 / --audio-file / --text)"] --> B["음성 인식 (faster-whisper 또는 텍스트 직접 사용)"]
    B --> C["1단계: 의도 분류 (로컬 LLM JSON 또는 키워드 폴백)"]
    C --> D{"허용된 도구인가?"}
    D -- "예 (gpu_status / disk_usage / memory_status)" --> E["2단계: 읽기 전용 시스템 명령 실행"]
    D -- "아니오" --> F["지원 기능 안내 문구 사용"]
    E --> G["3단계: 짧은 구어체 응답 생성 (LLM 또는 요약문)"]
    F --> G
    G --> H["4단계: WAV 음성 파일 생성 (espeak-ng/espeak 또는 내장 알림음)"]
    H --> I["5단계: 마크다운 로그 누적 저장"]
    I --> J["6단계: 터미널 요약 출력 및 결과 반환"]
```

### `snap-dedup` 실행 흐름

```mermaid
flowchart LR
    subgraph B["백업 (snap-dedup backup)"]
        B1["원본 폴더 재귀 탐색 (정렬, 심볼릭 링크 제외)"] --> B2["파일 전체 BLAKE3 해시 계산"]
        B2 --> B3["FastCDC 가변 길이 청킹"]
        B3 --> B4["청크별 BLAKE3 해시 계산"]
        B4 --> B5{"저장소에 이미 있는 청크?"}
        B5 -- "예" --> B6["재사용 카운트 증가 (쓰기 생략)"]
        B5 -- "아니오" --> B7["Zstd 압축 후 chunks/에 저장"]
        B6 --> B8["스냅샷 JSON 매니페스트 저장 및 중복 제거율 출력"]
        B7 --> B8
    end

    subgraph R["복원 (snap-dedup restore)"]
        R1["스냅샷 JSON 매니페스트 읽기"] --> R2["청크 파일 Zstd 해제 및 BLAKE3 검증"]
        R2 --> R3["대상 폴더에 파일 재조립"]
        R3 --> R4["파일 전체 BLAKE3 해시 재대조 및 결과 출력"]
    end
```

---

## 주요 파일 역할

### `voice-ops-local/`
- `voice-ops-local/config.py`: 기본 URL, 모델명, 타임아웃, 샘플레이트, 출력 파일 경로 설정 클래스(`AssistantConfig`).
- `voice-ops-local/audio_and_stt.py`: `arecord` 기반 Enter 시작/종료 녹음, `faster-whisper` 지연 로딩 음성 인식, 테스트용 모의 인식 결과 생성.
- `voice-ops-local/safe_tools.py`: `gpu_status`, `disk_usage`, `memory_status` 읽기 전용 조회 함수와 허용 목록 검증(`execute_allowed_tool`).
- `voice-ops-local/llm_router.py`: 로컬 OpenAI 호환 API 호출, 코드 블록 제거, 의도 분류 및 키워드 폴백, 구어체 답변 생성.
- `voice-ops-local/tts_and_log.py`: 외부 TTS 실행 또는 내장 16비트 PCM WAV 알림음 생성, 마크다운 로그 헤더 1회 작성 및 실행 기록 누적.
- `voice-ops-local/main.py`: 6단계 파이프라인과 CLI 인자 처리(`--text`, `--audio-file`, `--output-dir`, `--llm-url`, `--llm-model`, `--no-llm`).
- `voice-ops-local/test_voice_ops.py`: 도구 검증, 키워드/LLM 모킹, WAV 파일 구조, 로그 누적, 전체 파이프라인 통합 단위 테스트.

### `snap-dedup/`
- `snap-dedup/Cargo.toml`: `blake3`, `clap`, `fastcdc`, `serde`, `serde_json`, `zstd`, `tempfile`(개발용) 의존성 정의.
- `snap-dedup/src/chunker.rs`: FastCDC 청크 분할, BLAKE3 해시 계산, 결정성 및 부분 수정 시 청크 재사용 단위 테스트.
- `snap-dedup/src/storage.rs`: 저장소 초기화, 청크 압축 저장/중복 건너뛰기, 해제 시 해시 검증, 스냅샷 매니페스트 JSON 입출력.
- `snap-dedup/src/engine.rs`: 백업·복원 핵심 흐름, 중복 제거율 계산, 전체 해시 일치 검증, 백업→부분 수정→재백업→복원 통합 테스트.
- `snap-dedup/src/main.rs`: `backup`, `restore` 하위 명령 CLI와 한국어 실행 요약 출력.

---

## 실행 및 테스트 명령어

### `voice-ops-local` (Python)

```bash
# 1. 단위 테스트 실행
python3 -m unittest discover -s voice-ops-local -v

# 2. 문법 검사
python3 -m py_compile voice-ops-local/*.py

# 3. 텍스트 입력 + LLM 미사용(키워드 폴백) 빠른 실행
python3 voice-ops-local/main.py --text "현재 GPU 상태 알려줘" --no-llm --output-dir voice-ops-local/output

# 4. 로컬 LLM API를 켜 둔 상태로 실행 (기본 http://127.0.0.1:5712/v1)
python3 voice-ops-local/main.py --text "디스크 용량 확인해 줘" --output-dir voice-ops-local/output

# 5. 실제 마이크 Enter 녹음 모드 (arecord + faster-whisper 필요)
python3 voice-ops-local/main.py --output-dir voice-ops-local/output
```

### `snap-dedup` (Rust)

```bash
# 1. 단위·통합 테스트 실행
cd snap-dedup && cargo test

# 2. 1차 백업 실행
cargo run -- backup <원본_폴더> <저장소_폴더> --snapshot-id snap-001

# 3. 파일 일부 수정 후 2차 백업 실행 (중복 제거율 확인)
cargo run -- backup <원본_폴더> <저장소_폴더> --snapshot-id snap-002

# 4. 스냅샷 복원 및 전체 해시 검증
cargo run -- restore snap-002 <복원_폴더> --repo <저장소_폴더>
```

---

## 다음 단계

1. **`voice-ops-local`**: `faster-whisper`와 한국어 지원 로컬 TTS(`piper` 또는 `espeak-ng`)를 연결하고, 위험 작업(파일 쓰기·서비스 재시작)에 대한 음성 재확인 단계를 추가합니다.
2. **`snap-dedup`**: `rayon`으로 파일 탐색·청킹을 병렬화하고, `.gitignore` 제외 규칙과 보존 정책 기반 미참조 청크 회수(GC) 명령을 추가합니다.
3. **자동화 연계**: `snap-dedup`의 스냅샷 JSON을 읽어 용량 추이와 중복 제거율을 요약하는 Python 리포트 스크립트와 `systemd --user` 타이머를 붙여 정기 백업 루프를 완성합니다.

---

## OCR 경험자 눈높이 해설 & CS 기본기

### `snap-dedup` (Rust)
- **OCR 경험과 연결하기**: 비슷한 스캔본을 여러 번 저장할 때 바뀐 부분만 따로 보관해 디스크를 아끼는 구조와 같습니다.
- **건져갈 CS/언어 기본기**:
  - **콘텐츠 정의 청킹(CDC)**: 고정 크기 대신 내용 패턴으로 경계를 잘라 앞부분이 삽입돼도 뒤쪽 중복 제거율이 무너지지 않게 하는 알고리즘.
  - **해시 기반 주소 지정**: 데이터의 내용 해시(`SHA-256`)를 ID로 써서 똑같은 블록은 자동으로 한 번만 저장.

### `voice-ops-local` (Python)
- **OCR 경험과 연결하기**: 이미지 → 텍스트(OCR) → 후처리 규칙 대신, 음성 → 텍스트(STT) → 허용된 도구 실행으로 바뀐 같은 파이프라인 구조입니다.
- **건져갈 CS/언어 기본기**:
  - **의도 라우팅 & 안전 도구 제한**: LLM이 임의 셸 명령을 만들지 못하게 미리 허용된 함수 목록(`safe_tools.py`)만 호출하도록 제한하는 설계.
