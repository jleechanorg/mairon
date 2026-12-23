//! Opt-in consumer-side cursor persistence. The bus never owns this file.
use crate::{parse_read_request, pull_with_reader, snapshot, LockGuard, PullFilter};
use sha2::{Digest, Sha256};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::os::fd::AsRawFd;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

static TEMP_ID: AtomicU64 = AtomicU64::new(0);
const MAX_CURSOR_BYTES: u64 = 256;

fn digest(bytes: &[u8]) -> String {
    Sha256::digest(bytes).iter().map(|b| format!("{b:02x}")).collect()
}

fn board_identity(board: &Path) -> Result<(u64, u64), String> {
    let meta = fs::metadata(board).map_err(|_| "cannot inspect bus directory")?;
    if !meta.is_dir() { return Err("bus must be a directory".into()); }
    Ok((meta.dev(), meta.ino()))
}

fn scope_id(board: &Path, identity: (u64, u64), filter: &PullFilter, reader: &str) -> String {
    let mut bytes = Vec::from(b"mairon-cursor-v1\0".as_slice());
    for part in [board.as_os_str().as_bytes(), reader.as_bytes(),
        filter.lane.as_deref().unwrap_or("").as_bytes(),
        filter.pr_or_bead.as_deref().unwrap_or("").as_bytes()] {
        bytes.extend_from_slice(part);
        bytes.push(0);
    }
    bytes.extend_from_slice(&identity.0.to_be_bytes());
    bytes.extend_from_slice(&identity.1.to_be_bytes());
    digest(&bytes)
}

fn record(scope: &str, cursor: u64) -> String {
    let prefix = format!("v1 {scope} {cursor}");
    format!("{prefix} {}\n", digest(prefix.as_bytes()))
}

fn load_cursor(path: &Path, scope: &str) -> Result<Option<u64>, String> {
    let file = match OpenOptions::new().read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(path) {
        Ok(file) => file,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(_) => return Err("cannot open caller cursor".into()),
    };
    if !file.metadata().map_err(|_| "cannot inspect caller cursor")?.is_file() {
        return Err("caller cursor must be a regular file".into());
    }
    let mut raw = String::new();
    file.take(MAX_CURSOR_BYTES + 1).read_to_string(&mut raw)
        .map_err(|_| "invalid caller cursor bytes")?;
    let cursor: u64 = raw.split(' ').nth(2).and_then(|s| s.parse().ok())
        .ok_or("invalid caller cursor record")?;
    // Exact canonical bytes verify version, scope, number, digest, framing,
    // and absence of duplicate/extra fields. No malformed state is a reset.
    if raw.len() as u64 > MAX_CURSOR_BYTES || raw != record(scope, cursor) {
        return Err("caller cursor corrupt or scope mismatch".into());
    }
    Ok(Some(cursor))
}

fn sibling(path: &Path, suffix: &str) -> PathBuf {
    let mut name = path.file_name().expect("validated cursor filename").to_os_string();
    name.push(suffix);
    path.with_file_name(name)
}

fn save_cursor(path: &Path, scope: &str, cursor: u64) -> Result<(), String> {
    let temp = sibling(path, &format!(".tmp.{}.{}", std::process::id(), TEMP_ID.fetch_add(1, Ordering::Relaxed)));
    save_cursor_at_temp(path, &temp, scope, cursor)
}

fn save_cursor_at_temp(path: &Path, temp: &Path, scope: &str, cursor: u64) -> Result<(), String> {
    let mut file = OpenOptions::new().write(true).create_new(true).mode(0o600)
        .open(temp).map_err(|_| "cannot create caller cursor temporary file")?;
    let saved = (|| {
        file.write_all(record(scope, cursor).as_bytes()).map_err(|_| "cannot write caller cursor")?;
        file.sync_all().map_err(|_| "cannot sync caller cursor")?;
        fs::rename(temp, path).map_err(|_| "cannot replace caller cursor")?;
        Ok::<(), &str>(())
    })();
    if saved.is_err() {
        let _ = fs::remove_file(temp);
        return saved.map_err(String::from);
    }
    // If this fails after rename, the new complete record is visible but its
    // durability is uncertain. Never automatically reset or retry the read.
    File::open(path.parent().expect("canonical cursor parent"))
        .and_then(|dir| dir.sync_all())
        .map_err(|_| "caller cursor replaced; directory sync failed (durability uncertain)".into())
}

/// Explicit caller-side read. JSON names lane and/or exact PR/bead and a
/// required per-session reader, not op/after. The caller chooses a dedicated
/// *.cursor file in an existing directory outside the board. A missing file
/// starts a snapshot; an invalid file, missing/replaced board with a saved
/// cursor, or damaged board fails closed. Scope binds canonical path plus
/// directory device/inode; in-place log rollback or eventual inode reuse
/// cannot be distinguished. After an operator restore, choose a new cursor.
/// Cooperating consumers serialize by cursor path. Output must be completely
/// written and flushed before atomic replacement; a crash after output but
/// before replacement may replay notes, never skip them.
pub fn consume<W: Write>(dir: &Path, path: &Path, raw: &str, now_ms: u64, out: &mut W) -> Result<(), String> {
    let (_, mut filter, reader) = parse_read_request(raw, true)?;
    let reader = reader.ok_or("missing caller reader")?;
    let name = path.file_name().filter(|n| n.as_bytes().ends_with(b".cursor"))
        .ok_or("caller cursor filename must end in .cursor")?;
    let parent = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(Path::new("."));
    let parent = parent.canonicalize().map_err(|_| "caller cursor directory must exist")?;
    let path = parent.join(name);
    let board = match dir.canonicalize() {
        Ok(board) => board,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            match fs::symlink_metadata(&path) {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {},
                _ => return Err("saved cursor requires its existing bus directory".into()),
            }
            fs::create_dir_all(dir).map_err(|_| "cannot create bus directory")?;
            dir.canonicalize().map_err(|_| "cannot resolve bus directory")?
        }
        Err(_) => return Err("cannot resolve bus directory".into()),
    };
    if parent.starts_with(&board) {
        return Err("caller cursor must be outside bus directory".into());
    }
    let lock = OpenOptions::new().read(true).write(true).create(true).truncate(false)
        .mode(0o600).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(sibling(&path, ".lock")).map_err(|_| "cannot open caller cursor lock")?;
    if !lock.metadata().map_err(|_| "cannot inspect caller cursor lock")?.is_file() {
        return Err("caller cursor lock must be a regular file".into());
    }
    // SAFETY: lock is an owned descriptor, held across read, output and save.
    if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX) } != 0 {
        return Err("cannot lock caller cursor".into());
    }
    let _guard = LockGuard(lock);
    let identity = board_identity(&board)?;
    let scope = scope_id(&board, identity, &filter, &reader);
    let old = load_cursor(&path, &scope)?;
    let (text, next) = if let Some(after) = old {
        filter.after = after;
        let result = pull_with_reader(&board, &filter, Some(&reader), now_ms)?;
        if result.damaged != 0 || result.cursor < after
            || ((!result.cards.is_empty() || !result.claims.is_empty()) && result.cursor == after) {
            return Err("unsafe incremental cursor; inspect board before retry".into());
        }
        (result.format(), result.cursor)
    } else {
        let result = snapshot(&board, &filter, Some(&reader), now_ms)?;
        // Snapshot marks cursor conflicts as damage and cursor zero.
        if result.damaged != 0 {
            return Err("unsafe snapshot cursor; inspect board before retry".into());
        }
        if result.item_count == 0 && result.omitted == 0 {
            (String::new(), result.cursor)
        } else {
            (result.text, result.cursor)
        }
    };
    if board_identity(&board)? != identity {
        return Err("bus directory changed during read; cursor unchanged".into());
    }
    if text.is_empty() {
        return Ok(());
    }
    out.write_all(text.as_bytes()).and_then(|_| out.flush())
        .map_err(|_| "caller output failed; cursor unchanged")?;
    if board_identity(&board)? != identity {
        return Err("bus directory changed after output; cursor unchanged".into());
    }
    if old != Some(next) {
        save_cursor(&path, &scope, next)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn temp_collision_preserves_previous_cursor_and_foreign_temp() {
        let dir = std::env::temp_dir().join(format!("mairon-cursor-save-{}-{}", std::process::id(), TEMP_ID.fetch_add(1, Ordering::Relaxed)));
        fs::create_dir(&dir).unwrap();
        let path = dir.join("session.cursor");
        let temp = dir.join("already-exists");
        save_cursor(&path, "scope", 7).unwrap();
        let old = fs::read(&path).unwrap();
        fs::write(&temp, b"foreign").unwrap();
        assert!(save_cursor_at_temp(&path, &temp, "scope", 8).is_err());
        assert_eq!(fs::read(&path).unwrap(), old);
        assert_eq!(fs::read(&temp).unwrap(), b"foreign");
        assert_eq!(load_cursor(&path, "scope").unwrap(), Some(7));
        fs::remove_dir_all(dir).unwrap();
    }
}
