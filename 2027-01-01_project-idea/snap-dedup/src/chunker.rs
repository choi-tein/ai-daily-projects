//! 내용 기반 청크(CDC) 분할과 청크 해시 계산을 담당하는 모듈.
//!
//! 왜 내용 기반 분할을 쓰는가?
//! 고정 크기 분할은 파일 앞쪽에 몇 바이트가 추가되는 것만으로도 그 뒤의
//! 모든 블록 경계가 밀려버린다. 그러면 사실상 모든 블록이 새로운 내용으로
//! 취급되어 중복 제거가 동작하지 않는다.
//! 내용 기반 분할(FastCDC)은 경계를 파일 내용 자체에서 계산하므로,
//! 일부가 바뀌어도 나머지 청크의 해시는 그대로 유지된다.

use blake3::hash;
use fastcdc::v2020::FastCDC;

/// 청크의 최소 크기(바이트).
///
/// 왜 최소값을 두는가? 경계 탐색을 너무 자주 하면 청크 수가 폭발적으로
/// 늘어난다. 실제 표현: 청크 수가 너무 많아지면 인덱스 크기와 해시 계산
/// 횟수가 감당할 수 없어진다. (다음 줄은 의역: 청크 수가 폭증한다)
pub const MIN_CHUNK_SIZE_BYTES: u32 = 4 * 1024;

/// 청크의 평균 크기(바이트).
///
/// 평균값은 실제 청크 크기의 중심이 된다. 16KiB는 일반적인 파일 시스템
/// 블록 크기와 잘 맞아 디스크 기록 및 전송 오버헤드가 무난하다.
pub const AVG_CHUNK_SIZE_BYTES: u32 = 16 * 1024;

/// 청크의 최대 크기(바이트).
///
/// 왜 상한이 필요한가? 내용 분포에 따라 경계 지점을 계속 못 찾으면 청크가
/// 끝없이 길어질 수 있다. 상한을 정해두면 최악의 경우에도 크기가 제어된다.
pub const MAX_CHUNK_SIZE_BYTES: u32 = 64 * 1024;

/// 분할된 청크 하나와 그 부가 정보를 묶은 구조체.
pub struct DataChunk {
    /// 청크 내용의 blake3 해시(16진수 문자열).
    ///
    /// 해시를 미리 저장해 두는 이유는, 중복 파일을 판정할 때 원본 내용을
    /// 다시 디스크에서 읽지 않고도 비교할 수 있기 때문이다.
    pub hash_hex: String,

    /// 원본 내용에서 이 청크가 시작하는 바이트 오프셋.
    #[allow(dead_code)]
    pub offset: usize,

    /// 이 청크의 길이(바이트).
    pub length: usize,

    /// 청크 내용이 담긴 실제 바이트.
    pub data: Vec<u8>,
}

/// 바이트 슬라이스의 blake3 해시를 16진수 문자열로 계산해 돌려준다.
///
/// 16진수 문자열을 쓰는 이유는 저장하고 비교하기 쉬우면 디버그 로그도
/// 읽기 편하기 때문이다.
pub fn compute_blake3_hex(bytes: &[u8]) -> String {
    hash(bytes).to_hex().to_string()
}

/// 바이트 슬라이스를 내용 기반 청크들로 분할한다.
///
/// 동작 규칙:
/// - 빈 입력이면 청크가 없는 빈 벡터를 돌려준다. (저장할 내용이 없으므로
///   청크를 억지로 하나 만들 이유가 없다.)
/// - 최소 청크 크기 이하이면 경계 탐색이 필요 없으므로 청크 하나로 돌려준다.
/// - 그 사이 크기는 FastCDC 경계 탐색으로 나눈다.
pub fn split_bytes_into_chunks(content: &[u8]) -> Vec<DataChunk> {
    if content.is_empty() {
        return Vec::new();
    }

    if content.len() <= MIN_CHUNK_SIZE_BYTES as usize {
        return vec![DataChunk {
            hash_hex: compute_blake3_hex(content),
            offset: 0,
            length: content.len(),
            data: content.to_vec(),
        }];
    }

    // 최소/평균/최대 값을 분할기에 그대로 넘겨 내용 기반 경계를 계산한다.
    let mut splitter =
        FastCDC::new(content, MIN_CHUNK_SIZE_BYTES, AVG_CHUNK_SIZE_BYTES, MAX_CHUNK_SIZE_BYTES);

    let mut chunks: Vec<DataChunk> = Vec::new();

    while let Some(chunk) = splitter.next() {
        let start = chunk.offset;
        let end = start + chunk.length;

        // 분할기가 알려준 범위 그대로 잘라낸다.
        // 이렇게 하면 offset/length/data가 항상 서로 어긋나지 않는다.
        let slice = &content[start..end];

        chunks.push(DataChunk {
            hash_hex: compute_blake3_hex(slice),
            offset: start,
            length: chunk.length,
            data: slice.to_vec(),
        });
    }

    chunks
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    /// 고정된 초기값으로 의사 난수 버퍼를 만들어 준다.
    ///
    /// 왜 의사 난수를 쓰는가? 진짜 랜덤 데이터를 쓰면 테스트가 실행될
    /// 때마다 결과가 바뀌어 실패 원인을 재현하기가 불가능해진다.
    fn build_pseudo_random_buffer(length: usize) -> Vec<u8> {
        // xorshift64: 코드가 짧고 결과 분포가 무난한 난수 생성기다.
        let mut state: u64 = 0x243F_6A88_85A3_08D3;
        let mut buffer: Vec<u8> = Vec::with_capacity(length);

        while buffer.len() < length {
            state ^= state << 13;
            state ^= state >> 7;
            state ^= state << 17;
            buffer.push((state & 0xFF) as u8);
        }

        buffer
    }

    /// 청크 목록에서 해시만 순서대로 뽑아낸다.
    fn collect_hash_hex(chunks: &[DataChunk]) -> Vec<String> {
        chunks
            .iter()
            .map(|chunk| chunk.hash_hex.clone())
            .collect()
    }

    #[test]
    fn returns_empty_vec_for_empty_slice() {
        let chunks = split_bytes_into_chunks(&[]);

        assert!(chunks.is_empty(), "빈 입력에는 청크가 있으면 안 된다");
    }

    #[test]
    fn returns_single_chunk_for_small_input() {
        // 최소 크기보다 1바이트 작은 입력: 경계 탐색을 타면 안 된다.
        let content = build_pseudo_random_buffer(MIN_CHUNK_SIZE_BYTES as usize - 1);

        let chunks = split_bytes_into_chunks(&content);

        assert_eq!(chunks.len(), 1, "작은 입력은 청크 하나로 남아야 한다");
        assert_eq!(chunks[0].offset, 0);
        assert_eq!(chunks[0].length, content.len());
        assert_eq!(chunks[0].data, content);
        assert_eq!(chunks[0].hash_hex, compute_blake3_hex(&content));
    }

    #[test]
    fn splits_same_input_into_identical_hashes() {
        let content = build_pseudo_random_buffer(512 * 1024);

        let first = split_bytes_into_chunks(&content);
        let second = split_bytes_into_chunks(&content);

        assert!(first.len() > 1, "충분히 큰 입력은 여러 청크로 나여야 한다");
        // 같은 내용은 항상 같은 청크/같은 해시를 내야 한다. (결정적이어야 함)
        assert_eq!(collect_hash_hex(&first), collect_hash_hex(&second));

        // 청크를 순서대로 이어 붙이면 원본과 같아야 한다.
        // 경계가 한 칸이라도 어긋나면 이 단정이 실패한다.
        let joined: Vec<u8> = first
            .iter()
            .flat_map(|chunk| chunk.data.clone())
            .collect();
        assert_eq!(joined, content);

        // offset과 length가 원본 범위를 빈틈없이 덮는지 확인한다.
        let mut cursor = 0usize;
        for chunk in &first {
            assert_eq!(chunk.offset, cursor, "청크 오프셋은 연속이어야 한다");
            assert_eq!(chunk.length, chunk.data.len());
            cursor += chunk.length;
        }
        assert_eq!(cursor, content.len());
    }

    #[test]
    fn keeps_most_chunks_unchanged_after_small_edit() {
        // 2MiB 의사 난수 버퍼: 청크가 수십 개 만들어지는 크기다.
        let content = build_pseudo_random_buffer(2 * 1024 * 1024);
        let before = split_bytes_into_chunks(&content);

        let mut edited = content.clone();
        let middle = edited.len() / 2;
        for index in 0..8 {
            edited[middle + index] ^= 0xFF;
        }
        let after = split_bytes_into_chunks(&edited);

        // 수정 지점을 포함하는 청크 한두 개만 다시 나뉘는 것이 정상이다.
        let after_hashes: HashSet<&str> =
            after.iter().map(|chunk| chunk.hash_hex.as_str()).collect();
        let unchanged = before
            .iter()
            .filter(|chunk| after_hashes.contains(chunk.hash_hex.as_str()))
            .count();

        assert!(
            unchanged >= before.len() / 2,
            "중복 제거가 동작하려면 절반 이상의 청크 해시가 그대로 남아야 한다 (남은 개수: {}, 전체: {})",
            unchanged,
            before.len()
        );
        // 실제로 변경이 반영되었으므로 해시집합은 완전히 같으면 안 된다.
        assert_ne!(
            collect_hash_hex(&before),
            collect_hash_hex(&after),
            "일부 바이트 수정이 해시에 반영되지 않았다"
        );
    }
}
