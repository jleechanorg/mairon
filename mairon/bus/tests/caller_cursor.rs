//! Caller-owned durable cursor: actual CLI plus deterministic failure paths.
use mairon_bus::{cursor::consume, post_json, Card, MAX_PULL_CARDS, MAX_SNAPSHOT_BYTES, PULL_HEADER};
use std::collections::BTreeSet;
use serde_json::json;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Output, Stdio};
use std::time::{Duration, Instant};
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
fn cli_truncated_priority_snapshot_drains_every_eligible_note_across_restarts() {
    let f = Fixture::new();
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as u64;
    let subject = format!("example/repo#42@{}", "a".repeat(40));
    let stale = format!("example/repo#42@{}", "b".repeat(40));
    let scope = json!({"lane":"review","reader":"session-paged","pr_or_bead":subject}).to_string();
    let add = |lane: &str, pr: Option<&str>, kind: &str, body: &str, ttl: u64, at: u64| -> Card {
        post_json(&f.board(), &json!({"from":"fixture","seat_class":"local","lane":lane,
            "pr_or_bead":pr,"kind":kind,"body":body,"ttl":ttl}).to_string(), at).unwrap()
    };
    let expired = add("review", Some(&subject), "fact", "expired-fixture", 1, now - 60_000);
    let mut eligible = Vec::new();
    for i in 0..(4 * MAX_PULL_CARDS + 3) {
        let body = format!("eligible-{i:02} {}", "x".repeat(250));
        eligible.push(add("review", None, "fact", &body, 21_600, now));
    }
    let excluded = add("other", None, "fact", "excluded-lane", 21_600, now);
    let wrong_head = add("review", Some(&stale), "fact", "excluded-stale-head", 21_600, now);
    // Matching subject (not lane) also qualifies. This late blocker jumps
    // ahead of older facts in the byte-limited priority snapshot.
    let blocker = add("other", Some(&subject), "blocker", &format!("priority-blocker {}", "y".repeat(220)), 21_600, now);
    eligible.push(blocker.clone());
    assert!(eligible.iter().map(|c| c.render().len() + 1).sum::<usize>() > MAX_SNAPSHOT_BYTES);

    let read_cursor = || -> u64 {
        fs::read_to_string(f.cursor()).unwrap().split_whitespace().nth(2).unwrap().parse().unwrap()
    };
    let read_page = |out: Output, count_key: &str| -> (Vec<String>, u64, usize) {
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
        let text = String::from_utf8(out.stdout).unwrap();
        assert!(!text.contains(&expired.render()) && !text.contains(&excluded.render()) && !text.contains(&wrong_head.render()));
        let mut lines: Vec<_> = text.lines().collect();
        assert_eq!(lines.remove(0), PULL_HEADER);
        let footer = lines.pop().unwrap();
        let mut fields = footer.split_whitespace();
        let cursor: u64 = fields.next().unwrap().strip_prefix("cursor=").unwrap().parse().unwrap();
        let count: usize = fields.next().unwrap().strip_prefix(count_key).unwrap().parse().unwrap();
        assert!(fields.next().is_none(), "unexpected footer: {footer}");
        (lines.into_iter().map(str::to_owned).collect(), cursor, count)
    };

    let snapshot = cli(&f, &scope);
    assert!(snapshot.stdout.len() <= MAX_SNAPSHOT_BYTES);
    let (initial, mut cursor, omitted) = read_page(snapshot, "omitted=");
    assert_eq!(initial.first(), Some(&blocker.render()), "priority note displayed first");
    assert_eq!(omitted, eligible.len() - initial.len());
    assert!(omitted > MAX_PULL_CARDS, "fixture must require multiple pulls");
    let mut seen: BTreeSet<_> = initial.into_iter().collect();
    let oldest_omitted = eligible.iter().filter(|c| !seen.contains(&c.render())).map(|c| c.ts).min().unwrap();
    assert_eq!(cursor, oldest_omitted - 1);
    assert_eq!(cursor, read_cursor());
    assert!(cursor < blocker.ts, "priority snapshot deliberately permits replay");

    let mut pages = 0;
    let mut duplicate_blocker = false;
    // Each cli() spawns a new process; the only continuation state is the
    // same caller cursor file and exact scope. Interleave one new event.
    loop {
        assert!(pages <= eligible.len(), "bounded drain did not terminate");
        let output = cli(&f, &scope);
        if output.stdout.is_empty() {
            assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
            break;
        }
        let (rows, next, more) = read_page(output, "more=");
        let pending: Vec<_> = eligible.iter().filter(|c| c.ts > cursor).collect();
        assert_eq!(rows, pending.iter().take(MAX_PULL_CARDS).map(|c| c.render()).collect::<Vec<_>>());
        assert_eq!(more, pending.len().saturating_sub(MAX_PULL_CARDS));
        assert!(next > cursor);
        assert_eq!(next, pending.iter().take(MAX_PULL_CARDS).last().unwrap().ts);
        assert_eq!(read_cursor(), next);
        cursor = next;
        for row in rows {
            if row == blocker.render() && seen.contains(&row) { duplicate_blocker = true; }
            seen.insert(row);
        }
        pages += 1;
        if pages == 1 {
            let interleaved = add("review", Some(&subject), "fact", "arrived-between-processes", 21_600, now);
            assert!(interleaved.ts > cursor);
            eligible.push(interleaved);
        }
    }
    assert!(pages >= 3);
    assert!(duplicate_blocker, "at-least-once snapshot replay is intentional");
    assert_eq!(seen, eligible.iter().map(|c| c.render()).collect::<BTreeSet<_>>());
    let final_record = fs::read(f.cursor()).unwrap();
    assert_eq!(read_cursor(), eligible.last().unwrap().ts);
    let empty = cli(&f, &scope);
    assert!(empty.status.success() && empty.stdout.is_empty());
    assert_eq!(fs::read(f.cursor()).unwrap(), final_record);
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

// These small-output CLI probes must not hang the entire suite if a lock or
// child protocol regresses. Child ownership starts before stdin is written.
const CHILD_TIMEOUT: Duration = Duration::from_secs(15);
struct BoundedChild(Option<Child>);
impl BoundedChild {
    fn spawn(f: &Fixture, scope: &str, stdout: Stdio) -> Self {
        let mut owned = Self(Some(Command::new(env!("CARGO_BIN_EXE_mairon-bus"))
            .args(["consume", "--dir"]).arg(f.board()).arg("--cursor-file").arg(f.cursor())
            .stdin(Stdio::piped()).stdout(stdout).stderr(Stdio::piped()).spawn().unwrap()));
        owned.child().stdin.take().unwrap().write_all(scope.as_bytes()).unwrap();
        owned
    }
    fn child(&mut self) -> &mut Child { self.0.as_mut().unwrap() }
    fn finish(mut self) -> Output {
        until("CLI completion", || self.child().try_wait().unwrap().is_some());
        self.0.take().unwrap().wait_with_output().unwrap()
    }
}
impl Drop for BoundedChild {
    fn drop(&mut self) {
        if let Some(child) = self.0.as_mut() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}
fn until(label: &str, mut condition: impl FnMut() -> bool) {
    let deadline = Instant::now() + CHILD_TIMEOUT;
    while !condition() {
        assert!(Instant::now() < deadline, "timed out waiting for {label}");
        std::thread::sleep(Duration::from_millis(10));
    }
}
fn bounded_cli(f: &Fixture, scope: &str) -> Output {
    BoundedChild::spawn(f, scope, Stdio::piped()).finish()
}

#[test]
fn real_cli_refuses_wrong_scope_and_corrupt_cursor_without_replacement() {
    let f = Fixture::new();
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as u64;
    post(&f.board(), "review", "first-fixture", now);
    let first = bounded_cli(&f, SCOPE);
    assert!(first.status.success() && first.stderr.is_empty());
    let original = fs::read(f.cursor()).unwrap();
    post(&f.board(), "review", "second-fixture", now + 1);
    let board_bytes = || -> std::collections::BTreeMap<PathBuf, Vec<u8>> {
        fs::read_dir(f.board()).unwrap().map(|entry| {
            let p = entry.unwrap().path();
            (p.clone(), fs::read(p).unwrap())
        }).collect()
    };
    let before = board_bytes();
    let reject = |scope: &str, expected: &[u8]| {
        let result = bounded_cli(&f, scope);
        assert_eq!(result.status.code(), Some(1));
        assert!(result.stdout.is_empty());
        assert_eq!(result.stderr.as_slice(), b"error: caller cursor corrupt or scope mismatch\n");
        assert_eq!(fs::read(f.cursor()).unwrap(), expected);
        assert_eq!(board_bytes(), before, "rejected read must not append a board record");
    };
    for wrong in [
        r#"{"lane":"other","reader":"session-1"}"#,
        r#"{"lane":"review","reader":"session-2"}"#,
        r#"{"lane":"review","reader":"session-1","pr_or_bead":"bd-7q7u"}"#,
    ] {
        reject(wrong, &original);
    }

    let mut corrupt = original.clone();
    let index = corrupt.len() - 2; // final hex digest digit, before newline
    corrupt[index] = if corrupt[index] == b'0' { b'1' } else { b'0' };
    fs::write(f.cursor(), &corrupt).unwrap();
    reject(SCOPE, &corrupt);

    // The test owner restores the original valid record; the unsent note is
    // still available, and the successful continuation advances it once.
    fs::write(f.cursor(), &original).unwrap();
    let recovered = bounded_cli(&f, SCOPE);
    assert!(recovered.status.success() && recovered.stderr.is_empty());
    let text = String::from_utf8(recovered.stdout).unwrap();
    assert!(text.contains("second-fixture") && !text.contains("first-fixture"));
    let saved = fs::read(f.cursor()).unwrap();
    assert_ne!(saved, original);
    let empty = bounded_cli(&f, SCOPE);
    assert!(empty.status.success() && empty.stdout.is_empty() && empty.stderr.is_empty());
    assert_eq!(fs::read(f.cursor()).unwrap(), saved);
}

// The Linux hosted bus suite can witness actual kernel lock ownership and a
// blocked peer, not merely two processes launched near one another. The
// holder blocks at its real output write while still owning the cursor lock.
#[cfg(target_os = "linux")]
#[test]
fn real_cli_peer_waits_for_held_cursor_flock_then_observes_saved_progress() {
    use std::io::{ErrorKind, Read};
    use std::os::fd::{AsRawFd, FromRawFd};
    use std::os::unix::fs::MetadataExt;

    let f = Fixture::new();
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as u64;
    post(&f.board(), "review", "first-fixture", now);
    let first = bounded_cli(&f, SCOPE);
    assert!(first.status.success() && first.stderr.is_empty());
    let old = fs::read(f.cursor()).unwrap();
    let note = post_json(&f.board(), &json!({"from":"fixture","seat_class":"local",
        "lane":"review","kind":"fact","body":"second-fixture"}).to_string(), now + 1).unwrap();

    // Fill a private pipe before the holder starts, then make its write end
    // blocking. No dependence on stdout capacity or a scheduler sleep.
    let mut fds = [-1; 2];
    assert_eq!(unsafe { libc::pipe2(fds.as_mut_ptr(), libc::O_CLOEXEC | libc::O_NONBLOCK) }, 0);
    // SAFETY: successful pipe2 returned two distinct owned descriptors.
    let mut read_end = unsafe { fs::File::from_raw_fd(fds[0]) };
    let mut write_end = unsafe { fs::File::from_raw_fd(fds[1]) };
    let cap = unsafe { libc::fcntl(write_end.as_raw_fd(), libc::F_GETPIPE_SZ) };
    assert!((1..=1024 * 1024).contains(&cap));
    let prefix = vec![b'~'; cap as usize];
    write_end.write_all(&prefix).unwrap();
    let flags = unsafe { libc::fcntl(write_end.as_raw_fd(), libc::F_GETFL) };
    assert!(flags >= 0);
    assert_eq!(unsafe { libc::fcntl(write_end.as_raw_fd(), libc::F_SETFL, flags & !libc::O_NONBLOCK) }, 0);

    let mut holder = BoundedChild::spawn(&f, SCOPE, Stdio::from(write_end));
    let holder_pid = holder.child().id();
    let inode = fs::metadata(f.0.join("session.cursor.lock")).unwrap().ino();
    let lock_seen = |pid: u32, waiting: bool| {
        // Inspect only records belonging to our two synthetic children and
        // our exact private lock inode. Never report other process records.
        let locks = fs::read_to_string("/proc/locks").unwrap();
        locks.lines().any(|line| {
            let fields: Vec<_> = line.split_whitespace().collect();
            let blocked = fields.get(1) == Some(&"->");
            let offset = if blocked { 2 } else { 1 };
            blocked == waiting && fields.get(offset..offset + 3) == Some(&["FLOCK", "ADVISORY", "WRITE"][..])
                && fields.get(offset + 3).and_then(|s| s.parse::<u32>().ok()) == Some(pid)
                && fields.get(offset + 4).and_then(|s| s.rsplit(':').next())
                    .and_then(|s| s.parse::<u64>().ok()) == Some(inode)
        })
    };
    until("holder kernel flock", || {
        assert!(holder.child().try_wait().unwrap().is_none(), "holder exited before contention");
        lock_seen(holder_pid, false)
    });
    let mut peer = BoundedChild::spawn(&f, SCOPE, Stdio::piped());
    let peer_pid = peer.child().id();
    until("peer waiting on exact cursor flock", || {
        assert!(holder.child().try_wait().unwrap().is_none());
        assert!(peer.child().try_wait().unwrap().is_none(), "peer bypassed cursor flock");
        lock_seen(holder_pid, false) && lock_seen(peer_pid, true)
    });
    assert_eq!(fs::read(f.cursor()).unwrap(), old, "cursor advanced before output drained");

    // Drain the private pipe with a deadline. This unblocks holder's real
    // stdout write, which must flush/save before peer re-reads the cursor.
    let mut received = Vec::new();
    let mut chunk = [0; 4096];
    until("holder pipe EOF", || match read_end.read(&mut chunk) {
        Ok(0) => true,
        Ok(n) => {
            received.extend_from_slice(&chunk[..n]);
            assert!(received.len() <= prefix.len() + MAX_SNAPSHOT_BYTES);
            false
        }
        Err(error) if error.kind() == ErrorKind::WouldBlock || error.kind() == ErrorKind::Interrupted => false,
        Err(error) => panic!("holder pipe read: {error}"),
    });
    let done = holder.finish();
    assert!(done.status.success() && done.stdout.is_empty() && done.stderr.is_empty());
    assert!(received.starts_with(&prefix));
    let text = String::from_utf8(received.split_off(prefix.len())).unwrap();
    let expected = format!("{PULL_HEADER}\n{}\ncursor={} more=0\n", note.render(), note.ts);
    assert_eq!(text, expected);
    let after = peer.finish();
    assert!(after.status.success() && after.stdout.is_empty() && after.stderr.is_empty(),
        "same-cursor peer must not replay the holder's completed page");
    let saved = fs::read(f.cursor()).unwrap();
    assert_ne!(saved, old);
    assert_eq!(std::str::from_utf8(&saved).unwrap().split_whitespace().nth(2).unwrap().parse::<u64>().unwrap(), note.ts);
    let empty = bounded_cli(&f, SCOPE);
    assert!(empty.status.success() && empty.stdout.is_empty() && empty.stderr.is_empty());
    assert_eq!(fs::read(f.cursor()).unwrap(), saved);
}

#[test]
fn duplicate_post_and_failed_flush_replay_keep_stable_consumer_identity() {
    struct FailedFlush(Vec<u8>);
    impl Write for FailedFlush {
        fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
            self.0.extend_from_slice(bytes);
            Ok(bytes.len())
        }
        fn flush(&mut self) -> io::Result<()> { Err(io::ErrorKind::BrokenPipe.into()) }
    }
    let f = Fixture::new();
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
        .unwrap().as_millis() as u64;
    let raw = |reference: &str| json!({"from":"fixture","seat_class":"local",
        "lane":"review","kind":"fact","body":"same body","artifact_ref":reference}).to_string();
    let logs = || -> std::collections::BTreeMap<PathBuf, Vec<u8>> {
        fs::read_dir(f.board()).unwrap().map(|entry| entry.unwrap().path())
            .filter(|path| path.file_name().unwrap().to_str().is_some_and(|name|
                name.starts_with("bus-") && name.ends_with(".jsonl")))
            .map(|path| (path.clone(), fs::read(path).unwrap())).collect()
    };
    let read_row = |bytes: Vec<u8>, expected: &Card| -> String {
        let text = String::from_utf8(bytes).unwrap();
        let mut lines = text.lines();
        assert_eq!(lines.next(), Some(PULL_HEADER));
        let row = lines.next().unwrap();
        assert_eq!(row, expected.render());
        assert!(lines.next().unwrap().starts_with(&format!("cursor={} ", expected.ts)));
        assert!(lines.next().is_none());
        row.strip_prefix('[').unwrap().split_once(']').unwrap().0.to_owned()
    };
    let first = post_json(&f.board(), &raw("first-ref"), now).unwrap();
    let first_output = bounded_cli(&f, SCOPE);
    assert!(first_output.status.success() && first_output.stderr.is_empty());
    let mut seen = BTreeSet::from([read_row(first_output.stdout, &first)]);
    let before = logs();
    assert!(!before.is_empty());
    let old_cursor = fs::read(f.cursor()).unwrap();
    let dup = post_json(&f.board(), &raw("first-ref"), now + 1).unwrap();
    assert_eq!(first, dup);
    assert_eq!(logs(), before);
    let empty = bounded_cli(&f, SCOPE);
    assert!(empty.status.success() && empty.stdout.is_empty() && empty.stderr.is_empty());
    assert_eq!(fs::read(f.cursor()).unwrap(), old_cursor);

    let distinct = post_json(&f.board(), &raw("different-ref"), now + 2).unwrap();
    assert_ne!(first.id, distinct.id);
    assert!(distinct.ts > first.ts);
    let output = bounded_cli(&f, SCOPE);
    assert!(output.status.success() && output.stderr.is_empty());
    assert!(seen.insert(read_row(output.stdout, &distinct)));
    let cursor = fs::read(f.cursor()).unwrap();
    let third = post_json(&f.board(), &raw("replayed-ref"), now + 3).unwrap();
    let mut failed = FailedFlush(Vec::new());
    assert_eq!(consume(&f.board(), &f.cursor(), SCOPE, now + 3, &mut failed).unwrap_err(),
        "caller output failed; cursor unchanged");
    assert_eq!(fs::read(f.cursor()).unwrap(), cursor);
    let failed_id = read_row(failed.0.clone(), &third);
    assert!(seen.insert(failed_id.clone()));
    let replay = bounded_cli(&f, SCOPE);
    assert!(replay.status.success() && replay.stderr.is_empty());
    assert_eq!(replay.stdout, failed.0);
    let replay_id = read_row(replay.stdout, &third);
    assert_eq!(replay_id, failed_id);
    assert!(!seen.insert(replay_id)); // intentional replay, caller dedupes event ID
    assert_eq!(seen, BTreeSet::from([first.id, distinct.id, third.id]));
    assert_ne!(fs::read(f.cursor()).unwrap(), cursor);
    let settled = fs::read(f.cursor()).unwrap();
    let empty = bounded_cli(&f, SCOPE);
    assert!(empty.status.success() && empty.stdout.is_empty() && empty.stderr.is_empty());
    assert_eq!(fs::read(f.cursor()).unwrap(), settled);
}

#[test]
fn real_cli_refuses_symlink_cursor_and_lock_without_touching_targets() {
    use std::os::unix::fs::symlink;
    for is_lock in [false, true] {
        let f = Fixture::new();
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as u64;
        post(&f.board(), "review", "first-fixture", now);
        assert!(bounded_cli(&f, SCOPE).status.success());
        let record = fs::read(f.cursor()).unwrap();
        post(&f.board(), "review", "second-fixture", now + 1);
        let path = if is_lock { f.0.join("session.cursor.lock") } else { f.cursor() };
        let target = f.0.join("private-fixture-target");
        fs::rename(&path, &target).unwrap();
        symlink(&target, &path).unwrap();
        let target_before = fs::read(&target).unwrap();
        let board_bytes = || -> std::collections::BTreeMap<PathBuf, Vec<u8>> {
            fs::read_dir(f.board()).unwrap().map(|entry| {
                let p = entry.unwrap().path();
                (p.clone(), fs::read(p).unwrap())
            }).collect()
        };
        let before = board_bytes();

        let rejected = bounded_cli(&f, SCOPE);
        assert_eq!(rejected.status.code(), Some(1));
        assert!(rejected.stdout.is_empty());
        let expected = if is_lock { "error: cannot open caller cursor lock\n" }
            else { "error: cannot open caller cursor\n" };
        assert_eq!(rejected.stderr, expected.as_bytes());
        assert!(fs::symlink_metadata(&path).unwrap().file_type().is_symlink());
        assert_eq!(fs::read_link(&path).unwrap(), target);
        assert_eq!(fs::read(&target).unwrap(), target_before);
        assert_eq!(fs::read(f.cursor()).unwrap(), record);
        assert_eq!(board_bytes(), before, "rejected read must not append a board record");
    }
}

// O_RDWR opening a FIFO is unspecified by POSIX; the Linux CI runner
// supports it, so both open+metadata guard branches get a deterministic witness.
#[cfg(target_os = "linux")]
#[test]
fn real_cli_refuses_fifo_cursor_and_lock_without_blocking() {
    use std::ffi::CString;
    use std::os::unix::{ffi::OsStrExt, fs::FileTypeExt};
    for is_lock in [false, true] {
        let f = Fixture::new();
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as u64;
        post(&f.board(), "review", "first-fixture", now);
        assert!(bounded_cli(&f, SCOPE).status.success());
        let record = fs::read(f.cursor()).unwrap();
        post(&f.board(), "review", "second-fixture", now + 1);
        let path = if is_lock { f.0.join("session.cursor.lock") } else { f.cursor() };
        let saved = f.0.join("saved-fixture");
        fs::rename(&path, &saved).unwrap();
        let original = fs::read(&saved).unwrap();
        let name = CString::new(path.as_os_str().as_bytes()).unwrap();
        // SAFETY: the pathname is a valid NUL-terminated string in the private
        // fixture directory, and mkfifo creates only that test entry.
        assert_eq!(unsafe { libc::mkfifo(name.as_ptr(), 0o600) }, 0);
        let board_bytes = || -> std::collections::BTreeMap<PathBuf, Vec<u8>> {
            fs::read_dir(f.board()).unwrap().map(|entry| {
                let p = entry.unwrap().path();
                (p.clone(), fs::read(p).unwrap())
            }).collect()
        };
        let before = board_bytes();

        // No feeder is present. A blocking FIFO open would hit the existing
        // watchdog, whose Drop kills and reaps only this synthetic child.
        let rejected = bounded_cli(&f, SCOPE);
        assert_eq!(rejected.status.code(), Some(1));
        assert!(rejected.stdout.is_empty());
        let expected = if is_lock { "error: caller cursor lock must be a regular file\n" }
            else { "error: caller cursor must be a regular file\n" };
        assert_eq!(rejected.stderr, expected.as_bytes());
        assert!(fs::symlink_metadata(&path).unwrap().file_type().is_fifo());
        assert_eq!(fs::read(&saved).unwrap(), original);
        if is_lock { assert_eq!(fs::read(f.cursor()).unwrap(), record); }
        else { assert_eq!(original, record); }
        assert_eq!(board_bytes(), before, "rejected read must not append a board record");
    }
}

#[test]
fn stored_content_identity_mismatch_does_not_advance_managed_cursor() {
    let f = Fixture::new();
    fs::create_dir(f.board()).unwrap();
    // Slice 1's original writer used this exact SHA-256 prefix over
    // NUL-delimited fixture/local/review/(no subject)/fact/21600/
    // legacy-fixture/(no artifact). Optional fields were omitted on disk.
    let path = f.board().join("bus-2026-09-21.jsonl");
    let legacy = r#"{"id":"45877502243d6d8c","ts":1790000000000,"from":"fixture","seat_class":"local","lane":"review","kind":"fact","ttl":21600,"body":"legacy-fixture"}"#;
    fs::write(&path, format!("{legacy}\n")).unwrap();
    assert!(consume_text(&f, SCOPE, NOW).unwrap().contains("legacy-fixture"));
    let cursor = fs::read(f.cursor()).unwrap();
    let next = post_json(&f.board(), &json!({"from":"fixture","seat_class":"local",
        "lane":"review","pr_or_bead":"bd-7q7u","kind":"fact","body":"new-fixture",
        "artifact_ref":"fixture-ref"}).to_string(), NOW + 1).unwrap();
    let good = fs::read_to_string(&path).unwrap();
    let mut records: Vec<serde_json::Value> = good.lines().map(|line|
        serde_json::from_str(line).unwrap()).collect();
    assert_eq!(records.len(), 2);
    let original = records[1].clone();
    assert_eq!(original["id"], json!(&next.id));
    for (field, value) in [("body", "changed-fixture"), ("id", "ffffffffffffffff"),
        ("pr_or_bead", "bd-other"), ("artifact_ref", "changed-ref")] {
        records[1] = original.clone();
        records[1][field] = json!(value);
        assert_ne!(records[1], original);
        let damaged = records.iter().map(serde_json::Value::to_string).collect::<Vec<_>>().join("\n") + "\n";
        fs::write(&path, &damaged).unwrap();
        let mut out = Vec::new();
        assert_eq!(consume(&f.board(), &f.cursor(), SCOPE, NOW + 1, &mut out).unwrap_err(),
            "unsafe incremental cursor; inspect board before retry", "tampered {field}");
        assert!(out.is_empty());
        assert_eq!(fs::read(f.cursor()).unwrap(), cursor);
        assert_eq!(fs::read_to_string(&path).unwrap(), damaged);
    }
    // The fixture owner restores known-good bytes. No card was changed by
    // a rejected read; read-audit telemetry may still record the damage.
    fs::write(&path, &good).unwrap();
    let recovered = consume_text(&f, SCOPE, NOW + 1).unwrap();
    assert!(recovered.contains(&next.render()) && !recovered.contains("legacy-fixture"));
    assert_ne!(fs::read(f.cursor()).unwrap(), cursor);
    assert!(consume_text(&f, SCOPE, NOW + 1).unwrap().is_empty());
    assert_eq!(fs::read_to_string(&path).unwrap(), good);
}

fn board_leaf(f: &Fixture, name: &str) -> PathBuf {
    if name.ends_with('-') {
        fs::read_dir(f.board()).unwrap().find_map(|entry| {
            let entry = entry.unwrap();
            entry.file_name().to_string_lossy().starts_with(name).then(|| entry.path())
        }).unwrap()
    } else {
        f.board().join(name)
    }
}

#[test]
fn board_leaf_symlinks_fail_closed_without_changing_targets() {
    use std::os::unix::fs::symlink;
    for name in ["bus.lock", "bus-", "claims.jsonl", "reads.lock", "reads-"] {
        let f = Fixture::new();
        post(&f.board(), "review", "first-fixture", NOW);
        fs::write(f.board().join("claims.jsonl"), b"").unwrap();
        assert!(consume_text(&f, SCOPE, NOW).unwrap().contains("first-fixture"));
        let cursor = fs::read(f.cursor()).unwrap();
        post(&f.board(), "review", "second-fixture", NOW + 1);
        let path = board_leaf(&f, name);
        let target = f.0.join("external-fixture");
        fs::rename(&path, &target).unwrap();
        symlink(&target, &path).unwrap();
        let original = fs::read(&target).unwrap();
        let mut out = Vec::new();
        assert!(consume(&f.board(), &f.cursor(), SCOPE, NOW + 1, &mut out).is_err(), "{name}");
        assert!(out.is_empty(), "{name}");
        assert_eq!(fs::read(f.cursor()).unwrap(), cursor, "{name}");
        assert_eq!(fs::read(&target).unwrap(), original, "{name}");
        assert_eq!(fs::read_link(&path).unwrap(), target, "{name}");
        if matches!(name, "bus.lock" | "bus-" | "claims.jsonl") {
            let input = json!({"from":"fixture","seat_class":"local","lane":"review",
                "kind":"fact","body":"unsafe-write-fixture"}).to_string();
            assert!(post_json(&f.board(), &input, NOW + 2).is_err(), "{name}");
            assert_eq!(fs::read(&target).unwrap(), original, "{name}");
        }
        fs::remove_file(&path).unwrap();
        fs::rename(&target, &path).unwrap();
        assert!(consume_text(&f, SCOPE, NOW + 2).unwrap().contains("second-fixture"), "{name}");
    }
}

#[cfg(target_os = "linux")]
#[test]
fn board_leaf_fifos_fail_closed_without_blocking_cli() {
    use std::ffi::CString;
    use std::os::unix::{ffi::OsStrExt, fs::FileTypeExt};
    for name in ["bus.lock", "bus-", "claims.jsonl", "reads.lock", "reads-"] {
        let f = Fixture::new();
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_millis() as u64;
        post(&f.board(), "review", "first-fixture", now);
        fs::write(f.board().join("claims.jsonl"), b"").unwrap();
        assert!(bounded_cli(&f, SCOPE).status.success());
        let cursor = fs::read(f.cursor()).unwrap();
        post(&f.board(), "review", "second-fixture", now + 1);
        let path = board_leaf(&f, name);
        let saved = f.0.join("saved-fixture");
        fs::rename(&path, &saved).unwrap();
        let original = fs::read(&saved).unwrap();
        let raw = CString::new(path.as_os_str().as_bytes()).unwrap();
        // SAFETY: only this test's private fixture path is used.
        assert_eq!(unsafe { libc::mkfifo(raw.as_ptr(), 0o600) }, 0);
        // The bounded child watchdog prevents a regression from hanging CI.
        let rejected = bounded_cli(&f, SCOPE);
        assert_eq!(rejected.status.code(), Some(1), "{name}");
        assert!(rejected.stdout.is_empty(), "{name}");
        assert!(fs::symlink_metadata(&path).unwrap().file_type().is_fifo());
        assert_eq!(fs::read(f.cursor()).unwrap(), cursor, "{name}");
        assert_eq!(fs::read(&saved).unwrap(), original, "{name}");
    }
}

#[test]
fn dangling_claim_journal_symlink_is_not_a_missing_journal() {
    use std::os::unix::fs::symlink;
    let f = Fixture::new();
    post(&f.board(), "review", "first-fixture", NOW);
    let target = f.0.join("absent-fixture");
    let path = f.board().join("claims.jsonl");
    symlink(&target, &path).unwrap();
    let mut out = Vec::new();
    assert!(consume(&f.board(), &f.cursor(), SCOPE, NOW, &mut out).is_err());
    assert!(out.is_empty());
    assert!(!f.cursor().exists());
    assert!(mairon_bus::claims::claim(&f.board(), "edit:fixture:branch", "fixture", NOW).is_err());
    assert!(!target.exists());
    assert_eq!(fs::read_link(path).unwrap(), target);
}
