use axum::http::HeaderMap;
use serde::Serialize;
use std::collections::VecDeque;
use std::sync::{Arc, Mutex};
use tokio::sync::oneshot;

/// 클라이언트가 요청의 우선순위를 전달할 때 사용하는 HTTP 헤더 이름.
///
/// 왜 이 상수로 관리할까요?
/// 헤더 문자열을 코드 곳곳에 직접 쓰면 오타로 인한 버그가 발생하기 쉬우므로,
/// 헤더 이름을 한 곳에서만 정의해 모든 Places가 같은 값을 쓰도록 보장합니다.
/// (axum의 `HeaderMap::get`은 헤더 이름 비교를 이미 대소문자 무시로 수행합니다.)
pub const PRIORITY_HEADER_NAME: &str = "x-priority";

/// 요청의 우선순위.
///
/// VRAM이 부족한 상황에서는 모든 요청을 동시에 처리할 수 없으므로,
/// "긴급한 요청(High)"이 "일반 요청(Low)"보다 먼저 실행되도록 구분합니다.
/// `Serialize`를 붙인 이유는 스케줄러 상태를 JSON으로 노출할 때
/// 문자열로 깔끔하게 직렬화하기 위해서입니다.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum RequestPriority {
    /// 높은 우선순위: 먼저 처리해야 하는 요청 (예: 대화형 응답).
    High,
    /// 낮은 우선순위: 조금 늦어도 되는 요청 (예: 배치 작업).
    Low,
}

impl RequestPriority {
    /// 이 ưu선순위를 "high"/"low" 문자열로 변환합니다.
    ///
    /// 왜 이런 메서드가 필요할까요?
    /// JSON 직렬화 결과(`rename_all = "lowercase"`)와 사람이 읽는 문자열을
    /// 한 곳에서 관리해 두 포맷이 어긋나는 것을 막기 위함입니다.
    pub fn as_str(&self) -> &'static str {
        match self {
            RequestPriority::High => "high",
            RequestPriority::Low => "low",
        }
    }
}

/// HTTP 헤더에서 요청 우선순위를 추출합니다.
///
/// 동작 규칙:
/// - 헤더 값의 앞뒤 공백은 무시합니다 (예: `" high "` 도 유효).
/// - 값이 `"high"`(대소문자 무시)이면 `High`, 그 외에는 `Low`로 간주합니다.
///
/// 왜 "그 외에는 모두 Low"일까요?
/// 헤더가 없거나 잘못된 값을 보내는 클라이언트가 있어도 시스템이 절대 실패하지
/// 않고, 가장 안전한 기본값(낮은 우선순위)으로 동작하도록 하기 위함입니다.
pub fn parse_priority_from_headers(headers: &HeaderMap) -> RequestPriority {
    // HeaderMap::get 은 헤더 이름 비교를 case-insensitive로 수행해줍니다.
    if let Some(value) = headers.get(PRIORITY_HEADER_NAME).and_then(|v| v.to_str().ok()) {
        // 클라이언트가 " high " 처럼 공백을 섞어 보내는 경우를 대비해 trim 합니다.
        if value.trim().eq_ignore_ascii_case("high") {
            return RequestPriority::High;
        }
    }

    // 헤더가 없거나 unrecognized 값이면 기본값은 Low.
    RequestPriority::Low
}

/// 스케줄러의 현재 상태를 outsiders(모니터링/대시보드)에 보여주기 위한 스냅샷.
///
/// 왜 `Mutex`를 직접 노출하지 않고 스냅샷 구조체를 쓸까요?
/// 락 가드를 외부로 넘기면 데드링크 위험이 생기고, 조회 시점의 상태가
/// 중간에 변할 수 있기 때문입니다. 원자적으로 복사한 값만 전달하는 것이 안전합니다.
#[derive(Debug, Clone, Serialize)]
pub struct SchedulerSnapshot {
    ///동시에 처리할 수 있는 최대 요청 수.
    pub max_concurrent: usize,
    /// 현재 실행 중인(permits를 점유한) 요청 수.
    pub active_requests: usize,
    /// high 큐에서 대기 중인 요청 수.
    pub queued_high: usize,
    /// low 큐에서 대기 중인 요청 수.
    pub queued_low: usize,
}

/// 스케줄러의 실제 내부 상태.
///
/// `Mutex`로 감싸여 있어 여러 tokio 태스크가 동시에 접근해도 안전합니다.
struct SchedulerState {
    /// 허용되는 동시 실행 수 (변하지 않는 값).
    max_concurrent: usize,
    /// 지금 당장 사용할 수 있는 슬롯 수.
    /// 0이면 새 요청은 반드시 큐에서 기다려야 합니다.
    available_permits: usize,
    /// High 우선순위 대기열. 선입선출(FIFO)로 처리합니다.
    /// 각 항목은 "permits가 생기면 알림"을 보내는 oneshot 채널의Sender.
    high_queue: VecDeque<oneshot::Sender<()>>,
    /// Low 우선순위 대기열.
    low_queue: VecDeque<oneshot::Sender<()>>,
}

/// 우선순위 기반 요청 스케줄러.
///
/// `Arc<Mutex<SchedulerState>>` 하나를 모든 clone과 permit이 공유하기 때문에,
/// clone하여 여러 곳(예: HTTP 핸들러, 백그라운드 워커)에서 전달해도
/// 항상 같은 대기열/permits 상태를 보게 됩니다.
#[derive(Clone)]
pub struct PriorityScheduler {
    inner: Arc<Mutex<SchedulerState>>,
}

impl PriorityScheduler {
    /// 새 스케줄러를 생성합니다.
    ///
    /// `max_concurrent.max(1)`을 사용하는 이유:
    /// 0이 들어오면 어떤 요청도 영원히 처리할 수 없어 시스템이 멈춰버립니다.
    /// 최소 1개는 보장해 "무조건 하나씩은 처리된다"를 유지합니다.
    pub fn new(max_concurrent: usize) -> Self {
        Self {
            inner: Arc::new(Mutex::new(SchedulerState {
                max_concurrent: max_concurrent.max(1),
                available_permits: max_concurrent.max(1),
                high_queue: VecDeque::new(),
                low_queue: VecDeque::new(),
            })),
        }
    }

    /// 현재 스케줄러 상태의 스냅샷을 반환합니다.
    ///
    /// `active_requests = max_concurrent - available_permits` 인 이유:
    /// permits는 "빈 슬롯 수"이므로, 전체 슬롯에서 빈 슬롯을 빼면
    /// 점유된(실행 중인) 요청 수가 됩니다.
    pub fn snapshot(&self) -> SchedulerSnapshot {
        // 락은 상태 복사 전에 반드시 해제합니다 (임계 구간을 shortest로 유지).
        let state = self.inner.lock().expect("스케줄러 뮤텍스가 손상되었습니다");
        SchedulerSnapshot {
            max_concurrent: state.max_concurrent,
            active_requests: state.max_concurrent - state.available_permits,
            queued_high: state.high_queue.len(),
            queued_low: state.low_queue.len(),
        }
    }

    /// 요청 실행 허락(permit)을 획득할 때까지 대기합니다.
    ///
    /// 설계 핵심:
    /// 1) 빈 슬롯이 있고 대기열이 비어 있으면 즉시 반환 (대기 없이 통과).
    /// 2) 그렇지 않으면 oneshot 채널을 만들어 큐에 자신을 등록하고,
    ///    **락을 반드시 해제한 뒤** await 합니다. (락 상태에서 await하면 데드링크 위험!)
    /// 3) 알림을 받으면 permit를 반환합니다.
    pub async fn acquire(&self, priority: RequestPriority) -> PriorityPermit {
        loop {
            // ---- 1단계: 락을 짧게 잡고 즉시 획득이 가능한지 확인 ----
            let permit = {
                let mut state = self.inner.lock().expect("스케줄러 뮤텍스가 손상되었습니다");

                // 대기열이 비어있을 때만 즉시 통과시키는 이유:
                // 만약 큐에 이미 기다리는 요청이 있는데 새로 온 요청이
                // "빈 슬롯이 있다"는 이유로 선점하면, 대기열의 요청이
                // 계속 기아(state, starvation)에 빠집니다.
                if state.available_permits > 0 && state.high_queue.is_empty() && state.low_queue.is_empty()
                {
                    state.available_permits -= 1;
                    Some(PriorityPermit {
                        inner: Arc::clone(&self.inner),
                    })
                } else {
                    None
                }
            };
            // 블록을 끝내며 MutexGuard가 자동 해제됩니다.
            if let Some(permit) = permit {
                return permit;
            }

            // ---- 2단계: 대기열에 등록 (락은 이 블록에서만 잡는다) ----
            let (tx, rx) = oneshot::channel::<()>();
            {
                let mut state = self.inner.lock().expect("스케줄러 뮤텍스가 손상되었습니다");
                match priority {
                    RequestPriority::High => state.high_queue.push_back(tx),
                    RequestPriority::Low => state.low_queue.push_back(tx),
                }
            }
            // 락을 해제한 뒤에 await 합니다. permit을 releasing하는 다른 태스크가
            // 락을 잡을 수 있어야 하기 때문입니다.

            // ---- 3단계: permit 알림을 기다림 ----
            match rx.await {
                Ok(()) => {
                    // permit을 넘겨받았으므로 이제 우리가 점유자입니다.
                    return PriorityPermit {
                        inner: Arc::clone(&self.inner),
                    };
                }
                Err(_) => {
                    // senders가 예상 없이 사라진 경우(경합 상황).
                    // 이 요청을 잃어버리지 않도록 loop의 처음부터
                    // 상태를 다시 확인하고 재시도합니다.
                    continue;
                }
            }
        }
    }
}

/// 요청 실행 허락. 이 값이 드롭되는 순간 permit이 스케줄러로 반납됩니다.
///
/// RAII 패턴: permit을 가진 태스크가 panic하거나 조기에 종료해도
/// Drop이 guaranteed로 실행되므로 permit이 영구히 사라(유실)지지 않습니다.
pub struct PriorityPermit {
    inner: Arc<Mutex<SchedulerState>>,
}

impl Drop for PriorityPermit {
    fn drop(&mut self) {
        let mut state = self.inner.lock().expect("스케줄러 뮤텍스가 손상되었습니다");

        // permit을 반납할 때, "누가 다음 순서인가"를 결정하는 루프.
        loop {
            // 1) High 큐부터 먼저 확인합니다.
            //    이것이 "strictly high-priority-before-low" 보장의 핵심입니다:
            //    반납된 슬롯은 항상 high 대기자가 먼저 가져갑니다.
            if let Some(sender) = state.high_queue.pop_front() {
                // send 성공 = 대기하던 태스크가 wake-up 되어 이제 permit의
                // 소유권으로 넘겨받았습니다. available_permits를 늘리면 안 됩니다!
                // (슬롯은 그대로 그에게 이관되었으므로)
                if sender.send(()).is_ok() {
                    return;
                }
                // send 실패 = 대기 태스크가 이미 취소됨.
                // 이 슬롯은 버려선 안 되므로 다음 대기자를 계속 확인합니다.
                continue;
            }

            // 2) High 큐가 없으면 Low 큐를 확인합니다.
            if let Some(sender) = state.low_queue.pop_front() {
                if sender.send(()).is_ok() {
                    return;
                }
                continue;
            }

            // 3) 대기자가 모두 없으면 슬롯을 직접 회수합니다.
            //    cap을 두는 이유: available_permits가 max_concurrent를
            //    절대 넘어서면 "동시 실행 제한" 불변식이 깨집니다.
            if state.available_permits < state.max_concurrent {
                state.available_permits += 1;
            }
            return;
        }
    }
}