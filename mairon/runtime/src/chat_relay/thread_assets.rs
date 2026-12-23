use super::{history::HistoryError, native_media, thread_codec};
use rusqlite::{params_from_iter, types::Value as Sql, Connection};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
};

pub(crate) const TAPBACK: &str = "COALESCE(m.associated_message_type,0) BETWEEN 2000 AND 3999";
const MAX_ATTACHMENTS: usize = 32;
const MAX_REACTIONS: usize = 64;

pub(crate) fn attachment_descriptors(
    db: &Connection,
    row: i64,
    guid: &str,
    peer: &str,
    bearer: &[u8],
) -> Result<Vec<Value>, HistoryError> {
    let mut stmt = db.prepare(
        "SELECT a.ROWID,a.transfer_name,a.filename,a.mime_type,a.total_bytes
        FROM message_attachment_join j JOIN attachment a ON a.ROWID=j.attachment_id
        WHERE j.message_id=?1 ORDER BY a.ROWID LIMIT 33",
    )?;
    let mut rows = stmt.query([row])?;
    let mut descriptors = Vec::new();
    let peer_digits: String = peer.chars().filter(|c| c.is_ascii_digit()).collect();
    while let Some(row) = rows.next()? {
        if descriptors.len() >= MAX_ATTACHMENTS {
            return Err(HistoryError::Unavailable);
        }
        let id: i64 = row.get(0)?;
        let transferred: Option<String> = row.get(1)?;
        let private_path: Option<String> = row.get(2)?;
        let stored_mime: Option<String> = row.get(3)?;
        let size: Option<i64> = row.get(4)?;
        let path = Path::new(
            transferred
                .as_deref()
                .filter(|name| !name.trim().is_empty())
                .or(private_path.as_deref())
                .unwrap_or("attachment"),
        );
        let mut name = path
            .file_name()
            .and_then(|leaf| leaf.to_str())
            .unwrap_or("attachment")
            .to_owned();
        for token in [peer, peer_digits.as_str()] {
            if token.len() >= 4 {
                name = name.replace(token, "contact");
            }
        }
        let name: String = name.chars().filter(|c| !c.is_control()).take(256).collect();
        let mime = native_media::media_type(stored_mime.as_deref(), path);
        let kind = if mime.starts_with("image/") {
            "image"
        } else if mime.starts_with("video/") {
            "video"
        } else {
            "file"
        };
        descriptors.push(json!({"id":thread_codec::attachment_token(bearer,guid,id),"kind":kind,
            "name":if name.is_empty(){"attachment"}else{&name},"mime":mime,"size":size.unwrap_or(0).max(0)}));
    }
    Ok(descriptors)
}

/// Private review digest inputs, deliberately separate from public descriptors.
/// Preserve raw nullable fields; a dangling/invalid join is not an empty list.
pub(crate) type ReviewAttachment = (i64, Option<String>, Option<String>, Option<String>, Option<i64>);

pub(crate) fn review_attachments(
    db: &Connection,
    row: i64,
    has_attachments: bool,
) -> Result<Vec<ReviewAttachment>, HistoryError> {
    let mut stmt = db.prepare(
        "SELECT CASE WHEN typeof(j.attachment_id)='integer' THEN j.attachment_id ELSE NULL END,
            a.ROWID,
            CASE WHEN typeof(a.transfer_name)='null' OR (typeof(a.transfer_name)='text'
                AND length(CAST(a.transfer_name AS BLOB))<=4096) THEN a.transfer_name ELSE 0 END,
            CASE WHEN typeof(a.filename)='null' OR (typeof(a.filename)='text'
                AND length(CAST(a.filename AS BLOB))<=4096) THEN a.filename ELSE 0 END,
            CASE WHEN typeof(a.mime_type)='null' OR (typeof(a.mime_type)='text'
                AND length(CAST(a.mime_type AS BLOB))<=256) THEN a.mime_type ELSE 0 END,
            CASE WHEN typeof(a.total_bytes) IN ('integer','null') THEN a.total_bytes ELSE 'invalid' END
        FROM message_attachment_join j LEFT JOIN attachment a ON a.ROWID=j.attachment_id
        WHERE j.message_id=?1 ORDER BY a.ROWID LIMIT 33",
    )?;
    let mut rows = stmt.query([row])?;
    let mut raw = Vec::new();
    let mut previous = 0i64;
    while let Some(row) = rows.next()? {
        let joined: i64 = row.get(0)?;
        let id: i64 = row.get(1)?;
        let size: Option<i64> = row.get(5)?;
        if raw.len() >= MAX_ATTACHMENTS || id <= previous || joined != id
            || size.is_some_and(|n| n < 0) {
            return Err(HistoryError::Unavailable);
        }
        raw.push((id, row.get(2)?, row.get(3)?, row.get(4)?, size));
        previous = id;
    }
    if has_attachments != !raw.is_empty() { return Err(HistoryError::Unavailable); }
    Ok(raw)
}

pub(crate) fn reaction_target(raw: &str) -> Option<&str> {
    let direct = if let Some(target) = raw.strip_prefix("bp:") {
        target
    } else if let Some(pieces) = raw.strip_prefix("p:") {
        match pieces.split_once('/') {
            Some((position, target))
                if !position.is_empty() && position.bytes().all(|b| b.is_ascii_digit()) =>
            {
                target
            }
            _ => raw,
        }
    } else {
        raw
    };
    valid_id(direct).then_some(direct)
}

pub(crate) fn valid_id(value: &str) -> bool {
    !value.trim().is_empty() && value.len() <= 128 && !value.chars().any(char::is_control)
}

const TARGET:&str="CASE WHEN m.associated_message_guid LIKE 'bp:%' THEN substr(m.associated_message_guid,4)
 WHEN m.associated_message_guid LIKE 'p:%/%' THEN substr(m.associated_message_guid,instr(m.associated_message_guid,'/')+1)
 ELSE m.associated_message_guid END";

pub(crate) fn reactions(
    db: &Connection,
    chat: i64,
    peer: &str,
    guids: &BTreeSet<String>,
) -> Result<BTreeMap<String, Vec<Value>>, HistoryError> {
    if guids.is_empty() {
        return Ok(BTreeMap::new());
    }
    let has_emoji:bool=db.query_row("SELECT EXISTS(SELECT 1 FROM pragma_table_info('message') WHERE name='associated_message_emoji')",[],|row|row.get(0))?;
    let emoji = if has_emoji {
        "m.associated_message_emoji"
    } else {
        "NULL"
    };
    let mut results: BTreeMap<String, BTreeMap<(bool, i64, Option<String>), Value>> =
        BTreeMap::new();
    let wanted: Vec<_> = guids.iter().collect();
    for chunk in wanted.chunks(96) {
        let placeholders = std::iter::repeat_n("?", chunk.len())
            .collect::<Vec<_>>()
            .join(",");
        let sql=format!("SELECT m.is_from_me,h.id,m.date,m.associated_message_type,{emoji},m.associated_message_guid
            FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID LEFT JOIN handle h ON h.ROWID=m.handle_id
            WHERE j.chat_id=? AND {TAPBACK} AND {TARGET} IN ({placeholders}) ORDER BY m.ROWID LIMIT 8193");
        let args = std::iter::once(Sql::Integer(chat))
            .chain(chunk.iter().map(|id| Sql::Text((**id).clone())));
        let mut stmt = db.prepare(&sql)?;
        let mut rows = stmt.query(params_from_iter(args))?;
        let mut read = 0;
        while let Some(row) = rows.next()? {
            read += 1;
            if read > 8192 {
                return Err(HistoryError::Unavailable);
            }
            let from_me: bool = row.get(0)?;
            let sender: Option<String> = row.get(1)?;
            if !from_me && sender.as_deref() != Some(peer) {
                continue;
            }
            let date: Option<i64> = row.get(2)?;
            let action: i64 = row.get(3)?;
            let glyph: Option<String> = row.get(4)?;
            let tag: Option<String> = row.get(5)?;
            let Some(target) = tag
                .as_deref()
                .and_then(reaction_target)
                .filter(|target| guids.contains(*target))
            else {
                continue;
            };
            let base = action % 1000;
            let glyph = glyph.filter(|value| {
                !value.trim().is_empty()
                    && value.len() <= 128
                    && !value.chars().any(char::is_control)
            });
            let key = (from_me, base, if base == 6 { glyph.clone() } else { None });
            let bucket = results.entry(target.to_owned()).or_default();
            if action >= 3000 {
                bucket.remove(&key);
                continue;
            }
            let (kind, standard) = kind_and_emoji(base);
            bucket.insert(
                key,
                json!({"type":kind,"emoji":glyph.or_else(||standard.map(str::to_owned)),
                "from_me":from_me,"ts":apple_ms(date.unwrap_or_default())}),
            );
        }
    }
    results
        .into_iter()
        .map(|(guid, bucket)| {
            if bucket.len() > MAX_REACTIONS {
                return Err(HistoryError::Unavailable);
            }
            let mut ordered: Vec<_> = bucket.into_values().collect();
            ordered.sort_by(|a, b| {
                (a["ts"].as_i64(), a["type"].as_str()).cmp(&(b["ts"].as_i64(), b["type"].as_str()))
            });
            Ok((guid, ordered))
        })
        .collect()
}

fn kind_and_emoji(kind: i64) -> (&'static str, Option<&'static str>) {
    match kind {
        0 => ("love", Some("❤️")),
        1 => ("like", Some("👍")),
        2 => ("dislike", Some("👎")),
        3 => ("laugh", Some("😂")),
        4 => ("emphasis", Some("‼️")),
        5 => ("question", Some("❓")),
        _ => ("custom", None),
    }
}

pub(crate) fn apple_ms(value: i64) -> i64 {
    const EPOCH: i64 = 978_307_200_000;
    match value {
        0 => 0,
        n if n.unsigned_abs() > 100_000_000_000 => n.div_euclid(1_000_000).saturating_add(EPOCH),
        n => n.saturating_mul(1000).saturating_add(EPOCH),
    }
}
