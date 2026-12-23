use std::fs;
use std::process::{Command, Stdio};

#[test]
fn twenty_cli_claims_get_exactly_two_distinct_winners() {
    let dir = std::env::temp_dir().join(format!("mairon-bus-claim-race-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let bin = env!("CARGO_BIN_EXE_mairon-bus");
    let key = "review:jleechanorg/mairon#77@aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    let mut children = Vec::new();
    for i in 0..20 {
        let seat = format!("seat-{i}");
        let child = Command::new(bin)
            .args(["claim", "--dir"]).arg(&dir)
            .args(["--key", key, "--seat", &seat])
            .stdout(Stdio::piped()).stderr(Stdio::piped())
            .spawn().unwrap();
        children.push(child);
    }
    let mut winners = Vec::new();
    let mut slots = Vec::new();
    let mut denials = Vec::new();
    for (i, child) in children.into_iter().enumerate() {
        let out = child.wait_with_output().unwrap();
        let stdout = String::from_utf8(out.stdout).unwrap();
        assert!(out.stderr.is_empty(), "unexpected error from seat-{i}");
        if out.status.success() {
            assert!(stdout.starts_with("granted lease_id="));
            winners.push(format!("seat-{i}"));
            let slot = stdout.split_whitespace().find_map(|part| part.strip_prefix("slot=")).unwrap();
            slots.push(slot.parse::<usize>().unwrap());
        } else {
            assert_eq!(out.status.code(), Some(1));
            assert!(stdout.starts_with("denied "));
            denials.push(stdout);
        }
    }
    assert_eq!(winners.len(), 2);
    slots.sort_unstable();
    assert_eq!(slots, vec![1, 2]);
    assert_eq!(denials.len(), 18);
    for denied in denials {
        for winner in &winners {
            assert!(denied.contains(&format!("{winner} (active)")), "{denied}");
        }
    }
    let records = fs::read_to_string(dir.join("claims.jsonl")).unwrap();
    assert_eq!(records.lines().count(), 2);
    let ids: std::collections::HashSet<String> = records.lines().map(|line| {
        let row: serde_json::Value = serde_json::from_str(line).unwrap();
        row["lease_id"].as_str().unwrap().to_owned()
    }).collect();
    assert_eq!(ids.len(), 2);
    fs::remove_dir_all(dir).unwrap();
}

#[test]
fn cli_snapshot_routes_claims_by_lane() {
    let dir = std::env::temp_dir().join(format!("mairon-bus-claim-routing-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let bin = env!("CARGO_BIN_EXE_mairon-bus");
    for (key, seat, lane) in [
        ("edit:repo:bus", "bus-owner", "bus"),
        ("edit:repo:other", "other-owner", "other"),
    ] {
        let out = Command::new(bin).args(["claim", "--dir"]).arg(&dir)
            .args(["--key", key, "--seat", seat, "--lane", lane]).output().unwrap();
        assert!(out.status.success());
    }
    let out = Command::new(bin).args(["snapshot", "--dir"]).arg(&dir)
        .args(["--lane", "bus"]).output().unwrap();
    assert!(out.status.success());
    let stdout = String::from_utf8(out.stdout).unwrap();
    assert!(stdout.contains("bus-owner") && stdout.contains("lane=bus"));
    assert!(!stdout.contains("other-owner"));
    assert!(stdout.contains("omitted=0"));
    fs::remove_dir_all(dir).unwrap();
}

#[test]
fn cli_pull_observes_latest_claim_after_cursor() {
    let dir = std::env::temp_dir().join(format!("mairon-bus-claim-pull-{}", std::process::id()));
    fs::create_dir(&dir).unwrap();
    let bin = env!("CARGO_BIN_EXE_mairon-bus");
    let key = "edit:repo:branch";
    let invoke = |args: &[&str]| {
        let out = Command::new(bin).args(args).arg("--dir").arg(&dir).output().unwrap();
        assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
        String::from_utf8(out.stdout).unwrap()
    };
    invoke(&["claim", "--key", key, "--seat", "owner", "--lane", "bus"]);
    let first = invoke(&["pull", "--lane", "bus"]);
    assert!(first.contains("[claim]") && first.contains("owner"));
    let cursor = first.split_whitespace().find_map(|s| s.strip_prefix("cursor=")).unwrap();
    assert!(invoke(&["pull", "--lane", "bus", "--after", cursor]).is_empty());
    invoke(&["claim", "--key", key, "--seat", "owner", "--lane", "bus"]);
    let renewed = invoke(&["pull", "--lane", "bus", "--after", cursor]);
    assert!(renewed.contains("owner") && renewed.contains("[claim]"));
    let next = renewed.split_whitespace().find_map(|s| s.strip_prefix("cursor=")).unwrap();
    assert!(next.parse::<u64>().unwrap() > cursor.parse::<u64>().unwrap());
    fs::remove_dir_all(dir).unwrap();
}
