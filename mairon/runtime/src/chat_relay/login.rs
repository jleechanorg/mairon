#[cfg(test)]
use super::lifecycle::{Owner, OwnerError};
use super::{destinations::Destination, lifecycle::Profile};
#[cfg(test)]
use std::net::{Ipv4Addr, TcpListener};
use std::path::{Component, Path, PathBuf};

pub(crate) const LOOPBACK_PORT: u16 = 18796;
pub(crate) const PRIVATE_SERVE_PORT: u16 = 10000;

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    Home,
    Pairing,
    Registry,
    #[cfg(test)]
    Owned,
    #[cfg(test)]
    Listener,
}

/// Non-provisioning inventory for the supported login account. It never
/// creates state, rotates credentials, selects another user, or edits Serve.
pub(crate) struct LoginProfile {
    pub(crate) home: PathBuf,
    pub(crate) state: PathBuf,
    pub(crate) database: PathBuf,
}

impl LoginProfile {
    #[cfg(target_os = "macos")]
    pub(crate) fn current() -> Result<Self, Error> {
        Self::from_home(passwd_home()?)
    }

    fn from_home(home: PathBuf) -> Result<Self, Error> {
        if home == Path::new("/")
            || !home.is_absolute()
            || home
                .components()
                .any(|part| matches!(part, Component::ParentDir | Component::CurDir))
            || !home.symlink_metadata().is_ok_and(|meta| meta.is_dir())
        {
            return Err(Error::Home);
        }
        Ok(Self {
            state: home.join(".local/share/mairon/chat"),
            database: home.join("Library/Messages/chat.db"),
            home,
        })
    }

    pub(crate) fn existing(&self) -> Result<Profile, Error> {
        let profile = Profile::open(&self.state).map_err(|_| Error::Pairing)?;
        profile.token().map_err(|_| Error::Pairing)?;
        if profile.peer().map_err(|_| Error::Pairing)?.is_none() {
            return Err(Error::Pairing);
        }
        Destination::read(&profile).map_err(|_| Error::Registry)?;
        Ok(profile)
    }

    /// Port reservation deliberately has no command-line route yet. It is
    /// only the startup prerequisite for the production handler's eventual
    /// supervised entry point. As a unit it owns both socket and state guard.
    #[cfg(test)]
    fn reserve_for_test(&self, port: u16) -> Result<Reserved, Error> {
        self.existing()?;
        let owner = Owner::acquire(&self.state).map_err(|error| match error {
            OwnerError::AlreadyOwned => Error::Owned,
            _ => Error::Pairing,
        })?;
        let listener =
            TcpListener::bind((Ipv4Addr::LOCALHOST, port)).map_err(|_| Error::Listener)?;
        Ok(Reserved {
            listener,
            _owner: owner,
        })
    }
}

#[cfg(test)]
struct Reserved {
    listener: TcpListener,
    _owner: Owner,
}

#[cfg(target_os = "macos")]
fn passwd_home() -> Result<PathBuf, Error> {
    use std::{ffi::CStr, os::unix::ffi::OsStrExt};
    // SAFETY: getuid/geteuid have no arguments or borrowed state.
    let uid = unsafe { libc::getuid() };
    if uid == 0 || unsafe { libc::geteuid() } != uid {
        return Err(Error::Home);
    }
    let mut store = vec![0u8; 16384];
    let mut result = std::ptr::null_mut();
    let mut passwd = std::mem::MaybeUninit::<libc::passwd>::uninit();
    // SAFETY: libc writes to `passwd` and stores any strings in the buffer.
    // A successful result points to the initialized passwd struct.
    let status = unsafe {
        libc::getpwuid_r(
            uid,
            passwd.as_mut_ptr(),
            store.as_mut_ptr().cast(),
            store.len(),
            &mut result,
        )
    };
    if status != 0 || result.is_null() {
        return Err(Error::Home);
    }
    let passwd = unsafe { passwd.assume_init() };
    if passwd.pw_uid != uid || passwd.pw_dir.is_null() {
        return Err(Error::Home);
    }
    // SAFETY: pw_dir is a NUL-terminated field from the live passwd buffer.
    let path = unsafe { CStr::from_ptr(passwd.pw_dir) };
    Ok(PathBuf::from(std::ffi::OsStr::from_bytes(path.to_bytes())))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        os::unix::fs::{DirBuilderExt, PermissionsExt},
        time::{SystemTime, UNIX_EPOCH},
    };

    #[test]
    fn login_scope_is_stable_and_collision_never_starts_another_owner() {
        let home = crate::chat_relay::tests::fixture_temp_root().join(format!(
            "mairon-login-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::DirBuilder::new().mode(0o700).create(&home).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(home.clone());
        let scope = LoginProfile::from_home(home).unwrap();
        assert_eq!(scope.state, scope.home.join(".local/share/mairon/chat"));
        assert_eq!(scope.database, scope.home.join("Library/Messages/chat.db"));
        assert_eq!(scope.existing().err(), Some(Error::Pairing));
        assert!(!scope.state.exists());
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&scope.state)
            .unwrap();
        fs::write(
            scope.state.join("bearer"),
            b"fixture-only-bearer-for-login-test",
        )
        .unwrap();
        fs::write(scope.state.join("peer"), b"+12025550103").unwrap();
        for name in ["bearer", "peer"] {
            fs::set_permissions(scope.state.join(name), fs::Permissions::from_mode(0o600)).unwrap();
        }
        let incumbent = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let occupied = incumbent.local_addr().unwrap().port();
        assert_eq!(
            scope.reserve_for_test(occupied).err(),
            Some(Error::Listener)
        );
        drop(incumbent);
        let first = scope.reserve_for_test(0).unwrap();
        assert!(first.listener.local_addr().unwrap().ip().is_loopback());
        assert_eq!(scope.reserve_for_test(0).err(), Some(Error::Owned));
        drop(first);
        let _reopened = scope.reserve_for_test(0).unwrap();
        assert_eq!(
            fs::read(scope.state.join("bearer")).unwrap(),
            b"fixture-only-bearer-for-login-test"
        );
    }
}
