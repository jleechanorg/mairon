//! The paired review UI may ask for read-only GitHub evidence. A decision is
//! persisted only to the local owner journal, never posted to GitHub here.
use super::{
    imsg_process,
    lifecycle::Profile,
    review_cards,
    review_state::{self, Failure},
};
use serde_json::Value;
use std::{
    ffi::{OsStr, OsString},
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

const GH_UNAVAILABLE: Failure = (503, "GitHub CLI is unavailable");

#[cfg(target_os = "macos")]
fn installed_program() -> Result<PathBuf, Failure> {
    #[cfg(target_arch = "aarch64")]
    const PREFIX: &str = "/opt/homebrew";
    #[cfg(not(target_arch = "aarch64"))]
    const PREFIX: &str = "/usr/local";
    let prefix = Path::new(PREFIX);
    let executable = prefix
        .join("bin/gh")
        .canonicalize()
        .map_err(|_| GH_UNAVAILABLE)?;
    let meta = executable.symlink_metadata().map_err(|_| GH_UNAVAILABLE)?;
    if executable.file_name() != Some(OsStr::new("gh"))
        || !(executable.starts_with(prefix.join("Cellar/gh"))
            || executable == prefix.join("bin/gh"))
        || !meta.is_file()
        || meta.mode() & 0o022 != 0
        || meta.mode() & 0o100 == 0
        || (meta.uid() != 0 && meta.uid() != unsafe { libc::getuid() })
    {
        return Err(GH_UNAVAILABLE);
    }
    Ok(executable)
}

#[cfg(target_os = "macos")]
fn read_exact(program: &Path, args: &[&str], deadline: Instant) -> Result<Value, Failure> {
    let arguments: Vec<_> = args.iter().map(|arg| OsString::from(*arg)).collect();
    let budget = deadline
        .saturating_duration_since(Instant::now())
        .min(Duration::from_secs(12));
    if budget.is_zero() {
        return Err((503, "GitHub review budget expired"));
    }
    let raw = imsg_process::run(program, &arguments, budget, 4 * 1024 * 1024)
        .map_err(|_| (503, "GitHub could not be reached"))?;
    serde_json::from_slice(&raw).map_err(|_| (503, "GitHub returned invalid review data"))
}

pub(crate) fn respond(root: &Profile, body: &Value) -> Result<Value, Failure> {
    let program = std::sync::OnceLock::new();
    let binary = || {
        program
            .get_or_init(installed_program)
            .as_deref()
            .map_err(|error| *error)
    };
    let deadline = Instant::now() + Duration::from_secs(24);
    match body["op"].as_str() {
        Some("reviews") => review_cards::list(root, body, |repo| {
            let exact = format!("github.com/{repo}");
            read_exact(
                binary()?,
                &[
                    "pr",
                    "list",
                    "--repo",
                    &exact,
                    "--state",
                    "open",
                    "--limit",
                    "100",
                    "--json",
                    "number,title,headRefOid,url,body,statusCheckRollup,isDraft",
                ],
                deadline,
            )
        }),
        Some("decide") => {
            let instant = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_err(|_| (503, "Review clock is unavailable"))?
                .as_secs();
            review_state::decide(root, body, instant, |repo, number| {
                let exact = format!("repos/{repo}/pulls/{number}");
                read_exact(
                    binary()?,
                    &["api", "--hostname", "github.com", "--method", "GET", &exact],
                    deadline,
                )
            })
        }
        _ => Err((400, "Unsupported review operation")),
    }
}
