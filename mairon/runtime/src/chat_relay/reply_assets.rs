//! Reply-status attachment identity: one physical Messages row, never a path
//! from the request or the ledger. The legacy wire ID is the attachment GUID.
use super::native_media::{self, Error, Media, MAX_MEDIA};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::{
    collections::BTreeSet,
    path::{Path, PathBuf},
};

const MAX_REPLY_ATTACHMENTS: usize = 32;

pub(crate) fn valid_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 256
        && id == id.trim()
        && id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"._:-".contains(&byte))
}

pub(crate) struct Entry {
    id: String,
    filename: String,
    mime: String,
}

impl Entry {
    pub(crate) fn wire(&self) -> Value {
        let kind = if self.mime.starts_with("image/") {
            "image"
        } else if self.mime.starts_with("video/") {
            "video"
        } else {
            "file"
        };
        json!({"id":self.id,"kind":kind,"label":null})
    }
    pub(crate) fn id(&self) -> &str {
        &self.id
    }
    pub(crate) fn bytes(&self, home: &Path) -> Result<Media, Error> {
        let root = home.join("Library/Messages/Attachments");
        let file = self
            .filename
            .strip_prefix("~/")
            .map_or_else(|| PathBuf::from(&self.filename), |leaf| home.join(leaf));
        let data = native_media::read_under(home, &root, &file).ok_or(Error::Unknown)?;
        Ok(Media {
            data,
            mime: self.mime.clone(),
        })
    }
}

pub(crate) fn entries(db: &Connection, message_row: i64) -> Result<Vec<Entry>, Error> {
    let mut stmt=db.prepare("SELECT a.guid,a.filename,a.mime_type,a.total_bytes FROM attachment a
        JOIN message_attachment_join j ON j.attachment_id=a.ROWID WHERE j.message_id=?1 ORDER BY a.ROWID LIMIT 33").map_err(|_|Error::Unavailable)?;
    let mut rows = stmt.query([message_row]).map_err(|_| Error::Unavailable)?;
    let mut result = Vec::new();
    let mut unique = BTreeSet::new();
    while let Some(row) = rows.next().map_err(|_| Error::Unavailable)? {
        let id: Option<String> = row.get(0).map_err(|_| Error::Unavailable)?;
        let filename: Option<String> = row.get(1).map_err(|_| Error::Unavailable)?;
        let mime: Option<String> = row.get(2).map_err(|_| Error::Unavailable)?;
        let bytes: Option<i64> = row.get(3).map_err(|_| Error::Unavailable)?;
        let Some(id) = id.filter(|id| valid_id(id)) else {
            return Err(Error::Unknown);
        };
        let Some(filename) =
            filename.filter(|file| !file.is_empty() && file.len() < 4096 && !file.contains('\0'))
        else {
            return Err(Error::Unknown);
        };
        if result.len() == MAX_REPLY_ATTACHMENTS
            || !unique.insert(id.clone())
            || bytes.is_some_and(|len| len < 0 || len > MAX_MEDIA as i64)
        {
            return Err(Error::Unknown);
        }
        let mime = native_media::media_type(mime.as_deref(), Path::new(&filename));
        result.push(Entry { id, filename, mime });
    }
    Ok(result)
}

pub(crate) fn validate_descriptors(raw: &Value) -> Option<&[Value]> {
    let media = raw.as_array()?;
    if media.len() > MAX_REPLY_ATTACHMENTS {
        return None;
    }
    let mut unique = BTreeSet::new();
    for item in media {
        let id = item["id"].as_str().filter(|id| valid_id(id))?;
        if item.as_object()?.len() != 3
            || !unique.insert(id)
            || !matches!(item["kind"].as_str(), Some("image" | "video" | "file"))
            || !(item.get("label")?.is_null()
                || matches!(item["label"].as_str(), Some("before" | "after")))
        {
            return None;
        }
    }
    Some(media)
}
