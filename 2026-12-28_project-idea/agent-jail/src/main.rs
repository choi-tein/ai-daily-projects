mod config;
mod policy;
mod sandbox;
mod snapshot;

use std::process;

// 전체적인 진행 순서
//   1. 명령줄 인자를 해석해서 감옥 설정을 만든다.
//   2. 명령을 실행하기 전에 작업 디렉터리의 스냅샷을 찍어 둔다.
//   3. 샌드박스 안에서 명령을 실행한다.
//   4. 명령을 실행한 뒤에 다시 스냅샷을 찍는다.
//   5. 두 스냅샷을 비교해서 달라진 파일과 읽기 전용 위반을 찾고 결과를 JSON 으로 남긴다.
fn main() {
    // 운영체제가 넘겨준 원본 인자를 그대로 문자열로 모아 둔다.
    let raw_args: Vec<String> = std::env::args_os()
        .map(|item| item.to_string_lossy().into_owned())
        .skip(1)
        .collect();

    // 도움말 요청은 언제나 가장 먼저 처리하고 정상 종료한다.
    if raw_args.iter().any(|item| item == "--help" || item == "-h") {
        print!("{}", config::format_usage());
        process::exit(0);
    }

    // 인자 해석에 실패하면 원인 설명과 사용법을_stderr 에 남기고 종료한다.
    let jail_config = match config::parse_cli_args(&raw_args) {
        Ok(parsed) => parsed,
        Err(message) => {
            eprintln!("인자를 해석할 수 없습니다: {}", message);
            eprintln!();
            eprint!("{}", config::format_usage());
            process::exit(2);
        }
    };

    // 선택적 정책 파일(AGENT_JAIL_POLICY 환경변수)이 지정된 경우 명령 허용 여부를 먼저 검사한다.
    if let Ok(policy_path) = std::env::var("AGENT_JAIL_POLICY") {
        let trimmed = policy_path.trim();
        if !trimmed.is_empty() {
            let loaded_policy = match policy::JailPolicy::load_from_file(std::path::Path::new(trimmed)) {
                Ok(parsed) => parsed,
                Err(message) => {
                    eprintln!("정책 오류: {message}");
                    process::exit(2);
                }
            };
            if let Err(message) = loaded_policy.check_command(&jail_config.command) {
                eprintln!("정책 차단: {message}");
                process::exit(126);
            }
        }
    }

    // 감시 대상 루트는 설정에 들어 있는 작업 디렉터리다.
    let root_dir = jail_config.working_dir.clone();

    // 실행 전 스냅샷.
    let before =
        match snapshot::take_directory_snapshot(&root_dir, config::DEFAULT_MAX_SNAPSHOT_DEPTH) {
            Ok(captured) => captured,
            Err(message) => {
                eprintln!("실행 전 디렉터리 스냅샷을 만들 수 없습니다: {}", message);
                process::exit(1);
            }
        };

    // 샌드박스 안에서 실제 명령 실행.
    let execution = match sandbox::run_in_sandbox(&jail_config) {
        Ok(ran) => ran,
        Err(message) => {
            eprintln!("샌드박스에서 명령을 실행할 수 없습니다: {}", message);
            process::exit(1);
        }
    };

    // 실행 후 스냅샷.
    let after =
        match snapshot::take_directory_snapshot(&root_dir, config::DEFAULT_MAX_SNAPSHOT_DEPTH) {
            Ok(captured) => captured,
            Err(message) => {
                eprintln!("실행 후 디렉터리 스냅샷을 만들 수 없습니다: {}", message);
                process::exit(1);
            }
        };

    // 변경 전후 차이 계산과 읽기 전용 위반 판정.
    let diff = snapshot::compute_directory_diff(&before, &after);
    let violations = snapshot::find_ro_violations(&diff, &root_dir, &jail_config.read_only_paths);

    // 읽기 전용 규칙을 어긴 항목이 있으면 먼저 짧은 경고를 남긴다.
    if !violations.is_empty() {
        let preview: Vec<&str> = violations.iter().take(5).map(|item| item.as_str()).collect();
        eprintln!(
            "경고: 읽기 전용 규칙 위반 {}건을 찾았습니다: {}",
            violations.len(),
            preview.join(", ")
        );
    }

    // 결과를 보기 좋은 JSON 으로 만들어 표준 출력으로 내보낸다.
    // 자식의 종료 코드는 JSON 안의 exit_code 로 확인할 수 있으므로
    // 보고서가 정상적으로 만들어졌다는 의미로 항상 0 으로 종료한다.
    let report = build_report(&jail_config, &execution, &diff, &violations);
    println!("{}", report);
    process::exit(0);
}

// 결과 보고서를 손으로 조립해서 예쁜 JSON 문자열을 만든다.
fn build_report(
    jail_config: &config::JailConfig,
    execution: &sandbox::ExecutionResult,
    diff: &snapshot::DirectoryDiff,
    violations: &[String],
) -> String {
    let mut report = String::new();
    report.push_str("{\n");

    report.push_str("  \"command\": ");
    push_string_array(&mut report, &jail_config.command, 2);
    report.push_str(",\n");

    push_string_field(&mut report, "working_dir", &path_to_string(&jail_config.working_dir), 2);
    report.push_str(",\n");

    push_number_field(&mut report, "exit_code", execution.exit_code, 2);
    report.push_str(",\n");

    push_boolean_field(&mut report, "is_timed_out", execution.is_timed_out, 2);
    report.push_str(",\n");

    push_number_field(&mut report, "elapsed_ms", execution.elapsed_ms, 2);
    report.push_str(",\n");

    push_number_field(&mut report, "max_rss_kb", execution.max_rss_kb, 2);
    report.push_str(",\n");

    push_number_field(
        &mut report,
        "memory_limit_bytes",
        jail_config.memory_limit_bytes,
        2,
    );
    report.push_str(",\n");

    push_number_field(&mut report, "timeout_ms", jail_config.timeout_ms, 2);
    report.push_str(",\n");

    push_boolean_field(
        &mut report,
        "is_network_blocked_requested",
        jail_config.is_network_blocked,
        2,
    );
    report.push_str(",\n");

    push_boolean_field(
        &mut report,
        "is_network_isolated",
        execution.is_network_isolated,
        2,
    );
    report.push_str(",\n");

    push_string_field(&mut report, "network_isolation_note", &execution.network_isolation_note, 2);
    report.push_str(",\n");

    report.push_str("  \"changed_files\": {\n");
    report.push_str("    \"created\": ");
    push_string_array(&mut report, &diff.created, 4);
    report.push_str(",\n");
    report.push_str("    \"modified\": ");
    push_string_array(&mut report, &diff.modified, 4);
    report.push_str(",\n");
    report.push_str("    \"deleted\": ");
    push_string_array(&mut report, &diff.deleted, 4);
    report.push_str(&format!(",\n    \"is_truncated\": {}\n", diff.is_truncated));
    report.push_str("  },\n");

    report.push_str("  \"ro_violations\": ");
    push_string_array(&mut report, violations, 2);
    report.push_str(",\n");

    push_string_field(&mut report, "stdout", &execution.stdout, 2);
    report.push_str(",\n");

    push_string_field(&mut report, "stderr", &execution.stderr, 2);

    report.push_str("\n}");
    report
}

// 문자열 하나를 따옴표로 감싼 JSON 값으로 만들어 붙인다.
fn push_string_field(out: &mut String, key: &str, value: &str, indent: usize) {
    out.push_str(&indent_prefix(indent));
    out.push_str(&quote_json(key));
    out.push_str(": ");
    out.push_str(&quote_json(value));
}

// 숫자 값을 들여쓰기에 맞춰 붙인다.
fn push_number_field<T: std::fmt::Display>(out: &mut String, key: &str, value: T, indent: usize) {
    out.push_str(&indent_prefix(indent));
    out.push_str(&quote_json(key));
    out.push_str(": ");
    out.push_str(&value.to_string());
}

// 참 거짓 값을 들여쓰기에 맞춰 붙인다.
fn push_boolean_field(out: &mut String, key: &str, value: bool, indent: usize) {
    out.push_str(&indent_prefix(indent));
    out.push_str(&quote_json(key));
    out.push_str(": ");
    out.push_str(if value { "true" } else { "false" });
}

// 문자열 배열을 여러 줄 형태로 정리해서 붙인다.
fn push_string_array(out: &mut String, items: &[String], indent: usize) {
    if items.is_empty() {
        out.push_str("[]");
        return;
    }

    out.push_str("[\n");
    for (index, item) in items.iter().enumerate() {
        out.push_str(&indent_prefix(indent + 2));
        out.push_str(&quote_json(item));
        if index + 1 < items.len() {
            out.push(',');
        }
        out.push('\n');
    }
    out.push_str(&indent_prefix(indent));
    out.push(']');
}

// 경로 값을 문자열로 바꿔서 돌려준다.
fn path_to_string(path: &std::path::Path) -> String {
    path.to_string_lossy().into_owned()
}

// 들여쓰기 공백을 만들어 돌려준다.
fn indent_prefix(indent: usize) -> String {
    " ".repeat(indent)
}

// 따옴표로 감싸고 필요한 부분만 escapue 시켜준다.
fn quote_json(value: &str) -> String {
    let mut quoted = String::with_capacity(value.len() + 2);
    quoted.push('"');
    quoted.push_str(&escape_json_string(value));
    quoted.push('"');
    quoted
}

// JSON 문자열 안에 넣을 때 반드시 이스케이프해야 하는 글자만 처리한다.
fn escape_json_string(input: &str) -> String {
    let mut escaped = String::with_capacity(input.len());
    for symbol in input.chars() {
        match symbol {
            '\\' => escaped.push_str("\\\\"),
            '"' => escaped.push_str("\\\""),
            '\n' => escaped.push_str("\\n"),
            '\r' => escaped.push_str("\\r"),
            '\t' => escaped.push_str("\\t"),
            other if (other as u32) < 0x20 => {
                escaped.push_str(&format!("\\u{:04x}", other as u32));
            }
            other => escaped.push(other),
        }
    }
    escaped
}

// 전체적인 진행 순서
//   1. 명령줄 인자를 해석해서 감옥 설정을 만든다.
//   2. 명령을 실행하기 전에 작업 디렉터리의 스냅샷을 찍어 둔다.
//   3. 샌드박스 안에서 명령을 실행한다.
//   4. 명령을 실행한 뒤에 다시 스냅샷을 찍는다.
//   5. 두 스냅샷을 비교해서 달라진 파일과 읽기 전용 위반을 찾고 결과를 JSON 으로 남긴다.

    // 변전 전후의 차이를 계산하고 읽기 전용 위반을 판정한다.
