//! 저장소 관리 모듈
//!
//! 이 모듈은 snap-dedup이 실제 데이터를 보관하는 저장소(repository)를
//! 초기화하고, 청크(chunk) 파일과 스냅샷 매니페스트를 저장/불러오는
//! 역할을 담당한다. 저장소 구조는 아래 두 디렉터리로 나뉜다.
//!
//! - `chunks/`    : 내용 해시를 이름으로 갖는 압축 청크 파일들
//! - `snapshots/` : 스냅샷마다 하나씩 존재하는 JSON 매니페스트

use std::fs;
use std::io::Cursor;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

/// 청크 파일이 저장되는 하위 디렉터리 이름.
pub const CHUNKS_DIR_NAME: &str = "chunks";

/// 스냅샷 매니페스트 JSON 파일이 저장되는 하위 디렉터리 이름.
pub const SNAPSHOTS_DIR_NAME: &str = "snapshots";

/// zstd 압축에 사용할 압축 레벨.
/// 레벨 3은 압축 속도와 압축률의 균형이 좋아 CLI 도구에서 무난하게 선택된다.
pub const ZSTD_COMPRESSION_LEVEL: i32 = 3;

/// 파일 하나의 매니페스트 정보.
///
/// 원본 파일의 상대 경로, 크기, 파일 전체의 blake3 해시,
/// 그리고 파일을 나눌 때 생긴 각 청크의 해시 목록을 담는다.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FileManifest {
    /// 저장소 루트 기준 상대 경로. 절대 경로를 저장하면 다른 컴퓨터에서도
    /// 같은 저장소가 동작하지 않을 수 있으므로 상대 경로만 사용한다.
    pub relative_path: String,

    /// 원본 파일의 크기(바이트 단위).
    pub size_bytes: u64,

    /// 파일 전체 내용(복원 후)의 blake3 해시, 16진수 문자열 형식.
    pub file_blake3: String,

    /// 각 청크의 blake3 해시 목록. 목록 순서가 곧 청크의 순서다.
    pub chunk_hashes: Vec<String>,
}

/// 스냅샷 하나분의 매니페스트 정보.
///
/// 스냅샷 생성 시각과 원본 디렉터리, 그리고 포함된 파일들의
/// 매니페스트 목록을 저장한다.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SnapshotManifest {
    /// 스냅샷을 식별하는 고유 ID. 파일 이름으로도 사용된다.
    pub snapshot_id: String,

    /// 스냅샷이 만들어진 시각(유닉스 타임스탬프, 초 단위).
    pub created_unix_seconds: u64,

    /// 스냅샷 당시의 원본 소스 루트 경로(문자열).
    pub source_root: String,

    /// 스냅샷에 포함된 파일들의 매니페스트 목록.
    pub files: Vec<FileManifest>,
}

/// 저장소 디렉터리 구조를 초기화한다.
///
/// chunks/와 snapshots/ 디렉터리가 미리 준비되어 있지 않으면
/// 이후 청크나 매니페스트를 저장할 때 실패하기 때문에,
/// 저장소를 사용하기 전에 이 함수로 구조를 먼저 만들어 두는 것이 안전하다.
pub fn initialize_repository(repo_path: &Path) -> Result<(), String> {
    let chunks_dir = repo_path.join(CHUNKS_DIR_NAME);
    let snapshots_dir = repo_path.join(SNAPSHOTS_DIR_NAME);

    // create_dir_all은 이미 존재하는 경우에도 에러를 내지 않으므로
    // 여러 번 호출해도 안전한, 멱등적인 초기화가 가능하다.
    fs::create_dir_all(&chunks_dir).map_err(|err| {
        format!(
            "청크 디렉터리를 만들 수 없습니다 ({}): {}",
            chunks_dir.display(),
            err
        )
    })?;

    fs::create_dir_all(&snapshots_dir).map_err(|err| {
        format!(
            "스냅샷 디렉터리를 만들 수 없습니다 ({}): {}",
            snapshots_dir.display(),
            err
        )
    })?;

    Ok(())
}

/// 청크 해시로 보았을 때 실제 저장될 청크 파일 경로를 계산한다.
///
/// 반환되는 경로는 `<저장소>/chunks/<해시>.zst` 형태다.
pub fn get_chunk_file_path(repo_path: &Path, chunk_hash: &str) -> PathBuf {
    // 내용 기반 해시를 파일 이름으로 그대로 사용하므로,
    // 같은 내용을 가진 청크는 자동으로 같은 파일로 합쳐져 중복 저장이 사라진다.
    repo_path
        .join(CHUNKS_DIR_NAME)
        .join(format!("{}.zst", chunk_hash))
}

/// 청크가 저장소에 아직 없으면 압축해서 저장하고, 이미 있으면 건너뛴다.
///
/// 반환값은 `(저장 여부, 저장된 바이트 수)`이다.
/// 중복 제거가 이 도구의 핵심이므로, 이미 존재하는 청크는 다시 쓰지 않고
/// `(false, 0)`을 반환해 불필요한 디스크 쓰기를 피한다.
pub fn store_chunk_if_missing(
    repo_path: &Path,
    chunk_hash: &str,
    raw_bytes: &[u8],
) -> Result<(bool, u64), String> {
    let chunk_path = get_chunk_file_path(repo_path, chunk_hash);

    // 같은 해시의 청크는 내용이 같다는 보장이 있으므로,
    // 이미 존재하면 다시 저장할 필요 없이 그대로 재사용한다.
    if chunk_path.exists() {
        return Ok((false, 0));
    }

    // 압축은 먼저 메모리에 올린 뒤 파일로 한 번에 쓴다.
    // 이렇게 하면 쓰기 도중 실패하더라도 반쪽짜리 청크 파일이 남을 위험이 줄어든다.
    let compressed_bytes = zstd::encode_all(Cursor::new(raw_bytes), ZSTD_COMPRESSION_LEVEL)
        .map_err(|err| format!("zstd 압축에 실패했습니다: {}", err))?;

    fs::write(&chunk_path, &compressed_bytes).map_err(|err| {
        format!(
            "청크 파일 쓰기에 실패했습니다 ({}): {}",
            chunk_path.display(),
            err
        )
    })?;

    Ok((true, compressed_bytes.len() as u64))
}

/// 청크 파일을 읽고 압축을 푼 뒤, blake3 해시로 무결성을 검증한다.
///
/// 해시가 맞지 않으면 저장소가 손상된 것이므로 즉시 에러를 반환해
/// 잘못된 데이터가 사용되거나 복원 과정에서 섞이는 것을 막는다.
pub fn read_and_verify_chunk(repo_path: &Path, chunk_hash: &str) -> Result<Vec<u8>, String> {
    let chunk_path = get_chunk_file_path(repo_path, chunk_hash);

    let compressed_bytes = fs::read(&chunk_path).map_err(|err| {
        format!(
            "청크 파일 읽기에 실패했습니다 ({}): {}",
            chunk_path.display(),
            err
        )
    })?;

    // zstd는 Read trait을 받으므로 Vec<u8>을 Cursor로 감싸서 전달한다.
    let raw_bytes = zstd::decode_all(Cursor::new(compressed_bytes))
        .map_err(|err| format!("청크 압축 해제에 실패했습니다 ({}): {}", chunk_hash, err))?;

    let actual_hash = blake3::hash(&raw_bytes);
    if actual_hash.to_hex().to_string() != chunk_hash {
        return Err(format!(
            "청크 해시 검증에 실패했습니다. 예상 해시: {}, 실제 해시: {}",
            chunk_hash,
            actual_hash
        ));
    }

    Ok(raw_bytes)
}

/// 스냅샷 매니페스트를 JSON 파일로 저장하고 저장된 경로를 반환한다.
pub fn save_snapshot_manifest(
    repo_path: &Path,
    manifest: &SnapshotManifest,
) -> Result<PathBuf, String> {
    let snapshots_dir = repo_path.join(SNAPSHOTS_DIR_NAME);
    let manifest_path = snapshots_dir.join(format!("{}.json", manifest.snapshot_id));

    // 사람이 직접 열어 확인할 수 있도록 pretty printing 직렬화를 사용한다.
    let json_text = serde_json::to_string_pretty(manifest)
        .map_err(|err| format!("매니페스트 JSON 직렬화에 실패했습니다: {}", err))?;

    // 저장 시점에 snapshots/ 디렉터리가 없어도 동작하도록
    // 쓰기 전에 미리 만들어 둔다. initialize_repository를 거치지 않아도 안전하다.
    fs::create_dir_all(&snapshots_dir)
        .map_err(|err| format!("스냅샷 디렉터리를 만들 수 없습니다: {}", err))?;

    fs::write(&manifest_path, json_text).map_err(|err| {
        format!(
            "매니페스트 파일 쓰기에 실패했습니다 ({}): {}",
            manifest_path.display(),
            err
        )
    })?;

    Ok(manifest_path)
}

/// 저장된 스냅샷 매니페스트 JSON 파일을 읽어 구조체로 되돌린다.
pub fn load_snapshot_manifest(repo_path: &Path, snapshot_id: &str) -> Result<SnapshotManifest, String> {
    let manifest_path = repo_path
        .join(SNAPSHOTS_DIR_NAME)
        .join(format!("{}.json", snapshot_id));

    let json_text = fs::read_to_string(&manifest_path).map_err(|err| {
        format!(
            "매니페스트 파일 읽기에 실패했습니다 ({}): {}",
            manifest_path.display(),
            err
        )
    })?;

    serde_json::from_str(&json_text).map_err(|err| {
        format!(
            "매니페스트 JSON 역직렬화에 실패했습니다 ({}): {}",
            manifest_path.display(),
            err
        )
    })
}

