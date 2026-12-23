//! CLI wrapper for `mairon-bus` (`post`, `pull`, `snapshot`, `claim`, `release`, `request`, `consume`).
use mairon_bus::claims::{claim_with_lane, release, ClaimOutcome, LeaseState};
use mairon_bus::{post_json, pull_with_reader, read_request, snapshot, PullFilter, MAX_READ_REQUEST_BYTES};
use std::io::Read;
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis() as u64)
}

fn run(args: &[String]) -> Result<(String, bool), String> {
    let cmd = args.first().map(String::as_str)
        .ok_or("usage: mairon-bus <post|pull|snapshot|claim|release|request|consume> --dir <path> ...")?;
    if cmd == "request" {
        if args.len() != 3 || args[1] != "--dir" || args[2].is_empty() {
            return Err("usage: mairon-bus request --dir <path> (JSON on stdin)".into());
        }
        let mut raw = String::new();
        std::io::stdin().lock().take((MAX_READ_REQUEST_BYTES + 1) as u64)
            .read_to_string(&mut raw).map_err(|_| "cannot read request JSON as UTF-8")?;
        return Ok((read_request(&PathBuf::from(&args[2]), &raw, now_ms())?, true));
    }
    let mut dir: Option<PathBuf> = None;
    let mut json: Option<String> = None;
    let mut reader: Option<String> = None;
    let mut key: Option<String> = None;
    let mut seat: Option<String> = None;
    let mut lease_id: Option<String> = None;
    let mut state: Option<String> = None;
    let mut filter = PullFilter::default();
    let mut i = 1;
    while i < args.len() {
        let val = args.get(i + 1).ok_or_else(|| format!("missing value for {}", args[i]))?;
        match args[i].as_str() {
            "--dir" => dir = Some(PathBuf::from(val)),
            "--json" => json = Some(val.clone()),
            "--lane" => filter.lane = Some(val.clone()),
            "--pr" | "--pr-or-bead" => filter.pr_or_bead = Some(val.clone()),
            "--after" => filter.after = val.parse().map_err(|_| "invalid --after cursor")?,
            "--reader" => reader = Some(val.clone()),
            "--key" => key = Some(val.clone()),
            "--seat" => seat = Some(val.clone()),
            "--lease-id" => lease_id = Some(val.clone()),
            "--state" => state = Some(val.clone()),
            other => return Err(format!("unknown flag: {other}")),
        }
        i += 2;
    }
    let dir = dir.ok_or("missing --dir <path>")?;
    match cmd {
        "post" => {
            let card = post_json(&dir, json.as_deref().ok_or("missing --json <payload>")?, now_ms())?;
            Ok((format!("{}\n", card.render()), true))
        }
        "pull" => {
            let out = pull_with_reader(&dir, &filter, reader.as_deref(), now_ms())?.format();
            Ok((out, true))
        }
        "snapshot" => {
            let out = snapshot(&dir, &filter, reader.as_deref(), now_ms())?.text;
            Ok((out, true))
        }
        "claim" => {
            let k = key.as_deref().ok_or("missing --key <key>")?;
            let s = seat.as_deref().ok_or("missing --seat <seat>")?;
            match claim_with_lane(&dir, k, s, filter.lane.as_deref(), now_ms())? {
                ClaimOutcome::Granted { lease_id, key, seat, slot, expires_at, previous_holder } => {
                    let prev = previous_holder.map(|p| format!(" prev_holder={p}")).unwrap_or_default();
                    Ok((format!("granted lease_id={lease_id} key={key} seat={seat} slot={slot} expires={expires_at}{prev}\n"), true))
                }
                ClaimOutcome::Denied { key, seat, reason } => {
                    Ok((format!("denied key={key} seat={seat} reason={reason}\n"), false))
                }
            }
        }
        "release" => {
            let k = key.as_deref().ok_or("missing --key <key>")?;
            let lid = lease_id.as_deref().ok_or("missing --lease-id <id>")?;
            let st = match state.as_deref().ok_or("missing --state <done|abandoned>")? {
                "done" => LeaseState::Done,
                "abandoned" => LeaseState::Abandoned,
                other => return Err(format!("invalid release state: {other}")),
            };
            let res = release(&dir, k, lid, seat.as_deref(), st, now_ms())?;
            let applied = if res.applied { "applied" } else { "noop" };
            Ok((format!("{applied} lease_id={} key={} state={}\n", res.lease_id, res.key, res.state.as_str()), true))
        }
        other => Err(format!("unknown command: {other}")),
    }
}

fn run_consume(args: &[String]) -> Result<(), String> {
    if args.len() != 5 || args[1] != "--dir" || args[2].is_empty()
        || args[3] != "--cursor-file" || args[4].is_empty() {
        return Err("usage: mairon-bus consume --dir <path> --cursor-file <path.cursor> (scope JSON on stdin)".into());
    }
    let mut raw = String::new();
    std::io::stdin().lock().take((MAX_READ_REQUEST_BYTES + 1) as u64)
        .read_to_string(&mut raw).map_err(|_| "cannot read request JSON as UTF-8")?;
    mairon_bus::cursor::consume(
        &PathBuf::from(&args[2]), &PathBuf::from(&args[4]), &raw, now_ms(),
        &mut std::io::stdout().lock(),
    )
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|cmd| cmd == "consume") {
        if let Err(err) = run_consume(&args) {
            eprintln!("error: {err}");
            std::process::exit(1);
        }
        return;
    }
    match run(&args) {
        Ok((out, ok)) => {
            print!("{out}");
            if !ok { std::process::exit(1); }
        }
        Err(err) => {
            eprintln!("error: {err}");
            std::process::exit(1);
        }
    }
}
