## 1. 수행한 작업

- `PROJECT_IDEA.md`에 제안된 두 프로젝트(**voice-ops-local**: Python 로컬 음성 인터페이스·안전 도구 호출, **snap-dedup**: Rust 콘텐츠 기반 중복 제거 스냅샷 백업)의 아이디어를 받아, 각각의 **첫 번째 마일스톤 범위**만 분리해 구현했습니다.
- `voice-ops-local`은 "텍스트/음성 입력 → 의도 분류 → 읽기 전용 안전 도구 실행(`nvidia-smi`, 디스크, 메모리) → 로컬 LLM 응답 → TTS 음성 파일 + 마크다운 로그" 6단계 파이프라인과 CLI를 완성했습니다.
- `snap-dedup`은 `backup` / `restore` CLI와 FastCDC 가변 청킹 + BLAKE3 해시 + Zstd 압축 저장 + JSON 매니페스트, 중복 제거율 계산·복원 후 해시 검증을 완성했습니다.
- 로컬 Qwen4 서버에 코드 생성을 위임하고, 저장소·재사용 판별·CLI 인자 연결·문법 오류 등은 직접 수정·검증했습니다.
- 최종 산출물로 전체 실행·검증 방법을 정리한 `GUIDE.md`와 에이전트 규칙 파일 `AGENTS.md`를 함께 두었습니다.

## 2. 아키텍처와 파일 구조

### 디렉터리 트리

```
2027-01-01_project-idea/
├─ PROJECT_IDEA.md          # 원본 아이디어(두 프로젝트 제안문)
├─ GUIDE.md                 # 실행·검증 방법 종합 가이드
├─ AGENTS.md                # 에이전트 작업 규칙
├─ voice-ops-local/         # Python: 음성 운영 어시스턴트
│  ├─ __init__.py           # 패키지 표시용 빈 파일
│  ├─ config.py             # 경로·모델·도구 허용 목록 등 설정값
│  ├─ audio_and_stt.py      # Enter 키 구간 arecord 녹음 + faster-whisper STT(지연 로딩, 모의 입력 지원)
│  ├─ safe_tools.py         # 읽기 전용 도구 3종(gpu_status/disk_usage/memory_status) + 위험 명령 차단 검증
│  ├─ llm_router.py         # 로컬 OpenAI 호환 LLM 호출, 의도 분류, 코드 블록 제거·키워드 폴백
│  ├─ tts_and_log.py        # espeak-ng/espeak 또는 내장 WAV 알림음 + 마크다운 로그 누적
│  ├─ main.py               # 6단계 실행 파이프라인 및 CLI 엔트리
│  └─ test_voice_ops.py     # unittest 테스트(도구·라우터·로그 등)
└─ snap-dedup/              # Rust: 중복 제거 스냅샷 백업
   ├─ Cargo.toml            # 크레이트 메타데이터 및 의존성(blake3, zstd, clap 등)
   ├─ Cargo.lock            # 의존성 고정 파일
   └─ src/
      ├─ chunker.rs         # FastCDC 가변 길이 청킹 + BLAKE3 해시(단위 테스트 포함)
      ├─ storage.rs         # Zstd 청크 저장/기존 청크 재사용, 해제 시 해시 검증, JSON 매니페스트 입출력
      ├─ engine.rs          # backup/restore 오케스트레이션, 중복 제거율 계산, 전체 해시 검증(통합 테스트)
      └─ main.rs            # clap 기반 `backup` / `restore` CLI
```

### 데이터 흐름 요약

| 단계 | voice-ops-local | snap-dedup |
| --- | --- | --- |
| 입력 | 마이크 오디오 또는 `--text` 직접 입력 | 원본 디렉터리 경로 |
| 전처리 | STT로 텍스트화 | FastCDC 청킹 + BLAKE3 해시 |
| 처리 | 안전 도구 실행 → LLM 응답 생성 | 신규 청크만 Zstd 압축 저장 |
| 기록 | WAV 음성 파일 + 마크다운 로그 | 스냅샷 JSON 매니페스트 |
| 검증 | 도구 차단 규칙 검사 | 중복 제거율 출력 + 복원 해시 대조 |

### 실행 명령어

```bash
# 1) voice-ops-local 테스트
python3 -m unittest discover -s voice-ops-local -v

# 2) voice-ops-local 실제 실행(LLM 없이 도구 결과만 summarize)
python3 voice-ops-local/main.py --text "현재 GPU 상태 알려줘" --no-llm --output-dir voice-ops-local/output

# 3) snap-dedup 테스트
cd snap-dedup && cargo test

# 4) snap-dedup 백업 / 복원
cargo run -- backup <원본_폴더> <저장소_폴더> --snapshot-id snap-001
cargo run -- restore snap-001 <복원_폴더> --repo <저장소_폴더>
```

## 3. 빌드·테스트 통과 여부

| 항목 | 대상 | 결과 | 비고 |
| --- | --- | --- | --- |
| 문법 검사(`py_compile`) | `voice-ops-local` 전체 모듈 | **통과** | `llm_router.py`의 코드 블록 제거 함수에서 발생했던 문법 오류는 수정 후 통과 확인 |
| 단위/통합 테스트(`unittest`) | `test_voice_ops.py` | **통과 11/11** | 데이터클래스 검증을 직접 검증하도록 단순화해 재작성한 버전 기준 |
| Rust 컴파일 + 테스트(`cargo test`) | `snap-dedup` | **통과 5/5, 경고 0건** | 청킹 단위 테스트와 백업·복원 통합 테스트 포함 |
| CLI 스모크 테스트 | `voice-ops-local/main.py` | **통과** | 실제 `nvidia-smi`(RTX 4090) 호출, WAV 38KB 및 마크다운 로그 생성 확인 |
| CLI 스모크 테스트 | `snap-dedup` 2차 백업 | **통과** | 파일 일부 수정 후 재백업, **중복 제거율 75.00%**, 복원 후 전 파일 해시 일치 |
| 한자·일본어 문자 스캔 | 코드/설정/가이드 | **통과** | 정규식 스캔으로 초기 31줄을 한국어로 수정, 최종 재스캔 결과 코드·설정 0건, `GUIDE.md` 0건 |
| 릴리스 빌드(`cargo build --release`) | `snap-dedup` | **미실행** | 검증은 debug 프로필 테스트까지만 수행 |
| 실 마이크 녹음 / faster-whisper 모델 로드 | `audio_and_stt.py` | **미실행** | 샌드박스에 오디오 입력 경로와 모델 가중치가 없어 모의 입력 경로로만 확인 |
| 외부 TTS 합성(`espeak-ng`) | `tts_and_log.py` | **미실행(부분)** | 미설치 시 내장 WAV 알림음으로 대체되는 경로는 확인, 실제 음성 합성은 미검증 |
| 로컬 LLM API 연동 | `llm_router.py` | **미실행** | 서버 미연동 상태, 키워드 폴백 응답으로만 검증 |
| Git 커밋 | 전체 워크스페이스 | **미실행** | `git status --short`가 `?? ./`로 모든 파일이 미추적 상태, 추적 diff 없음 |

## 4. 다음 마일스톤 및 확인 필요 사항

### 다음 마일스톤 제안

1. **voice-ops-local 실음성 루프 연결** — Rust 보조 데몬으로 마이크 스트림 캡처 + VAD(무음 구간 절단)를 분리해 지연 편차를 줄이고, `faster-whisper` 실모델 상주 시 End-to-End 응답 시간을 측정·기록합니다. 동시에 위험 작업(파일 변경, 서비스 재시작)에 "음성 2단계 확인" 규칙을 추가합니다.
2. **snap-dedup 병렬화 + 보존 정책/GC** — rayon 기반 병렬 디렉터리 워커와 `.gitignore` 제외 규칙을 붙여 처리량을 끌어올리고, 미참조 청크 회수(GC)와 보존 정책(일별/주별retain 개수)을 구현합니다. 이와 연계하여 Python 리포트 에이전트로 중복 제거율·용량 추이를 요약합니다.
3. **복원 리허설 자동화와 신뢰성 강화** — 임시 경로에 복원 후 체크섬을 대조하고 정리하는 리허설 명령, 선택적 AEAD 암호화 계층, 무결성 검증(샘플/전체) CLI를 추가합니다.

### 사람이 직접 결정·확인해야 할 항목

- **로컬 LLM API 정보**: OpenAI 호환 엔드포인트 base URL, 모델명, 접근 토큰(필요 시) 지정 방법. 현재는 미연동 상태에서 키워드 폴백으로 동작합니다.
- **시스템 패키지 설치 여부**: `arecord`(알사/PipeWire), `espeak-ng` 또는 선정할 경량 TTS, `faster-whisper` 및 STT 모델 가중치 다운로드 경로.
- **추가 크레이트/패키지 승인**: `snap-dedup`의 rayon·blake3·zstd·clap 버전 고정 정책, Python 측 의존성(선택 입력) 설치 허용 범위.
- **오류·개선 수정 확인**: `storage.rs`의 중복 블록 정리 및 `Cursor` 수정, `main.py` 호출 인자 연결 수정 부분이 의도한 동작과 일치하는지 리뷰 필요.
- **Git 관리 시작 시점**: 현재 전체가 미추적 상태이므로 초기 커밋 시점, `.gitignore`(저장소 폴더·모델 가중치·출력 WAV 제외 여부) 정책 결정 필요.
- **백업 대상 경로 선정**: 실제 백업할 워크트리/데이터셋/체크포인트 경로와 저장소 위치, 용량 한도 확인.