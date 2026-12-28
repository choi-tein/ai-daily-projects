//! 디렉터리 스냅샷과 변경 비교, 읽기 전용 경로 위반 검사 로직을 담은 모듈입니다.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

/// 파일 내용을 해시할 때 허용하는 최대 파일 크기입니다 (1 MiB).
const MAX_HASH_FILE_SIZE_BYTES: u64 = 1024 * 1024;

/// 스냅샷 하나에 담을 수 있는 최대 파일 개수입니다.
const MAX_SNAPSHOT_FILES: usize = 10_000;

/// FNV-1a 해시 계산에 쓰는 64비트 오프셋 기반값입니다.
const FNV_OFFSET_BASIS: u64 = 14695981039346656037;

/// FNV-1a 해시 계산에 쓰는 64비트 곱셈 소수입니다.
const FNV_PRIME: u64 = 1099511628211;

/// 개별 파일 하나의 스냅샷 상태를 나타냅니다.
#[derive(Debug, Clone)]
pub struct FileEntry {
    /// 파일 크기 (바이트 단위).
    pub size_bytes: u64,
    /// 마지막 수정 시각 (1970년 1월 1일 기준 나노초).
    pub modified_nanos: u128,
    /// 파일 내용 해시. 너무 큰 파일이면 0으로 저장합니다.
    pub content_hash: u64,
}

/// 두 스냅샷을 비교해 생긴 변경 목록을 담습니다.
#[derive(Debug, Clone)]
pub struct DirectoryDiff {
    /// 새로 생긴 파일의 상대 경로 목록.
    pub created: Vec<String>,
    /// 내용이 변경된 파일의 상대 경로 목록.
    pub modified: Vec<String>,
    /// 사라진 파일의 상대 경로 목록.
    pub deleted: Vec<String>,
    /// 스냅샷이 파일 개수 제한으로 중간에 끊겼는지 여부.
    pub is_truncated: bool,
}

/// 디렉터리 전체 스냅샷 상태.
#[derive(Debug, Clone)]
pub struct DirectorySnapshot {
    /// 스냅샷에 사용한 최상위 디렉터리 경로.
    pub root_dir: PathBuf,
    /// 상대 경로 (슬래시 구분) 를 키로 쓰는 파일 정보 표.
    pub entries: BTreeMap<String, FileEntry>,
    /// 파일 개수 제한에 도달해 스냅샷이 잘렸는지 여부.
    pub is_truncated: bool,
}

impl DirectoryDiff {
    /// 변경 사항이 하나라도 있는지 확인합니다.
    pub fn has_changes(&self) -> bool {
        !self.created.is_empty() || !self.modified.is_empty() || !self.deleted.is_empty()
    }
}

/// root_dir 아래 파일들을 재귀적으로 훑어 스냅샷을 만듭니다.
/// 입력: 최상위 디렉터리 경로와 최대 탐색 깊이.
/// 출력: 스냅샷. 디렉터리가 없으면 한글 오류 문자열을 돌려줍니다.
pub fn take_directory_snapshot(
    root_dir: &Path,
    max_depth: usize,
) -> Result<DirectorySnapshot, String> {
    if !root_dir.exists() {
        return Err(format!(
            "디렉터리를 찾을 수 없습니다: {}",
            root_dir.display()
        ));
    }

    let mut entries: BTreeMap<String, FileEntry> = BTreeMap::new();
    let mut is_truncated = false;
    collect_file_entries(
        root_dir,
        root_dir,
        0,
        max_depth,
        &mut entries,
        &mut is_truncated,
    );

    Ok(DirectorySnapshot {
        root_dir: root_dir.to_path_buf(),
        entries,
        is_truncated,
    })
}

/// 이전 스냅샷과 이후 스냅샷을 비교해 변경 목록을 만듭니다.
/// 입력: 비교할 두 스냅샷.
/// 출력: 생성/수정/삭제 목록이 담긴 DirectoryDiff.
pub fn compute_directory_diff(
    before: &DirectorySnapshot,
    after: &DirectorySnapshot,
) -> DirectoryDiff {
    let mut created: Vec<String> = Vec::new();
    let mut modified: Vec<String> = Vec::new();
    let mut deleted: Vec<String> = Vec::new();

    // 이후 스냅샷은 이미 정렬되어 있으므로 순서대로 훑습니다.
    for (path, after_entry) in &after.entries {
        match before.entries.get(path) {
            None => created.push(path.clone()),
            Some(before_entry) => {
                if has_file_entry_changed(before_entry, after_entry) {
                    modified.push(path.clone());
                }
            }
        }
    }

    // 이전 스냅샷에만 있는 파일은 삭제된 파일입니다.
    for path in before.entries.keys() {
        if !after.entries.contains_key(path) {
            deleted.push(path.clone());
        }
    }

    DirectoryDiff {
        created,
        modified,
        deleted,
        is_truncated: before.is_truncated || after.is_truncated,
    }
}

/// 변경된 파일 중 읽기 전용 경로 안에 있는 것들을 찾아냅니다.
/// 입력: 변경 목록, 최상위 디렉터리, 읽기 전용 경로 목록.
/// 출력: 위반된 상대 경로를 정렬하고 중복 없이 정리한 목록.
pub fn find_ro_violations(
    diff: &DirectoryDiff,
    root_dir: &Path,
    read_only_paths: &[PathBuf],
) -> Vec<String> {
    if read_only_paths.is_empty() {
        return Vec::new();
    }

    let resolved_root_dir = canonicalize_or_keep_path(root_dir);
    let resolved_read_only_paths: Vec<PathBuf> = read_only_paths
        .iter()
        .map(|path| canonicalize_or_keep_path(path))
        .collect();

    // 세 목록을 하나의 변경 경로 목록으로 합칩니다.
    let mut changed_paths: Vec<String> = Vec::new();
    changed_paths.extend(diff.created.iter().cloned());
    changed_paths.extend(diff.modified.iter().cloned());
    changed_paths.extend(diff.deleted.iter().cloned());
    changed_paths.sort();
    changed_paths.dedup();

    let mut violated_paths: Vec<String> = Vec::new();
    for relative_path in changed_paths {
        let full_path = resolved_root_dir.join(Path::new(&relative_path));
        let is_under_read_only = resolved_read_only_paths
            .iter()
            .any(|read_only| full_path.starts_with(read_only));
        if is_under_read_only {
            violated_paths.push(relative_path);
        }
    }

    violated_paths.sort();
    violated_paths.dedup();
    violated_paths
}

/// current_dir 아래 항목들을 재귀적으로 훑어 표에 채웁니다.
/// 심볼릭 링크는 건너뛰고, 개수 제한에 닿으면 잘림 표시를 세웁니다.
fn collect_file_entries(
    current_dir: &Path,
    root_dir: &Path,
    current_depth: usize,
    max_depth: usize,
    entries: &mut BTreeMap<String, FileEntry>,
    is_truncated: &mut bool,
) {
    if *is_truncated || current_depth > max_depth {
        return;
    }

    let directory_iterator = match fs::read_dir(current_dir) {
        Ok(iterator) => iterator,
        Err(_) => return, // 읽기 실패한 디렉터리는 조용히 건너뜁니다.
    };

    for entry_result in directory_iterator {
        let entry = match entry_result {
            Ok(item) => item,
            Err(_) => continue,
        };
        let file_type = match entry.file_type() {
            Ok(kind) => kind,
            Err(_) => continue,
        };

        if file_type.is_symlink() {
            continue; // 심볼릭 링크는 스냅샷 대상에서 제외합니다.
        }

        let item_path = entry.path();

        if file_type.is_dir() {
            collect_file_entries(
                &item_path,
                root_dir,
                current_depth + 1,
                max_depth,
                entries,
                is_truncated,
            );
            if *is_truncated {
                return;
            }
            continue;
        }

        if !file_type.is_file() {
            continue;
        }

        if entries.len() >= MAX_SNAPSHOT_FILES {
            *is_truncated = true;
            return;
        }

        let relative_path = build_relative_path_string(&item_path, root_dir);
        entries.insert(relative_path, read_file_entry(&item_path));
    }
}

/// 단일 파일의 크기와 수정 시각, 해시를 읽어 표 형태로 만듭니다.
fn read_file_entry(file_path: &Path) -> FileEntry {
    let metadata = match fs::metadata(file_path) {
        Ok(info) => info,
        Err(_) => {
            return FileEntry {
                size_bytes: 0,
                modified_nanos: 0,
                content_hash: 0,
            };
        }
    };

    let size_bytes = metadata.len();
    let modified_nanos = metadata
        .modified()
        .ok()
        .and_then(|time| time.duration_since(UNIX_EPOCH).ok())
        .map(|duration| duration.as_nanos())
        .unwrap_or(0);

    let content_hash = if size_bytes <= MAX_HASH_FILE_SIZE_BYTES {
        read_file_hash(file_path)
    } else {
        0 // 큰 파일은 해시를 계산하지 않고 0으로 표시합니다.
    };

    FileEntry {
        size_bytes,
        modified_nanos,
        content_hash,
    }
}

/// 파일 전체를 읽어 FNV-1a 64비트 해시를 계산합니다.
/// 실패하면 0을 돌려줍니다.
fn read_file_hash(file_path: &Path) -> u64 {
    let contents = match fs::read(file_path) {
        Ok(bytes) => bytes,
        Err(_) => return 0,
    };

    let mut hash = FNV_OFFSET_BASIS;
    for byte in &contents {
        hash ^= *byte as u64;
        hash = hash.wrapping_mul(FNV_PRIME);
    }
    hash
}

/// 절대 경로를 root_dir 기준 상대 경로 문자열 (슬래시 구분) 로 바꿉니다.
fn build_relative_path_string(item_path: &Path, root_dir: &Path) -> String {
    let relative_parts: Vec<String> = item_path
        .strip_prefix(root_dir)
        .unwrap_or(item_path)
        .iter()
        .map(|part| part.to_string_lossy().into_owned())
        .collect();
    relative_parts.join("/")
}

/// 두 파일 정보가 실제로 달라졌는지 비교합니다.
fn has_file_entry_changed(before: &FileEntry, after: &FileEntry) -> bool {
    before.size_bytes != after.size_bytes
        || before.modified_nanos != after.modified_nanos
        || before.content_hash != after.content_hash
}

/// 경로를 정규화하되, 실패하면 원래 경로를 그대로 돌려줍니다.
fn canonicalize_or_keep_path(path: &Path) -> PathBuf {
    path.canonicalize().unwrap_or_else(|_| path.to_path_buf())
}

