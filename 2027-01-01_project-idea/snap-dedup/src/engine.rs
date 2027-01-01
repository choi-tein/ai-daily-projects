//! 백업과 복원 전체 흐름을 책임지는 엔진 모듈.
//!
//! 이 모듈은 "파일 모으기 -> 청크 나누기 -> 저장소에 보관하기 -> 매니페스트 남기기"
//! 라는 백업 절차, 그리고 "매니페스트 읽기 -> 청크 되살리기 -> 다시 조립해서 검증하기"
//! 라는 복원 절차를 제공한다.
//! CLI 레이어는 이 파일의 함수 두 개만 호출하면 되게 만드는 것이 목표다.

use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::chunker::{compute_blake3_hex, split_bytes_into_chunks};
use crate::storage::{
    initialize_repository, load_snapshot_manifest, read_and_verify_chunk,
    save_snapshot_manifest, store_chunk_if_missing, FileManifest, SnapshotManifest,
};

/// 백업 한 번을 마친 뒤 사용자에게 보여줄 요약 정보.
///
/// "원래 몇 бай트(바이트)였는데 새로 얼마나 저장했는지"를 바로 읽을 수 있도록
/// 원본 크기와 신규 저장 크기를 같이 담는다.
#[derive(Debug, Clone)]
pub struct BackupSummary {
    /// 이번 스냅샷을 식별하는 고유 이름.
    pub snapshot_id: String,
    /// 저장된 매니페스트 JSON 파일 경로.
    pub manifest_path: PathBuf,
    /// 백업에 포함된 파일 개수.
    pub file_count: usize,
    /// 잘라낸 청크 총 개수(파일 안에서는 중복을 포함한다).
    pub total_chunks: usize,
    /// 이번 실행에서 실제로 새로 저장한 청크 개수.
    pub new_chunks: usize,
    /// 이미 있어서 재사용한 청크 개수.
    pub reused_chunks: usize,
    /// 백업 대상 파일들의 원래 크기 합계.
    pub total_raw_bytes: u64,
    /// 새로 저장한 청크들의 원래 크기 합계.
    pub new_raw_bytes: u64,
    /// 새로 저장한 청크들이 압축 후 차지한 크기 합계.
    pub new_compressed_bytes: u64,
    /// 중복 제거 비율(백분율). 0.0 이면 중복이 없다는 뜻이다.
    pub dedup_ratio_percent: f64,
}

/// 복원 한 번을 마친 뒤 사용자에게 보여줄 요약 정보.
#[derive(Debug, Clone)]
pub struct RestoreSummary {
    /// 복원한 스냅샷 이름.
    pub snapshot_id: String,
    /// 실제로 디스크에 다시 써준 파일 개수.
    pub restored_file_count: usize,
    /// 다시 써준 파일들의 бай트(바이트) 수 합계.
    pub restored_bytes: u64,
    /// 해시 검증까지 통과한 파일 개수.
    pub matched_file_count: usize,
    /// 해시가 맞지 않는 파일의 상대 경로 목록.
    pub mismatched_files: Vec<String>,
    /// 모든 파일의 해시가 일치했는지 여부.
    pub all_hashes_matched: bool,
}

/// 지금 시각을 기반으로 스냅샷 이름을 만든다.
///
/// 형식은 `snap-<초>-<밀리초>` 이다. 밀리초를 붙이는 이유는
/// 같은 초 안에 두 번 백업해도 이름이 겹치지 않게 하려는 목적이다.
pub fn generate_snapshot_id() -> String {
    // 시스템 시계가 1970년보다 과거로 설정된 경우에도panic하지 않도록
    // 오차값(duration)을 그대로 받아서 사용한다.
    let elapsed = match SystemTime::now().duration_since(UNIX_EPOCH) {
        Ok(duration) => duration,
        Err(error) => error.duration(),
    };
    let seconds = elapsed.as_secs();
    let millis = elapsed.subsec_millis();
    format!("snap-{}-{:03}", seconds, millis)
}

/// `current` 경로 아래에 있는 "일반 파일"을 재귀적으로 모은다.
///
/// 심볼릭 링크와 소켓/디바이스 같은 특 special한 파일은 일부러 건너뛴다.
/// 링크를 따라가면 같은 파일이 두 번 백업되거나 무한 루프에 빠질 수 있기 때문이다.
/// 디렉터리 항목은 이름 순으로 정렬해서 순회하므로,
/// 같은 내용으로 두 번 백업해도 매니페스트가 항상 같은 순서로 만들어진다.
pub fn collect_regular_files_sorted(
    root: &Path,
    current: &Path,
    collected: &mut Vec<PathBuf>,
) -> Result<(), String> {
    let directory_entries = fs::read_dir(current).map_err(|error| {
        format!(
            "cannot read directory '{}' (source root: '{}'): {}",
            current.display(),
            root.display(),
            error
        )
    })?;

    // 항목을 먼저 다 읽고, 이름 기준으로 정렬한 뒤 처리한다.
    // read_dir의 반환 순서는 운영체제마다 달라서 그대로 쓰면 결과가 흔들린다.
    let mut sorted_paths: Vec<PathBuf> = Vec::new();
    for entry_result in directory_entries {
        let entry = entry_result.map_err(|error| {
            format!(
                "cannot read a directory entry under '{}': {}",
                current.display(),
                error
            )
        })?;
        sorted_paths.push(entry.path());
    }
    sorted_paths.sort();

    for path in sorted_paths {
        // 링크 자체의 정보를 본다. 링크를 따라가면 무한 루프 위험이 있기 때문이다.
        // 대상을 열기 전에 먼저 확인하는 방식이다.
        let metadata = fs::symlink_metadata(&path).map_err(|error| {
            format!(
                "cannot inspect '{}': {}",
                path.display(),
                error
            )
        })?;

        if metadata.is_symlink() {
            // 심볼릭 링크는 백업 대상에서 제외한다.
            continue;
        }

        if metadata.is_dir() {
            collect_regular_files_sorted(root, &path, collected)?;
        } else if metadata.is_file() {
            collected.push(path);
        }
        // 그 외(파이프, 소켓, 장치 파일)는 복사해도 의미가 없으므로 건너뛴다.
    }

    Ok(())
}

/// `src_dir`를 저장소 `repo_dir`에 스냅샷으로 백업한다.
///
/// `snapshot_id`를 주지 않으면 시각 기반으로 자동으로 이름을 만든다.
pub fn run_backup(
    src_dir: &Path,
    repo_dir: &Path,
    snapshot_id: Option<&str>,
) -> Result<BackupSummary, String> {
    // 1) 입력 검증: 백업 대상이 실제로 디렉터리인지 먼저 확인한다.
    let source_metadata = fs::metadata(src_dir).map_err(|error| {
        format!(
            "cannot access source directory '{}': {}",
            src_dir.display(),
            error
        )
    })?;
    if !source_metadata.is_dir() {
        return Err(format!(
            "source path '{}' is not a directory",
            src_dir.display()
        ));
    }

    // 2) 저장소 뼈대(폴더 구조, 메타 파일)를 준비한다. 이미 있어도 안전한 동작이다.
    initialize_repository(repo_dir)?;

    // 3) 백업할 파일 목록을 확정한다. 최종적으로 한 번 더 정렬해서
    //    매니페스트 순서를 완전히 고정시킨다.
    let mut file_paths: Vec<PathBuf> = Vec::new();
    collect_regular_files_sorted(src_dir, src_dir, &mut file_paths)?;
    file_paths.sort();

    // 4) 파일을 하나씩 처리하면서 통계를 모은다.
    let mut file_manifests: Vec<FileManifest> = Vec::with_capacity(file_paths.len());
    // 이번 실행 중에 이미 확인한 청크 해시를 기억하는 집합이다.
    // 같은 파일 안에 똑같은 청크가 여러 번 있으면 저장소에서는 두 번째부터
    // "재사용"으로 counted되지만, 카운트를 정확히 맞추려면 실행 중에도
    // 한 번 다룬 해시는 다시 저장소 호출을 하지 않는 편이 명확하다.
    let mut seen_chunk_hashes: HashSet<String> = HashSet::new();

    let mut total_chunks: usize = 0;
    let mut new_chunks: usize = 0;
    let mut reused_chunks: usize = 0;
    let mut total_raw_bytes: u64 = 0;
    let mut new_raw_bytes: u64 = 0;
    let mut new_compressed_bytes: u64 = 0;

    for path in &file_paths {
        let raw_bytes = fs::read(path)
            .map_err(|error| format!("cannot read file '{}': {}", path.display(), error))?;

        // 파일 전체 해시는 복원 후 검증할 때 사용한다.
        let file_blake3 = compute_blake3_hex(&raw_bytes);
        let chunks = split_bytes_into_chunks(&raw_bytes);
        let mut chunk_hashes: Vec<String> = Vec::with_capacity(chunks.len());

        total_raw_bytes += raw_bytes.len() as u64;

        for chunk in &chunks {
            total_chunks += 1;
            chunk_hashes.push(chunk.hash_hex.clone());

            let first_time_in_this_run = seen_chunk_hashes.insert(chunk.hash_hex.clone());
            if first_time_in_this_run {
                let (is_new_chunk, compressed_bytes) =
                    store_chunk_if_missing(repo_dir, &chunk.hash_hex, &chunk.data)?;
                if is_new_chunk {
                    new_chunks += 1;
                    new_raw_bytes += chunk.length as u64;
                    new_compressed_bytes += compressed_bytes;
                } else {
                    // 이번 실행에서 처음 보는 해시인데 저장소에는 이미 있던 경우.
                    reused_chunks += 1;
                }
            } else {
                // 이미 이번 실행에서 다룬 청크는 추가 저장이 필요 없다.
                reused_chunks += 1;
            }
        }

        let relative_path = path
            .strip_prefix(src_dir)
            .unwrap_or(path)
            .to_string_lossy()
            .into_owned();

        file_manifests.push(FileManifest {
            relative_path,
            size_bytes: raw_bytes.len() as u64,
            file_blake3,
            chunk_hashes,
        });
    }

    // 5) 중복 제거 비율을 계산한다.
    //    "원래 크기 중 얼마나을 newly 새로 저장했는지"를 보고
    //    100에서 빼주면 아낀 비율이 된다.
    let dedup_ratio_percent = if total_raw_bytes == 0 {
        0.0
    } else {
        (1.0 - (new_raw_bytes as f64 / total_raw_bytes as f64)) * 100.0
    };

    // 6) 매니페스트를 남긴다. 나중에 복원할 때 이 파일이 유일한 설계도다.
    let manifest = SnapshotManifest {
        snapshot_id: snapshot_id
            .map(|value| value.to_string())
            .unwrap_or_else(generate_snapshot_id),
        created_unix_seconds: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs(),
        source_root: src_dir.to_string_lossy().into_owned(),
        files: file_manifests,
    };
    let manifest_path = save_snapshot_manifest(repo_dir, &manifest)?;

    Ok(BackupSummary {
        snapshot_id: manifest.snapshot_id.clone(),
        manifest_path,
        file_count: file_paths.len(),
        total_chunks,
        new_chunks,
        reused_chunks,
        total_raw_bytes,
        new_raw_bytes,
        new_compressed_bytes,
        dedup_ratio_percent,
    })
}

/// 스냅샷을 읽어와서 `dst_dir`에 파일을 다시 만들어 둔다.
///
/// 청크를 이어 붙인 뒤 파일 전체 해시를 다시 계산해서
/// 백업 때 적은 해시와 비교한다. 그러면 저장소가 손상되었는지
/// 파일 쓰는 도중에 문제가 생겼는지 바로 알 수 있다.
pub fn run_restore(
    repo_dir: &Path,
    snapshot_id: &str,
    dst_dir: &Path,
) -> Result<RestoreSummary, String> {
    // 1) 설계도(매니페스트)를 먼저 읽는다.
    let manifest = load_snapshot_manifest(repo_dir, snapshot_id)?;

    // 2) 복원할 폴더를 만든다. 이미 있으면 그대로 사용한다.
    fs::create_dir_all(dst_dir)
        .map_err(|error| format!("cannot create destination '{}': {}", dst_dir.display(), error))?;

    let mut restored_file_count: usize = 0;
    let mut restored_bytes: u64 = 0;
    let mut matched_file_count: usize = 0;
    let mut mismatched_files: Vec<String> = Vec::new();

    for file in &manifest.files {
        // 3) 청크를 순서대로 읽어와 원래 내용을 조립한다.
        //    read_and_verify_chunk가 청크 자체의 해시도 확인해 given given given
        //    저장소 데이터가 중간에 바뀌지 않았는지 먼저 보장한다.
        let mut restored_content: Vec<u8> = Vec::new();
        for chunk_hash in &file.chunk_hashes {
            let chunk_bytes = read_and_verify_chunk(repo_dir, chunk_hash)?;
            restored_content.extend_from_slice(&chunk_bytes);
        }

        // 4) 원래 위치(복원 폴더 기준 상대 경로)에 써준다.
        let destination_path = dst_dir.join(&file.relative_path);
        if let Some(parent_directory) = destination_path.parent() {
            fs::create_dir_all(parent_directory).map_err(|error| {
                format!(
                    "cannot create parent directory '{}': {}",
                    parent_directory.display(),
                    error
                )
            })?;
        }
        fs::write(&destination_path, &restored_content).map_err(|error| {
            format!("cannot write file '{}': {}", destination_path.display(), error)
        })?;

        restored_file_count += 1;
        restored_bytes += restored_content.len() as u64;

        // 5) 다시 조립한 내용으로 해시를 검증한다.
        let recomputed_hash = compute_blake3_hex(&restored_content);
        if recomputed_hash == file.file_blake3 {
            matched_file_count += 1;
        } else {
            mismatched_files.push(file.relative_path.clone());
        }
    }

    let all_hashes_matched = mismatched_files.is_empty();
    Ok(RestoreSummary {
        snapshot_id: manifest.snapshot_id,
        restored_file_count,
        restored_bytes,
        matched_file_count,
        mismatched_files,
        all_hashes_matched,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::TempDir;

    fn build_deterministic_bytes(size: usize, seed: u64) -> Vec<u8> {
        let mut state = seed;
        let mut buffer = Vec::with_capacity(size);
        for _ in 0..size {
            state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            buffer.push((state >> 33) as u8);
        }
        buffer
    }

    #[test]
    fn backup_deduplicates_after_partial_edit_and_restore_matches_hashes() {
        let temp_dir = TempDir::new().expect("임시 디렉터리 생성 실패");
        let src_dir = temp_dir.path().join("src");
        let repo_dir = temp_dir.path().join("repo");
        let dst_dir = temp_dir.path().join("restored");
        fs::create_dir_all(&src_dir).expect("원본 디렉터리 생성 실패");

        // 약 256KiB의 결정적 데이터를 만들고, 2차 백업에서는 중간 일부만 수정한다.
        let mut large_data = build_deterministic_bytes(256 * 1024, 20270101);
        let file_a = src_dir.join("dataset.bin");
        let file_b = src_dir.join("notes.txt");
        fs::write(&file_a, &large_data).expect("dataset.bin 쓰기 실패");
        fs::write(&file_b, b"hello snap-dedup milestone 1").expect("notes.txt 쓰기 실패");

        let first_backup = run_backup(&src_dir, &repo_dir, Some("snap-first"))
            .expect("1차 백업 실패");
        assert_eq!(first_backup.file_count, 2);
        assert!(first_backup.new_chunks > 0);

        // 파일 중간의 32바이트만 변경하고 2차 백업을 실행한다.
        let mid = large_data.len() / 2;
        for byte in &mut large_data[mid..mid + 32] {
            *byte ^= 0xFF;
        }
        fs::write(&file_a, &large_data).expect("수정된 dataset.bin 쓰기 실패");

        let second_backup = run_backup(&src_dir, &repo_dir, Some("snap-second"))
            .expect("2차 백업 실패");
        assert!(second_backup.reused_chunks > 0);
        assert!(second_backup.dedup_ratio_percent > 50.0);

        // 2차 스냅샷을 복원하고 전체 파일 해시 일치를 검증한다.
        let restore_summary = run_restore(&repo_dir, "snap-second", &dst_dir)
            .expect("복원 실패");
        assert!(restore_summary.all_hashes_matched);
        assert_eq!(restore_summary.restored_file_count, 2);
        assert_eq!(fs::read(dst_dir.join("dataset.bin")).unwrap(), large_data);
    }
}
