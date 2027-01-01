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

/// 본문의 공백 구분 단어에 대해 64비트 SimHash 지문을 계산합니다.
///
/// 날짜나 광고 문구처럼 아주 작은 부분만 바뀌면 해밍 거리가 작게 나오므로,
/// 실제 내용이 유의미하게 변했는지 걸러내는 노이즈 필터로 활용할 수 있습니다.
pub fn compute_simhash(clean_text: &str) -> u64 {
    let mut bit_weights = [0i64; 64];
    for token in clean_text.split_whitespace() {
        let mut hasher = Sha256::new();
        hasher.update(token.to_lowercase().as_bytes());
        let digest = hasher.finalize();
        let token_hash = u64::from_le_bytes(
            digest[..8]
                .try_into()
                .expect("SHA-256 앞 8바이트는 항상 u64로 변환됩니다."),
        );

        for bit in 0..64 {
            if ((token_hash >> bit) & 1) == 1 {
                bit_weights[bit] += 1;
            } else {
                bit_weights[bit] -= 1;
            }
        }
    }

    let mut fingerprint = 0u64;
    for bit in 0..64 {
        if bit_weights[bit] > 0 {
            fingerprint |= 1u64 << bit;
        }
    }
    fingerprint
}

/// 두 64비트 SimHash 값 사이에서 서로 다른 비트 수(해밍 거리)를 반환합니다.
pub fn hamming_distance(hash_a: u64, hash_b: u64) -> u32 {
    (hash_a ^ hash_b).count_ones()
}

/// 두 본문의 SimHash 해밍 거리가 임계치 이상인지 판별합니다.
pub fn is_significant_simhash_change(old_text: &str, new_text: &str, min_distance: u32) -> bool {
    let old_hash = compute_simhash(old_text);
    let new_hash = compute_simhash(new_text);
    hamming_distance(old_hash, new_hash) >= min_distance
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
    use super::{
        compute_content_hash, compute_simhash, extract_clean_text, hamming_distance,
        is_significant_simhash_change,
    };

    #[test]
    fn simhash_distinguishes_minor_noise_from_real_change() {
        let base = "Rust async web change detector fetches pages and saves clean snapshots";
        let minor_noise = "Rust async web change detector fetches pages and saves clean snapshots 2027";
        let major_change = "Python SQLite graph database extracts academic paper nodes and edges";

        let d_minor = hamming_distance(compute_simhash(base), compute_simhash(minor_noise));
        let d_major = hamming_distance(compute_simhash(base), compute_simhash(major_change));
        assert!(d_major > d_minor);
        assert!(is_significant_simhash_change(base, major_change, 8));
    }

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
