//! CLI wrapper for `mairon-bus` (`post` and `pull`).
use mairon_bus::{post_json, pull, PullFilter};
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

fn now_ms() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis() as u64)
}

fn run(args: &[String]) -> Result<String, String> {
    let cmd = args.first().map(String::as_str).ok_or("usage: mairon-bus <post|pull> --dir <path> ...")?;
    let mut dir: Option<PathBuf> = None;
    let mut json: Option<String> = None;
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
            other => return Err(format!("unknown flag: {other}")),
        }
        i += 2;
    }
    let dir = dir.ok_or("missing --dir <path>")?;
    match cmd {
        "post" => {
            let card = post_json(&dir, json.as_deref().ok_or("missing --json <payload>")?, now_ms())?;
            Ok(format!("{}\n", card.render()))
        }
        "pull" => Ok(pull(&dir, &filter, now_ms())?.format()),
        other => Err(format!("unknown command: {other}")),
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match run(&args) {
        Ok(out) => print!("{out}"),
        Err(err) => {
            eprintln!("error: {err}");
            std::process::exit(1);
        }
    }
}
