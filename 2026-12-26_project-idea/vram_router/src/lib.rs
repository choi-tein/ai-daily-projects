//! vram-router 라이브러리 모듈 공개 진입점.
//!
//! 실행 파일(`main.rs`)과 통합 테스트(`tests/`)가 같은 코드를 재사용할 수 있도록
//! 핵심 모듈들을 한곳에서 내보냅니다.

pub mod config;
pub mod logging;
pub mod metrics;
pub mod priority;
pub mod proxy;
