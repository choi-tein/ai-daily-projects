//! syswatch-agent 라이브러리 진입점.
//!
//! 1차 마일스톤에서는 외부 크레이트 없이 표준 라이브러리(`std`)만으로
//! 지표 수집(`collector`), 설정 파싱(`config`), 링 버퍼·이상 탐지·JSON 덤프(`monitor`)를 제공합니다.

pub mod collector;
pub mod config;
pub mod monitor;
