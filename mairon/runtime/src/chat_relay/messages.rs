use rusqlite::{params, Connection, OpenFlags};
use std::{
    fs::OpenOptions, io::ErrorKind, os::unix::fs::OpenOptionsExt, path::Path, time::Duration,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Readiness {
    Ready,
    AccessDenied,
    MissingStore,
    StoreUnavailable,
    Unconfigured,
    DestinationUnavailable,
}

impl Readiness {
    pub(crate) fn wire(self) -> (u16, &'static str) {
        match self {
            Self::Ready => (200, "ready"),
            Self::AccessDenied => (503, "messages_access_denied"),
            Self::MissingStore => (503, "messages_store_missing"),
            Self::StoreUnavailable => (503, "messages_unavailable"),
            Self::Unconfigured => (503, "destination_not_configured"),
            Self::DestinationUnavailable => (503, "destination_unavailable"),
        }
    }
}

pub(crate) fn readiness(database: &Path, peer: Option<&str>) -> Readiness {
    let Some(peer) = peer.filter(|peer| !peer.is_empty()) else {
        return Readiness::Unconfigured;
    };
    match one_to_one(database, peer) {
        Ok(_) => Readiness::Ready,
        Err(problem) => problem,
    }
}

/// Use the same private read-only store and exact single-peer predicate as
/// the existing relay. This does not imply that Apple exposes a public
/// Messages-history API, or that Full Disk Access already applies to us.
pub(crate) fn one_to_one(database: &Path, peer: &str) -> Result<(i64, String), Readiness> {
    let connection = open_readonly(database)?;
    resolve_chat(&connection, peer)
}

pub(crate) fn open_readonly(database: &Path) -> Result<Connection, Readiness> {
    inspect_store(database)?;
    let conn = Connection::open_with_flags(
        database,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NOFOLLOW,
    )
    .map_err(|_| Readiness::StoreUnavailable)?;
    conn.busy_timeout(Duration::from_secs(1))
        .map_err(|_| Readiness::StoreUnavailable)?;
    Ok(conn)
}

pub(crate) fn resolve_chat(conn: &Connection, peer: &str) -> Result<(i64, String), Readiness> {
    let mut statement = conn
        .prepare(
            "SELECT ROWID, guid FROM chat WHERE chat_identifier = ?1 \
        AND service_name = 'iMessage' AND style = 45 LIMIT 2",
        )
        .map_err(|_| Readiness::StoreUnavailable)?;
    let mut rows = statement
        .query(params![peer])
        .map_err(|_| Readiness::StoreUnavailable)?;
    let row = rows
        .next()
        .map_err(|_| Readiness::StoreUnavailable)?
        .ok_or(Readiness::DestinationUnavailable)?;
    let chat = (
        row.get(0).map_err(|_| Readiness::StoreUnavailable)?,
        row.get(1).map_err(|_| Readiness::StoreUnavailable)?,
    );
    if rows
        .next()
        .map_err(|_| Readiness::StoreUnavailable)?
        .is_some()
    {
        return Err(Readiness::DestinationUnavailable);
    }
    Ok(chat)
}

fn inspect_store(database: &Path) -> Result<(), Readiness> {
    let original = database.as_os_str();
    for suffix in ["", "-wal", "-shm"] {
        let mut path = original.to_os_string();
        path.push(suffix);
        match OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK)
            .open(path)
        {
            Ok(file) if file.metadata().is_ok_and(|meta| meta.is_file()) => (),
            Ok(_) => return Err(Readiness::StoreUnavailable),
            Err(e) if e.kind() == ErrorKind::NotFound && !suffix.is_empty() => (),
            Err(e) => return Err(classify_open(e.kind())),
        }
    }
    Ok(())
}

pub(crate) fn classify_open(kind: ErrorKind) -> Readiness {
    match kind {
        ErrorKind::PermissionDenied => Readiness::AccessDenied,
        ErrorKind::NotFound => Readiness::MissingStore,
        _ => Readiness::StoreUnavailable,
    }
}
