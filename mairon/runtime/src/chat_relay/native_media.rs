use super::{messages, thread_codec};
use rusqlite::params;
use std::{
    ffi::{CStr, CString},
    fs::{File, OpenOptions},
    io::Read,
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::{
            ffi::OsStrExt,
            fs::{MetadataExt, OpenOptionsExt},
        },
    },
    path::{Component, Path, PathBuf},
};

pub(crate) const MAX_MEDIA: u64 = 32 * 1024 * 1024;
const MAX_ROWS_PER_MESSAGE: usize = 128;

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    Unknown,
    Unavailable,
    Invalid,
}

pub(crate) struct Media {
    pub(crate) data: Vec<u8>,
    pub(crate) mime: String,
}

/// Exact direct attachment only. A folded follower row needs separate proof
/// that it belongs to the held header. Never infer that link by adjacency here.
pub(crate) fn read_direct(
    database: &Path,
    owner_home: &Path,
    peer: &str,
    bearer: &[u8],
    guid: &str,
    token: &str,
) -> Result<Media, Error> {
    if !owner_home.is_absolute()
        || guid.is_empty()
        || guid.len() > 128
        || token.len() != 32
        || !token
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    {
        return Err(Error::Invalid);
    }
    let mut connection = messages::open_readonly(database).map_err(|_| Error::Unavailable)?;
    let read = connection.transaction().map_err(|_| Error::Unavailable)?;
    let (chat, _) = messages::resolve_chat(&read, peer).map_err(|_| Error::Unavailable)?;
    let mut sources = read
        .prepare(
            "SELECT m.ROWID FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID
         LEFT JOIN handle h ON h.ROWID=m.handle_id
         WHERE j.chat_id=?1 AND m.guid=?2 AND (m.is_from_me=1 OR h.id=?3)
           AND COALESCE(m.date_retracted,0)=0
           AND COALESCE(m.associated_message_type,0) NOT BETWEEN 2000 AND 3999 LIMIT 2",
        )
        .map_err(|_| Error::Unavailable)?;
    let mut source = sources
        .query(params![chat, guid, peer])
        .map_err(|_| Error::Unavailable)?;
    let Some(found) = source.next().map_err(|_| Error::Unavailable)? else {
        return Err(Error::Unknown);
    };
    let message_row: i64 = found.get(0).map_err(|_| Error::Unavailable)?;
    if source.next().map_err(|_| Error::Unavailable)?.is_some() {
        return Err(Error::Unknown);
    }
    let has_size: bool = read
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM pragma_table_info('attachment') WHERE name='total_bytes')",
            [],
            |row| row.get(0),
        )
        .map_err(|_| Error::Unavailable)?;
    let size = if has_size { "a.total_bytes" } else { "NULL" };
    let sql = format!(
        "SELECT a.ROWID,a.filename,a.mime_type,{size} FROM attachment a
        JOIN message_attachment_join j ON j.attachment_id=a.ROWID WHERE j.message_id=?1 LIMIT ?2"
    );
    let mut query = read.prepare(&sql).map_err(|_| Error::Unavailable)?;
    let mut rows = query
        .query(params![message_row, (MAX_ROWS_PER_MESSAGE + 1) as i64])
        .map_err(|_| Error::Unavailable)?;
    let mut selected = None;
    let mut count = 0;
    while let Some(row) = rows.next().map_err(|_| Error::Unavailable)? {
        count += 1;
        if count > MAX_ROWS_PER_MESSAGE {
            return Err(Error::Unavailable);
        }
        let row_id: i64 = row.get(0).map_err(|_| Error::Unavailable)?;
        let expected = thread_codec::attachment_token(bearer, guid, row_id);
        let diff = expected
            .bytes()
            .zip(token.bytes())
            .fold(0u8, |diff, (a, b)| diff | (a ^ b));
        if diff != 0 {
            continue;
        }
        if selected.is_some() {
            return Err(Error::Unknown);
        }
        let stated: Option<i64> = row.get(3).map_err(|_| Error::Unavailable)?;
        if stated.is_some_and(|bytes| bytes < 0 || bytes > MAX_MEDIA as i64) {
            return Err(Error::Unknown);
        }
        let path: Option<String> = row.get(1).map_err(|_| Error::Unavailable)?;
        let mime: Option<String> = row.get(2).map_err(|_| Error::Unavailable)?;
        selected = Some((path.ok_or(Error::Unknown)?, mime));
    }
    let (path, mime) = selected.ok_or(Error::Unknown)?;
    let root = owner_home.join("Library/Messages/Attachments");
    let candidate = path
        .strip_prefix("~/")
        .map(|rest| owner_home.join(rest))
        .unwrap_or_else(|| PathBuf::from(path));
    let data = read_under(owner_home, &root, &candidate).ok_or(Error::Unknown)?;
    Ok(Media {
        data,
        mime: media_type(mime.as_deref(), &candidate),
    })
}

pub(crate) fn read_under(home: &Path, root: &Path, candidate: &Path) -> Option<Vec<u8>> {
    let names: Vec<_> = candidate
        .strip_prefix(root)
        .ok()?
        .components()
        .map(|part| match part {
            Component::Normal(name) => CString::new(name.as_bytes()).ok(),
            _ => None,
        })
        .collect::<Option<Vec<_>>>()?;
    let (name, parents) = names.split_last()?;
    let directory_flags =
        libc::O_RDONLY | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK;
    let mut directory = OpenOptions::new()
        .read(true)
        .custom_flags(directory_flags)
        .open(home)
        .ok()?;
    for part in [c"Library", c"Messages", c"Attachments"] {
        directory = open_child(&directory, part, directory_flags)?;
    }
    for part in parents {
        directory = open_child(&directory, part, directory_flags)?;
    }
    let file = open_child(
        &directory,
        name,
        libc::O_RDONLY | libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK,
    )?;
    let metadata = file.metadata().ok()?;
    if !metadata.is_file()
        || metadata.len() > MAX_MEDIA
        || metadata.uid() != unsafe { libc::getuid() }
        || metadata.nlink() != 1
    {
        return None;
    }
    let mut data = Vec::new();
    file.take(MAX_MEDIA + 1).read_to_end(&mut data).ok()?;
    (data.len() <= MAX_MEDIA as usize).then_some(data)
}

fn open_child(parent: &File, name: &CStr, flags: libc::c_int) -> Option<File> {
    // SAFETY: the parent descriptor and name live through the call. The result
    // is a new descriptor and File takes ownership only on success.
    let fd = unsafe { libc::openat(parent.as_raw_fd(), name.as_ptr(), flags) };
    (fd >= 0).then(|| unsafe { File::from_raw_fd(fd) })
}

pub(crate) fn media_type(value: Option<&str>, path: &Path) -> String {
    if let Some(value) = value.filter(|v| !v.is_empty()) {
        if let Some((category, subtype)) = value.split_once('/') {
            if matches!(category, "image" | "video")
                && !matches!(subtype.to_ascii_lowercase().as_str(), "svg+xml" | "svg")
                && !subtype.is_empty()
                && subtype.len() < 80
                && subtype
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b".+-".contains(&b))
            {
                return value.to_owned();
            }
        }
        return "application/octet-stream".to_owned();
    }
    match path
        .extension()
        .and_then(|ext| ext.to_str())
        .map(str::to_ascii_lowercase)
        .as_deref()
    {
        Some("png") => "image/png",
        Some("jpg" | "jpeg") => "image/jpeg",
        Some("gif") => "image/gif",
        Some("webp") => "image/webp",
        Some("heic") => "image/heic",
        Some("mp4") => "video/mp4",
        Some("mov") => "video/quicktime",
        _ => "application/octet-stream",
    }
    .to_owned()
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::Connection;
    use std::sync::atomic::{AtomicU64, Ordering};
    use std::{
        fs,
        os::unix::fs::{symlink, DirBuilderExt},
    };
    const A: &str = "+12025550103";
    const BEARER: &[u8] = b"synthetic-media-bearer";

    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let home = crate::chat_relay::tests::fixture_temp_root().join(format!(
                "mairon-media-{}-{}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::DirBuilder::new().mode(0o700).create(&home).unwrap();
            let root = home.join("Library/Messages/Attachments");
            fs::create_dir_all(root.join("paired")).unwrap();
            fs::write(root.join("paired/example.png"), b"synthetic media bytes").unwrap();
            let connection = Connection::open(home.join("fixture-chat.sqlite")).unwrap();
            connection.execute_batch("CREATE TABLE chat(chat_identifier,service_name,style,guid);
               CREATE TABLE handle(id);
               CREATE TABLE message(guid,handle_id,is_from_me,date_retracted,associated_message_type);
               CREATE TABLE chat_message_join(chat_id,message_id);
               CREATE TABLE attachment(filename,mime_type);
               CREATE TABLE message_attachment_join(attachment_id,message_id);
               INSERT INTO chat VALUES ('+12025550103','iMessage',45,'fixture-1'),('+12025550104','iMessage',45,'fixture-2');
               INSERT INTO handle VALUES ('+12025550103'),('+12025550104');
               INSERT INTO message VALUES ('paired-guid',1,0,0,0),('other-guid',2,0,0,0),('mismatched-handle',2,0,0,0),('recalled',1,0,1,0);
               INSERT INTO chat_message_join VALUES (1,1),(2,2),(1,3),(1,4);
               INSERT INTO attachment VALUES ('~/Library/Messages/Attachments/paired/example.png','image/png');
               INSERT INTO message_attachment_join VALUES (1,1),(1,2),(1,3),(1,4);").unwrap();
            Self(home)
        }
        fn read(&self, guid: &str, token: &str) -> Result<Media, Error> {
            read_direct(
                &self.0.join("fixture-chat.sqlite"),
                &self.0,
                A,
                BEARER,
                guid,
                token,
            )
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn signed_token_only_reads_unique_direct_attachment_in_exact_chat() {
        let fixture = Fixture::new();
        let token = thread_codec::attachment_token(BEARER, "paired-guid", 1);
        let file = fixture.read("paired-guid", &token).unwrap();
        assert_eq!(file.data, b"synthetic media bytes");
        assert_eq!(file.mime, "image/png");
        for guid in ["other-guid", "mismatched-handle", "recalled"] {
            assert_eq!(
                fixture
                    .read(guid, &thread_codec::attachment_token(BEARER, guid, 1))
                    .err(),
                Some(Error::Unknown)
            );
        }
        assert_eq!(
            fixture
                .read(
                    "paired-guid",
                    &thread_codec::attachment_token(BEARER, "other-guid", 1)
                )
                .err(),
            Some(Error::Unknown)
        );
        assert_eq!(
            fixture.read("paired-guid", "invalid-token").err(),
            Some(Error::Invalid)
        );
    }

    #[test]
    fn files_cannot_escape_root_or_exceed_budget() {
        let fixture = Fixture::new();
        let root = fixture.0.join("Library/Messages/Attachments");
        let file = root.join("paired/example.png");
        let token = thread_codec::attachment_token(BEARER, "paired-guid", 1);
        let connection = OpenOptions::new().write(true).open(&file).unwrap();
        connection.set_len(MAX_MEDIA + 1).unwrap();
        assert_eq!(
            fixture.read("paired-guid", &token).err(),
            Some(Error::Unknown)
        );
        fs::remove_file(&file).unwrap();
        let outside = fixture.0.join("fixture-secret");
        fs::write(&outside, b"outside fixture bytes").unwrap();
        symlink(&outside, &file).unwrap();
        assert_eq!(
            fixture.read("paired-guid", &token).err(),
            Some(Error::Unknown)
        );
        assert!(read_under(&fixture.0, &root, &root.join("../../../fixture-secret")).is_none());
        fs::remove_file(&file).unwrap();
        fs::hard_link(&outside, &file).unwrap();
        assert_eq!(
            fixture.read("paired-guid", &token).err(),
            Some(Error::Unknown)
        );
        assert_eq!(
            media_type(Some("image/svg+xml"), &file),
            "application/octet-stream"
        );
        assert_eq!(
            media_type(Some("image/png\r\nX-Evil: 1"), &file),
            "application/octet-stream"
        );
    }
}
