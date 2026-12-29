//! HTML 본문 정규화 및 SHA-256 해시 계산 모듈입니다.
//! 광고·스크립트·스타일·과도한 공백 같은 노이즈를 제거해 실제 변경만 비교합니다.

use scraper::{Html, Node};
use sha2::{Digest, Sha256};

/// 본문 비교에서 완전히 제외할 HTML 태그 목록입니다.
const IGNORED_TAGS: &[&str] = &["script", "style", "noscript", "svg", "template"];

/// 문단이나 줄 경계로 취급할 블록 레벨 HTML 태그 목록입니다.
const BLOCK_TAGS: &[&str] = &[
    "p",
    "div",
    "section",
    "article",
    "main",
    "header",
    "footer",
    "nav",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "tr",
    "br",
    "pre",
    "blockquote",
];

/// HTML 원문에서 `<script>`, `<style>` 등의 노이즈와 불필요한 공백을 제거한 본문을 반환합니다.
pub fn extract_clean_text(raw_html: &str) -> String {
    let document = Html::parse_document(raw_html);
    let mut raw_output = String::new();

    // 가능하면 <body> 영역만 순회해 <head> 메타데이터 노이즈를 줄입니다.
    let body_selector = scraper::Selector::parse("body").expect("body 셀렉터는 항상 유효해야 합니다.");
    let start_node = document
        .select(&body_selector)
        .next()
        .map(|element| *element)
        .unwrap_or_else(|| *document.root_element());

    collect_visible_text(start_node, &mut raw_output);
    normalize_lines(&raw_output)
}

/// 정규화된 본문 문자열의 SHA-256 해시(소문자 16진수 64자)를 계산합니다.
pub fn compute_content_hash(clean_text: &str) -> String {
    let mut hasher = Sha256::new();
    hasher.update(clean_text.as_bytes());
    let digest = hasher.finalize();

    let mut hex_string = String::with_capacity(digest.len() * 2);
    for byte in digest {
        use std::fmt::Write;
        let _ = write!(&mut hex_string, "{byte:02x}");
    }
    hex_string
}

/// DOM 트리를 깊이 우선으로 순회하며 보이지 않는 태그를 건너뛰고 텍스트를 모읍니다.
fn collect_visible_text(node: ego_tree::NodeRef<'_, Node>, output: &mut String) {
    match node.value() {
        Node::Text(text_node) => {
            // HTML 소스 줄바꿈은 화면상 공백과 같으므로 단일 공백으로 바꿔 문단 안에서 이어 붙인다.
            let inline_text = text_node
                .text
                .split_whitespace()
                .collect::<Vec<&str>>()
                .join(" ");
            if !inline_text.is_empty() {
                if !output.is_empty() && !output.ends_with('\n') && !output.ends_with(' ') {
                    output.push(' ');
                }
                output.push_str(&inline_text);
            }
        }
        Node::Element(element) => {
            let tag_name = element.name();
            if IGNORED_TAGS.contains(&tag_name) {
                return;
            }

            let is_block_tag = BLOCK_TAGS.contains(&tag_name);
            if is_block_tag {
                output.push('\n');
            }

            for child in node.children() {
                collect_visible_text(child, output);
            }

            if is_block_tag {
                output.push('\n');
            }
        }
        _ => {
            // Document/Fragment 등 컨테이너 노드는 자식만 이어서 순회합니다.
            for child in node.children() {
                collect_visible_text(child, output);
            }
        }
    }
}

/// 각 줄의 연속 공백을 단일 공백으로 합치고 빈 줄을 제거합니다.
fn normalize_lines(raw_text: &str) -> String {
    let mut cleaned_lines: Vec<String> = Vec::new();

    for line in raw_text.lines() {
        let collapsed = line.split_whitespace().collect::<Vec<&str>>().join(" ");
        if !collapsed.is_empty() {
            cleaned_lines.push(collapsed);
        }
    }

    cleaned_lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::{compute_content_hash, extract_clean_text};

    #[test]
    fn removes_ignored_tags_completely() {
        let html = r#"
            <html>
              <head><title>Ignored Title</title><style>body { color: red; }</style></head>
              <body>
                <script>console.log("secret");</script>
                <noscript>enable js</noscript>
                <p>Hello world</p>
              </body>
            </html>
        "#;

        let cleaned = extract_clean_text(html);
        assert_eq!(cleaned, "Hello world");
    }

    #[test]
    fn collapses_whitespace_and_keeps_paragraphs_separate() {
        let html = r#"
            <body>
              <h1>  Title    Line  </h1>
              <p>First   paragraph
                 continues here.</p>
              <div>   </div>
              <p>Second paragraph</p>
            </body>
        "#;

        let cleaned = extract_clean_text(html);
        assert_eq!(
            cleaned,
            "Title Line\nFirst paragraph continues here.\nSecond paragraph"
        );
    }

    #[test]
    fn computes_deterministic_sha256_hash() {
        let hash_one = compute_content_hash("delta-watch");
        let hash_two = compute_content_hash("delta-watch");
        let hash_other = compute_content_hash("delta-watch-v2");

        assert_eq!(hash_one.len(), 64);
        assert_eq!(hash_one, hash_two);
        assert_ne!(hash_one, hash_other);
    }
}
