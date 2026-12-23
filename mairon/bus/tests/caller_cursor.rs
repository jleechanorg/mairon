//! Caller-owned durable cursor: actual CLI plus deterministic failure paths.
use mairon_bus::{cursor::consume, post_json};
use serde_json::json;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};

static ID: AtomicU64 = AtomicU64::new(0);
const NOW: u64 = 1_790_000_000_000;
const SCOPE: &str = r#"{"lane":"review","reader":"session-1"}"#;
struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let path = std::env::temp_dir().join(format!("mairon-cursor-{}-{}", std::process::id(), ID.fetch_add(1, Ordering::Relaxed)));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
    fn board(&self) -> PathBuf { self.0.join("board") }
    fn cursor(&self) -> PathBuf { self.0.join("session.cursor") }
}
impl Drop for Fixture {
    fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
}
fn post(dir: &Path, lane: &str, body: &str, now: u64) {
    post_json(dir, &json!({"from":"fixture","seat_class":"local","lane":lane,"kind":"fact","body":body}).to_string(), now).unwrap();
}
fn consume_text(f: &Fixture, scope: &str, time: u64) -> Result<String, String> {
    let mut out = Vec::new();
    consume(&f.board(), &f.cursor(), scope, time, &mut out)?;
    Ok(String::from_utf8(out).unwrap())
}
fn cli(f: &Fixture, scope: &str) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_mairon-bus"))
        .args(["consume", "--dir"]).arg(f.board()).arg("--cursor-file").arg(f.cursor())
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().unwrap();
    child.stdin.take().unwrap().write_all(scope.as_bytes()).unwrap();
    child.wait_with_output().unwrap()
}

#[test]
fn cli_restarts_with_same_scope_and_only_returns_new_notes() {
    let f = Fixture::new();
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as u64;
    let empty = cli(&f, SCOPE);
    assert!(empty.status.success() && empty.stdout.is_empty() && !f.cursor().exists());
    post(&f.board(), "review", "first", now);
    let first = cli(&f, SCOPE);
    assert!(first.status.success(), "{}", String::from_utf8_lossy(&first.stderr));
    assert!(String::from_utf8(first.stdout).unwrap().contains("first"));
    let old = fs::read(f.cursor()).unwrap();
    assert!(cli(&f, SCOPE).stdout.is_empty());
    assert_eq!(fs::read(f.cursor()).unwrap(), old);
    post(&f.board(), "other", "unrelated", now + 1);
    post(&f.board(), "review", "second", now + 2);
    let second = cli(&f, SCOPE);
    assert!(second.status.success());
    let text = String::from_utf8(second.stdout).unwrap();
    assert!(text.contains("second") && !text.contains("first") && !text.contains("unrelated"));
    assert_ne!(fs::read(f.cursor()).unwrap(), old);
    let again = cli(&f, SCOPE);
    assert!(again.status.success() && again.stdout.is_empty());
}

#[test]
fn scope_mismatch_and_corrupt_record_never_bootstrap_or_write() {
    let f = Fixture::new();
    post(&f.board(), "review", "first", NOW);
    consume_text(&f, SCOPE, NOW).unwrap();
    let old = fs::read(f.cursor()).unwrap();
    for wrong in [
        r#"{"lane":"other","reader":"session-1"}"#,
        r#"{"lane":"review","reader":"session-2"}"#,
        r#"{"lane":"review","reader":"session-1","pr_or_bead":"bd-7q7u"}"#,
        r#"{"lane":"review","reader":"session-1","after":0}"#,
        r#"{"lane":"review","reader":"session-1","op":"snapshot"}"#,
        r#"{"lane":"review","reader":"session-1","reader":"session-2"}"#,
        r#"{"lane":"review"}"#,
    ] {
        let mut out = Vec::new();
        assert!(consume(&f.board(), &f.cursor(), wrong, NOW, &mut out).is_err());
        assert!(out.is_empty());
        assert_eq!(fs::read(f.cursor()).unwrap(), old);
    }
    let other = f.0.join("different-board");
    post(&other, "review", "other-board", NOW);
    assert!(consume(&other, &f.cursor(), SCOPE, NOW, &mut Vec::new()).is_err());
    assert_eq!(fs::read(f.cursor()).unwrap(), old);
    let corrupt = String::from_utf8(old).unwrap().replace(&NOW.to_string(), &(NOW + 1).to_string());
    fs::write(f.cursor(), &corrupt).unwrap();
    assert!(consume_text(&f, SCOPE, NOW).is_err());
    assert_eq!(fs::read_to_string(f.cursor()).unwrap(), corrupt);
    let out = cli(&f, SCOPE);
    assert!(!out.status.success() && out.stdout.is_empty());
}

#[test]
fn write_and_flush_failures_do_not_advance_or_lose_replay() {
    struct Broken { remaining: usize }
    impl Write for Broken {
        fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
            if self.remaining == 0 { return Err(io::ErrorKind::BrokenPipe.into()); }
            let n = self.remaining.min(bytes.len()); self.remaining -= n; Ok(n)
        }
        fn flush(&mut self) -> io::Result<()> { Err(io::ErrorKind::BrokenPipe.into()) }
    }
    let f = Fixture::new();
    post(&f.board(), "review", "first", NOW);
    assert!(consume(&f.board(), &f.cursor(), SCOPE, NOW, &mut Broken { remaining: 2 }).is_err());
    assert!(!f.cursor().exists());
    consume_text(&f, SCOPE, NOW).unwrap();
    let old = fs::read(f.cursor()).unwrap();
    post(&f.board(), "review", "second", NOW + 1);
    for remaining in [2, usize::MAX] {
        assert!(consume(&f.board(), &f.cursor(), SCOPE, NOW + 1, &mut Broken { remaining }).is_err());
        assert_eq!(fs::read(f.cursor()).unwrap(), old);
    }
    assert!(consume_text(&f, SCOPE, NOW + 1).unwrap().contains("second"));
}

#[test]
fn tied_or_damaged_board_never_advances_cursor() {
    let f = Fixture::new();
    post(&f.board(), "review", "first", NOW);
    consume_text(&f, SCOPE, NOW).unwrap();
    let old = fs::read(f.cursor()).unwrap();
    post(&f.board(), "review", "second", NOW + 1);
    let log = fs::read_dir(f.board()).unwrap().map(|e| e.unwrap().path())
        .find(|p| p.file_name().unwrap().to_string_lossy().starts_with("bus-")).unwrap();
    let good = fs::read_to_string(&log).unwrap();
    fs::write(&log, good.replace(&(NOW + 1).to_string(), &NOW.to_string())).unwrap();
    assert!(consume_text(&f, SCOPE, NOW + 1).is_err());
    let new_path = f.0.join("new.cursor");
    let mut out = Vec::new();
    assert!(consume(&f.board(), &new_path, SCOPE, NOW + 1, &mut out).is_err());
    assert!(!new_path.exists() && out.is_empty());
    fs::write(&log, format!("{good}broken\n")).unwrap();
    assert!(consume_text(&f, SCOPE, NOW + 1).is_err());
    assert_eq!(fs::read(f.cursor()).unwrap(), old);
    let out = consume(&f.board(), &f.board().join("inside.cursor"), SCOPE, NOW + 1, &mut Vec::new());
    assert!(out.is_err());
    assert!(!f.board().join("inside.cursor").exists());
}

#[test]
fn concurrent_same_cursor_readers_emit_new_page_once() {
    let f = Fixture::new();
    post(&f.board(), "review", "first", NOW);
    consume_text(&f, SCOPE, NOW).unwrap();
    post(&f.board(), "review", "second", NOW + 1);
    let barrier = std::sync::Barrier::new(2);
    std::thread::scope(|s| {
        let f = &f;
        let barrier = &barrier;
        let a = s.spawn(move || { barrier.wait(); consume_text(f, SCOPE, NOW + 1).unwrap() });
        let b = s.spawn(move || { barrier.wait(); consume_text(f, SCOPE, NOW + 1).unwrap() });
        let pages = [a.join().unwrap(), b.join().unwrap()];
        assert_eq!(pages.iter().filter(|p| p.contains("second")).count(), 1);
        assert_eq!(pages.iter().filter(|p| p.is_empty()).count(), 1);
    });
    assert!(consume_text(&f, SCOPE, NOW + 1).unwrap().is_empty());
}

#[test]
fn missing_or_replaced_board_at_same_path_rejects_saved_cursor() {
    let f = Fixture::new();
    post(&f.board(), "review", "first", NOW);
    consume_text(&f, SCOPE, NOW).unwrap();
    let old = fs::read(f.cursor()).unwrap();
    // Keep the old inode alive so this is a distinct board incarnation.
    fs::rename(f.board(), f.0.join("retired-board")).unwrap();
    let mut out = Vec::new();
    assert!(consume(&f.board(), &f.cursor(), SCOPE, NOW + 1, &mut out).is_err());
    assert!(out.is_empty() && !f.board().exists());
    assert_eq!(fs::read(f.cursor()).unwrap(), old);
    post(&f.board(), "review", "new-board", NOW + 1);
    assert!(consume(&f.board(), &f.cursor(), SCOPE, NOW + 1, &mut out).is_err());
    assert!(out.is_empty());
    assert_eq!(fs::read(f.cursor()).unwrap(), old);
    let result = cli(&f, SCOPE);
    assert!(!result.status.success() && result.stdout.is_empty());
}
