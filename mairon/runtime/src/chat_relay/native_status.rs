use super::{
    history::decode_typed_stream, ledger::Ledger, messages, reconciliation::track_trailer, status,
};
use rusqlite::params;
use serde_json::Value;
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
    let unavailable = || status::Error(503, "reply readback unavailable");
    let snapshot = ledger.snapshot().map_err(|_| unavailable())?;
    let receipt = status::cached(&snapshot, request, revision)?;
    if !matches!(receipt["state"].as_str(), Some("pending" | "uncertain")) {
        return Ok(receipt);
    }
    let id = receipt["id"].as_str().ok_or_else(unavailable)?;
    let key = format!("instinct:{id}");
    let turn = snapshot.get(&key).ok_or_else(unavailable)?;
    if turn["reply_revision"] != revision
        || !turn["upload"].is_null()
        || (!turn["reply_to"].is_null()
            && (turn["app_history"] != true
                || super::app_parent::Parent::parse(&turn["reply_to"]).is_none()))
        || !turn["media"].as_array().is_some_and(Vec::is_empty)
    {
        return Err(status::Error(501, "reply media or parent is not verified"));
    }
    let dispatch = turn["timeline"]["dispatch"]
        .as_f64()
        .filter(|val| val.is_finite() && *val >= 0.0)
        .ok_or_else(unavailable)?;
    let known_guid = turn["message_guid"]
        .as_str()
        .filter(|guid| !guid.is_empty() && guid.len() <= 128);
    let Some(answer) = read_paired_reply(database, peer, id, known_guid, dispatch).map_err(
        |problem| match problem {
            ReadError::Unavailable => unavailable(),
            ReadError::Ambiguous => status::Error(409, "reply evidence is ambiguous"),
            ReadError::Unported => status::Error(501, "reply content is not verified"),
        },
    )?
    else {
        return Ok(receipt);
    };
    let (body, track) = track_trailer(&answer);
    match ledger.record_plain_reply(id, revision, body, track, observed) {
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

fn read_paired_reply(
    database: &Path,
    peer: &str,
    id: &str,
    known_guid: Option<&str>,
    dispatch: f64,
) -> Result<Option<String>, ReadError> {
    let mut db = messages::open_readonly(database).map_err(|_| ReadError::Unavailable)?;
    let deadline = Instant::now() + Duration::from_secs(1);
    db.progress_handler(1024, Some(move || Instant::now() >= deadline));
    let transaction = db.transaction()?;
    let (chat, _) =
        messages::resolve_chat(&transaction, peer).map_err(|_| ReadError::Unavailable)?;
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
    let marker = format!("MAIRON {id}");
    let mut statement = transaction.prepare(
        "SELECT m.ROWID,m.date,
                CASE WHEN length(CAST(m.text AS BLOB)) <= 65536 THEN m.text END,
                CASE WHEN length(m.attributedBody) <= 1048576 THEN m.attributedBody END,
                m.thread_originator_guid,COALESCE(m.cache_has_attachments,0)
         FROM message m JOIN chat_message_join j ON j.message_id=m.ROWID
         JOIN handle h ON h.ROWID=m.handle_id
         WHERE j.chat_id=?1 AND h.id=?2 AND m.is_from_me=0 AND m.service='iMessage'
           AND COALESCE(m.date_edited,0)=0 AND COALESCE(m.date_retracted,0)=0
           AND COALESCE(m.associated_message_type,0) NOT BETWEEN 2000 AND 3999
           AND (instr(lower(m.text),?3)>0 OR instr(m.attributedBody,CAST(?4 AS BLOB))>0 OR m.thread_originator_guid=?5)
         ORDER BY m.ROWID LIMIT 17"
    )?;
    let mut rows = statement.query(params![
        chat,
        peer,
        marker.to_ascii_lowercase(),
        marker,
        parent.map(|(guid, _)| guid)
    ])?;
    let mut candidate = None;
    let mut count = 0;
    while let Some(row) = rows.next()? {
        count += 1;
        if count > 16 {
            return Err(ReadError::Ambiguous);
        }
        let absolute = mac_timestamp(row.get::<_, Option<i64>>(1)?.unwrap_or_default());
        if absolute.is_none_or(|timestamp| timestamp < dispatch) {
            continue;
        }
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
        let tagged = text.split_once('|').and_then(|(header, body)| {
            let tag = header.trim().strip_prefix("MAIRON ")?;
            (tag.eq_ignore_ascii_case(id) && !body.trim().is_empty()).then(|| body.trim())
        });
        let edge = parent.is_some_and(|(guid, origin_row)| {
            native.as_deref() == Some(guid) && row_id > origin_row
        });
        let Some(answer) = tagged
            .or_else(|| (edge && !text.is_empty() && !text.starts_with("MAIRON ")).then_some(text))
        else {
            continue;
        };
        if row.get::<_, i64>(5)? != 0 {
            return Err(ReadError::Unported);
        }
        if answer.len() > 65536 {
            return Err(ReadError::Unported);
        }
        if candidate.is_some() {
            return Err(ReadError::Ambiguous);
        }
        candidate = Some(answer.to_owned());
    }
    Ok(candidate)
}

fn mac_timestamp(stored: i64) -> Option<f64> {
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
            Ok(Some("Native answer".into()))
        );
    }
}
