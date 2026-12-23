//! Exercise the hook-facing JSON stdin adapter through the actual bus binary.
use serde_json::{json, Value};
use std::fs;
use std::io::Write;
use std::path::Path;
use std::process::{Command, Output, Stdio};

fn request(dir: &Path, raw: &[u8]) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_mairon-bus"))
        .args(["request", "--dir"]).arg(dir)
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped())
        .spawn().unwrap();
    // Oversize input may close the pipe before all bytes are consumed.
    let write = child.stdin.take().unwrap().write_all(raw);
    let out = child.wait_with_output().unwrap();
    if out.status.success() { write.unwrap(); }
    out
}

fn output(dir: &Path, payload: Value) -> String {
    let out = request(dir, payload.to_string().as_bytes());
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    assert!(out.stderr.is_empty());
    String::from_utf8(out.stdout).unwrap()
}

fn post(dir: &Path, lane: &str, subject: &str, body: &str) {
    let payload = json!({"from":"fixture","seat_class":"local","lane":lane,
                         "pr_or_bead":subject,"kind":"fact","body":body});
    let out = Command::new(env!("CARGO_BIN_EXE_mairon-bus"))
        .args(["post","--dir"]).arg(dir).args(["--json",&payload.to_string()])
        .output().unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
}

fn board_files(dir: &Path) -> std::collections::BTreeMap<String, Vec<u8>> {
    fs::read_dir(dir).unwrap().map(|entry| {
        let entry = entry.unwrap();
        (entry.file_name().into_string().unwrap(), fs::read(entry.path()).unwrap())
    }).collect()
}

#[test]
fn stdin_bootstrap_and_pull_preserve_exact_filter_and_cursor() {
    let dir = std::env::temp_dir().join(format!("mairon-bus-json-filter-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let sha_a = format!("repo#9@{}", "a".repeat(40));
    let sha_b = format!("repo#9@{}", "b".repeat(40));
    assert!(output(&dir, json!({"op":"snapshot","lane":"review","reader":"synthetic"})).is_empty());
    post(&dir, "review", &sha_a, "old-head");
    post(&dir, "review", &sha_b, "current-head");
    post(&dir, "other", "bd-separate", "unrelated");
    post(&dir, "other", &sha_b, "matching-PR");
    let snap = output(&dir, json!({"op":"snapshot","lane":"review","pr_or_bead":sha_b,"reader":"synthetic"}));
    assert!(snap.starts_with(mairon_bus::PULL_HEADER));
    assert!(snap.contains("current-head") && snap.contains("matching-PR"));
    assert!(!snap.contains("old-head") && !snap.contains("unrelated"));
    let cursor: u64 = snap.lines().last().unwrap().split_whitespace()
        .next().unwrap().strip_prefix("cursor=").unwrap().parse().unwrap();
    let incremental = json!({"op":"pull","lane":"review","pr_or_bead":sha_b,"after":cursor,"reader":"synthetic"});
    assert!(output(&dir, incremental.clone()).is_empty());
    post(&dir, "review", &sha_a, "new-stale-head");
    post(&dir, "review", &sha_b, "new-current-head");
    let page = output(&dir, incremental.clone());
    assert!(page.contains("new-current-head"));
    assert!(!page.contains("new-stale-head") && !page.contains("unrelated"));
    assert_eq!(output(&dir, incremental), page); // caller, not board, owns cursor
    let next = page.lines().last().unwrap().split_whitespace().next().unwrap()
        .strip_prefix("cursor=").unwrap().parse::<u64>().unwrap();
    assert!(next > cursor);
    assert!(output(&dir, json!({"op":"pull","lane":"review","pr_or_bead":sha_b,"after":next,"reader":"synthetic"})).is_empty());
    let records: Vec<_> = board_files(&dir).into_iter().filter(|(name,_)| name.starts_with("reads-") && name.ends_with(".jsonl"))
        .flat_map(|(_, data)| String::from_utf8(data).unwrap().lines().map(|line| serde_json::from_str::<Value>(line).unwrap()).collect::<Vec<_>>()).collect();
    assert_eq!(records.len(), 3); // one nonempty snapshot, two replayed nonempty pulls
    assert!(records.iter().all(|x| x["reader"] == "synthetic"));
    fs::remove_dir_all(dir).unwrap();
}

#[test]
fn stdin_bad_requests_do_not_touch_board_or_emit_cursor() {
    let dir = std::env::temp_dir().join(format!("mairon-bus-json-reject-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    post(&dir, "review", "bd-7q7u", "fixture");
    let before = board_files(&dir);
    let bad = [
        "", "{", "[]", "{\"op\":\"snapshot\",\"lane\":\"review\"}{}",
        "{\"op\":\"snapshot\"}", "{\"op\":\"snapshot\",\"lane\":\"\"}",
        "{\"op\":\"snapshot\",\"lane\":\"review\",\"grant\":true}",
        "{\"op\":\"snapshot\",\"lane\":\"review\",\"lane\":\"other\"}",
        "{\"op\":\"pull\",\"lane\":\"review\",\"after\":0,\"after\":1}",
        "{\"op\":\"snapshot\",\"lane\":\"review\",\"pr_or_bead\":\"repo#9@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\",\"pr_or_bead\":null}",
        "{\"op\":\"snapshot\",\"lane\":\"review\",\"pr_or_bead\":\"repo#9@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\",\"pr_or_bead\":\"repo#9@bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\"}",
        "{\"op\":\"snapshot\",\"lane\":\"review\",\"hidden\\n\\u001bkey\":true}",
        "{\"op\":\"snapshot\",\"lane\":\"review\",\"reader\":\"\\n\"}",
        "{\"op\":\"snapshot\",\"lane\":\"review\\u2028other\"}",
        "{\"op\":\"snapshot\",\"lane\":\"review\",\"pr_or_bead\":\"repo#9@abc\"}",
        "{\"op\":\"snapshot\",\"lane\":\"review\",\"after\":0}",
        "{\"op\":\"pull\",\"lane\":\"review\"}",
        "{\"op\":\"pull\",\"lane\":\"review\",\"after\":-1}",
        "{\"op\":\"pull\",\"lane\":\"review\",\"after\":\"0\"}",
        "{\"op\":\"pull\",\"lane\":\"review\",\"after\":null}",
        "{\"op\":\"post\",\"lane\":\"review\"}",
        "{\"op\":\"claim\",\"lane\":\"review\"}",
    ];
    for payload in bad {
        let out = request(&dir, payload.as_bytes());
        assert!(!out.status.success(), "accepted {payload}");
        assert!(out.stdout.is_empty(), "emitted cursor for {payload}");
        let error = String::from_utf8(out.stderr).unwrap();
        assert_eq!(error.lines().count(), 1);
        assert!(!error.contains("hidden") && !error.contains('\u{1b}') && !error.contains("grant"));

        assert_eq!(board_files(&dir), before, "mutated board for {payload}");
    }
    let valid = br#"{"op":"snapshot","lane":"review"}"#;
    let mut oversized = valid.to_vec();
    oversized.resize(mairon_bus::MAX_READ_REQUEST_BYTES + 1, b' ');
    for bytes in [&oversized[..], &[0xff][..]] {
        let out = request(&dir, bytes);
        assert!(!out.status.success() && out.stdout.is_empty());
        assert_eq!(board_files(&dir), before);
    }
    let out = Command::new(env!("CARGO_BIN_EXE_mairon-bus"))
        .args(["request","--dir"]).arg(&dir).args(["--lane","review"])
        .stdin(Stdio::null()).output().unwrap();
    assert!(!out.status.success() && out.stdout.is_empty());
    assert_eq!(board_files(&dir), before);
    fs::remove_dir_all(dir).unwrap();
}
