//! `syswatch_agent`의 실행 설정을 다루는 모듈입니다.
//!
//! 이 모듈은 두 가지 일만 합니다.
//! 1. 기본값을 담은 [`MonitorConfig`]를 정의한다.
//! 2. 명령행 인자를 검증해서 [`ParseOutcome`]로 바꿔준다.
//!
//! 외부 크레이트 없이 표준 라이브러리(`std`)만 사용하며,
//! 잘못된 입력은 반드시 한국어 오류 메시지로 돌려주도록 설계했습니다.
//!
//! 대표 출력물:
//! - [`format_usage`]: `-h`/`--help` 때 화면에 보여줄 사용법 문구
//! - [`parse_args`]: 인자 목록을 해석한 결과를 [`Result`]로 반환

use std::path::PathBuf;

/// 기본 샘플링 주기(초). 1초마다 시스템 상태를 한 번 기록한다.
pub const DEFAULT_SAMPLE_INTERVAL_SECS: u64 = 1;
/// 기본 링버퍼 크기. 1초 간격이면 300개의 표본 = 5분치 데이터.
pub const DEFAULT_BUFFER_CAPACITY: usize = 300;
/// CPU 사용량 경고 기준(퍼센트).
pub const DEFAULT_CPU_THRESHOLD_PERCENT: f64 = 85.0;
/// 비디오 메모리(VRAM) 사용량 경고 기준(퍼센트).
pub const DEFAULT_VRAM_THRESHOLD_PERCENT: f64 = 90.0;
/// 임계값을 이 시간(초) 이상 계속 유지해야 경고로 간주한다.
pub const DEFAULT_SUSTAINED_SECS: u64 = 10;
/// 경고 후 다시 경고할 때까지 기다리는 시간(초). 0이면 대기 없이 즉시 재경고.
pub const DEFAULT_COOLDOWN_SECS: u64 = 30;
/// 덤프 파일을 저장할 기본 폴더 이름.
pub const DEFAULT_OUTPUT_DIR: &str = "syswatch_dumps";

/// 에이전트 전체 동작을 결정하는 설정 값 한 묶음.
///
/// [`Default`] 구현으로 언제든 안전한 기본값을 만들 수 있고,
/// 명령행 인자로 일부 필드를 덮어쓸 수 있다.
#[derive(Debug, Clone)]
pub struct MonitorConfig {
    /// 상태를 측정하는 주기(초). 0보다 커야 한다.
    pub sample_interval_secs: u64,
    /// 표본을 보관하는 링버퍼의 최대 개수. 0보다 커야 한다.
    pub buffer_capacity: usize,
    /// CPU 사용량 경고 기준 퍼센트(0.0 ~ 100.0).
    pub cpu_threshold_percent: f64,
    /// VRAM 사용량 경고 기준 퍼센트(0.0 ~ 100.0).
    pub vram_threshold_percent: f64,
    /// 임계값을 얼마나 오래 유지해야 경고할지(초). 0보다 커야 한다.
    pub sustained_secs: u64,
    /// 경고 후 재경고까지 기다리는 시간(초). 0도 허용한다.
    pub cooldown_secs: u64,
    /// 덤프 파일을 저장할 디렉터리 경로.
    pub output_dir: PathBuf,
    /// `Some(n)`이면 n번 샘플링 후 종료, `None`이면 무한 실행(기본값).
    pub max_iterations: Option<u64>,
}

/// [`MonitorConfig`]의 기본값을 상수로부터 채워 만든다.
///
/// 입력: 없음
/// 출력: 문서에 명시된 기본값을 모두 가진 [`MonitorConfig`]
impl Default for MonitorConfig {
    fn default() -> Self {
        Self {
            // 값들이 서로 맞물려 있으므로(버퍼 크기 = 저장 기간 / 주기) 상수로 한곳에서 관리한다.
            sample_interval_secs: DEFAULT_SAMPLE_INTERVAL_SECS,
            buffer_capacity: DEFAULT_BUFFER_CAPACITY,
            cpu_threshold_percent: DEFAULT_CPU_THRESHOLD_PERCENT,
            vram_threshold_percent: DEFAULT_VRAM_THRESHOLD_PERCENT,
            sustained_secs: DEFAULT_SUSTAINED_SECS,
            cooldown_secs: DEFAULT_COOLDOWN_SECS,
            output_dir: PathBuf::from(DEFAULT_OUTPUT_DIR),
            // 기본은 Ctrl+C 누를 때까지 계속 감시하는 것이 자연스럽다.
            max_iterations: None,
        }
    }
}

/// 인자 해석의 두 가지 가능한 결과.
///
/// `-h`/`--help`는 설정이 아니라 안내 화면을 요청한 것이므로
/// [`ParseOutcome::ShowHelp`]로 분리해 호출부가 쉽게 구분하게 한다.
#[derive(Debug, Clone)]
pub enum ParseOutcome {
    /// 모든 검증을 통과한 실행 설정.
    Run(MonitorConfig),
    /// 사용법을 화면에 보여주고 종료해야 함을 뜻하는 문구.
    ShowHelp(String),
}

/// `-h`/`--help`로 출력할 사용법 문구를 만든다.
///
/// 입력: 없음
/// 출력: 모든 플래그와 기본값, 값 조건을 한국어로 설명한 문자열
pub fn format_usage() -> String {
    // 기본값을 상수에서 직접 뽑아오므로, 상수를 바꾸면 안내 문구도 자동으로 따라간다.
    let mut text = String::new();
    text.push_str("syswatch-agent - 시스템 자원을 주기적으로 측정하고 경고하는 감시 에이전트\n");
    text.push_str("\n사용법:\n");
    text.push_str("  syswatch-agent [옵션]...\n");
    text.push_str("\n옵션 (값이 없는 플래그는 목록의 마지막에 있습니다):\n");
    text.push_str(&format!(
        "  --interval-secs <초>\n      상태를 측정하는 주기. 0보다 커야 합니다. (기본값: {DEFAULT_SAMPLE_INTERVAL_SECS})\n"
    ));
    text.push_str(&format!(
        "  --buffer-capacity <개수>\n      표본을 보관할 링버퍼 크기. 0보다 커야 합니다. (기본값: {DEFAULT_BUFFER_CAPACITY})\n"
    ));
    text.push_str(&format!(
        "  --cpu-threshold <퍼센트>\n      CPU 사용량 경고 기준. 0.0 이상 100.0 이하의 유한한 숫자. (기본값: {DEFAULT_CPU_THRESHOLD_PERCENT})\n"
    ));
    text.push_str(&format!(
        "  --vram-threshold <퍼센트>\n      VRAM 사용량 경고 기준. 0.0 이상 100.0 이하의 유한한 숫자. (기본값: {DEFAULT_VRAM_THRESHOLD_PERCENT})\n"
    ));
    text.push_str(&format!(
        "  --sustained-secs <초>\n      임계값을 이 시간 이상 유지해야 경고합니다. 0보다 커야 합니다. (기본값: {DEFAULT_SUSTAINED_SECS})\n"
    ));
    text.push_str(&format!(
        "  --cooldown-secs <초>\n      경고 후 재경고까지 기다리는 시간. 0도 허용합니다. (기본값: {DEFAULT_COOLDOWN_SECS})\n"
    ));
    text.push_str(&format!(
        "  --output-dir <경로>\n      덤프 파일을 저장할 디렉터리. 빈 문자열은 허용하지 않습니다. (기본값: {DEFAULT_OUTPUT_DIR})\n"
    ));
    text.push_str(&format!(
        "  --max-iterations <횟수>\n      이 횟수만큼 샘플링한 뒤 종료합니다. 0보다 커야 합니다. (기본값: 지정하지 않으면 무한 실행)\n"
    ));
    text.push_str("  -h, --help\n      이 안내문을 보여주고 종료합니다.\n");
    text.push_str("\n예시:\n");
    text.push_str("  syswatch-agent --interval-secs 2 --cpu-threshold 90 --max-iterations 60\n");
    text
}

/// 명령행 인자를 해석한다.
///
/// 입력:
/// - `args`: 인자 목록. 0번 항목은 실행 파일 경로이므로 **무조건 건너뛴다.**
///
/// 출력:
/// - `Ok(ParseOutcome::Run(config))`: 모든 값이 유효한 [`MonitorConfig`]
/// - `Ok(ParseOutcome::ShowHelp(문구))`: `-h`/`--help`가 주어짐
/// - `Err(한국어 메시지)`: 알 수 없는 플래그, 값 누락, 값 형식 오류
pub fn parse_args<I, S>(args: I) -> Result<ParseOutcome, String>
where
    I: IntoIterator<Item = S>,
    S: Into<String>,
{
    // 먼저 Vec으로 모아야 "다음 인자가 있는지"를 안전하게 확인할 수 있다.
    let collected: Vec<String> = args.into_iter().map(Into::into).collect();
    let mut config = MonitorConfig::default();
    // 0번 항목(프로그램 이름)은 설정과 무관하므로 1부터 시작한다.
    let mut index: usize = 1;

    while index < collected.len() {
        let flag: &str = &collected[index];
        match flag {
            "--help" | "-h" => return Ok(ParseOutcome::ShowHelp(format_usage())),
            "--interval-secs" => {
                let raw = take_flag_value(&collected, &mut index, flag)?;
                config.sample_interval_secs = parse_positive_u64(flag, &raw)?;
            }
            "--buffer-capacity" => {
                let raw = take_flag_value(&collected, &mut index, flag)?;
                config.buffer_capacity = parse_positive_usize(flag, &raw)?;
            }
            "--cpu-threshold" => {
                let raw = take_flag_value(&collected, &mut index, flag)?;
                config.cpu_threshold_percent = parse_percent(flag, &raw)?;
            }
            "--vram-threshold" => {
                let raw = take_flag_value(&collected, &mut index, flag)?;
                config.vram_threshold_percent = parse_percent(flag, &raw)?;
            }
            "--sustained-secs" => {
                let raw = take_flag_value(&collected, &mut index, flag)?;
                config.sustained_secs = parse_positive_u64(flag, &raw)?;
            }
            "--cooldown-secs" => {
                // 대기 시간은 0이면 "대기 없이 즉시 재경고"라는 뜻이므로 0을 허용한다.
                let raw = take_flag_value(&collected, &mut index, flag)?;
                config.cooldown_secs = parse_non_negative_u64(flag, &raw)?;
            }
            "--output-dir" => {
                let raw = take_flag_value(&collected, &mut index, flag)?;
                config.output_dir = parse_output_dir(&raw)?;
            }
            "--max-iterations" => {
                let raw = take_flag_value(&collected, &mut index, flag)?;
                config.max_iterations = Some(parse_positive_u64(flag, &raw)?);
            }
            _ => {
                // 오타를 즉시 알려주는 편이 "조용히 기본값으로 실행"보다 훨씬 디버깅이 쉽다.
                return Err(format!(
                    "알 수 없는 플래그 `{flag}` 입니다. 플래그 이름이나 철자를 확인하세요.\n\
                     사용 가능한 플래그와 예시는 아래 안내문을 참고하세요.\n\n{}",
                    format_usage()
                ));
            }
        }
    }

    Ok(ParseOutcome::Run(config))
}

/// `flag` 뒤에 오는 값 하나를 인자 목록에서 꺼내고 인덱스를 두 칸 옮긴다.
///
/// 입력:
/// - `args`: 전체 인자 목록
/// - `index`: 현재 플래그가 있는 위치
/// - `flag`: 오류 메시지에 그대로 넣을 플래그 이름
///
/// 출력:
/// - `Ok(값)`: 값이 있었고 인덱스가 다음 플래그로 이동함
/// - `Err(메시지)`: 값이 отсутствовал(마지막 인자)인 경우
fn take_flag_value(args: &[String], index: &mut usize, flag: &str) -> Result<String, String> {
    match args.get(*index + 1) {
        Some(value) => {
            let taken = value.clone();
            // 플래그 1칸 + 값 1칸을 함께 넘겨야 다음 루프가 어긋나지 않는다.
            *index += 2;
            Ok(taken)
        }
        None => Err(format!(
            "`{flag}` 플래그에 값이 없습니다. 값까지 같이 써주세요. 예: `{flag} 5`"
        )),
    }
}

/// 0보다 큰 `u64` 값을 parsing 한다.
///
/// 입력: 플래그 이름과 문자열 값
/// 출력: `Ok(1 이상의 값)` 또는 원인과 해결 방법을 알려주는 `Err`
fn parse_positive_u64(flag: &str, raw: &str) -> Result<u64, String> {
    match raw.parse::<u64>() {
        Ok(value) => {
            if value > 0 {
                Ok(value)
            } else {
                // "정수가 아니다"와 "0이다"는 고치는 방법이 다르므로 메시지를 나눈다.
                Err(format!(
                    "`{flag}` 값은 0보다 커야 합니다. 입력값: {raw} (예: `{flag} 5`)"
                ))
            }
        }
        Err(_) => Err(format!(
            "`{flag}` 값은 0보다 큰 정수여야 합니다. 입력값: {raw} (예: `{flag} 5`)"
        )),
    }
}

/// 0 이상의 `u64` 값을 parsing 한다(대기 시간처럼 0이 의미 있는 값용).
///
/// 입력: 플래그 이름과 문자열 값
/// 출력: `Ok(0 이상의 값)` 또는 `Err`
fn parse_non_negative_u64(flag: &str, raw: &str) -> Result<u64, String> {
    raw.parse::<u64>().map_err(|_| {
        format!(
            "`{flag}` 값은 0 이상의 정수여야 합니다. 입력값: {raw} (예: `{flag} 30`)"
        )
    })
}

/// 0보다 큰 `usize` 값을 parsing 한다.
///
/// 입력: 플래그 이름과 문자열 값
/// 출력: `Ok(1 이상의 값)` 또는 `Err`
fn parse_positive_usize(flag: &str, raw: &str) -> Result<usize, String> {
    // usize는 32비트 플랫폼에서 32비트와 크기가 다르므로 파싱 실패도 "형식 오류"로 묶는다.
    match raw.parse::<usize>() {
        Ok(value) => {
            if value > 0 {
                Ok(value)
            } else {
                Err(format!(
                    "`{flag}` 값은 0보다 커야 합니다. 입력값: {raw} (예: `{flag} 300`)"
                ))
            }
        }
        Err(_) => Err(format!(
            "`{flag}` 값은 0보다 큰 정수여야 합니다. 입력값: {raw} (예: `{flag} 300`)"
        )),
    }
}

/// 0.0 ~ 100.0 범위의 유한한 퍼센트 값을 parsing 한다.
///
/// 입력: 플래그 이름과 문자열 값
/// 출력: `Ok(퍼센트 값)` 또는 `Err`
fn parse_percent(flag: &str, raw: &str) -> Result<f64, String> {
    let value: f64 = raw.parse().map_err(|_| {
        format!(
            "`{flag}` 값은 숫자여야 합니다. 입력값: {raw} (예: `{flag} 85.5`)"
        )
    })?;
    // NaN, 양/음 무한대는 비교가 전부 뒤집히므로 경고 로직이 이상하게 동작한다.
    if !value.is_finite() {
        return Err(format!(
            "`{flag}` 값은 유한한 숫자여야 합니다. 입력값: {raw} (예: `{flag} 85.0`)"
        ));
    }
    if !(0.0..=100.0).contains(&value) {
        return Err(format!(
            "`{flag}` 값은 0.0 이상 100.0 이하여야 합니다. 입력값: {raw} (예: `{flag} 90.0`)"
        ));
    }
    Ok(value)
}

/// 덤프 저장 경로를 [`PathBuf`]로 변환한다.
///
/// 입력: 사용자 입력으로 받은 문자열
/// 출력: `Ok(PathBuf)` 또는 빈 경로에 대한 `Err`
fn parse_output_dir(raw: &str) -> Result<PathBuf, String> {
    // 공백만 입력된 경우도 "빈 경로"로 간주해야 저장 시점까지 문제를 미루지 않는다.
    if raw.trim().is_empty() {
        return Err(
            "`--output-dir` 값은 비어 있을 수 없습니다. 폴더 이름을 입력하세요. 예: `--output-dir syswatch_dumps`"
                .to_string(),
        );
    }
    Ok(PathBuf::from(raw))
}