use super::{
    messages,
    thread_codec::{self, Cursor, ThreadQuery},
};
use rusqlite::{params, Row};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    path::Path,
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_TEXT: usize = 65536;
const APPLE_EPOCH_MS: i64 = 978307200000;
const BODY_BUDGET: usize = 1536 * 1024;

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum HistoryError {
    Unavailable,
    UnportedFixture,
}

impl From<rusqlite::Error> for HistoryError {
    fn from(_: rusqlite::Error) -> Self {
        Self::Unavailable
    }
}

struct Item {
    row: i64,
    guid: String,
    text: Option<String>,
    timestamp: i64,
    from_me: bool,
    undecodable: bool,
}

// Phase 1 transcript fixture: read plain rows and all cursor directions, with
// an explicit failure if a fixture calls a behavior not yet ported. This avoids
// presenting partial data or false completion as protocol compatibility.
pub(crate) fn plain_fixture_page(
    path: &Path,
    peer: &str,
    bearer: &[u8],
    query: &ThreadQuery,
) -> Result<Value, HistoryError> {
    if query.wait_ms > 0 {
        return Err(HistoryError::UnportedFixture);
    }
    let mut conn = messages::open_readonly(path).map_err(|_| HistoryError::Unavailable)?;
    let txn = conn.transaction()?;
    let (chat, guid) = messages::resolve_chat(&txn, peer).map_err(|_| HistoryError::Unavailable)?;
    let top: i64 = txn.query_row(
        "SELECT COALESCE(MAX(message_id), 0) FROM chat_message_join WHERE chat_id = ?1",
        [chat],
        |row| row.get(0),
    )?;
    let unsupported: bool = txn.query_row("SELECT EXISTS(SELECT 1 FROM message m JOIN chat_message_join j \
         ON j.message_id=m.ROWID WHERE j.chat_id=?1 AND (COALESCE(m.cache_has_attachments, 0) != 0 \
         OR COALESCE(m.thread_originator_guid, '') != '' OR COALESCE(m.date_edited, 0) > 0 \
         OR COALESCE(m.date_retracted, 0) > 0 OR COALESCE(m.associated_message_type, 0) BETWEEN 2000 AND 3999))",
                                           [chat], |row| row.get(0))?;
    if unsupported {
        return Err(HistoryError::UnportedFixture);
    }
    let digest = Sha256::digest(b"")
        .iter()
        .take(8)
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let reset = query
        .after
        .as_ref()
        .is_some_and(|cursor| cursor.row_id > top);
    let after = query.after.as_ref().filter(|_| !reset);
    if after.is_some_and(|cursor| cursor.digest != digest) {
        // The real backend must emit edits/retractions before we can accept this.
        return Err(HistoryError::UnportedFixture);
    }
    let before = query.before.as_ref();
    let page_limit = query.limit as i64;
    let select = "SELECT m.ROWID,m.guid,m.date,m.is_from_me,m.text,m.attributedBody, \
                  h.id FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID \
                  LEFT JOIN handle h ON h.ROWID=m.handle_id WHERE j.chat_id=?1";
    let order = if after.is_some() {
        "AND m.ROWID>?2 ORDER BY m.ROWID ASC LIMIT ?3"
    } else {
        "AND m.ROWID<?2 ORDER BY m.ROWID DESC LIMIT ?3"
    };
    let marker = after.or(before).map_or(i64::MAX, |cursor| cursor.row_id);
    let sql = format!("{select} {order}");
    let mut s = txn.prepare(&sql)?;
    let mut rows = s.query(params![chat, marker, page_limit])?;
    let mut items = Vec::new();
    while let Some(row) = rows.next()? {
        items.push(parse_row(row, peer)?);
    }
    if after.is_none() && items.iter().any(|item| item.undecodable) {
        // Don't pretend we've retained the legacy row when the decoder cannot read it.
        return Err(HistoryError::UnportedFixture);
    }
    let mut budget = 0;
    let mut stale = false;
    let mut keep = 0;
    for item in &items {
        if item.undecodable {
            stale = true;
            break;
        }
        budget += item.text.as_ref().map_or(0, |t| t.chars().count());
        if budget > BODY_BUDGET && keep > 0 {
            break;
        }
        keep += 1;
    }
    items.truncate(keep);
    let processed = after.map_or(top, |cursor| {
        items.last().map_or(cursor.row_id, |item| item.row)
    });
    let earliest = items.iter().map(|item| item.row).min();
    let has_earlier = if let Some(row) = earliest.filter(|_| after.is_none()) {
        txn.query_row(
            "SELECT EXISTS(SELECT 1 FROM chat_message_join WHERE chat_id=?1 AND message_id<?2)",
            [chat, row],
            |r| r.get::<_, bool>(0),
        )?
    } else {
        false
    };
    let cursor = |row| {
        Cursor {
            row_id: row,
            digest: digest.clone(),
        }
        .wire()
    };
    let mut represented = items.into_iter().map(|item| {
        let mut text = item.text;
        let truncated = text.as_ref().is_some_and(|t| t.len() > MAX_TEXT);
        if let Some(t) = &mut text {
            if truncated {
                let mut n = MAX_TEXT;
                while !t.is_char_boundary(n) { n -= 1; }
                t.truncate(n);
            }
        }
        let mut row = json!({"guid":item.guid,"ts":item.timestamp,"from_me":item.from_me,"text":text,
                              "retracted":false,"edited":false,"reply_to":null,"turn":null,
                              "reactions":[],"attachments":[],"origin":"external"});
        if truncated { row["truncated"] = json!(true); }
        row
    }).collect::<Vec<_>>();
    represented.sort_by(|a, b| {
        (a["ts"].as_i64(), a["guid"].as_str()).cmp(&(b["ts"].as_i64(), b["guid"].as_str()))
    });
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64;
    Ok(
        json!({"items": represented, "next_after":before.is_none().then(|| cursor(processed)),
      "prev_before":earliest.filter(|_| has_earlier).map(cursor), "has_earlier":has_earlier,
      "has_more":after.is_some() && !stale && processed < top, "stale":stale, "reset":reset,
      "epoch":thread_codec::epoch(bearer, chat, &guid), "server_time":now}),
    )
}

fn parse_row(row: &Row<'_>, peer: &str) -> Result<Item, HistoryError> {
    let from_me: bool = row.get(3)?;
    let handle: Option<String> = row.get(6)?;
    if !from_me && handle.as_deref() != Some(peer) {
        return Err(HistoryError::UnportedFixture);
    }
    let db_time: Option<i64> = row.get(2)?;
    let timestamp = match db_time.unwrap_or_default() {
        0 => 0,
        since_apple_epoch if since_apple_epoch.unsigned_abs() > 100_000_000_000 => {
            since_apple_epoch
                .div_euclid(1_000_000)
                .saturating_add(APPLE_EPOCH_MS)
        }
        since_apple_epoch => since_apple_epoch
            .saturating_mul(1000)
            .saturating_add(APPLE_EPOCH_MS),
    };
    let plain: Option<String> = row.get(4)?;
    let attributed: Option<Vec<u8>> = row.get(5)?;
    let (text, undecodable) = match plain.filter(|p| !p.is_empty()) {
        Some(text) => (Some(text), false),
        None => {
            let blob = attributed.as_deref().unwrap_or(&[]);
            let decoded = decode_typed_stream(blob);
            let undecodable = decoded.is_none() && !blob.is_empty();
            (decoded.map(str::to_owned), undecodable)
        }
    };
    let text = text
        .map(|t| t.replace('\u{fffc}', ""))
        .filter(|t| !t.trim().is_empty());
    // Tagged ledger correlations are not external rows and must not leak their system header.
    if text.as_ref().is_some_and(|t| {
        t.lines()
            .next()
            .unwrap_or_default()
            .trim()
            .starts_with("MAIRON ")
    }) {
        return Err(HistoryError::UnportedFixture);
    }
    Ok(Item {
        row: row.get(0)?,
        guid: row.get(1)?,
        text,
        timestamp,
        from_me,
        undecodable,
    })
}

pub(crate) fn decode_typed_stream(bytes: &[u8]) -> Option<&str> {
    const TAG: &[u8] = b"NSString";
    let idx = bytes.windows(TAG.len()).position(|window| window == TAG)? + TAG.len() + 5;
    let tail = bytes.get(idx..)?;
    let (size, header) = match *tail.first()? {
        0x81 => (
            u16::from_le_bytes(tail.get(1..3)?.try_into().ok()?) as usize,
            3usize,
        ),
        0x82 => (
            u32::from_le_bytes(tail.get(1..5)?.try_into().ok()?) as usize,
            5usize,
        ),
        0x83..=0xff => return None,
        size => (size as usize, 1usize),
    };
    std::str::from_utf8(tail.get(header..header.checked_add(size)?)?).ok()
}
