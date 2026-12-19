//! Incumbent chat attachment payload and owner-private staging rules.
use base64::{
    alphabet,
    engine::{
        general_purpose::{GeneralPurpose, GeneralPurposeConfig},
        DecodePaddingMode,
    },
    Engine,
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, DirBuilder, OpenOptions},
    io::Write,
    os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    time::{Duration, SystemTime},
};

pub(crate) const MAX_BYTES: usize = 32 * 1024 * 1024;
const MAX_ENCODED: usize = 4 * MAX_BYTES.div_ceil(3);
const MAX_ATTACHMENTS: usize = 20;
const PRIVATE_PREFIX: &str = ".mairon-rust-upload-";
const ORPHAN_AGE: Duration = Duration::from_secs(86_400);
const STANDARD: GeneralPurpose = GeneralPurpose::new(
    &alphabet::STANDARD,
    GeneralPurposeConfig::new()
        .with_decode_allow_trailing_bits(true)
        .with_decode_padding_mode(DecodePaddingMode::RequireCanonical),
);

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    Invalid,
    Unavailable,
}

// Do not implement Debug: the held bytes are not a diagnostic.
pub(crate) struct Upload<'a> {
    name: &'a str,
    kind: &'a str,
    data: Vec<u8>,
}

pub(crate) fn parse(body: &Value) -> Result<Vec<Upload<'_>>, Error> {
    let mut list = match (body.get("attachment"), body.get("attachments")) {
        (None, None) => return Ok(Vec::new()),
        (Some(one), None) => vec![one],
        (None, Some(many)) => many
            .as_array()
            .filter(|items| (1..=MAX_ATTACHMENTS).contains(&items.len()))
            .ok_or(Error::Invalid)?
            .iter()
            .collect(),
        _ => return Err(Error::Invalid),
    };
    let mut total = 0;
    list.drain(..)
        .map(|value| {
            let name = value["name"]
                .as_str()
                .filter(|name| {
                    !name.is_empty()
                        && name.chars().count() <= 255
                        && name.len() <= 255
                        && !name.ends_with([' ', '.'])
                        && !name
                            .bytes()
                            .any(|b| b <= 31 || b == 127 || matches!(b, b'/' | b'\\'))
                })
                .ok_or(Error::Invalid)?;
            let kind = value["kind"]
                .as_str()
                .filter(|kind| matches!(*kind, "file" | "image" | "video"))
                .ok_or(Error::Invalid)?;
            if kind != "file" && kind != filename_kind(name) {
                return Err(Error::Invalid);
            }
            let encoded = value["data"]
                .as_str()
                .filter(|encoded| {
                    !encoded.is_empty() && encoded.len() <= MAX_ENCODED && encoded.is_ascii()
                })
                .ok_or(Error::Invalid)?;
            let data = STANDARD.decode(encoded).map_err(|_| Error::Invalid)?;
            total += data.len();
            if data.is_empty() || total > MAX_BYTES {
                return Err(Error::Invalid);
            }
            Ok(Upload { name, kind, data })
        })
        .collect()
}

fn filename_kind(name: &str) -> &'static str {
    let extension = Path::new(name)
        .extension()
        .and_then(|part| part.to_str())
        .map(str::to_ascii_lowercase);
    match extension.as_deref() {
        Some(
            "avif" | "bmp" | "emf" | "gif" | "heic" | "heif" | "ico" | "jpe" | "jpeg" | "jpg"
            | "jxl" | "pbm" | "pgm" | "png" | "pnm" | "ppm" | "svg" | "svgz" | "tif" | "tiff"
            | "webp" | "wmf" | "xbm" | "xpm",
        ) => "image",
        Some(
            "3g2" | "3gp" | "avi" | "flv" | "m1v" | "m2v" | "m4v" | "mkv" | "mov" | "movie" | "mp4"
            | "mpe" | "mpeg" | "mpg" | "ogv" | "qt" | "ts" | "webm" | "wmv",
        ) => "video",
        _ => "file",
    }
}

impl Upload<'_> {
    pub(crate) fn kind(&self) -> &str {
        self.kind
    }

    pub(crate) fn signature(&self) -> Value {
        json!([
            self.name,
            self.kind,
            format!("{:x}", Sha256::digest(&self.data))
        ])
    }
}

pub(crate) fn signature(uploads: &[Upload<'_>]) -> Value {
    match uploads {
        [] => Value::Null,
        [one] => one.signature(),
        _ => Value::Array(uploads.iter().map(Upload::signature).collect()),
    }
}

pub(crate) fn single_signature(value: &Value) -> bool {
    value.as_array().is_some_and(|fields| {
        fields.len() == 3
            && fields[0].as_str().is_some_and(|name| !name.is_empty())
            && fields[1]
                .as_str()
                .is_some_and(|kind| matches!(kind, "file" | "image" | "video"))
            && fields[2].as_str().is_some_and(|digest| {
                digest.len() == 64
                    && digest
                        .bytes()
                        .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
            })
    })
}

pub(crate) fn valid_signature(value: &Value) -> bool {
    value.is_null()
        || single_signature(value)
        || value.as_array().is_some_and(|items| {
            (2..=MAX_ATTACHMENTS).contains(&items.len()) && items.iter().all(single_signature)
        })
}

pub(crate) struct Staged {
    directory: PathBuf,
    file: PathBuf,
    created: bool,
}
impl Staged {
    pub(crate) fn path(&self) -> &Path {
        &self.file
    }
}
impl Drop for Staged {
    fn drop(&mut self) {
        if self.created {
            let _ = fs::remove_file(&self.file);
        }
        let _ = fs::remove_dir(&self.directory);
    }
}

/// Even for the Messages subprocess the bytes exist only while the staging
/// handle is retained. An owner-only directory and O_NOFOLLOW/O_EXCL prevent
/// accidental writes to earlier paths. A failed stage never starts an adapter.
pub(crate) fn stage(state: &Path, upload: &Upload<'_>) -> Result<Staged, Error> {
    stage_bytes(state, upload.name, &upload.data)
}

pub(crate) fn stage_dot_draft(state: &Path, data: &str) -> Result<Staged, Error> {
    if data.is_empty() || data.len() > 64 * 1024 {
        return Err(Error::Invalid);
    }
    stage_bytes(state, "message.txt", data.as_bytes())
}

fn stage_bytes(state: &Path, name: &str, bytes: &[u8]) -> Result<Staged, Error> {
    let owner = fs::symlink_metadata(state).map_err(|_| Error::Unavailable)?;
    if !state.is_absolute()
        || !owner.is_dir()
        || owner.uid() != unsafe { libc::getuid() }
        || owner.mode() & 0o077 != 0
    {
        return Err(Error::Unavailable);
    }
    let mut nonce = [0u8; 16];
    getrandom::getrandom(&mut nonce).map_err(|_| Error::Unavailable)?;
    let directory = state.join(format!(
        "{PRIVATE_PREFIX}{:032x}",
        u128::from_be_bytes(nonce)
    ));
    DirBuilder::new()
        .mode(0o700)
        .create(&directory)
        .map_err(|_| Error::Unavailable)?;
    let mut staged = Staged {
        file: directory.join(name),
        directory,
        created: false,
    };
    let mut file = OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC)
        .open(&staged.file)
        .map_err(|_| Error::Unavailable)?;
    staged.created = true;
    file.write_all(bytes)
        .and_then(|_| file.sync_all())
        .map_err(|_| Error::Unavailable)?;
    Ok(staged)
}

/// Run only from the successfully acquired login listener, while its exact
/// owner lock is held. Leave the incumbent's files and recent work alone.
pub(crate) fn reap_orphans(state: &Path, now: SystemTime) -> usize {
    let Ok(directories) = fs::read_dir(state) else {
        return 0;
    };
    let mut reaped = 0;
    for entry in directories.take(256).flatten() {
        if reaped == 16 {
            break;
        }
        let name = entry.file_name();
        let Some(nonce) = name
            .to_str()
            .and_then(|name| name.strip_prefix(PRIVATE_PREFIX))
        else {
            continue;
        };
        if nonce.len() != 32
            || !nonce
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        {
            continue;
        }
        let directory = entry.path();
        let Ok(meta) = fs::symlink_metadata(&directory) else {
            continue;
        };
        if !meta.is_dir()
            || meta.uid() != unsafe { libc::getuid() }
            || meta.mode() & 0o077 != 0
            || !meta
                .modified()
                .ok()
                .and_then(|stamp| now.duration_since(stamp).ok())
                .is_some_and(|elapsed| elapsed >= ORPHAN_AGE)
        {
            continue;
        }
        let Ok(mut children) = fs::read_dir(&directory) else {
            continue;
        };
        if let Some(child) = children.next() {
            let Ok(child) = child else {
                continue;
            };
            if children.next().is_some() {
                continue;
            }
            let path = child.path();
            let Ok(meta) = fs::symlink_metadata(&path) else {
                continue;
            };
            if !meta.is_file()
                || meta.uid() != unsafe { libc::getuid() }
                || meta.mode() & 0o077 != 0
                || meta.nlink() != 1
            {
                continue;
            }
            if fs::remove_file(path).is_err() {
                continue;
            }
        }
        if fs::remove_dir(directory).is_ok() {
            reaped += 1;
        }
    }
    reaped
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parses_legacy_single_and_ordered_shapes_without_accepting_unsafe_filenames() {
        let item = json!({"name":"Fixture file.png","kind":"image","data":"aGk="});
        let one = json!({"attachment":item});
        let uploads = parse(&one).unwrap();
        let expected = json!([
            "Fixture file.png",
            "image",
            format!("{:x}", Sha256::digest(b"hi"))
        ]);
        assert_eq!(signature(&uploads), expected);
        let ordered =
            json!({"attachments":[item, {"name":"Other.mov","kind":"video","data":"aGk="}]});
        assert_eq!(signature(&parse(&ordered).unwrap())[0], expected);
        assert_eq!(signature(&parse(&ordered).unwrap())[1][0], "Other.mov");
        for bad in [
            json!({"attachment":item,"attachments":[]}),
            json!({"attachments":[]}),
            json!({"attachment":{"name":"../Fixture.png","kind":"image","data":"aGk="}}),
            json!({"attachment":{"name":"Fixture.png","kind":"video","data":"aGk="}}),
            json!({"attachment":{"name":"Fixture.png","kind":"image","data":"aGk"}}),
        ] {
            assert!(matches!(parse(&bad), Err(Error::Invalid)));
        }
    }
    #[test]
    fn staging_keeps_the_original_basename_and_cleans_up_on_return() {
        let fixture = crate::chat_relay::tests::fixture_temp_root()
            .join(format!("mairon-upload-stage-{}", std::process::id()));
        DirBuilder::new().mode(0o700).create(&fixture).unwrap();
        let body =
            json!({"attachment":{"name":"synthetic photo.png","kind":"image","data":"aGk="}});
        let uploads = parse(&body).unwrap();
        let staged = stage(&fixture, &uploads[0]).unwrap();
        let path = staged.path().to_owned();
        assert_eq!(path.file_name().unwrap(), "synthetic photo.png");
        assert_eq!(fs::read(&path).unwrap(), b"hi");
        assert_eq!(fs::metadata(&path).unwrap().mode() & 0o777, 0o600);
        assert_eq!(
            fs::metadata(path.parent().unwrap()).unwrap().mode() & 0o777,
            0o700
        );
        drop(staged);
        assert!(!path.exists());
        assert_eq!(fs::read_dir(&fixture).unwrap().count(), 0);
        fs::remove_dir(fixture).unwrap();
    }
    #[test]
    fn restart_cleanup_removes_only_old_private_rust_artifacts() {
        use std::os::unix::fs::symlink;
        let state = crate::chat_relay::tests::fixture_temp_root()
            .join(format!("mairon-upload-reap-{}", std::process::id()));
        DirBuilder::new().mode(0o700).create(&state).unwrap();
        let old_empty = state.join(format!("{PRIVATE_PREFIX}{:032x}", 2));
        let with_link = state.join(format!("{PRIVATE_PREFIX}{:032x}", 3));
        let incumbent = state.join(".mairon-upload-123");
        for dir in [&old_empty, &with_link, &incumbent] {
            DirBuilder::new().mode(0o700).create(dir).unwrap();
        }
        let bytes = b"fixture-only";
        let body =
            json!({"attachment":{"name":"owned.png","kind":"image","data":"Zml4dHVyZS1vbmx5"}});
        let items = parse(&body).unwrap();
        let staged = stage(&state, &items[0]).unwrap();
        let orphan = staged.path().to_owned();
        let directory = orphan.parent().unwrap().to_owned();
        assert_eq!(fs::read(&orphan).unwrap(), bytes);
        // A killed process did not run Drop; use the actual staging path and
        // lifetime behavior rather than fabricating a correctly named orphan.
        std::mem::forget(staged);
        let other = incumbent.join("incumbent.png");
        fs::write(&other, bytes).unwrap();
        symlink(&other, with_link.join("link.png")).unwrap();
        let now = SystemTime::now();
        assert_eq!(reap_orphans(&state, now), 0);
        assert!(orphan.is_file());
        assert_eq!(
            reap_orphans(&state, now + ORPHAN_AGE + Duration::from_secs(1)),
            2
        );
        assert!(!orphan.exists() && !directory.exists());
        assert_eq!(fs::read(&other).unwrap(), bytes);
        assert!(with_link
            .join("link.png")
            .symlink_metadata()
            .unwrap()
            .is_symlink());
        fs::remove_dir_all(state).unwrap();
    }
}
