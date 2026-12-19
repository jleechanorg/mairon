use std::{
    fs::{File, OpenOptions},
    io::{self, Read},
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    },
    path::Path,
};

const MAX_SETTING: usize = 8192;

/// Read and validate the existing relay state without claiming its listener.
pub(crate) struct Profile {
    directory: File,
}

/// Lock ownership outlives the listener and watcher. Closing the descriptor,
/// even on a crash, releases it. Never unlink the lock inode at shutdown.
pub(crate) struct Owner {
    lock: File,
    profile: Profile,
}

impl Drop for Owner {
    fn drop(&mut self) {
        // A concurrent fork can briefly share the open file description before
        // close-on-exec takes effect. Release clean shutdown's lock explicitly.
        // SAFETY: this live descriptor is owned by this guard.
        let _ = unsafe { libc::flock(self.lock.as_raw_fd(), libc::LOCK_UN) };
    }
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum OwnerError {
    AlreadyOwned,
    UnsafeState,
    Unavailable,
}

impl Owner {
    pub(crate) fn acquire(state: &Path) -> Result<Self, OwnerError> {
        let profile = Profile::open(state)?;
        let lock = open_below(&profile.directory, c".relay-owner.lock", true)
            .map_err(|_| OwnerError::Unavailable)?;
        owner_private(&lock, false)?;
        // SAFETY: lock is a live descriptor, held by this struct until drop.
        if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return if io::Error::last_os_error().kind() == io::ErrorKind::WouldBlock {
                Err(OwnerError::AlreadyOwned)
            } else {
                Err(OwnerError::Unavailable)
            };
        }
        Ok(Self { lock, profile })
    }

    pub(crate) fn profile(&self) -> &Profile {
        &self.profile
    }

    pub(crate) fn token(&self) -> Result<String, OwnerError> {
        self.profile.token()
    }

    pub(crate) fn peer(&self) -> Result<Option<String>, OwnerError> {
        self.profile.peer()
    }
}

impl Profile {
    pub(crate) fn open(state: &Path) -> Result<Self, OwnerError> {
        let directory = open_directory(state)?;
        owner_private(&directory, true)?;
        Ok(Self { directory })
    }

    pub(crate) fn matches_path(&self, path: &Path) -> Result<bool, OwnerError> {
        let resolved = open_directory(path)?;
        owner_private(&resolved, true)?;
        let held = self
            .directory
            .metadata()
            .map_err(|_| OwnerError::Unavailable)?;
        let current = resolved.metadata().map_err(|_| OwnerError::Unavailable)?;
        Ok((held.dev(), held.ino()) == (current.dev(), current.ino()))
    }

    /// Existing Dot config directories may be traversable to other users.
    /// They must still be owned by this user and not writable by anyone else;
    /// actual settings are always opened as owner-private, no-follow files.
    pub(crate) fn open_config_directory(state: &Path) -> Result<Self, OwnerError> {
        let directory = open_directory(state)?;
        let info = directory.metadata().map_err(|_| OwnerError::Unavailable)?;
        if !info.is_dir()
            || info.uid() != unsafe { libc::getuid() }
            || info.permissions().mode() & 0o022 != 0
        {
            return Err(OwnerError::UnsafeState);
        }
        Ok(Self { directory })
    }

    pub(crate) fn token(&self) -> Result<String, OwnerError> {
        let token = self
            .read_setting(c"bearer")?
            .ok_or(OwnerError::UnsafeState)?;
        if token.len() < 32 || !token.bytes().all(|b| (33..=126).contains(&b)) {
            return Err(OwnerError::UnsafeState);
        }
        Ok(token)
    }

    pub(crate) fn peer(&self) -> Result<Option<String>, OwnerError> {
        let peer = self.read_setting(c"peer")?;
        match peer.as_deref() {
            None | Some("") => Ok(None),
            Some(peer)
                if (3..=254).contains(&peer.len())
                    && peer
                        .bytes()
                        .all(|c| c.is_ascii_alphanumeric() || b"._+@-".contains(&c)) =>
            {
                Ok(Some(peer.to_owned()))
            }
            _ => Err(OwnerError::UnsafeState),
        }
    }

    fn read_setting(&self, name: &std::ffi::CStr) -> Result<Option<String>, OwnerError> {
        self.read_private_file(name, MAX_SETTING)?
            .map(|bytes| {
                String::from_utf8(bytes)
                    .map(|s| s.trim().to_owned())
                    .map_err(|_| OwnerError::UnsafeState)
            })
            .transpose()
    }

    pub(crate) fn read_private_file(
        &self,
        name: &std::ffi::CStr,
        limit: usize,
    ) -> Result<Option<Vec<u8>>, OwnerError> {
        let file = match open_below(&self.directory, name, false) {
            Ok(file) => file,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(_) => return Err(OwnerError::UnsafeState),
        };
        owner_private(&file, false)?;
        let mut bytes = Vec::new();
        file.take((limit + 1) as u64)
            .read_to_end(&mut bytes)
            .map_err(|_| OwnerError::Unavailable)?;
        if bytes.len() > limit {
            return Err(OwnerError::UnsafeState);
        }
        Ok(Some(bytes))
    }
}

fn open_directory(state: &Path) -> Result<File, OwnerError> {
    OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC)
        .open(state)
        .map_err(|_| OwnerError::Unavailable)
}

fn open_below(dir: &File, leaf: &std::ffi::CStr, create: bool) -> io::Result<File> {
    let flags = libc::O_RDONLY
        | libc::O_NOFOLLOW
        | libc::O_CLOEXEC
        | libc::O_NONBLOCK
        | if create { libc::O_CREAT } else { 0 };
    // SAFETY: the directory and C string are valid for the call; the fd is new.
    let fd = unsafe { libc::openat(dir.as_raw_fd(), leaf.as_ptr(), flags, 0o600) };
    if fd < 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(unsafe { File::from_raw_fd(fd) })
    }
}

fn owner_private(file: &File, directory: bool) -> Result<(), OwnerError> {
    let info = file.metadata().map_err(|_| OwnerError::Unavailable)?;
    let correct_type = if directory {
        info.is_dir()
    } else {
        info.is_file() && info.nlink() == 1
    };
    // SAFETY: getuid has no arguments or side effects.
    if !correct_type
        || info.uid() != unsafe { libc::getuid() }
        || info.permissions().mode() & 0o077 != 0
    {
        return Err(OwnerError::UnsafeState);
    }
    Ok(())
}
