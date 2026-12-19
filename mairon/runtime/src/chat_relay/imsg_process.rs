use std::{
    ffi::OsString,
    io::{self, Read, Write},
    os::{
        fd::AsRawFd,
        unix::process::{CommandExt, ExitStatusExt},
    },
    path::Path,
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    InvalidProgram,
    Unavailable,
    NotStarted,
    Deadline,
    OutputLimit,
    Failed {
        code: Option<i32>,
        signal: Option<i32>,
        kind: Rejection,
    },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum Rejection {
    ChatTarget,
    DatabaseAccess,
    AutomationDenied,
    AttachmentMissing,
    AppleScript,
    Other,
}

/// Match the v0.5 imsg error *type*, never publish its arguments or payload.
/// imsg may put errors on stdout even with --json. AppleScript may have
/// sent text before failing to send an attachment; only typed, pre-send
/// failures may be treated as definitively not sent.
fn rejection(stdout: &[u8], stderr: &[u8]) -> Rejection {
    for output in [stdout, stderr] {
        let Ok(text) = std::str::from_utf8(output) else {
            continue;
        };
        let text = text.trim();
        if text.starts_with("invalidChatTarget(") || text.starts_with("chatNotFound(") {
            return Rejection::ChatTarget;
        }
        if text.starts_with("permissionDenied(path:") {
            return Rejection::DatabaseAccess;
        }
        if text.starts_with("appleScriptFailure(") {
            if text.starts_with("appleScriptFailure(\"Attachment not found at ") {
                return Rejection::AttachmentMissing;
            }
            if text.contains("(-1743)")
                || text.contains("Not authorized to send Apple events to Messages")
            {
                return Rejection::AutomationDenied;
            }
            return Rejection::AppleScript;
        }
    }
    Rejection::Other
}

struct Invocation {
    child: Child,
    reaped: bool,
}

impl Drop for Invocation {
    fn drop(&mut self) {
        if !self.reaped {
            // A fresh group belongs only to this invocation. Never signal the
            // helper or user's process group, or any group after reaping its leader.
            let id = self.child.id();
            if let Ok(group) = libc::pid_t::try_from(id) {
                if group > 0 {
                    // SAFETY: spawn requested a fresh group whose leader has not been reaped.
                    unsafe { libc::kill(-group, libc::SIGKILL) };
                }
            }
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}

fn set_nonblocking(pipe: &impl AsRawFd) -> Result<(), Error> {
    let fd = pipe.as_raw_fd();
    // SAFETY: fd belongs to the live child pipe passed to this function.
    let flags = unsafe { libc::fcntl(fd, libc::F_GETFL) };
    if flags < 0 || unsafe { libc::fcntl(fd, libc::F_SETFL, flags | libc::O_NONBLOCK) } < 0 {
        return Err(Error::Unavailable);
    }
    Ok(())
}

fn drain(
    pipe: &mut impl Read,
    buffer: &mut Vec<u8>,
    limit: usize,
    expires: Instant,
) -> Result<bool, Error> {
    let mut chunk = [0; 8192];
    loop {
        if Instant::now() >= expires {
            return Err(Error::Deadline);
        }
        match pipe.read(&mut chunk) {
            Ok(0) => return Ok(true),
            Ok(n) if n <= limit.saturating_sub(buffer.len()) => {
                buffer.extend_from_slice(&chunk[..n])
            }
            Ok(_) => return Err(Error::OutputLimit),
            Err(error) if error.kind() == io::ErrorKind::WouldBlock => return Ok(false),
            Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => return Err(Error::Unavailable),
        }
    }
}

/// Runs an already-authorized absolute adapter path with literal arguments.
/// Standard input is closed, both outputs are bounded, and raw output on a failed child
/// is neither printed nor returned. The caller still owns dispatch and receipt semantics.
pub(crate) fn run(
    program: &Path,
    argv: &[OsString],
    timeout: Duration,
    limit: usize,
) -> Result<Vec<u8>, Error> {
    let capture = capture(program, argv, timeout, limit, None)?;
    if capture.status.success() {
        Ok(capture.stdout)
    } else {
        Err(Error::Failed {
            code: capture.status.code(),
            signal: capture.status.signal(),
            kind: rejection(&capture.stdout, &capture.stderr),
        })
    }
}

pub(crate) struct DotCapture {
    pub(crate) stdout: Vec<u8>,
    pub(crate) stderr: Vec<u8>,
    pub(crate) status: std::process::ExitStatus,
}

/// The caller validates the installed Dot path and approved account. The Dot
/// profile can never rotate to another login when a probe is unavailable.
pub(crate) fn run_dot(
    program: &Path,
    argv: &[OsString],
    config: &Path,
    timeout: Duration,
    limit: usize,
) -> Result<DotCapture, Error> {
    if !config.is_absolute() {
        return Err(Error::InvalidProgram);
    }
    capture(program, argv, timeout, limit, Some(config))
}

fn adapter_command(
    program: &Path,
    argv: &[OsString],
    dot_config: Option<&Path>,
    interactive: bool,
) -> Command {
    let mut command = Command::new(program);
    command
        .args(argv)
        .env_clear()
        .env("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        .env("GH_PROMPT_DISABLED", "1")
        .env("GH_NO_UPDATE_NOTIFIER", "1")
        .stdin(if interactive {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .process_group(0);
    // Preserve platform home and locale only. The adapter must not inherit
    // credentials or injection-related environment from the broader agent.
    for key in ["HOME", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL"] {
        if let Some(value) = std::env::var_os(key) {
            command.env(key, value);
        }
    }
    if let Some(config) = dot_config {
        command
            .env("DOT_ROTATE_ON_LIMIT", "0")
            .env("DOT_NO_REMOTE", "1")
            .env("DOT_CONFIG_FILE", config)
            .env(
                "PATH",
                "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
            );
    }
    command
}

/// The installed exact-destination helper pauses after checking the account,
/// page and complete draft. Only its one fresh framed nonce can be committed.
/// Never invoke a second process if this attempt is interrupted or ambiguous.
pub(crate) fn run_prepared_dot(
    program: &Path,
    argv: &[OsString],
    config: &Path,
    budget: Duration,
    verify: impl FnOnce() -> bool,
) -> Result<(), Error> {
    if !program.is_absolute() || !config.is_absolute() || budget.is_zero() {
        return Err(Error::InvalidProgram);
    }
    let mut expires = Instant::now()
        .checked_add(budget)
        .ok_or(Error::InvalidProgram)?;
    let mut invocation = Invocation {
        child: adapter_command(program, argv, Some(config), true)
            .spawn()
            .map_err(|_| Error::NotStarted)?,
        reaped: false,
    };
    let mut stdin = invocation.child.stdin.take();
    let mut stdout = invocation.child.stdout.take().ok_or(Error::Unavailable)?;
    let mut stderr = invocation.child.stderr.take().ok_or(Error::Unavailable)?;
    set_nonblocking(&stdout)?;
    set_nonblocking(&stderr)?;
    let (mut out, mut err) = (Vec::new(), Vec::new());
    let (mut out_done, mut err_done) = (false, false);
    let mut exited = None;
    let mut verify = Some(verify);
    let mut decision = None;
    loop {
        if !out_done {
            out_done = drain(&mut stdout, &mut out, 65536, expires)?;
        }
        if !err_done {
            err_done = drain(&mut stderr, &mut err, 16384, expires)?;
        }
        let prepared = prepared_nonce(&out)?;
        if decision.is_none() {
            if let Some(nonce) = prepared {
                let allowed =
                    verify.take().is_some_and(|check| check()) && Instant::now() < expires;
                let mut control = stdin.take().ok_or(Error::Unavailable)?;
                let action = if allowed { "commit" } else { "abort" };
                writeln!(control, "{action} {nonce}").map_err(|_| Error::Unavailable)?;
                decision = Some(allowed);
                if !allowed {
                    expires = expires.min(Instant::now() + Duration::from_secs(5));
                }
            }
        }
        if exited.is_none() {
            exited = invocation
                .child
                .try_wait()
                .map_err(|_| Error::Unavailable)?;
            invocation.reaped = exited.is_some();
        }
        if let Some(exit) = exited {
            if out_done && err_done {
                let stable = std::str::from_utf8(&out).ok().is_some_and(|text| {
                    text.lines()
                        .filter(|line| *line == "DOT_SENT_VERIFIED")
                        .count()
                        == 1
                        && !text.lines().any(|line| {
                            line.starts_with("aborted ")
                                || line.starts_with("DOT_PRECOMMIT_NO_SEND ")
                        })
                });
                return if decision == Some(true) && exit.success() && stable {
                    Ok(())
                } else {
                    Err(Error::Unavailable)
                };
            }
        }
        let remaining = expires.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(Error::Deadline);
        }
        std::thread::sleep(remaining.min(Duration::from_millis(5)));
    }
}

fn prepared_nonce(bytes: &[u8]) -> Result<Option<&str>, Error> {
    let mut nonce = None;
    for line in bytes.split_inclusive(|byte| *byte == b'\n') {
        let Some(line) = line.strip_suffix(b"\n") else {
            continue;
        };
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        if line.starts_with(b"prepared ") {
            return Err(Error::Unavailable);
        }
        let Some(raw) = line.strip_prefix(b"prepared-exact ") else {
            continue;
        };
        if nonce.is_some()
            || raw.len() != 32
            || !raw
                .iter()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(b))
        {
            return Err(Error::Unavailable);
        }
        nonce = Some(std::str::from_utf8(raw).map_err(|_| Error::Unavailable)?);
    }
    Ok(nonce)
}

fn capture(
    program: &Path,
    argv: &[OsString],
    timeout: Duration,
    limit: usize,
    dot_config: Option<&Path>,
) -> Result<DotCapture, Error> {
    if !program.is_absolute() || timeout.is_zero() || limit == 0 {
        return Err(Error::InvalidProgram);
    }
    let expires = Instant::now()
        .checked_add(timeout)
        .ok_or(Error::InvalidProgram)?;
    let child = adapter_command(program, argv, dot_config, false)
        .spawn()
        .map_err(|_| Error::NotStarted)?;
    let mut invocation = Invocation {
        child,
        reaped: false,
    };
    let mut stdout = invocation.child.stdout.take().ok_or(Error::Unavailable)?;
    let mut stderr = invocation.child.stderr.take().ok_or(Error::Unavailable)?;
    set_nonblocking(&stdout)?;
    set_nonblocking(&stderr)?;
    let (mut out, mut err) = (Vec::new(), Vec::new());
    let (mut out_done, mut err_done) = (false, false);
    let mut exit = None;
    loop {
        if !out_done {
            out_done = drain(&mut stdout, &mut out, limit, expires)?;
        }
        if !err_done {
            err_done = drain(&mut stderr, &mut err, 16 * 1024, expires)?;
        }
        if exit.is_none() {
            exit = invocation
                .child
                .try_wait()
                .map_err(|_| Error::Unavailable)?;
            invocation.reaped = exit.is_some();
        }
        if let Some(status) = exit {
            if out_done && err_done {
                return Ok(DotCapture {
                    stdout: out,
                    stderr: err,
                    status,
                });
            }
        }
        let remaining = expires.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(Error::Deadline);
        }
        std::thread::sleep(remaining.min(Duration::from_millis(5)));
    }
}
