use super::{
    history::decode_typed_stream,
    ledger::{canonical_uuid, Ledger},
    messages,
    reconciliation::track_trailer,
    reply_assets, status,
};
use rusqlite::params;
use serde_json::{json, Value};
use std::{
    path::Path,
    time::{Duration, Instant},
};

/// Refresh an already-held turn from local read-only Messages evidence.
/// No calls to the send adapter, and no negative outcome is persisted merely
/// because the database is unavailable or does not show an answer yet.
pub(crate) fn refresh_plain(
    ledger: &Ledger,
    request: &Value,
    revision: &str,
    database: &Path,
    peer: &str,
    observed: f64,
) -> Result<Value, status::Error> {
    refresh_owned(ledger, request, revision, database, None, peer, observed)
}

pub(crate) fn refresh_owned(
    ledger: &Ledger,
    request: &Value,
    revision: &str,
    database: &Path,
    owner_home: Option<&Path>,
    peer: &str,
    observed: f64,
) -> Result<Value, status::Error> {
    let unavailable = || status::Error(503, "reply readback unavailable");
    let snapshot = ledger.snapshot().map_err(|_| unavailable())?;
    if let Some(id) = request["id"].as_str().filter(|id| canonical_uuid(id)) {
        if let Some(turn) = legacy_candidate(&snapshot, id) {
            validate_legacy_request(request, revision)?;
            return read_legacy_status(database, owner_home, peer, id, turn, observed);
        }
        if snapshot
            .get(&format!("instinct:{id}"))
            .is_some_and(|row| row["app_history"] != true && row["reply_revision"] != revision)
        {
            return Err(status::Error(
                409,
                "legacy receipt pairing could not be verified",
            ));
        }
    }
    let mut receipt = status::cached(&snapshot, request, revision)?;
    if !matches!(receipt["state"].as_str(), Some("pending" | "uncertain")) {
        return Ok(receipt);
    }
    let id = request["id"].as_str().ok_or_else(unavailable)?;
    let key = format!("instinct:{id}");
    let turn = snapshot.get(&key).ok_or_else(unavailable)?;
    let attachment = !turn["upload"].is_null();
    if turn["reply_revision"] != revision
        || (attachment && !super::chat_upload::single_signature(&turn["upload"]))
        || (!turn["reply_to"].is_null()
            && super::app_parent::Parent::parse(&turn["reply_to"]).is_none())
        || !turn["media"].as_array().is_some_and(Vec::is_empty)
    {
        return Err(status::Error(501, "reply media or parent is not verified"));
    }
    let dispatch = turn["timeline"]["dispatch"]
        .as_f64()
        .filter(|val| val.is_finite() && *val >= 0.0)
        .ok_or_else(unavailable)?;
    let mut known_guid = turn["message_guid"]
        .as_str()
        .filter(|guid| valid_guid(guid))
        .map(str::to_owned);
    // A matching text header cannot show that the outgoing attachment was
    // sent. Preserve uncertainty unless a full adapter receipt arrived or we
    // can prove there was an actual exact-pair reply.
    if known_guid.is_none() && !attachment {
        if let Some(draft) = turn["text"].as_str() {
            // A read failure may still leave the separate exact tagged route
            // available. No absence/failure is ever persisted from this path.
            if let Ok(Some((guid, accepted))) =
                acquire_outgoing(database, peer, id, draft, dispatch)
            {
                if accepted <= observed
                    && ledger
                        .pin_native_acceptance(id, revision, &guid, accepted)
                        .map_err(|_| unavailable())?
                {
                    known_guid = Some(guid);
                    receipt = status::cached(
                        &ledger.snapshot().map_err(|_| unavailable())?,
                        request,
                        revision,
                    )?;
                }
            }
        }
    }
    let Some(answer) = read_paired_reply_with_media(
        database,
        peer,
        id,
        known_guid.as_deref(),
        dispatch,
        turn["app_history"] != true,
    )
    .map_err(|problem| match problem {
        ReadError::Unavailable => unavailable(),
        ReadError::Ambiguous => status::Error(409, "reply evidence is ambiguous"),
        ReadError::Unported => status::Error(501, "reply content is not verified"),
    })?
    else {
        return Ok(receipt);
    };
    if answer.timestamp > observed {
        return Ok(receipt);
    }
    let (body, track) = track_trailer(&answer.text);
    match ledger.record_native_reply_with_media(
        id,
        revision,
        body,
        track,
        observed,
        Some(&answer.guid),
        &answer.media,
    ) {
        Err(_) => return Err(unavailable()),
        Ok(_) => (), // Existing terminal outcomes win on a concurrent update.
    }
    status::cached(
        &ledger.snapshot().map_err(|_| unavailable())?,
        request,
        revision,
    )
}

#[derive(Debug, Eq, PartialEq)]
enum ReadError {
    Unavailable,
    Ambiguous,
    Unported,
}
impl From<rusqlite::Error> for ReadError {
    fn from(_: rusqlite::Error) -> Self {
        Self::Unavailable
    }
}

fn valid_guid(guid: &str) -> bool {
    !guid.trim().is_empty() && guid.len() <= 128 && !guid.chars().any(char::is_control)
}

fn acquire_outgoing(
    path: &Path,
    peer: &str,
    id: &str,
    draft: &str,
    dispatch: f64,
) -> Result<Option<(String, f64)>, ReadError> {
    let mut db = messages::open_readonly(path).map_err(|_| ReadError::Unavailable)?;
    let deadline = Instant::now() + Duration::from_secs(1);
    db.progress_handler(1024, Some(move || Instant::now() >= deadline));
    let txn = db.transaction()?;
    let (chat, _) = messages::resolve_chat(&txn, peer).map_err(|_| ReadError::Unavailable)?;
    acquire_outgoing_in(&txn, chat, id, draft, dispatch)
}

fn acquire_outgoing_in(
    txn: &rusqlite::Connection,
    chat: i64,
    id: &str,
    draft: &str,
    dispatch: f64,
) -> Result<Option<(String, f64)>, ReadError> {
    let mut stmt = txn.prepare(
        "SELECT m.guid,m.date,
         CASE WHEN length(CAST(m.text AS BLOB))<=131072 THEN m.text END,
         CASE WHEN length(m.attributedBody)<=1048576 THEN m.attributedBody END
         FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID
         WHERE j.chat_id=?1 AND m.is_from_me=1 AND m.service='iMessage'
           AND m.is_sent=1 AND COALESCE(m.error,0)=0
           AND COALESCE(m.date_edited,0)=0 AND COALESCE(m.date_retracted,0)=0
           AND COALESCE(m.cache_has_attachments,0)=0
           AND COALESCE(m.associated_message_type,0) NOT BETWEEN 2000 AND 3999
           AND (instr(m.text,?2)>0 OR instr(m.attributedBody,CAST(?2 AS BLOB))>0)
         LIMIT 9",
    )?;
    let marker = format!("MAIRON {id}");
    let mut rows = stmt.query(params![chat, marker])?;
    let mut observed = None;
    let mut total = 0;
    while let Some(row) = rows.next()? {
        total += 1;
        if total > 8 {
            return Err(ReadError::Ambiguous);
        }
        let Some(stamp) = mac_timestamp(row.get::<_, Option<i64>>(1)?.unwrap_or_default())
            .filter(|value| *value >= dispatch)
        else {
            continue;
        };
        let text: Option<String> = row.get(2)?;
        let blob: Option<Vec<u8>> = row.get(3)?;
        let Some(text) = text
            .as_deref()
            .filter(|value| !value.is_empty())
            .or_else(|| blob.as_deref().and_then(decode_typed_stream))
        else {
            continue;
        };
        if !super::native_send::matches_outgoing(id, draft, text) {
            continue;
        }
        let guid: String = row.get(0)?;
        if !valid_guid(&guid) || observed.is_some() {
            return Err(ReadError::Ambiguous);
        }
        observed = Some((guid, stamp));
    }
    Ok(observed)
}

#[derive(Debug, PartialEq)]
struct Match {
    guid: String,
    row: i64,
    text: String,
    timestamp: f64,
    media: Vec<Value>,
}

#[cfg(test)]
fn read_paired_reply(
    database: &Path,
    peer: &str,
    id: &str,
    known_guid: Option<&str>,
    dispatch: f64,
) -> Result<Option<Match>, ReadError> {
    read_paired_reply_with_media(database, peer, id, known_guid, dispatch, false)
}

fn read_paired_reply_with_media(
    database: &Path,
    peer: &str,
    id: &str,
    known_guid: Option<&str>,
    dispatch: f64,
    allow_media: bool,
) -> Result<Option<Match>, ReadError> {
    let mut db = messages::open_readonly(database).map_err(|_| ReadError::Unavailable)?;
    let deadline = Instant::now() + Duration::from_secs(1);
    db.progress_handler(1024, Some(move || Instant::now() >= deadline));
    let transaction = db.transaction()?;
    let (chat, _) =
        messages::resolve_chat(&transaction, peer).map_err(|_| ReadError::Unavailable)?;
    read_paired_reply_in(
        &transaction,
        chat,
        peer,
        id,
        known_guid,
        dispatch,
        allow_media,
    )
}

fn read_paired_reply_in(
    transaction: &rusqlite::Connection,
    chat: i64,
    peer: &str,
    id: &str,
    known_guid: Option<&str>,
    dispatch: f64,
    allow_media: bool,
) -> Result<Option<Match>, ReadError> {
    let parent = if let Some(guid) = known_guid {
        let mut query = transaction.prepare(
            "SELECT m.ROWID FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID
             WHERE j.chat_id=?1 AND m.guid=?2 AND m.is_from_me=1 AND m.service='iMessage'
               AND COALESCE(m.date_edited,0)=0 AND COALESCE(m.date_retracted,0)=0 LIMIT 2",
        )?;
        let mut rows = query.query(params![chat, guid])?;
        let first = rows.next()?.map(|row| row.get::<_, i64>(0)).transpose()?;
        if rows.next()?.is_some() {
            return Err(ReadError::Ambiguous);
        }
        first.map(|row| (guid, row))
    } else {
        None
    };
    let mut statement = transaction.prepare(
        "SELECT m.ROWID,m.date,
                CASE WHEN length(CAST(m.text AS BLOB)) <= 65536 THEN m.text END,
                CASE WHEN length(m.attributedBody) <= 1048576 THEN m.attributedBody END,
                m.thread_originator_guid,COALESCE(m.cache_has_attachments,0),m.guid
         FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID
         JOIN handle h ON h.ROWID=m.handle_id
         WHERE j.chat_id=?1 AND h.id=?2 AND m.is_from_me=0 AND m.service='iMessage'
           AND COALESCE(m.date_edited,0)=0 AND COALESCE(m.date_retracted,0)=0
           AND COALESCE(m.associated_message_type,0) NOT BETWEEN 2000 AND 3999
           AND (instr(lower(m.text),?3)>0 OR instr(m.attributedBody,CAST(?3 AS BLOB))>0
                OR instr(m.attributedBody,CAST(?4 AS BLOB))>0 OR m.thread_originator_guid=?5)
         ORDER BY m.ROWID LIMIT 17",
    )?;
    let mut rows = statement.query(params![
        chat,
        peer,
        id,
        id.to_ascii_uppercase(),
        parent.map(|(guid, _)| guid)
    ])?;
    let mut candidate = None;
    let mut count = 0;
    while let Some(row) = rows.next()? {
        count += 1;
        if count > 16 {
            return Err(ReadError::Ambiguous);
        }
        let Some(timestamp) = mac_timestamp(row.get::<_, Option<i64>>(1)?.unwrap_or_default())
            .filter(|stamp| *stamp >= dispatch)
        else {
            continue;
        };
        let text: Option<String> = row.get(2)?;
        let blob: Option<Vec<u8>> = row.get(3)?;
        let Some(text) = text
            .as_deref()
            .filter(|p| !p.is_empty())
            .or_else(|| blob.as_deref().and_then(decode_typed_stream))
        else {
            continue;
        };
        let (text, native) = (text.trim(), row.get::<_, Option<String>>(4)?);
        let row_id: i64 = row.get(0)?;
        let tagged = tagged_reply_body(text, id).filter(|answer| !answer.is_empty() || allow_media);
        let is_tag = text
            .split_whitespace()
            .next()
            .is_some_and(|word| word.eq_ignore_ascii_case("MAIRON"));
        let edge = parent.is_some_and(|(guid, origin_row)| {
            native.as_deref() == Some(guid) && row_id > origin_row
        });
        if tagged.is_some()
            && parent.is_some()
            && native.as_deref().is_some_and(|guid| !guid.is_empty())
            && !edge
        {
            // Do not resolve conflicting native and explicit provenance.
            return Err(ReadError::Ambiguous);
        }
        let Some(answer) = tagged.or_else(|| (edge && !text.is_empty() && !is_tag).then_some(text))
        else {
            continue;
        };
        let media = if row.get::<_, i64>(5)? != 0 {
            if !allow_media {
                return Err(ReadError::Unported);
            }
            let entries =
                reply_assets::entries(transaction, row_id).map_err(|_| ReadError::Unported)?;
            if entries.is_empty() {
                return Err(ReadError::Unported);
            }
            entries
                .iter()
                .map(reply_assets::Entry::wire)
                .collect::<Vec<_>>()
        } else {
            Vec::new()
        };
        if answer.is_empty() && media.is_empty() {
            continue;
        }
        if answer.len() > 65536 {
            return Err(ReadError::Unported);
        }
        if candidate.is_some() {
            return Err(ReadError::Ambiguous);
        }
        let guid: String = row.get(6)?;
        if !valid_guid(&guid) {
            return Err(ReadError::Ambiguous);
        }
        candidate = Some(Match {
            guid,
            row: row_id,
            media,
            text: answer.to_owned(),
            timestamp,
        });
    }
    Ok(candidate)
}

/// Resolve old unpinned transcript aliases only from exact native evidence.
/// This does not mutate the ledger, create a proof capability or mark delivery.
pub(crate) fn legacy_association(
    txn: &rusqlite::Connection,
    chat: i64,
    peer: &str,
    id: &str,
    draft: &str,
    dispatch: f64,
    old_out: Option<&str>,
    old_reply: Option<&str>,
) -> Option<(String, Option<String>)> {
    let (outgoing, time) = acquire_outgoing_in(txn, chat, id, draft, dispatch)
        .ok()
        .flatten()?;
    if old_out.is_some_and(|pinned| pinned != outgoing) {
        return None;
    }
    let inbound = read_paired_reply_in(txn, chat, peer, id, Some(&outgoing), time, false)
        .ok()
        .flatten()
        .map(|row| row.guid);
    if old_reply.is_some_and(|pinned| inbound.as_deref() != Some(pinned)) {
        return Some((outgoing, None));
    }
    Some((outgoing, inbound))
}

pub(crate) fn tagged_answer<'a>(text: &'a str, id: &str) -> Option<&'a str> {
    tagged_reply_body(text, id).filter(|body| !body.is_empty())
}

fn tagged_reply_body<'a>(text: &'a str, id: &str) -> Option<&'a str> {
    let (header, body) = text.split_once('|')?;
    if header.contains(['\r', '\n']) {
        return None;
    }
    let mut words = header.split_whitespace();
    let prefix = words.next()?;
    let target = words.next()?;
    (prefix.eq_ignore_ascii_case("MAIRON")
        && target.eq_ignore_ascii_case(id)
        && words.next().is_none())
    .then(|| body.trim())
}

// Migration is read-only. A confirmed physical pair can explain a legacy
// receipt to the client but cannot mint an exact-revision message or reply ID.
fn legacy_candidate<'a>(ledger: &'a serde_json::Map<String, Value>, id: &str) -> Option<&'a Value> {
    let turn = match (ledger.get(&format!("instinct:{id}")), ledger.get(id)) {
        (Some(old), None) | (None, Some(old)) => old,
        _ => return None,
    };
    (turn["id"] == id
        && (turn["lane"].is_null() || turn["lane"] == "instinct")
        && (turn["lane_config"].is_null()
            || turn["lane_config"] == json!({"kind":"imessage","endpoint":null}))
        && turn["app_history"] != true
        && turn["reply_revision"].is_null()
        && (turn["upload"].is_null() || super::chat_upload::single_signature(&turn["upload"])))
    .then_some(turn)
}

fn validate_legacy_request(request: &Value, revision: &str) -> Result<(), status::Error> {
    if request["op"] != "status"
        || request.get("lane").is_some_and(|lane| lane != "instinct")
        || request.as_object().is_none_or(|fields| {
            fields
                .keys()
                .any(|key| !matches!(key.as_str(), "op" | "lane" | "id" | "revision" | "wait_ms"))
        })
        || request
            .get("wait_ms")
            .is_some_and(|wait| !wait.as_u64().is_some_and(|wait| wait <= 10_000))
    {
        return Err(status::Error(400, "invalid request"));
    }
    if request
        .get("revision")
        .is_some_and(|supplied| supplied != revision)
    {
        return Err(status::Error(409, "Destination changed"));
    }
    Ok(())
}

fn held_dispatch(turn: &Value) -> Option<f64> {
    turn["timeline"]["dispatch"]
        .as_f64()
        .or_else(|| turn["sent_at"].as_f64())
        .filter(|stamp| stamp.is_finite() && *stamp >= 0.0)
}

fn confirm_legacy_pair(
    db: &rusqlite::Connection,
    chat: i64,
    home: Option<&Path>,
    peer: &str,
    id: &str,
    turn: &Value,
) -> Result<Option<Match>, ReadError> {
    let dispatch = held_dispatch(turn).ok_or(ReadError::Unported)?;
    let (outgoing, at) = if turn["upload"].is_null() {
        let draft = turn["text"]
            .as_str()
            .filter(|draft| !draft.trim().is_empty() && draft.chars().count() <= 12_000)
            .ok_or(ReadError::Unported)?;
        acquire_outgoing_in(db, chat, id, draft, dispatch)?.ok_or(ReadError::Unported)?
    } else {
        let home = home.ok_or(ReadError::Unported)?;
        super::native_history::verified_legacy_upload(db, chat, home, peer, id, turn, dispatch)
            .map_err(|_| ReadError::Unavailable)?
            .ok_or(ReadError::Unported)?
    };
    if !turn["message_guid"].is_null() && turn["message_guid"] != outgoing {
        return Err(ReadError::Ambiguous);
    }
    if turn["state"] != "replied" {
        return Ok(None);
    }
    let answer = read_paired_reply_in(db, chat, peer, id, Some(&outgoing), at, true)?
        .ok_or(ReadError::Unported)?;
    if !turn["reply_guid"].is_null() && turn["reply_guid"] != answer.guid {
        return Err(ReadError::Ambiguous);
    }
    Ok(Some(answer))
}

pub(crate) fn verify_historical_uploaded_association(
    db: &rusqlite::Connection,
    chat: i64,
    home: &Path,
    peer: &str,
    id: &str,
    turn: &Value,
) -> Option<(String, Option<String>)> {
    let outgoing = turn["message_guid"].as_str()?;
    let reply = confirm_legacy_pair(db, chat, Some(home), peer, id, turn).ok()?;
    Some((outgoing.to_owned(), reply.map(|reply| reply.guid)))
}

fn read_legacy_status(
    database: &Path,
    home: Option<&Path>,
    peer: &str,
    id: &str,
    turn: &Value,
    observed: f64,
) -> Result<Value, status::Error> {
    let invalid = || status::Error(409, "legacy receipt pairing could not be verified");
    let unavailable = || status::Error(503, "reply readback unavailable");
    let state = turn["state"]
        .as_str()
        .filter(|state| matches!(*state, "replied" | "pending" | "uncertain"))
        .ok_or_else(invalid)?;
    let mut db = messages::open_readonly(database).map_err(|_| unavailable())?;
    let deadline = Instant::now() + Duration::from_secs(1);
    db.progress_handler(1024, Some(move || Instant::now() >= deadline));
    let txn = db.transaction().map_err(|_| unavailable())?;
    let (chat, _) = messages::resolve_chat(&txn, peer).map_err(|_| unavailable())?;
    let reply = confirm_legacy_pair(&txn, chat, home, peer, id, turn).map_err(|error| {
        if error == ReadError::Unavailable {
            unavailable()
        } else {
            invalid()
        }
    })?;
    let mut receipt = json!({"id":id,"lane":"instinct","text":turn["text"],"state":state,"reply":null,"media":[],"sent_at":held_dispatch(turn).ok_or_else(invalid)?});
    if let Some(reply) = reply {
        if reply.timestamp > observed {
            return Err(invalid());
        }
        let (text, track) = track_trailer(&reply.text);
        receipt["reply"] = json!(text);
        receipt["media"] = json!(legacy_descriptors(turn, &reply).ok_or_else(invalid)?);
        if let Some(track) = track {
            receipt["track"] = json!(track);
        }
    }
    Ok(receipt)
}

fn legacy_descriptors<'a>(turn: &'a Value, reply: &Match) -> Option<Vec<&'a Value>> {
    if turn["media"].is_null() && reply.media.is_empty() {
        return Some(Vec::new());
    }
    let saved = reply_assets::validate_descriptors(&turn["media"])?;
    if saved.len() != reply.media.len()
        || saved.iter().any(|item| {
            !reply
                .media
                .iter()
                .any(|actual| actual["id"] == item["id"] && actual["kind"] == item["kind"])
        })
    {
        return None;
    }
    Some(saved.iter().collect())
}

/// A saved descriptor is a necessary filter, never path authority. Confirm
/// the same paired reply and attachment again before exposing file bytes.
pub(crate) fn read_reply_media(
    ledger: &serde_json::Map<String, Value>,
    database: &Path,
    home: &Path,
    peer: &str,
    revision: &str,
    id: &str,
    attachment: &str,
) -> Result<super::native_media::Media, super::native_media::Error> {
    use super::native_media::Error;
    if !canonical_uuid(id) || !reply_assets::valid_id(attachment) {
        return Err(Error::Invalid);
    }
    let legacy = legacy_candidate(ledger, id).filter(|row| row["state"] == "replied");
    let turn = if let Some(legacy) = legacy {
        legacy
    } else {
        if ledger.contains_key(id) {
            return Err(Error::Unknown);
        }
        ledger
            .get(&format!("instinct:{id}"))
            .filter(|turn| {
                turn["id"] == id
                    && turn["lane"] == "instinct"
                    && turn["state"] == "replied"
                    && turn["app_history"] != true
                    && turn["lane_config"] == json!({"kind":"imessage","endpoint":null})
                    && turn["reply_revision"] == revision
            })
            .ok_or(Error::Unknown)?
    };
    let descriptors = reply_assets::validate_descriptors(&turn["media"]).ok_or(Error::Unknown)?;
    let saved = descriptors
        .iter()
        .find(|item| item["id"] == attachment)
        .ok_or(Error::Unknown)?;
    let mut db = messages::open_readonly(database).map_err(|_| Error::Unavailable)?;
    let deadline = Instant::now() + Duration::from_secs(1);
    db.progress_handler(1024, Some(move || Instant::now() >= deadline));
    let txn = db.transaction().map_err(|_| Error::Unavailable)?;
    let (chat, _) = messages::resolve_chat(&txn, peer).map_err(|_| Error::Unavailable)?;
    let map_error = |reason| {
        if reason == ReadError::Unavailable {
            Error::Unavailable
        } else {
            Error::Unknown
        }
    };
    let answer = if legacy.is_some() {
        let answer = confirm_legacy_pair(&txn, chat, Some(home), peer, id, turn)
            .map_err(map_error)?
            .ok_or(Error::Unknown)?;
        legacy_descriptors(turn, &answer).ok_or(Error::Unknown)?;
        answer
    } else {
        let pinned = turn["reply_guid"]
            .as_str()
            .filter(|guid| valid_guid(guid))
            .ok_or(Error::Unknown)?;
        let dispatch = held_dispatch(turn).ok_or(Error::Unknown)?;
        let outgoing = turn["message_guid"]
            .as_str()
            .filter(|guid| valid_guid(guid));
        read_paired_reply_in(&txn, chat, peer, id, outgoing, dispatch, true)
            .map_err(map_error)?
            .filter(|seen| seen.guid == pinned)
            .ok_or(Error::Unknown)?
    };
    let assets = reply_assets::entries(&txn, answer.row)?;
    let asset = assets
        .iter()
        .find(|entry| entry.id() == attachment && entry.wire()["kind"] == saved["kind"])
        .ok_or(Error::Unknown)?;
    asset.bytes(home)
}

/// Round-robin over a small number of held exact-scope turns per tick.
/// This runs independently of client status requests. A missing, ambiguous,
/// inaccessible or partial reply never changes delivery state.
#[derive(Default)]
pub(crate) struct Scan {
    after: Option<String>,
}

#[derive(Debug, Default, Eq, PartialEq)]
pub(crate) struct ScanResult {
    pub(crate) checked: usize,
    pub(crate) adopted: usize,
    pub(crate) unavailable: usize,
}

impl Scan {
    pub(crate) fn tick(
        &mut self,
        ledger: &Ledger,
        revision: &str,
        path: &Path,
        peer: &str,
        observed: f64,
    ) -> Result<ScanResult, status::Error> {
        const MAX_PER_TICK: usize = 4;
        let snapshot = ledger
            .snapshot()
            .map_err(|_| status::Error(503, "reply readback unavailable"))?;
        let mut matching: Vec<_> = snapshot
            .iter()
            .filter_map(|(key, turn)| {
                let id = key.strip_prefix("instinct:")?;
                (canonical_uuid(id)
                    && !snapshot.contains_key(id)
                    && turn["id"] == id
                    && turn["lane"] == "instinct"
                    && turn["reply_revision"] == revision
                    && matches!(turn["state"].as_str(), Some("pending" | "uncertain")))
                .then_some(id)
            })
            .collect();
        matching.sort_unstable();
        let start = self
            .after
            .as_deref()
            .map_or(0, |after| matching.partition_point(|id| *id <= after));
        let pending = if start >= matching.len() {
            &matching[..]
        } else {
            &matching[start..]
        };
        let mut result = ScanResult::default();
        self.after = None;
        for id in pending.iter().take(MAX_PER_TICK) {
            self.after = Some((*id).to_owned());
            result.checked += 1;
            let query = json!({"op":"status","lane":"instinct","id":id,"revision":revision});
            match refresh_plain(ledger, &query, revision, path, peer, observed) {
                Ok(receipt) if receipt["state"] == "replied" => result.adopted += 1,
                Ok(_) => (),
                Err(_) => result.unavailable += 1,
            }
        }
        Ok(result)
    }
}

pub(crate) fn mac_timestamp(stored: i64) -> Option<f64> {
    if stored <= 0 {
        return None;
    }
    let seconds = if stored.unsigned_abs() > 100_000_000_000 {
        stored as f64 / 1_000_000_000.0
    } else {
        stored as f64
    };
    Some(978_307_200.0 + seconds)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chat_relay::{ledger::Reservation, lifecycle::Owner};
    use rusqlite::Connection;
    use serde_json::json;
    use std::{
        fs,
        os::unix::fs::DirBuilderExt,
        path::PathBuf,
        sync::atomic::{AtomicU64, Ordering},
    };

    const PEER: &str = "+12025550103";
    const ID: &str = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
    const REV: &str = "a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1";
    const BASE: f64 = 978_307_200.0;

    struct Fixture {
        root: PathBuf,
        phone: PathBuf,
    }
    impl Fixture {
        fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let root = crate::chat_relay::tests::fixture_temp_root().join(format!(
                "mairon-native-status-{}-{}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos(),
                NEXT.fetch_add(1, Ordering::Relaxed)
            ));
            fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
            let phone = root.join("fixture-chat.sqlite");
            let db = Connection::open(&phone).unwrap();
            db.execute_batch("CREATE TABLE chat(chat_identifier,service_name,style,guid);
                CREATE TABLE handle(id);
                CREATE TABLE message(guid,date,text,attributedBody,thread_originator_guid,cache_has_attachments,handle_id,is_from_me,service,date_edited,date_retracted,associated_message_type);
                CREATE TABLE chat_message_join(chat_id,message_id);
                INSERT INTO chat VALUES ('+12025550103','iMessage',45,'fixture-chat'),('+12025550104','iMessage',45,'fixture-stranger');
                INSERT INTO handle VALUES ('+12025550103'),('+12025550104');").unwrap();
            Self { root, phone }
        }
        fn insert(&self, chat: i64, other: bool, timestamp: i64, text: &str, media: bool) {
            let db = Connection::open(&self.phone).unwrap();
            let handle = if other { 2 } else { 1 };
            db.execute("INSERT INTO message VALUES ('fixture-msg',?1,?2,NULL,NULL,?3,?4,0,'iMessage',0,0,0)",params![timestamp,text,media,handle]).unwrap();
            db.execute(
                "INSERT INTO chat_message_join VALUES (?1,?2)",
                params![chat, db.last_insert_rowid()],
            )
            .unwrap();
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    fn pending(ledger: &Ledger) {
        let Reservation::Reserved(dispatch) = ledger
            .reserve(ID, "Fixture outbound", REV, BASE + 3.0, true)
            .unwrap()
        else {
            panic!("new dispatch required");
        };
        ledger.mark_accepted(dispatch, BASE + 5.0).unwrap();
    }

    #[test]
    fn unrevisioned_receipt_remains_read_only_and_cannot_mint_logical_ids() {
        let fixture = Fixture::new();
        let db = Connection::open(&fixture.phone).unwrap();
        db.execute_batch(
            "ALTER TABLE message ADD COLUMN is_sent; ALTER TABLE message ADD COLUMN error;",
        )
        .unwrap();
        let out=format!("MAIRON {ID}\nReply with exactly one first line: MAIRON {ID} | <your reply>\n\nHistorical held draft");
        db.execute("INSERT INTO message VALUES ('legacy-sent',5,?1,NULL,NULL,0,NULL,1,'iMessage',0,0,0,1,0)",[out]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,1)", [])
            .unwrap();
        db.execute("INSERT INTO message VALUES ('legacy-answer',7,?1,NULL,'legacy-sent',0,1,0,'iMessage',0,0,0,1,0)",[format!("MAIRON {ID} | Historical reply")]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,2)", [])
            .unwrap();
        let turn = json!({"id":ID,"lane":"instinct","state":"replied","text":"Historical held draft","sent_at":BASE+4.0,"message_guid":"legacy-sent","reply_guid":"legacy-answer","media":[]});
        let state = json!({(format!("instinct:{ID}")):turn});
        assert_eq!(
            legacy_candidate(state.as_object().unwrap(), ID),
            Some(&turn)
        );
        let receipt =
            read_legacy_status(&fixture.phone, None, PEER, ID, &turn, BASE + 9.0).unwrap();
        assert_eq!(receipt["reply"], "Historical reply");
        for field in ["revision", "message_id", "reply_id"] {
            assert!(receipt.get(field).is_none());
        }
        let mut wrong = turn.clone();
        wrong["text"] = json!("Foreign draft");
        assert_eq!(
            read_legacy_status(&fixture.phone, None, PEER, ID, &wrong, BASE + 9.0),
            Err(status::Error(
                409,
                "legacy receipt pairing could not be verified"
            ))
        );
        db.execute("DELETE FROM chat_message_join WHERE message_id=2", [])
            .unwrap();
        assert_eq!(
            read_legacy_status(&fixture.phone, None, PEER, ID, &turn, BASE + 9.0),
            Err(status::Error(
                409,
                "legacy receipt pairing could not be verified"
            ))
        );
    }

    #[test]
    fn legacy_status_media_binds_saved_receipt_to_same_physical_reply_and_private_file() {
        use super::super::native_media::Error;
        let fixture = Fixture::new();
        let home = &fixture.root;
        let assets = home.join("Library/Messages/Attachments");
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&assets)
            .unwrap();
        let file = assets.join("answer.png");
        fs::write(&file, b"only-synthetic-asset").unwrap();
        let _owner = Owner::acquire(home).unwrap();
        let ledger = Ledger::new(home);
        let Reservation::Reserved(turn) = ledger
            .reserve(ID, "Held fixture", REV, BASE + 3.0, false)
            .unwrap()
        else {
            panic!("new turn required");
        };
        ledger.mark_accepted(turn, BASE + 4.0).unwrap();
        fixture.insert(1, false, 7, &format!("MAIRON {ID} |"), true);
        let db = Connection::open(&fixture.phone).unwrap();
        db.execute_batch("CREATE TABLE attachment(guid,filename,mime_type,total_bytes); CREATE TABLE message_attachment_join(attachment_id,message_id);").unwrap();
        let q = json!({"op":"status","lane":"instinct","id":ID,"revision":REV});
        assert!(matches!(
            refresh_plain(&ledger, &q, REV, &fixture.phone, PEER, BASE + 8.0),
            Err(status::Error(501, _))
        ));
        assert_eq!(
            ledger.snapshot().unwrap()[&format!("instinct:{ID}")]["state"],
            "pending"
        );
        db.execute(
            "INSERT INTO attachment VALUES ('at_fixture_id',?1,'image/png',20)",
            [file.to_str().unwrap()],
        )
        .unwrap();
        db.execute("INSERT INTO message_attachment_join VALUES (1,1)", [])
            .unwrap();
        let receipt = refresh_plain(&ledger, &q, REV, &fixture.phone, PEER, BASE + 9.0).unwrap();
        assert_eq!(receipt["state"], "replied");
        assert_eq!(receipt["reply"], "");
        assert_eq!(
            receipt["media"],
            json!([{"id":"at_fixture_id","kind":"image","label":null}])
        );
        let state = ledger.snapshot().unwrap();
        let read = |revision, attachment| {
            read_reply_media(&state, &fixture.phone, home, PEER, revision, ID, attachment)
        };
        assert_eq!(
            read(REV, "at_fixture_id").unwrap().data,
            b"only-synthetic-asset"
        );
        assert_eq!(
            read("different-revision", "at_fixture_id").err(),
            Some(Error::Unknown)
        );
        assert_eq!(read(REV, "other_id").err(), Some(Error::Unknown));
        db.execute(
            "UPDATE chat_message_join SET chat_id=2 WHERE message_id=1",
            [],
        )
        .unwrap();
        assert_eq!(read(REV, "at_fixture_id").err(), Some(Error::Unknown));
        db.execute(
            "UPDATE chat_message_join SET chat_id=1 WHERE message_id=1",
            [],
        )
        .unwrap();
        db.execute("UPDATE message SET date_retracted=8 WHERE ROWID=1", [])
            .unwrap();
        assert_eq!(read(REV, "at_fixture_id").err(), Some(Error::Unknown));
        db.execute("UPDATE message SET date_retracted=0 WHERE ROWID=1", [])
            .unwrap();
        let external = home.join("external.png");
        fs::write(&external, b"must not return").unwrap();
        db.execute(
            "UPDATE attachment SET filename=?1 WHERE ROWID=1",
            [external.to_str().unwrap()],
        )
        .unwrap();
        assert_eq!(read(REV, "at_fixture_id").err(), Some(Error::Unknown));
    }

    #[test]
    fn native_status_can_get_a_text_reply_to_an_upload_without_claiming_local_acceptance() {
        let fixture = Fixture::new();
        let _owner = Owner::acquire(&fixture.root).unwrap();
        let ledger = Ledger::new(&fixture.root);
        let upload = json!(["fixture.png", "image", "4".repeat(64)]);
        assert!(matches!(
            ledger
                .reserve_native(ID, "", REV, BASE + 3.0, false, None, &upload)
                .unwrap(),
            Reservation::Reserved(_)
        ));
        let q = json!({"op":"status","lane":"instinct","id":ID,"revision":REV});
        let cached = refresh_plain(&ledger, &q, REV, &fixture.phone, PEER, BASE + 5.0).unwrap();
        assert_eq!(cached["state"], "uncertain");
        fixture.insert(1, false, 7, &format!("MAIRON {ID} | Fixture reply"), false);
        let next = refresh_plain(&ledger, &q, REV, &fixture.phone, PEER, BASE + 9.0).unwrap();
        assert_eq!(next["state"], "replied");
        assert_eq!(next["reply"], "Fixture reply");
        assert!(next.get("message_id").is_none());
        let state = ledger.snapshot().unwrap();
        let turn = &state[&format!("instinct:{ID}")];
        assert_eq!(turn["upload"], upload);
        assert!(turn["timeline"].get("accepted").is_none());
    }

    #[tokio::test(start_paused = true)]
    async fn status_wait_adopts_paired_rows_at_observed_delay_or_by_the_next_client_poll() {
        use std::future::ready;
        use tokio::time::{sleep, Instant};
        for delay in [Duration::from_millis(3943), Duration::from_millis(10800)] {
            let fixture = Fixture::new();
            let _owner = Owner::acquire(&fixture.root).unwrap();
            let ledger = Ledger::new(&fixture.root);
            pending(&ledger);
            let request =
                json!({"op":"status","lane":"instinct","id":ID,"revision":REV,"wait_ms":6000});
            let check = || {
                ready((
                    200,
                    refresh_plain(&ledger, &request, REV, &fixture.phone, PEER, BASE + 30.0)
                        .unwrap(),
                ))
            };
            let start = Instant::now();
            let read = async {
                let first = super::super::status_wait::poll(
                    Duration::from_secs(6),
                    ledger.changes(),
                    check,
                )
                .await;
                if delay < Duration::from_secs(6) {
                    assert_eq!(first.1["state"], "replied");
                    assert!(
                        start.elapsed() >= delay
                            && start.elapsed() - delay < Duration::from_millis(280)
                    );
                    return first;
                }
                assert_eq!(first.1["state"], "pending");
                assert_eq!(start.elapsed(), Duration::from_secs(6));
                let second = super::super::status_wait::poll(
                    Duration::from_secs(6),
                    ledger.changes(),
                    check,
                )
                .await;
                assert!(
                    start.elapsed() >= delay
                        && start.elapsed() - delay < Duration::from_millis(280)
                );
                second
            };
            let delivery = async {
                sleep(delay).await;
                fixture.insert(
                    1,
                    false,
                    12,
                    &format!("MAIRON {ID} | delayed paired fixture response"),
                    false,
                );
            };
            let ((code, receipt), ()) = tokio::join!(read, delivery);
            assert_eq!(code, 200);
            assert_eq!(receipt["state"], "replied");
            assert_eq!(
                ledger.snapshot().unwrap()[&format!("instinct:{ID}")]["reply"],
                "delayed paired fixture response"
            );
        }
    }

    #[test]
    fn exact_paired_reply_persists_after_owner_restart_without_messages_write() {
        let fixture = Fixture::new();
        let owner = Owner::acquire(&fixture.root).unwrap();
        pending(&Ledger::new(&fixture.root));
        drop(owner);
        fixture.insert(2, true, 10, &format!("MAIRON {ID} | other chat"), false);
        fixture.insert(1, true, 10, &format!("MAIRON {ID} | wrong peer"), false);
        fixture.insert(
            1,
            false,
            1,
            &format!("MAIRON {ID} | earlier than dispatch"),
            false,
        );
        fixture.insert(
            1,
            false,
            11,
            &format!("MAIRON {ID} | Paired answer\nTrack: fixture-task"),
            false,
        );
        let before = fs::read(&fixture.phone).unwrap();
        let owner = Owner::acquire(&fixture.root).unwrap();
        let ledger = Ledger::new(&fixture.root);
        let q = json!({"op":"status","lane":"instinct","id":ID,"revision":REV});
        let receipt = refresh_plain(&ledger, &q, REV, &fixture.phone, PEER, BASE + 20.0).unwrap();
        assert_eq!(receipt["state"], "replied");
        let state = ledger.snapshot().unwrap();
        let row = &state[&format!("instinct:{ID}")];
        assert_eq!(row["reply"], "Paired answer");
        assert_eq!(row["track"], "fixture-task");
        assert_eq!(fs::read(&fixture.phone).unwrap(), before);
        drop(owner);
        let _owner = Owner::acquire(&fixture.root).unwrap();
        let cached = refresh_plain(
            &Ledger::new(&fixture.root),
            &q,
            REV,
            &fixture.root.join("missing"),
            PEER,
            BASE + 40.0,
        )
        .unwrap();
        assert_eq!(receipt, cached);
    }

    #[test]
    fn uncertain_evidence_does_not_turn_pending_into_false_replied_or_failed() {
        let fixture = Fixture::new();
        let _owner = Owner::acquire(&fixture.root).unwrap();
        let ledger = Ledger::new(&fixture.root);
        pending(&ledger);
        let q = json!({"op":"status","lane":"instinct","id":ID,"revision":REV});
        assert_eq!(
            refresh_plain(
                &ledger,
                &q,
                REV,
                &fixture.root.join("missing"),
                PEER,
                BASE + 20.0
            ),
            Err(status::Error(503, "reply readback unavailable"))
        );
        fixture.insert(1, false, 10, &format!("MAIRON {ID} | Partial media"), true);
        assert_eq!(
            refresh_plain(&ledger, &q, REV, &fixture.phone, PEER, BASE + 20.0),
            Err(status::Error(501, "reply content is not verified"))
        );
        assert_eq!(
            status::cached(&ledger.snapshot().unwrap(), &q, REV).unwrap()["state"],
            "pending"
        );
        let empty = Fixture::new();
        empty.insert(1, false, 11, &format!("MAIRON {ID} | First"), false);
        empty.insert(1, false, 12, &format!("MAIRON {ID} | Conflicting"), false);
        assert_eq!(
            refresh_plain(&ledger, &q, REV, &empty.phone, PEER, BASE + 20.0),
            Err(status::Error(409, "reply evidence is ambiguous"))
        );
        assert_eq!(
            status::cached(&ledger.snapshot().unwrap(), &q, REV).unwrap()["state"],
            "pending"
        );
    }

    #[test]
    fn a_native_edge_requires_the_verified_outbound_guid_in_the_same_chat() {
        let fixture = Fixture::new();
        let db = Connection::open(&fixture.phone).unwrap();
        db.execute_batch("INSERT INTO message VALUES ('sent-native',4,'Synthetic send',NULL,NULL,0,NULL,1,'iMessage',0,0,0);
            INSERT INTO chat_message_join VALUES (1,1);
            INSERT INTO message VALUES ('wrong-chat',6,'Other peer',NULL,'sent-native',0,2,0,'iMessage',0,0,0);
            INSERT INTO chat_message_join VALUES (2,2);
            INSERT INTO message VALUES ('edited',6,'Edited reply',NULL,'sent-native',0,1,0,'iMessage',1,0,0);
            INSERT INTO chat_message_join VALUES (1,3);
            INSERT INTO message VALUES ('exact-native-edge',7,'Native answer',NULL,'sent-native',0,1,0,'iMessage',0,0,0);
            INSERT INTO chat_message_join VALUES (1,4);").unwrap();
        assert_eq!(
            read_paired_reply(&fixture.phone, PEER, ID, None, BASE + 3.0),
            Ok(None)
        );
        assert_eq!(
            read_paired_reply(&fixture.phone, PEER, ID, Some("unknown-guid"), BASE + 3.0),
            Ok(None)
        );
        assert_eq!(
            read_paired_reply(&fixture.phone, PEER, ID, Some("sent-native"), BASE + 3.0),
            Ok(Some(Match {
                guid: "exact-native-edge".into(),
                row: 4,
                media: vec![],
                text: "Native answer".into(),
                timestamp: BASE + 7.0
            }))
        );
    }

    #[test]
    fn background_adopts_one_paired_reply_with_both_tag_and_native_edge() {
        let fixture = Fixture::new();
        let owner = Owner::acquire(&fixture.root).unwrap();
        let ledger = Ledger::new(&fixture.root);
        pending(&ledger);
        // Shape mirrors the verified Mac pair. Identifiers, text and values
        // here are fabricated and do not carry live chat data.
        let guid = "fixture-outgoing-guid";
        let key = format!("instinct:{ID}");
        let original = ledger.snapshot().unwrap().remove(&key).unwrap();
        let mut with_guid = original.clone();
        with_guid["message_guid"] = json!(guid);
        ledger.replace_held(&key, &original, with_guid).unwrap();
        for n in 1..=4 {
            let id = format!("00000000-0000-0000-0000-{n:012x}");
            ledger
                .reserve(&id, "Earlier held draft", REV, BASE + 3.0, true)
                .unwrap();
        }
        let db = Connection::open(&fixture.phone).unwrap();
        db.execute("INSERT INTO message VALUES (?1,700000000000,'Fixture outgoing',NULL,NULL,0,NULL,1,'iMessage',0,0,0)",[guid]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,1)", [])
            .unwrap();
        let reply = format!("MAIRON  {ID} | Verified fixture answer");
        db.execute("INSERT INTO message VALUES ('fixture-reply-guid',703000000000,?1,NULL,?2,0,1,0,'iMessage',0,0,0)",params![reply,guid]).unwrap();
        db.execute("INSERT INTO chat_message_join VALUES (1,2)", [])
            .unwrap();
        drop(db);
        let unchanged = fs::read(&fixture.phone).unwrap();
        let mut scan = Scan::default();
        assert_eq!(
            scan.tick(&ledger, REV, &fixture.phone, PEER, BASE + 710.0)
                .unwrap(),
            ScanResult {
                checked: 4,
                adopted: 0,
                unavailable: 0
            }
        );
        assert_eq!(
            scan.tick(&ledger, REV, &fixture.phone, PEER, BASE + 711.0)
                .unwrap(),
            ScanResult {
                checked: 1,
                adopted: 1,
                unavailable: 0
            }
        );
        assert_eq!(fs::read(&fixture.phone).unwrap(), unchanged);
        drop(owner);
        let _owner = Owner::acquire(&fixture.root).unwrap();
        let row = Ledger::new(&fixture.root)
            .snapshot()
            .unwrap()
            .remove(&key)
            .unwrap();
        assert_eq!(row["state"], "replied");
        assert_eq!(row["reply"], "Verified fixture answer");
        assert_eq!(row["message_guid"], guid);
    }

    #[test]
    fn eligible_sent_row_pins_guid_then_adopts_native_reply_without_process_ack() {
        let fixture = Fixture::new();
        let owner = Owner::acquire(&fixture.root).unwrap();
        let ledger = Ledger::new(&fixture.root);
        assert!(matches!(
            ledger.reserve(ID, "Held fixture text", REV, BASE + 100.0, true),
            Ok(Reservation::Reserved(_))
        ));
        let db = Connection::open(&fixture.phone).unwrap();
        db.execute_batch(
            "ALTER TABLE message ADD COLUMN is_sent; ALTER TABLE message ADD COLUMN error;",
        )
        .unwrap();
        let insert_outgoing = |guid, text, sent| {
            db.execute("INSERT INTO message VALUES (?1,700000000000,?2,NULL,NULL,0,NULL,1,'iMessage',0,0,0,?3,0)",params![guid,text,sent]).unwrap();
            db.execute(
                "INSERT INTO chat_message_join VALUES (1,?1)",
                [db.last_insert_rowid()],
            )
            .unwrap();
        };
        let envelope = |text| {
            format!("MAIRON {ID}\nReply with exactly one first line: MAIRON {ID} | <your reply>\n\n{text}")
        };
        insert_outgoing("wrong-text", envelope("Another draft"), true);
        insert_outgoing("not-sent", envelope("Held fixture text"), false);
        let request = json!({"op":"status","lane":"instinct","id":ID,"revision":REV});
        let pending =
            || refresh_plain(&ledger, &request, REV, &fixture.phone, PEER, BASE + 720.0).unwrap();
        assert_eq!(pending()["state"], "uncertain");
        insert_outgoing("eligible-guid", envelope("Held fixture text"), true);
        assert_eq!(pending()["state"], "pending");
        let key = format!("instinct:{ID}");
        let saved = &ledger.snapshot().unwrap()[&key];
        assert_eq!(saved["message_guid"], "eligible-guid");
        assert_eq!(saved["timeline"]["accepted"], BASE + 700.0);
        db.execute("INSERT INTO message VALUES ('verified-reply',701000000000,'A native reply',NULL,'eligible-guid',0,1,0,'iMessage',0,0,0,1,0)",[]).unwrap();
        db.execute(
            "INSERT INTO chat_message_join VALUES (1,?1)",
            [db.last_insert_rowid()],
        )
        .unwrap();
        assert_eq!(pending()["state"], "replied");
        drop(owner);
        let _owner = Owner::acquire(&fixture.root).unwrap();
        let restored = Ledger::new(&fixture.root).snapshot().unwrap();
        assert_eq!(restored[&key]["reply"], "A native reply");
        assert_eq!(restored[&key]["reply_guid"], "verified-reply");
    }
}
