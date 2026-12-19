#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Permission {
    Granted,
    Denied,
    ConsentNeeded,
    MessagesNotRunning,
    Unavailable,
}

impl Permission {
    pub(crate) fn from_status(code: i32) -> Self {
        match code {
            0 => Self::Granted,
            -1743 => Self::Denied,
            -1744 => Self::ConsentNeeded,
            -600 => Self::MessagesNotRunning,
            _ => Self::Unavailable,
        }
    }

    #[cfg(target_os = "macos")]
    fn wire(&self) -> &'static str {
        match self {
            Self::Granted => "granted",
            Self::Denied => "denied",
            Self::ConsentNeeded => "consent_needed",
            Self::MessagesNotRunning => "messages_not_running",
            Self::Unavailable => "unavailable",
        }
    }
}

/// One-shot only: queries this executable's permission and never prompts,
/// launches Messages, sends an Apple event or opens a listener.
#[cfg(target_os = "macos")]
pub(crate) fn probe_in_responsible_process() -> Result<i32, String> {
    use std::{ffi::c_void, sync::mpsc, time::Duration};

    // The SDK defines the descriptor as a FourCharCode and a handle pointer.
    #[repr(C)]
    struct AeDesc {
        kind: u32,
        data: *mut c_void,
    }

    #[link(name = "ApplicationServices", kind = "framework")]
    unsafe extern "C" {
        fn AECreateDesc(kind: u32, data: *const c_void, length: isize, output: *mut AeDesc) -> i32;
        fn AEDisposeDesc(output: *mut AeDesc) -> i32;
        fn AEDeterminePermissionToAutomateTarget(
            target: *const AeDesc,
            class: u32,
            event: u32,
            ask: u8,
        ) -> i32;
    }

    // AppleEvents can wait on an OS service. A separate watchdog bounds this
    // diagnostic without moving the permission check into another identity.
    let (stop, wait) = mpsc::channel();
    let timer = std::thread::Builder::new().name("automation-probe-deadline".into()).spawn(move || {
        if matches!(wait.recv_timeout(Duration::from_secs(5)), Err(mpsc::RecvTimeoutError::Timeout)) {
            const TIMEOUT: &[u8] = b"{\"automation\":\"timed_out\",\"listener\":\"not_started\",\"prompted\":false}\n";
            // SAFETY: static bytes are valid for the duration of write. This
            // exits only the one-shot diagnostic; no listener or lock exists.
            unsafe { libc::write(libc::STDOUT_FILENO, TIMEOUT.as_ptr().cast(), TIMEOUT.len()); libc::_exit(1); }
        }
    }).map_err(|_| "Automation probe deadline unavailable")?;

    const BUNDLE: &[u8] = b"com.apple.MobileSMS";
    const WILDCARD: u32 = u32::from_be_bytes(*b"****");
    let mut target = AeDesc {
        kind: 0,
        data: std::ptr::null_mut(),
    };
    // SAFETY: the SDK accepts an exact byte count and a valid descriptor
    // out-pointer. Only a successfully created descriptor is used/disposed.
    let query = unsafe {
        let created = AECreateDesc(
            u32::from_be_bytes(*b"bund"),
            BUNDLE.as_ptr().cast(),
            BUNDLE.len() as isize,
            &mut target,
        );
        if created == 0 {
            let result = AEDeterminePermissionToAutomateTarget(&target, WILDCARD, WILDCARD, 0);
            AEDisposeDesc(&mut target);
            Ok(result)
        } else {
            Err(created)
        }
    };
    let _ = stop.send(());
    timer
        .join()
        .map_err(|_| "Automation probe deadline unavailable")?;
    let permission = query.map_or(Permission::Unavailable, Permission::from_status);
    let payload = serde_json::json!({"automation":permission.wire(),"listener":"not_started","prompted":false,"os_status":query.unwrap_or_else(|create_error|create_error)});
    println!("{payload}");
    Ok(i32::from(permission != Permission::Granted))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn automation_permission_distinguishes_unprompted_denial_from_unknown() {
        assert_eq!(Permission::from_status(0), Permission::Granted);
        assert_eq!(Permission::from_status(-1743), Permission::Denied);
        assert_eq!(Permission::from_status(-1744), Permission::ConsentNeeded);
        assert_eq!(
            Permission::from_status(-600),
            Permission::MessagesNotRunning
        );
        assert_eq!(Permission::from_status(-50), Permission::Unavailable);
    }
}
