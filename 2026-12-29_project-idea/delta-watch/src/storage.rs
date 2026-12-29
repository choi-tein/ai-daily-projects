//! SQLite 기반 스냅샷 저장 계층.
//!
//! delta-watch는 문서를 가져올 때마다 내용 해시와 정제된 텍스트를
//! `snapshots` 테이블에 남긴다. 다음 실행에서는 같은 URL의 가장 최근
//! 스냅샷을 읽어 현재 내용과 비교하므로, 이 테이블이 변화 감지의 기준선이 된다.

use std::path::Path;

use anyhow::{Context, Result};
use rusqlite::{params, Connection, OptionalExtension};

/// 저장소에서 조회한 스냅샷 한 건.
#[derive(Debug, Clone)]
pub struct StoredSnapshot {
    pub url: String,
    pub source_name: String,
    pub content_hash: String,
    pub clean_text: String,
    pub fetched_at: String,
}

/// `snapshots` 테이블을 감싸는 얇은 저장고 래퍼.
pub struct SnapshotStore {
    connection: Connection,
}

impl SnapshotStore {
    /// 데이터베이스 파일 경로를 열고 스키마를 준비한다.
    pub fn open(database_path: &Path) -> Result<Self> {
        // 부모 디렉터리가 있으면 미리 만들어 둔다.
        // 그래야 처음 실행할 때 "경로를 찾을 수 없음" 오류로 죽지 않는다.
        if let Some(parent_directory) = database_path.parent() {
            if !parent_directory.as_os_str().is_empty() {
                std::fs::create_dir_all(parent_directory).with_context(|| {
                    format!(
                        "데이터베이스 디렉터리를 만들 수 없음: {}",
                        parent_directory.display()
                    )
                })?;
            }
        }

        let connection = Connection::open(database_path).with_context(|| {
            format!("데이터베이스를 열 수 없음: {}", database_path.display())
        })?;
        let store = Self { connection };
        store.initialize_schema()?;
        Ok(store)
    }

    /// 메모리 데이터베이스 저장고를 연다. 단위 테스트에서만 사용한다.
    pub fn open_in_memory() -> Result<Self> {
        let connection =
            Connection::open_in_memory().context("메모리 데이터베이스를 열 수 없음")?;
        let store = Self { connection };
        store.initialize_schema()?;
        Ok(store)
    }

    /// 필요한 테이블과 인덱스를 없으면 생성한다.
    /// `IF NOT EXISTS`를 쓰는 이유는 이미 존재하는 데이터베이스에서도
    /// 안전하게 열 수 있어야 하기 때문이다.
    fn initialize_schema(&self) -> Result<()> {
        self.connection
            .execute_batch(
                "
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_name TEXT NOT NULL,
                    url TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    clean_text TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_url_id
                    ON snapshots(url, id DESC);
                ",
            )
            .context("스키마를 초기화할 수 없음")?;
        Ok(())
    }

    /// 주어진 URL의 가장 최신 스냅샷을 반환한다. 기록이 없으면 `None`.
    pub fn load_latest_snapshot(&self, url: &str) -> Result<Option<StoredSnapshot>> {
        // id 내림차순 정렬이 가장 신뢰할 수 있는 최신 순서이므로 timestamp 문자열에는 의존하지 않는다.
        self.connection
            .query_row(
                "SELECT url, source_name, content_hash, clean_text, fetched_at
                 FROM snapshots
                 WHERE url = ?1
                 ORDER BY id DESC
                 LIMIT 1",
                params![url],
                |row| {
                    Ok(StoredSnapshot {
                        url: row.get("url")?,
                        source_name: row.get("source_name")?,
                        content_hash: row.get("content_hash")?,
                        clean_text: row.get("clean_text")?,
                        fetched_at: row.get("fetched_at")?,
                    })
                },
            )
            // 조회 결과가 0행인 경우는 오류가 아니라 "아직 없는 URL"이므로 None으로 바꾼다.
            .optional()
            .context("최신 스냅샷을 조회할 수 없음")
    }

    /// 스냅샷 한 건을 저장하고 새로 저장된 행의 id를 반환한다.
    pub fn save_snapshot(
        &self,
        source_name: &str,
        url: &str,
        content_hash: &str,
        clean_text: &str,
        fetched_at: &str,
    ) -> Result<i64> {
        self.connection
            .execute(
                "INSERT INTO snapshots (source_name, url, content_hash, clean_text, fetched_at)
                 VALUES (?1, ?2, ?3, ?4, ?5)",
                params![source_name, url, content_hash, clean_text, fetched_at],
            )
            .context("스냅샷을 저장할 수 없음")?;

        // 호출자가 방금 저장한 레코드를 바로 되조회할 수 있도록 id를 돌려준다.
        let inserted_id = self.connection.last_insert_rowid();
        Ok(inserted_id)
    }

    /// 테이블에 쌓인 스냅샷 총 개수를 반환한다.
    pub fn count_snapshots(&self) -> Result<i64> {
        let total_count = self
            .connection
            .query_row("SELECT COUNT(*) FROM snapshots", params![], |row| {
                row.get::<_, i64>(0)
            })
            .context("스냅샷 개수를 셀 수 없음")?;
        Ok(total_count)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TEST_URL: &str = "https://example.com/docs/release-notes";

    #[test]
    fn save_snapshot_and_load_latest_returns_newest_row() {
        let store = SnapshotStore::open_in_memory().expect("메모리 저장고를 열 수 없음");

        let first_id = store
            .save_snapshot("공식 문서", TEST_URL, "hash-1", "첫 번째 내용", "2024-01-01T00:00:00Z")
            .expect("첫 번째 스냅샷 저장 실패");
        let second_id = store
            .save_snapshot("공식 문서", TEST_URL, "hash-2", "두 번째 내용", "2024-01-02T00:00:00Z")
            .expect("두 번째 스냅샷 저장 실패");

        // 더 나중에 저장한 행이 더 큰 id를 가져야 최신 조회 기준이 성립한다.
        assert!(second_id > first_id);
        assert_eq!(store.count_snapshots().expect("개수 조회 실패"), 2);

        let latest_snapshot = store
            .load_latest_snapshot(TEST_URL)
            .expect("최신 스냅샷 조회 실패")
            .expect("저장한 스냅샷이 조회되지 않음");

        assert_eq!(latest_snapshot.url, TEST_URL);
        assert_eq!(latest_snapshot.source_name, "공식 문서");
        assert_eq!(latest_snapshot.content_hash, "hash-2");
        assert_eq!(latest_snapshot.clean_text, "두 번째 내용");
        assert_eq!(latest_snapshot.fetched_at, "2024-01-02T00:00:00Z");
    }

    #[test]
    fn load_latest_snapshot_returns_none_for_missing_url() {
        let store = SnapshotStore::open_in_memory().expect("메모리 저장고를 열 수 없음");

        store
            .save_snapshot("공식 문서", TEST_URL, "hash-1", "내용", "2024-01-01T00:00:00Z")
            .expect("스냅샷 저장 실패");

        let missing_snapshot = store
            .load_latest_snapshot("https://example.com/docs/never-seen")
            .expect("조회 실패");

        assert!(missing_snapshot.is_none());
    }
}
