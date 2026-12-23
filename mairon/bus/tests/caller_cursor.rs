//! Caller-owned durable cursor: actual CLI plus deterministic failure paths.
use mairon_bus::{cursor::consume, post_json, Card, MAX_PULL_CARDS, MAX_SNAPSHOT_BYTES, PULL_HEADER};
use std::collections::BTreeSet;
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
