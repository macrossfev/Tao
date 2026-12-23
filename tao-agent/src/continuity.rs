//! 开机只续本席明确登记的那条会话。先写日志，后切指针；没有“挑最新文件”回退。
use serde_json::Value;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, Write};
use std::path::{Path, PathBuf};

pub struct Cursor {
    path: PathBuf,
    seat: String,
    _lock: File,
}

impl Cursor {
    pub fn jobs_dir(&self) -> PathBuf {
        self.path.with_file_name(format!(".tao-jobs-{}", self.seat))
    }

    pub fn claim(session: &Path, seat: &str, expected: Option<&str>) -> io::Result<Self> {
        if seat.is_empty() || !seat.bytes().all(|c| c.is_ascii_alphanumeric() || b"_-:".contains(&c)) {
            return Err(io::Error::other("无效座位号"));
        }
        let path = session.with_file_name(format!(".tao-current-{seat}"));
        let lock = File::options().create(true).truncate(false).write(true).open(path.with_extension("lock"))?;
        lock.try_lock().map_err(|_| io::Error::other("席位会话正在使用"))?;
        let cursor = Self { path, seat: seat.into(), _lock: lock };
        if let Some(sid) = expected {
            if sid.is_empty() {
                if cursor.path.try_exists()? {
                    return Err(io::Error::other("席位已有会话，请重新拉起"));
                }
            } else {
                if session.file_stem() != Some(sid.as_ref()) || fs::read_to_string(&cursor.path)? != format!("{seat} {sid}\n")
                    || !session.symlink_metadata()?.is_file() {
                    return Err(io::Error::other("席位会话已变化，请重新拉起"));
                }
                return Ok(cursor);
            }
        }
        File::options().create(true).append(true).open(session)?.sync_all()?;
        cursor.publish(session)?;
        Ok(cursor)
    }

    pub fn publish(&self, session: &Path) -> io::Result<()> {
        let sid = session.file_stem().and_then(|s| s.to_str()).ok_or_else(|| io::Error::other("缺会话号"))?;
        let tmp = self.path.with_extension(format!("tmp-{}", crate::util::new_session_id()));
        let mut f = File::create_new(&tmp)?;
        writeln!(f, "{} {sid}", self.seat)?;
        f.sync_all()?;
        fs::rename(tmp, &self.path)?;
        // rename 已生效，目录同步失败也不能退回旧会话写。
        if let Err(e) = File::open(self.path.parent().unwrap()).and_then(|dir| dir.sync_all()) {
            eprintln!("[tao-agent] 会话指针目录同步失败：{e}");
        }
        Ok(())
    }
}

/// 保存的是已校验的断点快照，不重新读取同名、可能已被覆盖的存档。
/// 下一条 user 行本身带断点，历史恢复时不能再注入一次，更不能主动重跑。
pub fn pending(path: &Path) -> io::Result<Option<String>> {
    let mut bp = None;
    for line in BufReader::new(File::open(path)?).lines() {
        let Ok(event) = serde_json::from_str::<Value>(&line?) else { continue };
        match event["type"].as_str() {
            Some("clear" | "breakpoint_pending") => bp = event["pending_bp"].as_str().map(String::from),
            Some("user") => bp = None,
            _ => {}
        }
    }
    Ok(bp)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exclusive_cursor_follows_rotation_and_rejects_stale_boot() {
        let dir = std::env::temp_dir().join(crate::util::new_session_id());
        fs::create_dir(&dir).unwrap();
        let a = dir.join("a.jsonl");
        let b = dir.join("b.jsonl");
        let cursor = Cursor::claim(&a, "team:one", Some("")).unwrap();
        assert!(Cursor::claim(&a, "team:one", Some("a")).is_err());
        fs::write(&b, "{\"type\":\"clear\",\"pending_bp\":\"from a\"}\n").unwrap();
        cursor.publish(&b).unwrap();
        drop(cursor);
        assert!(Cursor::claim(&a, "team:one", Some("a")).is_err());
        assert!(Cursor::claim(&b, "team:two", Some("b")).is_err());
        let _next = Cursor::claim(&b, "team:one", Some("b")).unwrap();
        assert_eq!(pending(&b).unwrap().as_deref(), Some("from a"));
        writeln!(File::options().append(true).open(&b).unwrap(), "{{\"type\":\"user\"}}").unwrap();
        assert!(pending(&b).unwrap().is_none());
        fs::remove_dir_all(dir).unwrap();
    }
}
