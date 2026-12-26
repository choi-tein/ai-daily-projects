//! vram-router 실행 진입점.
//!
//! 전체 실행 흐름:
//! 1. 환경변수에서 설정(포트, 백엔드 주소, 최대 동시 요청 수, 타임아웃) 읽기
//! 2. HTTP 클라이언트와 우선순위 스케줄러 생성
//! 3. Axum 라우터 구성 및 TCP 리스너 바인딩
//! 4. 종료 신호가 올 때까지 프록시 서버 실행

use std::time::Duration;

use tokio::net::TcpListener;
use vram_router::config::load_config_from_env;
use vram_router::priority::PriorityScheduler;
use vram_router::proxy::{build_router, AppState};

#[tokio::main]
async fn main() {
    // 1. 설정 불러오기
    let config = match load_config_from_env() {
        Ok(loaded_config) => loaded_config,
        Err(error_message) => {
            eprintln!("설정 오류: {}", error_message);
            std::process::exit(1);
        }
    };

    // 2. 백엔드 중계용 HTTP 클라이언트 생성
    let http_client = reqwest::Client::builder()
        .timeout(Duration::from_secs(config.request_timeout_secs))
        .build()
        .expect("HTTP 클라이언트를 생성하지 못했습니다.");

    // 3. 동시 실행 제한 및 우선순위 대기열 스케줄러 생성
    let scheduler = PriorityScheduler::new(config.max_concurrent);

    let listen_addr = config.listen_addr.clone();
    let backend_url = config.backend_url.clone();
    let max_concurrent = config.max_concurrent;

    let app_state = AppState::new(config, http_client, scheduler);
    let router = build_router(app_state);

    // 4. 지정한 주소에 서버 바인딩 후 실행
    let listener = TcpListener::bind(&listen_addr)
        .await
        .unwrap_or_else(|error| {
            eprintln!("주소 '{}'에 서버를 열지 못했습니다: {}", listen_addr, error);
            std::process::exit(1);
        });

    eprintln!(
        "vram-router 시작: 수신={} -> 백엔드={} (최대 동시 요청={})",
        listen_addr, backend_url, max_concurrent
    );

    if let Err(error) = axum::serve(listener, router).await {
        eprintln!("프록시 서버 실행 중 오류가 발생했습니다: {}", error);
        std::process::exit(1);
    }
}
