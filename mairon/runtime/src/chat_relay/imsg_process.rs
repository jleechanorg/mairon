use std::{
    ffi::OsString,
    io::{self, Read},
    os::{fd::AsRawFd, unix::process::CommandExt},
    path::Path,
    process::{Child, Command, Stdio},
    time::{Duration, Instant},
};

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    InvalidProgram,
    Unavailable,
    Deadline,
    OutputLimit,
    Failed,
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
/// Standard input is closed, both outputs are bounded, and stderr is never
/// printed or returned. The caller still owns dispatch and receipt semantics.
pub(crate) fn run(
    program: &Path,
    argv: &[OsString],
    timeout: Duration,
    limit: usize,
) -> Result<Vec<u8>, Error> {
    if !program.is_absolute() || timeout.is_zero() || limit == 0 {
        return Err(Error::InvalidProgram);
    }
    let expires = Instant::now()
        .checked_add(timeout)
        .ok_or(Error::InvalidProgram)?;
    let mut command = Command::new(program);
    command
        .args(argv)
        .env_clear()
        .env("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
        .stdin(Stdio::null())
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
    let child = command.spawn().map_err(|_| Error::Unavailable)?;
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
                return status.success().then_some(out).ok_or(Error::Failed);
            }
        }
        let remaining = expires.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(Error::Deadline);
        }
        std::thread::sleep(remaining.min(Duration::from_millis(5)));
    }
}
