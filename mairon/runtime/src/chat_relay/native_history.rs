use super::{
    history::{decode_typed_stream, HistoryError},
    messages,
    native_projection::{placeholder, project, RowView},
    thread_assets::{self, TAPBACK},
    thread_codec::{self, Cursor, ThreadQuery},
};
use rusqlite::{params, params_from_iter, types::Value as Sql, Connection, Row};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashMap, HashSet},
    path::Path,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

const PAGE_MAX: usize = 1536 * 1024;
const MAX_REVIEW_ROW_BYTES: usize = 512 * 1024;
const PHYSICAL_MAX: usize = 800;
const CHANGED_MAX: usize = 2048;
const ROW: &str = "SELECT m.ROWID,m.guid,m.date,m.is_from_me,
 CASE WHEN length(CAST(m.text AS BLOB))<=131072 THEN m.text END,
 CASE WHEN length(m.attributedBody)<=1048576 THEN m.attributedBody END,
 m.thread_originator_guid,COALESCE(m.cache_has_attachments,0),m.date_edited,m.date_retracted,h.id,
 COALESCE(m.associated_message_type,0),m.associated_message_guid,
 COALESCE(length(CAST(m.text AS BLOB)),0),COALESCE(length(m.attributedBody),0),m.service,m.is_sent,m.error
 FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID
 LEFT JOIN handle h ON h.ROWID=m.handle_id WHERE j.chat_id=?1";

struct Item {
    row: i64,
    guid: String,
    ts: i64,
    from_me: bool,
    text: Option<String>,
    parent: Option<String>,
    has_attachments: bool,
    edited: bool,
    retracted: bool,
    undecodable: bool,
    local_accept: bool,
    imessage: bool,
    legacy_time: Option<f64>,
    projection_changed_text: bool,
    native_origin_present: bool,
}

impl Item {
    fn view(&self) -> RowView {
        RowView {
            guid: self.guid.clone(),
            timestamp: self.ts,
            from_me: self.from_me,
            text: self.text.clone(),
            edited: self.edited,
            retracted: self.retracted,
            quote: None,
            reactions: vec![],
            attachments: vec![],
        }
    }
}

pub(crate) fn probe(path: &Path, peer: &str) -> Result<Cursor, HistoryError> {
    let mut db = open(path)?;
    let txn = db.transaction()?;
    let (chat, _) = messages::resolve_chat(&txn, peer).map_err(|_| HistoryError::Unavailable)?;
    let (digest, _) = edit_state(&txn, chat)?;
    Ok(Cursor {
        row_id: top(&txn, chat)?,
        digest,
    })
}

/// One bounded native snapshot. All normal rows, quote origins, reaction
/// events and media descriptors originate from the same paired chat and
/// SQLite transaction. It never changes the Messages database or ledger.
pub(crate) fn page(
    path: &Path,
    home: &Path,
    peer: &str,
    bearer: &[u8],
    revision: &str,
    ledger: &Map<String, Value>,
    q: &ThreadQuery,
) -> Result<Value, HistoryError> {
    page_with_reviews(path, home, peer, bearer, revision, ledger, q, None, || false)
}

pub(crate) fn page_with_reviews(
    path: &Path,
    home: &Path,
    peer: &str,
    bearer: &[u8],
    revision: &str,
    ledger: &Map<String, Value>,
    q: &ThreadQuery,
    reviews: Option<&dyn super::review_links::ReviewSource>,
    current_pair: impl Fn() -> bool,
) -> Result<Value, HistoryError> {
    let mut db = open(path)?;
    let txn = db.transaction()?;
    let (chat, chat_guid) =
        messages::resolve_chat(&txn, peer).map_err(|_| HistoryError::Unavailable)?;
    let top = top(&txn, chat)?;
    let (digest, edits) = edit_state(&txn, chat)?;
    let reset = q.after.as_ref().is_some_and(|cursor| cursor.row_id > top);
    let after = q.after.as_ref().filter(|_| !reset);
    let before = q.before.as_ref();
    let mut touched = BTreeSet::new();
    let mut kept = Vec::new();
    let mut seen = HashSet::new();
    let mut processed = after.map_or(top, |cursor| cursor.row_id);
    let mut stale = false;
    let mut text_size = 0usize;
    if let Some(after) = after {
        let sql = format!("{ROW} AND m.ROWID>?2 ORDER BY m.ROWID LIMIT ?3");
        let mut stmt = txn.prepare(&sql)?;
        let mut rows = stmt.query(params![chat, after.row_id, PHYSICAL_MAX as i64])?;
        while let Some(row) = rows.next()? {
            let rid: i64 = row.get(0)?;
            if is_reaction(row)? {
                if paired_direction(row, peer)? {
                    let target: Option<String> = row.get(12)?;
                    if let Some(target) = target.as_deref().and_then(thread_assets::reaction_target)
                    {
                        touched.insert(target.to_owned());
                    }
                }
                processed = rid;
                continue;
            }
            if kept.len() == q.limit {
                break;
            }
            let item = parse(row, peer)?;
            if item.undecodable {
                stale = true;
                break;
            }
            text_size += item.text.as_ref().map_or(0, String::len);
            if text_size > PAGE_MAX && !kept.is_empty() {
                break;
            }
            if !seen.insert(item.guid.clone()) {
                return Err(HistoryError::Unavailable);
            }
            processed = rid;
            kept.push(item);
        }
        if after.digest != digest {
            touched.extend(edits);
            // A reply stores a projected excerpt of its parent. Refresh already
            // observed replies as well as edited/retracted parents, so a delta
            // cannot leave the previous excerpt on screen.
            touched.extend(edited_quote_dependents(&txn, chat, peer, after.row_id)?);
        }
    } else {
        let sql =
            format!("{ROW} AND m.ROWID<?2 AND NOT ({TAPBACK}) ORDER BY m.ROWID DESC LIMIT ?3");
        let mut stmt = txn.prepare(&sql)?;
        let mut rows = stmt.query(params![
            chat,
            before.map_or(i64::MAX, |cursor| cursor.row_id),
            q.limit as i64
        ])?;
        while let Some(row) = rows.next()? {
            let item = parse(row, peer)?;
            if item.undecodable {
                return Err(HistoryError::Unavailable);
            }
            text_size += item.text.as_ref().map_or(0, String::len);
            if text_size > PAGE_MAX && !kept.is_empty() {
                break;
            }
            if !seen.insert(item.guid.clone()) {
                return Err(HistoryError::Unavailable);
            }
            kept.push(item);
        }
    }
    let earliest = kept.iter().map(|item| item.row).min();
    for guid in touched {
        if seen.contains(&guid) {
            continue;
        }
        if kept.len() >= q.limit.saturating_add(CHANGED_MAX) {
            return Err(HistoryError::Unavailable);
        }
        if let Some(item) = find(&txn, chat, peer, &guid)? {
            if item.undecodable {
                return Err(HistoryError::Unavailable);
            }
            seen.insert(guid);
            kept.push(item);
        }
    }
    let legacy = legacy_view(&txn, chat, home, peer, revision, ledger, &kept)?;
    let mut folded = std::collections::BTreeMap::new();
    let mut fold_attempts = 0usize;
    for item in &kept {
        if fold_attempts >= 4 {
            break;
        }
        let maybe_head = if item.from_me
            && item.has_attachments
            && item.text.as_deref().is_none_or(|v| v.trim().is_empty())
        {
            previous(&txn, chat, peer, item.row)?
        } else {
            None
        };
        let head = maybe_head.as_ref().unwrap_or(item);
        if folded.contains_key(&head.guid) || upload_intent(head, &legacy, revision).is_none() {
            continue;
        }
        fold_attempts += 1;
        if let Some((child, descriptors, _)) = folded_attachment(
            &txn, chat, path, home, peer, bearer, revision, &legacy, head, None,
        )? {
            let header = head.guid.clone();
            folded.insert(header, (child, descriptors));
        }
    }
    let updates: Vec<_> = folded
        .iter()
        .filter(|(guid, _)| !seen.contains(*guid))
        .map(|(guid, _)| guid.clone())
        .collect();
    for header in updates {
        if let Some(row) = find(&txn, chat, peer, &header)? {
            kept.push(row);
        }
    }
    let hidden: HashSet<_> = folded.values().map(|(guid, _)| guid.clone()).collect();
    let targets = kept.iter().map(|item| item.guid.clone()).collect();
    let mut reactions = thread_assets::reactions(&txn, chat, peer, &targets)?;
    let mut items = Vec::new();
    for item in kept {
        if hidden.contains(&item.guid) || is_saved_app_row(&item, ledger, revision) {
            continue;
        }
        let mut view = item.view();
        if item.has_attachments && !item.retracted {
            view.attachments =
                thread_assets::attachment_descriptors(&txn, item.row, &item.guid, peer, bearer)?;
        }
        if let Some((_, extra)) = folded.remove(&item.guid) {
            view.attachments.extend(extra);
        }
        view.reactions = reactions.remove(&item.guid).unwrap_or_default();
        if let Some(guid) = item.parent.as_deref().filter(|guid| *guid != item.guid) {
            if let Some(parent) = find(&txn, chat, peer, guid)? {
                if !is_saved_app_row(&parent, ledger, revision) && !parent.undecodable {
                    let excerpt = project(parent.view(), &legacy, revision)["text"]
                        .as_str()
                        .map(|text| text.chars().take(140).collect::<String>());
                    view.quote = Some(json!({"guid":guid,"excerpt":excerpt}));
                }
            }
        }
        items.push(project(view, &legacy, revision));
    }
    if before.is_none() {
        for key in legacy.keys() {
            if let Some(item) = key
                .strip_prefix("instinct:")
                .and_then(|id| placeholder(id, &legacy, revision))
            {
                items.push(item);
            }
        }
    }
    items.sort_by(|a, b| {
        (a["ts"].as_i64(), a["guid"].as_str()).cmp(&(b["ts"].as_i64(), b["guid"].as_str()))
    });
    let has_earlier=match earliest.filter(|_|after.is_none()) {
        Some(earliest)=>txn.query_row(&format!("SELECT EXISTS(SELECT 1 FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID
            WHERE j.chat_id=?1 AND m.ROWID<?2 AND NOT ({TAPBACK}))"),params![chat,earliest],|row|row.get::<_,bool>(0))?,
        None=>false,
    };
    let cursor = |row_id| {
        Cursor {
            row_id,
            digest: digest.clone(),
        }
        .wire()
    };
    let mut reply = json!({"items":items,"next_after":before.is_none().then(||cursor(processed)),
        "prev_before":earliest.filter(|_|has_earlier).map(cursor),"has_earlier":has_earlier,
        "has_more":after.is_some()&&!stale&&processed<top,"stale":stale,"reset":reset,
        "epoch":thread_codec::epoch(bearer,chat,&chat_guid),"server_time":SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64});
    if serde_json::to_vec(&reply)
        .map_err(|_| HistoryError::Unavailable)?
        .len()
        > PAGE_MAX
    {
        return Err(HistoryError::Unavailable);
    }
    // An adapter observation is not enough: the first row revision must come
    // from the same SQLite transaction as the displayed page, then agree with
    // a fresh read of that paired epoch. Optional metadata exceeding the
    // ordinary reply budget is omitted, never a reason to fail the transcript.
    if let Some(reviews) = reviews.filter(|_| q.scope_receipts && !stale && !reset && reply["has_more"] == false && current_pair()) {
        let epoch = thread_codec::epoch(bearer, chat, &chat_guid);
        if let Some(route) = reviews.current_route().filter(|r| r.matches(peer, &epoch, revision)) {
            let mut first = true;
            if let Some(snapshot) = super::review_links::receive(reviews, &route, |guids| {
                if first {
                    first = false;
                    review_rows_in_snapshot(&txn, chat, peer, guids).ok()
                } else {
                    review_row_revisions(path, peer, bearer, &epoch, guids).ok()
                }
            }) {
                if current_pair() {
                    reply["review_links"] = snapshot;
                    if serde_json::to_vec(&reply).map_or(true, |bytes| bytes.len() > PAGE_MAX) {
                        reply.as_object_mut().unwrap().remove("review_links");
                    }
                }
            }
        }
    }
    Ok(reply)
}

/// Independently re-read exact native review rows, not the projected timeline.
/// Every call resolves the current paired chat and checks its epoch, even when
/// there are no links (a complete revocation is still scoped).
pub(crate) fn review_row_revisions(
    path: &Path,
    peer: &str,
    bearer: &[u8],
    epoch: &str,
    guids: &[String],
) -> Result<HashMap<String, String>, HistoryError> {
    let mut db = open(path)?;
    let txn = db.transaction()?;
    let (chat, chat_guid) = messages::resolve_chat(&txn, peer).map_err(|_| HistoryError::Unavailable)?;
    if thread_codec::epoch(bearer, chat, &chat_guid) != epoch { return Err(HistoryError::Unavailable); }
    review_rows_in_snapshot(&txn, chat, peer, guids)
}

fn native_review_guid(value: &str) -> bool {
    (1..=128).contains(&value.len())
        && value.as_bytes()[0].is_ascii_alphanumeric()
        && value.bytes().all(|b| b.is_ascii_alphanumeric() || b":._-".contains(&b))
        && !value.starts_with("turn:")
        && !value.starts_with("placeholder:")
}

fn review_row_bytes(
    item: &Item,
    body: Option<&str>,
    origin: &Option<String>,
    attachments: &[thread_assets::ReviewAttachment],
) -> Option<Vec<u8>> {
    if !native_review_guid(&item.guid) || item.row <= 0
        || body.is_some_and(|value| value.len() > 65536)
        || origin.as_ref().is_some_and(|value| value.len() > 256) {
        return None;
    }
    // Limit private canonical UTF-8, including JSON escapes, before the
    // serializer can accumulate an oversized digest input.
    struct BoundedBytes(Vec<u8>);
    impl std::io::Write for BoundedBytes {
        fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
            if bytes.len() > MAX_REVIEW_ROW_BYTES - self.0.len() {
                return Err(std::io::Error::other("native review observation too large"));
            }
            self.0.extend_from_slice(bytes);
            Ok(bytes.len())
        }

        fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
    }
    let mut encoded = BoundedBytes(Vec::new());
    serde_json::to_writer(&mut encoded, &(super::review_links::REVIEW_ROW_VERSION, &item.guid,
        item.row, item.ts, body, origin, attachments)).ok()?;
    Some(encoded.0)
}

fn review_rows_in_snapshot(
    db: &Connection,
    chat: i64,
    peer: &str,
    guids: &[String],
) -> Result<HashMap<String, String>, HistoryError> {
    if guids.len() > 100 { return Err(HistoryError::Unavailable); }
    let sql = format!("{ROW} AND m.guid=?2 AND NOT ({TAPBACK}) LIMIT 2");
    let mut stmt = db.prepare(&sql)?;
    let mut result = HashMap::new();
    for guid in guids {
        if !native_review_guid(guid) { continue; }
        let mut rows = stmt.query(params![chat, guid])?;
        let Some(row) = rows.next()? else { continue; };
        if !matches!(row.get::<_, i64>(3)?, 0 | 1)
            || !matches!(row.get::<_, i64>(7)?, 0 | 1) {
            return Err(HistoryError::Unavailable);
        }
        let item = parse(row, peer)?;
        let edited = row.get::<_,Option<i64>>(8)?.unwrap_or_default() != 0;
        let retracted = row.get::<_,Option<i64>>(9)?.unwrap_or_default() != 0;
        let origin: Option<String> = row.get(6)?;
        let plain_len: i64 = row.get(13)?;
        if rows.next()?.is_some() { return Err(HistoryError::Unavailable); }
        // Ambiguous or truncated text cannot reproduce the exact native digest.
        let body = item.text.as_deref().filter(|text| !text.trim().is_empty());
        if item.from_me || edited || retracted || item.undecodable || plain_len > 64*1024
            || body.is_some_and(|text| text.len() > 64*1024) { continue; }
        let attachments = thread_assets::review_attachments(db, item.row, item.has_attachments)?;
        let Some(bytes) = review_row_bytes(&item, body, &origin, &attachments) else { continue; };
        let digest = format!("{:x}", Sha256::digest(bytes));
        if result.insert(item.guid,digest).is_some() { return Err(HistoryError::Unavailable); }
    }
    Ok(result)
}

/// Old aliases remain flat, temporary overlays backed by real paired rows.
/// Persisted GUID pairs are checked in batches rather than capped at the
/// costly lookup budget for rows which genuinely have no GUID yet.
fn legacy_view(
    db: &Connection,
    chat: i64,
    home: &Path,
    peer: &str,
    revision: &str,
    ledger: &Map<String, Value>,
    kept: &[Item],
) -> Result<Map<String, Value>, HistoryError> {
    let mut view: Map<_, _> = ledger
        .iter()
        .filter(|(_, turn)| turn["app_history"] != true)
        .map(|(key, turn)| (key.clone(), turn.clone()))
        .collect();
    let on_page: HashSet<_> = kept.iter().map(|row| row.guid.as_str()).collect();
    let mut hints: BTreeSet<_> = kept
        .iter()
        .filter_map(|item| {
            item.text
                .as_deref()
                .and_then(super::native_projection::logical_hint)
        })
        .collect();
    for (key, turn) in &view {
        if ["message_guid", "reply_guid"].iter().any(|field| {
            turn[field]
                .as_str()
                .is_some_and(|guid| on_page.contains(guid))
        }) {
            let id = key.strip_prefix("instinct:").unwrap_or(key);
            if super::ledger::canonical_uuid(id) {
                hints.insert(id.to_owned());
            }
        }
    }
    let mut candidates = Vec::new();
    let mut guides = BTreeSet::new();
    for id in hints {
        let key = format!("instinct:{id}");
        let candidate = match (view.get(&key), view.get(&id)) {
            (Some(turn), None) | (None, Some(turn)) => turn,
            _ => continue,
        };
        if candidate["id"] != id
            || (!candidate["lane"].is_null() && candidate["lane"] != "instinct")
            || (!candidate["lane_config"].is_null()
                && candidate["lane_config"] != json!({"kind":"imessage","endpoint":null}))
            || (!candidate["reply_revision"].is_null() && candidate["reply_revision"] != revision)
            || (!candidate["upload"].is_null()
                && !super::chat_upload::single_signature(&candidate["upload"]))
            || !matches!(
                candidate["state"].as_str(),
                Some("pending" | "uncertain" | "replied" | "failed")
            )
        {
            continue;
        }
        let answered = candidate["state"] == "replied";
        let uploaded = !candidate["upload"].is_null();
        let outgoing = candidate["message_guid"]
            .as_str()
            .filter(|guid| thread_assets::valid_id(guid));
        let incoming = candidate["reply_guid"]
            .as_str()
            .filter(|guid| thread_assets::valid_id(guid));
        if (outgoing.is_none() && !candidate["message_guid"].is_null())
            || (incoming.is_none() && !candidate["reply_guid"].is_null())
        {
            continue;
        }
        if view.contains_key(&key)
            && candidate["reply_revision"] == revision
            && outgoing.is_some()
            && (!answered || incoming.is_some())
        {
            continue;
        }
        let Some(draft) = candidate["text"]
            .as_str()
            .filter(|text| (uploaded || !text.trim().is_empty()) && text.chars().count() <= 12_000)
        else {
            continue;
        };
        let Some(dispatch) = candidate["timeline"]["dispatch"]
            .as_f64()
            .or_else(|| candidate["sent_at"].as_f64())
            .filter(|stamp| stamp.is_finite() && *stamp >= 0.0)
        else {
            continue;
        };
        if let Some(guid) = outgoing {
            guides.insert(guid.to_owned());
        }
        if let Some(guid) = incoming {
            guides.insert(guid.to_owned());
        }
        candidates.push((
            id, key, candidate, draft, dispatch, outgoing, incoming, answered, uploaded,
        ));
    }
    let rows = find_many(db, chat, peer, &guides)?;
    let mut overlays = Vec::new();
    let mut unpinned = 0;
    let mut upload_attempts = 0;
    for (id, key, candidate, draft, dispatch, outgoing, incoming, answered, uploaded) in candidates
    {
        let direct = match (outgoing, incoming, answered) {
            (Some(out), Some(answer), true) => Some(
                rows.get(out)
                    .zip(rows.get(answer))
                    .filter(|(out, reply)| {
                        legacy_outgoing(out, &id, draft, dispatch)
                            && legacy_incoming(reply, out, &id)
                    })
                    .map(|_| (out.to_owned(), Some(answer.to_owned()))),
            ),
            (Some(out), _, false) => Some(
                rows.get(out)
                    .filter(|out| legacy_outgoing(out, &id, draft, dispatch))
                    .map(|_| (out.to_owned(), None)),
            ),
            _ => None,
        };
        let proof = if uploaded {
            if upload_attempts >= 4 {
                continue;
            }
            upload_attempts += 1;
            super::native_status::verify_historical_uploaded_association(
                db, chat, home, peer, &id, candidate,
            )
        } else {
            match direct {
                Some(evidence) => evidence,
                None if unpinned < 16 => {
                    unpinned += 1;
                    super::native_status::legacy_association(
                        db, chat, peer, &id, draft, dispatch, outgoing, incoming,
                    )
                }
                None => None,
            }
        };
        let Some((outgoing, incoming)) = proof else {
            continue;
        };
        if answered && incoming.is_none() {
            continue;
        }
        let mut overlay = candidate.clone();
        overlay["lane"] = json!("instinct");
        overlay["lane_config"] = json!({"kind":"imessage","endpoint":null});
        overlay["reply_revision"] = json!(revision);
        if uploaded && overlay["timeline"]["dispatch"].is_null() {
            if !overlay["timeline"].is_object() {
                overlay["timeline"] = json!({});
            }
            overlay["timeline"]["dispatch"] = json!(dispatch);
        }
        overlay["message_guid"] = json!(outgoing);
        overlay["reply_guid"] = json!(if answered { incoming } else { None });
        overlays.push((id, key, overlay));
    }
    for (id, key, overlay) in overlays {
        view.remove(&id);
        view.insert(key, overlay);
    }
    Ok(view)
}

fn legacy_outgoing(row: &Item, id: &str, draft: &str, dispatch: f64) -> bool {
    !row.has_attachments && legacy_header(row, id, draft, dispatch)
}

fn legacy_header(row: &Item, id: &str, draft: &str, dispatch: f64) -> bool {
    row.from_me
        && row.imessage
        && row.local_accept
        && !row.retracted
        && !row.edited
        && !row.projection_changed_text
        && row.legacy_time.is_some_and(|stamp| stamp >= dispatch)
        && row
            .text
            .as_deref()
            .is_some_and(|text| super::native_send::matches_outgoing(id, draft, text))
}

fn legacy_incoming(row: &Item, out: &Item, id: &str) -> bool {
    if row.from_me
        || !row.imessage
        || row.edited
        || row.retracted
        || row.has_attachments
        || row.projection_changed_text
        || !row
            .legacy_time
            .zip(out.legacy_time)
            .is_some_and(|(reply, sent)| reply >= sent)
        || row.row <= out.row
    {
        return false;
    }
    let Some(text) = row
        .text
        .as_deref()
        .map(str::trim)
        .filter(|text| !text.is_empty())
    else {
        return false;
    };
    let tag = super::native_status::tagged_answer(text, id);
    let edge = row.parent.as_deref() == Some(out.guid.as_str());
    if let Some(body) = tag {
        return (!row.native_origin_present || edge) && body.len() <= 65_536;
    }
    edge && text.len() <= 65_536
        && !text
            .split_whitespace()
            .next()
            .is_some_and(|first| first.eq_ignore_ascii_case("MAIRON"))
}

fn find_many(
    db: &Connection,
    chat: i64,
    peer: &str,
    guids: &BTreeSet<String>,
) -> Result<HashMap<String, Item>, HistoryError> {
    let mut result = HashMap::new();
    let mut duplicates = HashSet::new();
    let wanted: Vec<_> = guids.iter().collect();
    for chunk in wanted.chunks(96) {
        let marks = std::iter::repeat_n("?", chunk.len())
            .collect::<Vec<_>>()
            .join(",");
        let sql = format!("{ROW} AND m.guid IN ({marks}) AND NOT ({TAPBACK}) LIMIT 193");
        let args = std::iter::once(Sql::Integer(chat))
            .chain(chunk.iter().map(|guid| Sql::Text((**guid).clone())));
        let mut stmt = db.prepare(&sql)?;
        let mut rows = stmt.query(params_from_iter(args))?;
        let mut n = 0;
        while let Some(row) = rows.next()? {
            n += 1;
            if n > 192 {
                return Err(HistoryError::Unavailable);
            }
            if !paired_direction(row, peer)? {
                continue;
            }
            let item = parse(row, peer)?;
            let guid = item.guid.clone();
            if duplicates.contains(&guid) {
                continue;
            }
            if result.insert(guid.clone(), item).is_some() {
                result.remove(&guid);
                duplicates.insert(guid);
            }
        }
    }
    Ok(result)
}

struct UploadIntent<'a> {
    name: &'a str,
    sha256: &'a str,
}

fn upload_intent<'a>(
    head: &Item,
    ledger: &'a Map<String, Value>,
    revision: &str,
) -> Option<UploadIntent<'a>> {
    let text = head.text.as_deref()?;
    if !head.from_me || head.retracted || head.edited {
        return None;
    }
    let id = super::native_projection::logical_hint(text)?;
    let turn = ledger.get(&format!("instinct:{id}"))?;
    if ledger.contains_key(&id)
        || turn["id"] != id
        || turn["lane"] != "instinct"
        || turn["reply_revision"] != revision
        || turn["lane_config"] != json!({"kind":"imessage","endpoint":null})
        || turn["message_guid"] != head.guid
        || !matches!(turn["state"].as_str(), Some("pending" | "replied"))
        || turn["app_history"] == true
        || !super::native_send::matches_outgoing(&id, turn["text"].as_str()?, text)
    {
        return None;
    }
    let stamp = turn["timeline"]["dispatch"].as_f64()?;
    if !stamp.is_finite() || stamp < 0.0 || (head.ts as f64) / 1000.0 < stamp {
        return None;
    }
    let fields = turn["upload"].as_array()?;
    if fields.len() != 3 {
        return None;
    }
    let name = fields[0].as_str()?;
    let kind = fields[1].as_str()?;
    let sha256 = fields[2].as_str()?;
    if name.is_empty()
        || name.len() > 255
        || name
            .chars()
            .any(|c| c == '/' || c == '\\' || c.is_control())
        || !matches!(kind, "image" | "video" | "file")
        || sha256.len() != 64
        || !sha256
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return None;
    }
    Some(UploadIntent { name, sha256 })
}

/// A historical uploaded send can be read only from the exact pinned
/// outgoing message and byte-for-byte attachment proof. The verifier does
/// not add a pairing revision, logical ID, or new effect to the ledger.
pub(crate) fn verified_legacy_upload(
    db: &Connection,
    chat: i64,
    owner_home: &Path,
    peer: &str,
    id: &str,
    turn: &Value,
    dispatch: f64,
) -> Result<Option<(String, f64)>, HistoryError> {
    use super::native_media::{self, MAX_MEDIA};
    let no = Ok(None);
    if !super::chat_upload::single_signature(&turn["upload"]) {
        return no;
    }
    let Some(guid) = turn["message_guid"]
        .as_str()
        .filter(|guid| thread_assets::valid_id(guid))
    else {
        return no;
    };
    let Some(caption) = turn["text"]
        .as_str()
        .filter(|text| text.chars().count() <= 12_000)
    else {
        return no;
    };
    let Some(header) = find(db, chat, peer, guid)? else {
        return no;
    };
    if !legacy_header(&header, id, caption, dispatch) {
        return no;
    }
    let Some(stamp) = header.legacy_time else {
        return no;
    };
    let expected = &turn["upload"];
    let linked = if header.has_attachments {
        header.row
    } else {
        let query = format!("{ROW} AND m.ROWID>?2 AND NOT ({TAPBACK}) ORDER BY m.ROWID LIMIT 1");
        let mut stmt = db.prepare(&query)?;
        let mut nearby = stmt.query(params![chat, header.row])?;
        let Some(raw) = nearby.next()? else {
            return no;
        };
        if !paired_direction(raw, peer)? {
            return no;
        }
        let child = parse(raw, peer)?;
        if !child.from_me
            || !child.imessage
            || !child.local_accept
            || child.retracted
            || child.edited
            || child.native_origin_present
            || !child.has_attachments
            || child.undecodable
            || !child
                .text
                .as_deref()
                .is_none_or(|text| text.trim().is_empty())
            || !child
                .legacy_time
                .is_some_and(|when| when >= stamp && when - stamp <= 10.0)
        {
            return no;
        }
        child.row
    };
    let mut stmt=db.prepare("SELECT a.transfer_name,a.filename,a.total_bytes FROM attachment a JOIN message_attachment_join j
        ON j.attachment_id=a.ROWID WHERE j.message_id=?1 LIMIT 2")?;
    let mut items = stmt.query([linked])?;
    let Some(row) = items.next()? else {
        return no;
    };
    let saved_name: Option<String> = row.get(0)?;
    let saved_path: Option<String> = row.get(1)?;
    let saved_size: Option<i64> = row.get(2)?;
    if items.next()?.is_some()
        || saved_name.as_deref() != expected[0].as_str()
        || saved_size.is_some_and(|len| len < 0 || len > MAX_MEDIA as i64)
    {
        return no;
    }
    let Some(saved_path) = saved_path else {
        return no;
    };
    let base = owner_home.join("Library/Messages/Attachments");
    let file = saved_path.strip_prefix("~/").map_or_else(
        || std::path::PathBuf::from(&saved_path),
        |relative| owner_home.join(relative),
    );
    let Some(bytes) = native_media::read_under(owner_home, &base, &file) else {
        return no;
    };
    if expected[2] != format!("{:x}", Sha256::digest(&bytes)) {
        return no;
    }
    Ok(Some((guid.to_owned(), stamp)))
}

fn previous(
    db: &Connection,
    chat: i64,
    peer: &str,
    row: i64,
) -> Result<Option<Item>, HistoryError> {
    let sql = format!("{ROW} AND m.ROWID<?2 AND NOT ({TAPBACK}) ORDER BY m.ROWID DESC LIMIT 1");
    let mut stmt = db.prepare(&sql)?;
    let mut rows = stmt.query(params![chat, row])?;
    rows.next()?.map(|row| parse(row, peer)).transpose()
}

/// Association proof for a Messages headerless follower. Adjacency alone
/// is not enough to reveal a file through the header's GUID. Check direction,
/// time, exact held basename and the original upload byte digest too.
fn folded_attachment(
    db: &Connection,
    chat: i64,
    path: &Path,
    home: &Path,
    peer: &str,
    bearer: &[u8],
    revision: &str,
    ledger: &Map<String, Value>,
    head: &Item,
    requested: Option<&str>,
) -> Result<Option<(String, Vec<Value>, super::native_media::Media)>, HistoryError> {
    let Some(intent) = upload_intent(head, ledger, revision) else {
        return Ok(None);
    };
    let sql = format!("{ROW} AND m.ROWID>?2 AND NOT ({TAPBACK}) ORDER BY m.ROWID LIMIT 1");
    let mut stmt = db.prepare(&sql)?;
    let mut rows = stmt.query(params![chat, head.row])?;
    let Some(child) = rows.next()?.map(|row| parse(row, peer)).transpose()? else {
        return Ok(None);
    };
    if !child.from_me
        || !child.has_attachments
        || child.retracted
        || child.edited
        || child.parent.is_some()
        || !(0..=10_000).contains(&child.ts.saturating_sub(head.ts))
        || child
            .text
            .as_deref()
            .is_some_and(|value| !value.trim().is_empty())
    {
        return Ok(None);
    }
    let mut files=db.prepare("SELECT a.ROWID,a.transfer_name FROM attachment a JOIN message_attachment_join j ON j.attachment_id=a.ROWID
        WHERE j.message_id=?1 LIMIT 2")?;
    let mut found = files.query([child.row])?;
    let Some(row) = found.next()? else {
        return Ok(None);
    };
    let rowid: i64 = row.get(0)?;
    let name: Option<String> = row.get(1)?;
    if found.next()?.is_some() || name.as_deref() != Some(intent.name) {
        return Ok(None);
    }
    let token = thread_codec::attachment_token(bearer, &child.guid, rowid);
    if requested.is_some_and(|value| value != token) {
        return Ok(None);
    }
    let Ok(media) = super::native_media::read_direct(path, home, peer, bearer, &child.guid, &token)
    else {
        return Ok(None);
    };
    let hash: String = Sha256::digest(&media.data)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    if hash != intent.sha256 {
        return Ok(None);
    }
    let descriptors =
        thread_assets::attachment_descriptors(db, child.row, &child.guid, peer, bearer)?;
    Ok(Some((child.guid, descriptors, media)))
}

pub(crate) fn folded_media(
    path: &Path,
    home: &Path,
    peer: &str,
    bearer: &[u8],
    revision: &str,
    ledger: &Map<String, Value>,
    head: &str,
    token: &str,
) -> Result<super::native_media::Media, super::native_media::Error> {
    use super::native_media::Error;
    let mut db = open(path).map_err(|_| Error::Unavailable)?;
    let txn = db.transaction().map_err(|_| Error::Unavailable)?;
    let (chat, _) = messages::resolve_chat(&txn, peer).map_err(|_| Error::Unavailable)?;
    let head = find(&txn, chat, peer, head)
        .map_err(|_| Error::Unavailable)?
        .ok_or(Error::Unknown)?;
    let historical;
    let ledger = if upload_intent(&head, ledger, revision).is_some() {
        ledger
    } else {
        historical = legacy_view(
            &txn,
            chat,
            home,
            peer,
            revision,
            ledger,
            std::slice::from_ref(&head),
        )
        .map_err(|_| Error::Unavailable)?;
        &historical
    };
    folded_attachment(
        &txn,
        chat,
        path,
        home,
        peer,
        bearer,
        revision,
        ledger,
        &head,
        Some(token),
    )
    .map_err(|_| Error::Unavailable)?
    .map(|(_, _, media)| media)
    .ok_or(Error::Unknown)
}

fn is_saved_app_row(row: &Item, ledger: &Map<String, Value>, rev: &str) -> bool {
    ledger.values().any(|turn| {
        turn["app_history"] == true
            && turn["lane"] == "instinct"
            && turn["reply_revision"] == rev
            && (if row.from_me {
                turn["message_guid"] == row.guid
            } else {
                turn["reply_guid"] == row.guid
            })
    })
}

fn open(path: &Path) -> Result<Connection, HistoryError> {
    let db = messages::open_readonly(path).map_err(|_| HistoryError::Unavailable)?;
    let deadline = Instant::now() + Duration::from_secs(2);
    db.progress_handler(1024, Some(move || Instant::now() >= deadline));
    Ok(db)
}

fn top(db: &Connection, chat: i64) -> Result<i64, HistoryError> {
    Ok(db.query_row(
        "SELECT COALESCE(MAX(message_id),0) FROM chat_message_join WHERE chat_id=?1",
        [chat],
        |row| row.get(0),
    )?)
}

fn edit_state(db: &Connection, chat: i64) -> Result<(String, BTreeSet<String>), HistoryError> {
    let mut stmt=db.prepare("SELECT m.guid,m.date_edited,m.date_retracted FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID
        WHERE j.chat_id=?1 AND (m.date_edited>0 OR m.date_retracted>0) LIMIT 2049")?;
    let mut rows = stmt.query([chat])?;
    let mut material = Vec::new();
    let mut ids = BTreeSet::new();
    while let Some(row) = rows.next()? {
        if material.len() >= CHANGED_MAX {
            return Err(HistoryError::Unavailable);
        }
        let guid: String = row.get(0)?;
        if !thread_assets::valid_id(&guid) {
            return Err(HistoryError::Unavailable);
        }
        ids.insert(guid.clone());
        let edited: Option<i64> = row.get(1)?;
        let recalled: Option<i64> = row.get(2)?;
        let python =
            |value: Option<i64>| value.map_or_else(|| "None".to_owned(), |stamp| stamp.to_string());
        material.push(format!("{guid}:{}:{}", python(edited), python(recalled)));
    }
    material.sort_unstable();
    let digest = Sha256::digest(material.join("\n").as_bytes())
        .iter()
        .take(8)
        .map(|byte| format!("{byte:02x}"))
        .collect();
    Ok((digest, ids))
}

// Match only rows in the current paired chat that could already be cached.
// The same bound as changed parents keeps the projection bounded.
fn edited_quote_dependents(
    db: &Connection,
    chat: i64,
    peer: &str,
    through: i64,
) -> Result<BTreeSet<String>, HistoryError> {
    let sql = format!(
        "SELECT DISTINCT m.guid FROM message m
         JOIN chat_message_join j ON j.message_id=m.ROWID
         LEFT JOIN handle h ON h.ROWID=m.handle_id
         WHERE j.chat_id=?1 AND (m.is_from_me OR h.id=?2) AND m.ROWID<=?3
           AND NOT ({TAPBACK}) AND m.guid<>m.thread_originator_guid
           AND m.thread_originator_guid IN (
             SELECT p.guid FROM message p JOIN chat_message_join pj ON pj.message_id=p.ROWID
             WHERE pj.chat_id=?1 AND (p.date_edited>0 OR p.date_retracted>0)
           )
         LIMIT ?4"
    );
    let mut stmt = db.prepare(&sql)?;
    let mut rows = stmt.query(params![chat, peer, through, (CHANGED_MAX+1) as i64])?;
    let mut ids = BTreeSet::new();
    while let Some(row) = rows.next()? {
        let id: String = row.get(0)?;
        if ids.len() >= CHANGED_MAX || !thread_assets::valid_id(&id) {
            return Err(HistoryError::Unavailable);
        }
        ids.insert(id);
    }
    Ok(ids)
}

fn find(db: &Connection, chat: i64, peer: &str, guid: &str) -> Result<Option<Item>, HistoryError> {
    if !thread_assets::valid_id(guid) {
        return Ok(None);
    }
    let sql = format!("{ROW} AND m.guid=?2 AND NOT ({TAPBACK}) LIMIT 2");
    let mut stmt = db.prepare(&sql)?;
    let mut rows = stmt.query(params![chat, guid])?;
    let first = rows.next()?.map(|row| parse(row, peer)).transpose()?;
    if rows.next()?.is_some() {
        return Err(HistoryError::Unavailable);
    }
    Ok(first)
}

fn is_reaction(row: &Row<'_>) -> Result<bool, HistoryError> {
    Ok((2000..=3999).contains(&row.get::<_, i64>(11)?))
}
fn paired_direction(row: &Row<'_>, peer: &str) -> Result<bool, HistoryError> {
    Ok(row.get::<_, bool>(3)? || row.get::<_, Option<String>>(10)?.as_deref() == Some(peer))
}
fn parse(row: &Row<'_>, peer: &str) -> Result<Item, HistoryError> {
    if !paired_direction(row, peer)? {
        return Err(HistoryError::Unavailable);
    }
    let guid: String = row.get(1)?;
    if !thread_assets::valid_id(&guid) {
        return Err(HistoryError::Unavailable);
    }
    let plain: Option<String> = row.get(4)?;
    let blob: Option<Vec<u8>> = row.get(5)?;
    let blob_len: i64 = row.get(14)?;
    let plain_len: i64 = row.get(13)?;
    let retracted = row.get::<_, Option<i64>>(9)?.is_some_and(|stamp| stamp > 0);
    let attachments: bool = row.get(7)?;
    let text = plain
        .as_deref()
        .filter(|text| !text.is_empty())
        .or_else(|| blob.as_deref().and_then(decode_typed_stream));
    let undecodable =
        !retracted && !attachments && text.is_none() && (blob_len > 0 || plain_len > 0);
    let origin: Option<String> = row.get(6)?;
    let stamp = row.get::<_, Option<i64>>(2)?.unwrap_or_default();
    Ok(Item {
        row: row.get(0)?,
        guid,
        ts: thread_assets::apple_ms(stamp),
        from_me: row.get(3)?,
        text: text.map(|value| value.replace('\u{fffc}', "")),
        native_origin_present: origin.as_deref().is_some_and(|parent| !parent.is_empty()),
        parent: origin.filter(|id| thread_assets::valid_id(id)),
        projection_changed_text: text.is_some_and(|value| value.contains('￼')),
        legacy_time: super::native_status::mac_timestamp(stamp),
        has_attachments: attachments,
        edited: row.get::<_, Option<i64>>(8)?.is_some_and(|stamp| stamp > 0),
        retracted,
        undecodable,
        local_accept: row.get::<_, Option<i64>>(16)? == Some(1)
            && row.get::<_, Option<i64>>(17)?.unwrap_or(0) == 0,
        imessage: row.get::<_, Option<String>>(15)?.as_deref() == Some("iMessage"),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, os::unix::fs::DirBuilderExt, path::PathBuf};
    const PEER: &str = "+12025550103";
    const BEARER: &[u8] = b"synthetic-thread-replay";
    const REV: &str = "scope-revision";
    const TURN: &str = "3fa85f64-5717-4562-b3fc-2c963f66afa6";

    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            let home = crate::chat_relay::tests::fixture_temp_root().join(format!(
                "mairon-native-history-{}-{}",
                std::process::id(),
                SystemTime::now()
                    .duration_since(UNIX_EPOCH)
                    .unwrap()
                    .as_nanos()
            ));
            fs::DirBuilder::new().mode(0o700).create(&home).unwrap();
            let db = Connection::open(home.join("native.sqlite")).unwrap();
            db.execute_batch("CREATE TABLE chat(chat_identifier,service_name,style,guid);
                CREATE TABLE handle(id);
                CREATE TABLE message(guid,date,is_from_me,text,attributedBody,thread_originator_guid,cache_has_attachments,date_edited,date_retracted,handle_id,associated_message_type,associated_message_guid,associated_message_emoji,is_sent,error,service);
                CREATE TABLE chat_message_join(chat_id,message_id);
                CREATE TABLE attachment(transfer_name,filename,mime_type,total_bytes);
                CREATE TABLE message_attachment_join(message_id,attachment_id);
                INSERT INTO chat VALUES ('+12025550103','iMessage',45,'fixture-chat'),('+12025550104','iMessage',45,'stranger-chat');
                INSERT INTO handle VALUES ('+12025550103'),('+12025550104');
                INSERT INTO message VALUES ('earlier',1,0,'Earlier external message',NULL,NULL,1,0,0,1,0,NULL,NULL,1,0,'iMessage');
                INSERT INTO chat_message_join VALUES (1,1);
                INSERT INTO attachment VALUES ('/private/example/photo-12025550103.png','/private/path-not-returned','image/png',24);
                INSERT INTO message_attachment_join VALUES (1,1);").unwrap();
            Self(home)
        }
        fn path(&self) -> PathBuf {
            self.0.join("native.sqlite")
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn shared_review_row_v2_core_sqlite_bounds_and_timestamp_parity() {
        const SQL: &str = include_str!("../../tests/fixtures/review_row_v2.sql");
        const BOUNDS: &str = include_str!("../../tests/fixtures/review_row_v2_bounds.sql");
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(SQL).unwrap();
        db.execute_batch(BOUNDS).unwrap();
        let mut stmt = db.prepare("SELECT label,guid,expected_sha FROM review_row_bound_case").unwrap();
        let cases = stmt.query_map([], |r| Ok((r.get::<_, String>(0)?,
            r.get::<_, String>(1)?, r.get::<_, Option<String>>(2)?)))
            .unwrap().collect::<Result<Vec<_>, _>>().unwrap();
        assert_eq!(cases.len(), 31);
        for (label, guid, expected) in cases {
            let actual = review_rows_in_snapshot(&db, 1, PEER, std::slice::from_ref(&guid))
                .ok().and_then(|rows| rows.get(&guid).cloned());
            assert_eq!(actual, expected, "{label}");
        }
    }

    #[test]
    fn shared_review_row_v2_aggregate_encoded_cap_and_control_unicode_parity() {
        const SQL: &str = include_str!("../../tests/fixtures/review_row_v2.sql");
        const AGGREGATE: &str = include_str!("../../tests/fixtures/review_row_v2_aggregate.sql");
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(SQL).unwrap();
        db.execute_batch(AGGREGATE).unwrap();
        let guids = ["review-v2-fixture".to_owned()];
        let digest = || review_rows_in_snapshot(&db, 1, PEER, &guids).unwrap();
        let bytes = || {
            let mut stmt = db.prepare(&format!("{ROW} AND m.guid=?2")).unwrap();
            let mut rows = stmt.query(params![1, &guids[0]]).unwrap();
            let row = rows.next().unwrap().unwrap();
            let item = parse(row, PEER).unwrap();
            let origin: Option<String> = row.get(6).unwrap();
            let raw = thread_assets::review_attachments(&db, item.row, item.has_attachments).unwrap();
            review_row_bytes(&item, item.text.as_deref(), &origin, &raw)
        };
        let exact = bytes().unwrap();
        assert_eq!(exact.len(), 512 * 1024);
        assert_eq!(digest()[&guids[0]], "d4a419ffeae34ede1544307c23ee2669d4dd6f6f6adeb205ffb7c8c40c094192");
        let text = std::str::from_utf8(&exact).unwrap();
        assert!(text.contains("\\u0000"));
        assert!(text.contains("\u{7f}\u{2028}\u{2029}é e\u{301}"));
        db.execute_batch("UPDATE attachment SET filename=filename||'x' WHERE ROWID=22").unwrap();
        assert!(bytes().is_none());
        assert!(digest().is_empty());
        db.execute_batch("UPDATE attachment SET filename=substr(filename,1,length(filename)-3) WHERE ROWID=22").unwrap();
        assert_eq!(bytes().unwrap().len(), 512 * 1024 - 2);
        let before = digest();
        db.execute_batch("UPDATE attachment SET transfer_name=replace(transfer_name,char(233),char(101,769)) WHERE ROWID=22").unwrap();
        assert!(!digest().is_empty());
        assert_ne!(digest(), before);
    }

    #[test]
    fn shared_review_row_v2_attachment_bytes_and_invalid_native_controls() {
        const SQL: &str = include_str!("../../tests/fixtures/review_row_v2.sql");
        const EXPECTED: &[u8] = include_bytes!("../../tests/fixtures/review_row_v2.json");
        let db = Connection::open_in_memory().unwrap();
        db.execute_batch(SQL).unwrap();
        let guids = ["review-v2-fixture".to_owned()];
        let digest = || review_rows_in_snapshot(&db, 1, PEER, &guids);
        let expected: Value = serde_json::from_slice(EXPECTED).unwrap();
        let mut stmt = db.prepare(&format!("{ROW} AND m.guid=?2")).unwrap();
        let mut rows = stmt.query(params![1, &guids[0]]).unwrap();
        let row = rows.next().unwrap().unwrap();
        let item = parse(row, PEER).unwrap();
        let origin: Option<String> = row.get(6).unwrap();
        let raw = thread_assets::review_attachments(&db, item.row, item.has_attachments).unwrap();
        assert_eq!(serde_json::to_value(&raw).unwrap(), expected[6]);
        assert_eq!(review_row_bytes(&item, item.text.as_deref(), &origin, &raw).unwrap().as_slice(), EXPECTED);
        drop(rows);
        drop(stmt);
        let original = format!("{:x}", Sha256::digest(EXPECTED));
        assert_eq!(digest().unwrap()[&guids[0]], original);
        println!("review-row-v2 fixture bytes={} sha256={original}", EXPECTED.len());

        // Every private native field is significant, even when a display
        // descriptor or inferred MIME would be unchanged.
        for change in [
            "UPDATE attachment SET transfer_name='quote.png' WHERE ROWID=2",
            "UPDATE attachment SET filename='/synthetic/elsewhere/画像.png' WHERE ROWID=2",
            "UPDATE attachment SET mime_type='image/png' WHERE ROWID=2",
            "UPDATE attachment SET total_bytes=0 WHERE ROWID=2",
            "UPDATE attachment SET total_bytes=NULL WHERE ROWID=10",
        ] {
            db.execute_batch("SAVEPOINT changed").unwrap();
            db.execute_batch(change).unwrap();
            assert_ne!(digest().unwrap()[&guids[0]], original, "{change}");
            db.execute_batch("ROLLBACK TO changed; RELEASE changed").unwrap();
        }
        for invalid in [
            "INSERT INTO message_attachment_join VALUES (7,2)",
            "INSERT INTO message_attachment_join VALUES (7,999)",
            "UPDATE message_attachment_join SET attachment_id='2' WHERE attachment_id=2",
            "UPDATE attachment SET total_bytes=-1 WHERE ROWID=2",
            "UPDATE attachment SET total_bytes=1.5 WHERE ROWID=2",
            "UPDATE attachment SET transfer_name=x'ff' WHERE ROWID=2",
            "UPDATE attachment SET filename=CAST(x'ff' AS TEXT) WHERE ROWID=2",
            "UPDATE attachment SET transfer_name=printf('%04097d',0) WHERE ROWID=2",
            "UPDATE attachment SET filename=printf('%04097d',0) WHERE ROWID=2",
            "UPDATE attachment SET mime_type=printf('%0257d',0) WHERE ROWID=2",
            "UPDATE message SET cache_has_attachments=0 WHERE ROWID=7",
            "DELETE FROM message_attachment_join",
            "INSERT INTO attachment(ROWID) VALUES (0); INSERT INTO message_attachment_join VALUES (7,0)",
        ] {
            db.execute_batch("SAVEPOINT invalid").unwrap();
            db.execute_batch(invalid).unwrap();
            assert!(digest().is_err(), "{invalid}");
            db.execute_batch("ROLLBACK TO invalid; RELEASE invalid").unwrap();
        }
        db.execute_batch("WITH RECURSIVE ids(n) AS (SELECT 31 UNION ALL SELECT n+1 FROM ids WHERE n<59)
            INSERT INTO attachment(ROWID) SELECT n FROM ids;
            INSERT INTO message_attachment_join SELECT 7,ROWID FROM attachment WHERE ROWID>=31").unwrap();
        assert_eq!(thread_assets::review_attachments(&db,7,true).unwrap().len(),32);
        assert!(digest().is_ok());
        db.execute_batch("INSERT INTO attachment(ROWID) VALUES (60); INSERT INTO message_attachment_join VALUES (7,60)").unwrap();
        assert!(digest().is_err());
    }

    #[test]
    fn negotiated_review_receiver_revalidates_scope_and_native_revision_without_stock_authority() {
        use crate::chat_relay::{http::Routes, lifecycle::Owner, review_links::*};
        use std::{cell::Cell, os::unix::fs::PermissionsExt};
        const TOKEN: &str = "synthetic-review-receiver-32-chars";
        let fixture = Fixture::new();
        for (name, value) in [("peer", PEER), ("bearer", TOKEN)] {
            let path = fixture.0.join(name);
            fs::write(&path, value).unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
        }
        let db = Connection::open(fixture.path()).unwrap();
        db.execute_batch("PRAGMA journal_mode=WAL; INSERT INTO message VALUES ('review-row',2,0,'Synthetic exact review',NULL,NULL,0,0,0,1,0,NULL,NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (1,2);").unwrap();
        let routes = Routes::from_owner(Owner::acquire(&fixture.0).unwrap(), &fixture.0).unwrap();
        let query = ThreadQuery::parse(&json!({"op":"thread","transcript_contract":"scope-receipts-v1"})).unwrap();
        let (status, stock) = routes.native_thread_page(&fixture.path(), &fixture.0, &query);
        assert_eq!(status,200);
        assert!(stock.get("review_links").is_none());
        assert!(stock.get("transcript_proof").is_none());
        let scope = ReviewScope {
            contract:thread_codec::SCOPE_RECEIPTS.into(), lane:"instinct".into(),
            account:"a".repeat(64), conversation:"b".repeat(64),
            epoch:stock["epoch"].as_str().unwrap().into(),
            revision:crate::chat_relay::app_history::instinct_revision(TOKEN.as_bytes(),PEER),
            pairing_generation:"c".repeat(64), provenance_binding:"d".repeat(64),
        };
        let route = ReviewRoute {scope,peer:PEER.into()};
        // Independent canonical observation text uses the Python compact row digest.
        let revision = format!("{:x}",Sha256::digest(br#"["review-row-v2","review-row",2,978307202000,"Synthetic exact review",null,[]]"#));
        assert_eq!(review_row_revisions(&fixture.path(), PEER, TOKEN.as_bytes(), &route.scope.epoch, &["review-row".into()])
            .unwrap()["review-row"],revision);
        struct Source {
            route: ReviewRoute,
            snapshot_route: ReviewRoute,
            claim_route: ReviewRoute,
            revision: String,
            version: Option<String>,
            calls: Cell<usize>,
            revoked: bool,
            rotate: bool,
            duplicate: bool,
            database: PathBuf,
            mutate_during_snapshot: Option<&'static str>,
        }
        impl ReviewSource for Source {
            fn current_route(&self) -> Option<ReviewRoute> {
                let mut route = self.route.clone();
                if self.rotate && self.calls.get() > 0 { route.scope.account = "e".repeat(64); }
                Some(route)
            }
            fn snapshot(&self, _: &ReviewRoute) -> Option<ReviewSnapshot> {
                self.calls.set(self.calls.get()+1);
                if let Some(sql) = self.mutate_during_snapshot {
                    Connection::open(&self.database).unwrap().execute_batch(sql).unwrap();
                }
                let id = ReviewIdentity{repository:"example/repo".into(),number:7,head:"a".repeat(40),workflow:"review".into()};
                let claim = || ReviewClaim{route:self.claim_route.clone(),row_guid:"review-row".into(),row_revision:self.revision.clone(),row_revision_version:self.version.clone(),review:id.clone()};
                Some(ReviewSnapshot{route:self.snapshot_route.clone(),complete:true,
                    claims:if self.revoked {vec![]} else if self.duplicate {vec![claim(),claim()]} else {vec![claim()]},
                    cards:if self.revoked {vec![]} else {vec![ReviewCard{review:id,title:"Review fixture".into(),evidence:vec![],
                        key_detail:None,prod_loc:Some((0,0)),blockers:None,verdict:Some("WITHHELD".into())}]}})
            }
        }
        let mut source = Source{route:route.clone(),snapshot_route:route.clone(),claim_route:route.clone(),
            revision,version:Some(REVIEW_ROW_VERSION.into()),calls:Cell::new(0),revoked:false,rotate:false,duplicate:false,
            database:fixture.path(),mutate_during_snapshot:None};
        let read = |source: &Source, query: &ThreadQuery| {
            let (status, page) = routes.native_thread_page_with_reviews(&fixture.path(), &fixture.0, query, Some(source));
            assert_eq!(status,200);
            page
        };
        let legacy = ThreadQuery::parse(&json!({"op":"thread","transcript_contract":"unknown"})).unwrap();
        let legacy_page = read(&source,&legacy);
        assert!(legacy_page.get("review_links").is_none());
        assert!(legacy_page.get("transcript_proof").is_none());
        assert_eq!(source.calls.get(),0);
        let accepted = read(&source,&query);
        assert_eq!(accepted["review_links"]["links"][0]["row_guid"],"review-row");
        assert_eq!(accepted["review_links"]["cards"][0]["decisions"],false);
        assert_eq!(accepted["review_links"]["cards"][0]["verdict"],"WITHHELD");
        assert_eq!(accepted["review_links"]["cards"][0]["prodLoc"]["added"],0);
        assert!(accepted.get("transcript_proof").is_none());
        let idle = ThreadQuery::parse(&json!({"op":"thread","transcript_contract":"scope-receipts-v1","after":accepted["next_after"]})).unwrap();
        let page = read(&source,&idle);
        assert_eq!(page["items"],json!([]));
        assert_eq!(page["review_links"]["links"],accepted["review_links"]["links"]);
        source.revoked=true;
        let empty = read(&source,&idle);
        assert_eq!(empty["items"],json!([]));
        assert_eq!(empty["review_links"]["complete"],true);
        assert_eq!(empty["review_links"]["links"],json!([]));
        assert_eq!(empty["review_links"]["cards"],json!([]));
        source.revoked=false;
        for version in [None, Some("review-row-v1".into())] {
            source.version=version;
            assert!(read(&source,&idle).get("review_links").is_none());
        }
        source.version=Some(REVIEW_ROW_VERSION.into());
        let v2=source.revision.clone();
        source.revision=format!("{:x}",Sha256::digest(br#"["review-row",2,978307202000,"Synthetic exact review",null,[]]"#));
        assert_eq!(read(&source,&idle)["review_links"]["links"],json!([]));
        source.revision=v2;
        source.duplicate=true;
        assert!(read(&source,&idle).get("review_links").is_none());
        source.duplicate=false;
        source.claim_route.scope.account="f".repeat(64);
        assert!(read(&source,&query).get("review_links").is_none());
        source.claim_route=route.clone();
        source.snapshot_route.scope.pairing_generation="f".repeat(64);
        assert!(read(&source,&query).get("review_links").is_none());
        source.snapshot_route=route.clone();
        source.route.peer="wrong".into();
        assert!(read(&source,&query).get("review_links").is_none());
        source.route=route.clone();
        source.route.scope.revision="f".repeat(64);
        assert!(read(&source,&query).get("review_links").is_none());
        source.route=route.clone();
        source.route.scope.epoch="f".repeat(64);
        assert!(read(&source,&query).get("review_links").is_none());
        source.route=route.clone();
        source.calls.set(0);
        source.rotate=true;
        assert!(read(&source,&query).get("review_links").is_none());
        source.rotate=false;
        // The first digest is from the displayed page's transaction. A WAL
        // edit committed during source observation is not allowed to bind it.
        source.mutate_during_snapshot=Some("UPDATE message SET text='WAL changed' WHERE guid='review-row'");
        let raced=read(&source,&query);
        assert!(raced.get("review_links").is_none());
        assert!(raced["items"].as_array().unwrap().iter().any(|row| row["guid"]=="review-row" && row["text"]=="Synthetic exact review"));
        source.mutate_during_snapshot=None;
        db.execute("UPDATE message SET text='changed' WHERE guid='review-row'",[]).unwrap();
        assert_eq!(read(&source,&query)["review_links"]["links"],json!([]));
        db.execute("UPDATE message SET text='Synthetic exact review',date_edited=3 WHERE guid='review-row'",[]).unwrap();
        assert_eq!(read(&source,&query)["review_links"]["links"],json!([]));
        db.execute("UPDATE message SET date_edited=0 WHERE guid='review-row'",[]).unwrap();
        // Changing raw metadata that is absent from the display descriptor
        // still invalidates the independently acknowledged v2 row.
        db.execute_batch("INSERT INTO attachment VALUES ('report.png','/synthetic/original/report.png','image/png',NULL);
            INSERT INTO message_attachment_join VALUES (2,2);
            UPDATE message SET cache_has_attachments=1 WHERE ROWID=2").unwrap();
        source.revision=format!("{:x}",Sha256::digest(br#"["review-row-v2","review-row",2,978307202000,"Synthetic exact review",null,[[2,"report.png","/synthetic/original/report.png","image/png",null]]]"#));
        let attached=read(&source,&query);
        assert_eq!(attached["review_links"]["links"][0]["row_guid"],"review-row");
        assert!(!attached.to_string().contains("/synthetic/original"));
        source.mutate_during_snapshot=Some("UPDATE attachment SET filename='/synthetic/other/report.png' WHERE ROWID=2");
        assert!(read(&source,&query).get("review_links").is_none());
        source.mutate_during_snapshot=None;
        assert_eq!(read(&source,&query)["review_links"]["links"],json!([]));
        source.revoked=true;
        assert_eq!(read(&source,&query)["review_links"]["cards"],json!([]));
        source.mutate_during_snapshot=Some("UPDATE chat SET guid='new-native-epoch' WHERE ROWID=1");
        assert!(read(&source,&query).get("review_links").is_none(), "even an empty revocation requires a fresh epoch");

        // Test-only export of the actual receiver values using the same
        // serde_json Value::to_string serialization as the HTTP response.
        // Keep server_time, cursors, and all other bytes intact. The opt-in
        // harness supplies a fresh private directory and Swift checks the
        // producer digest before decoding the very same bytes.
        if let Some(dir) = std::env::var_os("MAIRON_TEST_NATIVE_REVIEW_FIXTURE_DIR") {
            use std::io::Write;
            use std::os::unix::fs::OpenOptionsExt;
            let dir = PathBuf::from(dir);
            for (name, response) in [("accepted", accepted), ("idle", page), ("empty", empty), ("legacy", legacy_page)] {
                let bytes = response.to_string().into_bytes();
                let digest = format!("{:x}", Sha256::digest(&bytes));
                for (suffix, contents) in [("json", bytes.as_slice()), ("sha256", digest.as_bytes())] {
                    fs::OpenOptions::new().create_new(true).write(true).mode(0o600)
                        .open(dir.join(format!("{name}.{suffix}"))).unwrap().write_all(contents).unwrap();
                }
                println!("native-review-fixture {name} bytes={} sha256={digest}", bytes.len());
            }
        }
    }

    #[test]
    fn edited_quote_dependents_only_selects_previously_seen_paired_replies() {
        let fixture = Fixture::new();
        let db = Connection::open(fixture.path()).unwrap();
        db.execute_batch("UPDATE message SET date_edited=2 WHERE ROWID=1;
            INSERT INTO message VALUES ('seen-reply',3,0,'Reply',NULL,'earlier',0,0,0,1,0,NULL,NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (1,2);
            INSERT INTO message VALUES ('other-chat',4,0,'Other',NULL,'earlier',0,0,0,2,0,NULL,NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (2,3);
            INSERT INTO message VALUES ('not-yet-seen',5,0,'Later',NULL,'earlier',0,0,0,1,0,NULL,NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (1,4);").unwrap();
        assert_eq!(edited_quote_dependents(&db, 1, PEER, 3).unwrap(),
            BTreeSet::from(["seen-reply".to_owned()]));
    }

    #[test]
    fn native_delta_refreshes_cached_reply_excerpt_when_parent_changes() {
        let fixture = Fixture::new();
        let db = Connection::open(fixture.path()).unwrap();
        db.execute_batch("INSERT INTO message VALUES ('reply',2,0,'Reply',NULL,'earlier',0,0,0,1,0,NULL,NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (1,2);").unwrap();
        let ledger = Map::new();
        let q = ThreadQuery::parse(&json!({"op":"thread","lane":"instinct","limit":10})).unwrap();
        let first = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, &ledger, &q).unwrap();
        let excerpt = |page: &Value| page["items"].as_array().unwrap().iter()
            .find(|item| item["guid"] == "reply").unwrap()["reply_to"]["excerpt"].clone();
        assert_eq!(excerpt(&first), "Earlier external message");

        db.execute("UPDATE message SET text='Edited excerpt',date_edited=3 WHERE ROWID=1", []).unwrap();
        let q = ThreadQuery::parse(&json!({"op":"thread","after":first["next_after"],"limit":10})).unwrap();
        let edited = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, &ledger, &q).unwrap();
        assert_eq!(excerpt(&edited), "Edited excerpt");

        db.execute("UPDATE message SET date_retracted=4 WHERE ROWID=1", []).unwrap();
        let q = ThreadQuery::parse(&json!({"op":"thread","after":edited["next_after"],"limit":10})).unwrap();
        let retracted = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, &ledger, &q).unwrap();
        assert!(excerpt(&retracted).is_null());
    }

    #[test]
    fn scoped_native_projection_applies_attachment_quote_retention_and_reaction_delta() {
        let fixture = Fixture::new();
        let db = Connection::open(fixture.path()).unwrap();
        let empty = Map::new();
        let q = ThreadQuery::parse(&json!({"op":"thread","lane":"instinct","limit":10})).unwrap();
        let before = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, &empty, &q).unwrap();
        let first = &before["items"][0];
        assert_eq!(first["attachments"][0]["name"], "photo-contact.png");
        assert_eq!(
            first["attachments"][0]["id"],
            thread_codec::attachment_token(BEARER, "earlier", 1)
        );
        assert!(!first.to_string().contains("/private"));
        let after = before["next_after"].clone();
        let raw = format!("MAIRON {TURN}\\nPrivate route line\\n\\nHeld message");
        // Test strings are plain values, not runtime instructions.
        let raw = raw.replace("\\n", "\n");
        db.execute(
            "INSERT INTO message VALUES ('sent',3,1,?1,NULL,NULL,0,0,0,NULL,0,NULL,NULL,1,0,'iMessage')",
            [raw],
        )
        .unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,2)", [])
            .unwrap();
        let wrapped = format!("MAIRON {TURN} | The real reply\nTrack: abc-01");
        db.execute(
            "INSERT INTO message VALUES ('answer',4,0,?1,NULL,'sent',0,0,0,1,0,NULL,NULL,1,0,'iMessage')",
            [wrapped],
        )
        .unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,3)", [])
            .unwrap();
        db.execute_batch("INSERT INTO message VALUES ('thumb',5,0,NULL,NULL,NULL,0,0,0,1,2001,'p:0/earlier',NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (1,4);
            INSERT INTO message VALUES ('stranger-thumb',6,0,NULL,NULL,NULL,0,0,0,2,2000,'p:0/earlier',NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (2,5);").unwrap();
        let fixture_ledger = json!({(format!("instinct:{TURN}")):{"id":TURN,"lane":"instinct","text":"Held message","state":"replied","reply_revision":REV,"lane_config":{"kind":"imessage","endpoint":null},"message_guid":"sent","reply_guid":"answer"}});
        let ledger = fixture_ledger.as_object().unwrap();
        let q = ThreadQuery::parse(&json!({"op":"thread","after":after,"limit":10})).unwrap();
        let page1 = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, ledger, &q).unwrap();
        let rows = page1["items"].as_array().unwrap();
        let find = |guid| rows.iter().find(|row| row["guid"] == guid).unwrap();
        assert_eq!(find("earlier")["reactions"][0]["type"], "like");
        assert_eq!(find("earlier")["reactions"].as_array().unwrap().len(), 1);
        assert_eq!(find("sent")["text"], "Held message");
        assert_eq!(find("answer")["text"], "The real reply");
        assert_eq!(find("answer")["reply_to"]["excerpt"], "Held message");
        assert!(!page1.to_string().contains("Private route line"));
        db.execute_batch("UPDATE message SET date_retracted=7 WHERE ROWID=1;
            INSERT INTO message VALUES ('unthumb',7,0,NULL,NULL,NULL,0,0,0,1,3001,'p:0/earlier',NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (1,6);").unwrap();
        let q2 = ThreadQuery::parse(&json!({"op":"thread","after":page1["next_after"],"limit":10}))
            .unwrap();
        let page2 = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, ledger, &q2).unwrap();
        let recalled = &page2["items"][0];
        assert_eq!(recalled["guid"], "earlier");
        assert_eq!(recalled["retracted"], true);
        assert!(recalled["text"].is_null());
        assert_eq!(recalled["attachments"], json!([]));
        assert_eq!(recalled["reactions"], json!([]));
        assert_ne!(
            q2.after.unwrap().digest,
            probe(&fixture.path(), PEER).unwrap().digest
        );
    }

    #[test]
    fn legacy_only_renders_when_native_outgoing_and_reply_match_without_minting_proof() {
        let fixture = Fixture::new();
        let db = Connection::open(fixture.path()).unwrap();
        let wrapped=format!("MAIRON {TURN}\nReply with exactly one first line: MAIRON {TURN} | <your reply>\n\nOld saved text");
        db.execute("INSERT INTO message VALUES ('old-physical',2,1,?1,NULL,NULL,0,0,0,NULL,0,NULL,NULL,1,0,'iMessage')",[wrapped]).unwrap();
        let answer = format!("MAIRON {TURN} | Older native answer");
        db.execute("INSERT INTO message VALUES ('old-answer',3,0,?1,NULL,'old-physical',0,0,0,1,0,NULL,NULL,1,0,'iMessage')",[answer]).unwrap();
        db.execute_batch("INSERT INTO chat_message_join VALUES (1,2),(1,3)")
            .unwrap();
        let legacy = json!({(TURN):{"id":TURN,"text":"Old saved text","state":"replied","sent_at":978307201}});
        let q =
            ThreadQuery::parse(&json!({"op":"thread","transcript_contract":"scope-receipts-v1"}))
                .unwrap();
        let old = legacy.as_object().unwrap();
        let restored = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, old, &q).unwrap();
        let items = restored["items"].as_array().unwrap();
        assert_eq!(items[1]["text"], "Old saved text");
        assert_eq!(items[2]["text"], "Older native answer");
        assert!(restored.get("transcript_proof").is_none());
        assert!(restored.get("review_links").is_none());
        assert!(restored.get("transcript_scope").is_none());
        assert!(old.get(TURN).unwrap().get("reply_revision").is_none());
        let mut other = old.clone();
        other.get_mut(TURN).unwrap()["reply_revision"] = json!("another-pairing");
        let protected = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, &other, &q).unwrap();
        assert!(protected["items"][1]["text"].is_null());
        assert!(protected["items"][2]["turn"].is_null());
        let mut ambiguous = old.clone();
        ambiguous.insert(format!("instinct:{TURN}"), old[TURN].clone());
        let protected = page(
            &fixture.path(),
            &fixture.0,
            PEER,
            BEARER,
            REV,
            &ambiguous,
            &q,
        )
        .unwrap();
        assert!(protected["items"][1]["turn"].is_null());
    }

    #[test]
    fn folded_upload_is_visible_on_the_exact_header_only_when_its_bytes_match() {
        let fixture = Fixture::new();
        let db = Connection::open(fixture.path()).unwrap();
        let raw=format!("MAIRON {TURN}\nReply with exactly one first line: MAIRON {TURN} | <your reply>\n\nSent with a file");
        db.execute("INSERT INTO message VALUES ('physical-header',2,1,?1,NULL,NULL,0,0,0,NULL,0,NULL,NULL,1,0,'iMessage')",[raw]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,2)", [])
            .unwrap();
        let cursor = probe(&fixture.path(), PEER).unwrap().wire();
        let root = fixture.0.join("Library/Messages/Attachments");
        fs::create_dir_all(&root).unwrap();
        let payload = b"fixture file bytes";
        let file = root.join("note.txt");
        fs::write(&file, payload).unwrap();
        db.execute_batch("INSERT INTO message VALUES ('headerless-file',3,1,NULL,NULL,NULL,1,0,0,NULL,0,NULL,NULL,1,0,'iMessage');
            INSERT INTO chat_message_join VALUES (1,3);
            INSERT INTO attachment VALUES ('note.txt','~/Library/Messages/Attachments/note.txt','text/plain',18);
            INSERT INTO message_attachment_join VALUES (3,2);").unwrap();
        let sha: String = Sha256::digest(payload)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        let value = json!({(format!("instinct:{TURN}")):{"id":TURN,"lane":"instinct","state":"pending","text":"Sent with a file", "reply_revision":REV,
             "lane_config":{"kind":"imessage","endpoint":null},"message_guid":"physical-header", "timeline":{"dispatch":978307201},"upload":["note.txt","file",sha]}});
        let ledger = value.as_object().unwrap();
        let delta = ThreadQuery::parse(&json!({"op":"thread","after":cursor})).unwrap();
        let read = || {
            page(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                ledger,
                &delta,
            )
            .unwrap()
        };
        let result = read();
        assert_eq!(result["items"].as_array().unwrap().len(), 1);
        assert_eq!(result["items"][0]["guid"], "physical-header");
        let token = thread_codec::attachment_token(BEARER, "headerless-file", 2);
        assert_eq!(result["items"][0]["attachments"][0]["id"], token);
        assert_eq!(
            folded_media(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                ledger,
                "physical-header",
                &token
            )
            .unwrap()
            .data,
            payload
        );
        let mut historical = ledger.clone();
        let key = format!("instinct:{TURN}");
        let row = historical.get_mut(&key).unwrap().as_object_mut().unwrap();
        row.remove("reply_revision");
        row.remove("timeline");
        row.insert("sent_at".into(), json!(978307201));
        let _owner = super::super::lifecycle::Owner::acquire(&fixture.0).unwrap();
        let snapshot = fixture.0.join("chat-ledger.json");
        fs::write(&snapshot, serde_json::to_vec(&historical).unwrap()).unwrap();
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&snapshot, fs::Permissions::from_mode(0o600)).unwrap();
        let saved = fs::read(&snapshot).unwrap();
        let checkout = super::super::ledger::Ledger::new(&fixture.0);
        let status = || {
            super::super::native_status::refresh_owned(
                &checkout,
                &json!({"op":"status","lane":"instinct","id":TURN}),
                REV,
                &fixture.path(),
                Some(&fixture.0),
                PEER,
                978307220.0,
            )
        };
        let receipt = status().unwrap();
        assert_eq!(receipt["state"], "pending");
        assert!(receipt.get("message_id").is_none());
        let historic_page = || {
            page(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                &historical,
                &delta,
            )
            .unwrap()
        };
        assert_eq!(historic_page()["items"][0]["attachments"][0]["id"], token);
        assert_eq!(
            folded_media(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                &historical,
                "physical-header",
                &token
            )
            .unwrap()
            .data,
            payload
        );
        assert_eq!(fs::read(&snapshot).unwrap(), saved);
        // Some Messages versions attach the saved object directly to the
        // caption row. That row still needs exactly the same byte proof.
        db.execute(
            "UPDATE message SET cache_has_attachments=1 WHERE ROWID=2",
            [],
        )
        .unwrap();
        db.execute(
            "UPDATE message_attachment_join SET message_id=2 WHERE attachment_id=2",
            [],
        )
        .unwrap();
        assert_eq!(status().unwrap()["state"], "pending");
        db.execute(
            "UPDATE message SET cache_has_attachments=0 WHERE ROWID=2",
            [],
        )
        .unwrap();
        db.execute(
            "UPDATE message_attachment_join SET message_id=3 WHERE attachment_id=2",
            [],
        )
        .unwrap();
        fs::write(&file, b"different file data").unwrap();
        assert_eq!(
            folded_media(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                ledger,
                "physical-header",
                &token
            )
            .err(),
            Some(super::super::native_media::Error::Unknown)
        );
        assert_eq!(read()["items"][0]["guid"], "headerless-file");
        assert_eq!(historic_page()["items"][0]["guid"], "headerless-file");
        assert!(matches!(status(), Err(super::super::status::Error(409, _))));
        assert_eq!(
            folded_media(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                &historical,
                "physical-header",
                &token
            )
            .err(),
            Some(super::super::native_media::Error::Unknown)
        );

        use super::super::native_media::Error;
        fs::write(&file, payload).unwrap();
        assert_eq!(
            folded_media(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                ledger,
                "earlier",
                &token
            )
            .err(),
            Some(Error::Unknown)
        );
        let wrong = thread_codec::attachment_token(BEARER, "other-file", 2);
        assert_eq!(
            folded_media(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                ledger,
                "physical-header",
                &wrong
            )
            .err(),
            Some(Error::Unknown)
        );
        db.execute(
            "UPDATE attachment SET total_bytes=?1 WHERE ROWID=2",
            [32_i64 * 1024 * 1024 + 1],
        )
        .unwrap();
        assert_eq!(
            folded_media(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                ledger,
                "physical-header",
                &token
            )
            .err(),
            Some(Error::Unknown)
        );
        db.execute("UPDATE attachment SET total_bytes=18 WHERE ROWID=2", [])
            .unwrap();
        db.execute(
            "UPDATE chat_message_join SET chat_id=2 WHERE message_id=3",
            [],
        )
        .unwrap();
        assert_eq!(
            folded_media(
                &fixture.path(),
                &fixture.0,
                PEER,
                BEARER,
                REV,
                ledger,
                "physical-header",
                &token
            )
            .err(),
            Some(Error::Unknown)
        );
    }

    #[test]
    fn a_replied_legacy_row_requires_both_physical_rows_and_the_exact_draft() {
        let fixture = Fixture::new();
        let db = Connection::open(fixture.path()).unwrap();
        let wrap=format!("MAIRON {TURN}\nReply with exactly one first line: MAIRON {TURN} | <your reply>\n\nHeld legacy draft");
        db.execute("INSERT INTO message VALUES ('legacy-sent',2,1,?1,NULL,NULL,0,0,0,NULL,0,NULL,NULL,1,0,'iMessage')",[wrap]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,2)", [])
            .unwrap();
        let ledger = json!({(format!("instinct:{TURN}")):{"id":TURN,"lane":"instinct","state":"replied","text":"Held legacy draft","sent_at":978307201,"message_guid":"legacy-sent","reply_guid":"expected-answer"}});
        let mut ledger = ledger.as_object().unwrap().clone();
        let q = ThreadQuery::parse(&json!({"op":"thread"})).unwrap();
        let read = |ledger: &Map<String, Value>| {
            page(&fixture.path(), &fixture.0, PEER, BEARER, REV, ledger, &q).unwrap()
        };
        let shown = |reply: &Value| {
            reply["items"]
                .as_array()
                .unwrap()
                .iter()
                .any(|row| row["guid"] == "legacy-sent" && row["turn"]["state"] == "replied")
        };
        assert!(
            !shown(&read(&ledger)),
            "a missing physical reply cannot attest a legacy reply"
        );
        let valid = format!("MAIRON {TURN} | Held reply");
        db.execute("INSERT INTO message VALUES ('other-answer',3,0,?1,NULL,'legacy-sent',0,0,0,1,0,NULL,NULL,1,0,'iMessage')",[&valid]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,3)", [])
            .unwrap();
        assert!(
            !shown(&read(&ledger)),
            "do not replace the old pinned reply with a different GUID"
        );
        db.execute("UPDATE message SET guid='expected-answer',thread_originator_guid='conflicting-native-link' WHERE ROWID=3",[]).unwrap();
        assert!(
            !shown(&read(&ledger)),
            "tag and native origin must not contradict"
        );
        db.execute(
            "UPDATE message SET thread_originator_guid='legacy-sent' WHERE ROWID=3",
            [],
        )
        .unwrap();
        assert!(shown(&read(&ledger)));
        ledger.get_mut(&format!("instinct:{TURN}")).unwrap()["text"] =
            json!("Wrong persisted draft");
        assert!(
            !shown(&read(&ledger)),
            "same UUID does not permit a different draft"
        );
    }

    #[test]
    fn pinned_legacy_lookups_cover_more_than_the_unpinned_scan_budget() {
        let fixture = Fixture::new();
        let mut db = Connection::open(fixture.path()).unwrap();
        let write = db.transaction().unwrap();
        let mut ledger = Map::new();
        for number in 1_i64..=40 {
            let id = format!("00000000-0000-0000-0000-{number:012x}");
            let out = format!("legacy-out-{number}");
            let incoming = format!("legacy-in-{number}");
            let draft = format!("Historical draft {number}");
            let exact=format!("MAIRON {id}\nReply with exactly one first line: MAIRON {id} | <your reply>\n\n{draft}");
            write.execute("INSERT INTO message VALUES (?1,?2,1,?3,NULL,NULL,0,0,0,NULL,0,NULL,NULL,1,0,'iMessage')",params![out,number*3,exact]).unwrap();
            write
                .execute(
                    "INSERT INTO chat_message_join VALUES (1,?1)",
                    [write.last_insert_rowid()],
                )
                .unwrap();
            write.execute("INSERT INTO message VALUES (?1,?2,0,?3,NULL,?4,0,0,0,1,0,NULL,NULL,1,0,'iMessage')",params![incoming,number*3+1,format!("MAIRON {id} | Historical answer"),out]).unwrap();
            write
                .execute(
                    "INSERT INTO chat_message_join VALUES (1,?1)",
                    [write.last_insert_rowid()],
                )
                .unwrap();
            ledger.insert(format!("instinct:{id}"),json!({"id":id,"lane":"instinct","state":"replied","text":draft,"sent_at":978307201,"message_guid":out,"reply_guid":incoming}));
        }
        write.commit().unwrap();
        let q = ThreadQuery::parse(&json!({"op":"thread","limit":100})).unwrap();
        let result = page(&fixture.path(), &fixture.0, PEER, BEARER, REV, &ledger, &q).unwrap();
        assert_eq!(
            result["items"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|row| row["turn"]["state"] == "replied")
                .count(),
            80
        );
        assert!(ledger
            .values()
            .all(|row| row.get("reply_revision").is_none()));
    }
}
