use serde_json::{json, Map, Value};
use std::{
    fs::{self, File, OpenOptions},
    io::{ErrorKind, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicU64, Ordering},
        Mutex,
    },
};

static TEMP: AtomicU64 = AtomicU64::new(0);

pub(crate) struct Ledger {
    directory: PathBuf,
    transaction: Mutex<()>,
    changes: tokio::sync::watch::Sender<u64>,
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Error {
    Unavailable,
    Invalid,
    Conflict,
}
#[derive(Debug, PartialEq)]
pub(crate) enum Reservation {
    Reserved(Dispatch),
    Existing(Value),
}
#[derive(Debug, PartialEq)]
pub(crate) struct Dispatch {
    key: String,
    revision: String,
}

impl Ledger {
    /// Must only be used while holding the process-wide relay owner lock.
    pub(crate) fn new(directory: &Path) -> Self {
        Self {
            directory: directory.to_owned(),
            transaction: Mutex::new(()),
            changes: tokio::sync::watch::channel(0).0,
        }
    }

    pub(crate) fn changes(&self) -> tokio::sync::watch::Receiver<u64> {
        self.changes.subscribe()
    }

    /// Reserves one exact plain Instinct turn. No call to `imsg` is allowed
    /// until `Reserved` is returned. Duplicates never yield another dispatch.
    /// Later port stages must validate recipient/parent/upload before reserve.
    pub(crate) fn reserve_plain(
        &self,
        id: &str,
        text: &str,
        revision: &str,
        dispatch: f64,
    ) -> Result<Reservation, Error> {
        self.reserve(id, text, revision, dispatch, false)
    }

    pub(crate) fn reserve(
        &self,
        id: &str,
        text: &str,
        revision: &str,
        dispatch: f64,
        app_history: bool,
    ) -> Result<Reservation, Error> {
        self.reserve_with_parent(id, text, revision, dispatch, app_history, None)
    }

    /// An app reply is an in-app association, not an Apple Messages native
    /// edge. Validate the server-issued parent identity atomically with the
    /// new dispatch record. Only a fresh reservation can invoke an adapter.
    pub(crate) fn reserve_with_parent(
        &self,
        id: &str,
        text: &str,
        revision: &str,
        dispatch: f64,
        app_history: bool,
        parent: Option<&super::app_parent::Parent>,
    ) -> Result<Reservation, Error> {
        self.reserve_native(
            id,
            text,
            revision,
            dispatch,
            app_history,
            parent,
            &Value::Null,
        )
    }

    /// A validated upload signature binds bytes to a turn without persisting
    /// bytes or a local staging path. Duplicate IDs never redispatch.
    pub(crate) fn reserve_native(
        &self,
        id: &str,
        text: &str,
        revision: &str,
        dispatch: f64,
        app_history: bool,
        parent: Option<&super::app_parent::Parent>,
        upload: &Value,
    ) -> Result<Reservation, Error> {
        if !upload.is_null() && (app_history || !super::chat_upload::single_signature(upload)) {
            return Err(Error::Invalid);
        }
        let reply_to = parent.map_or(Value::Null, super::app_parent::Parent::wire);
        if !canonical_uuid(id)
            || (text.trim().is_empty() && upload.is_null())
            || text.contains('\0')
            || text.chars().count() > 12000
            || revision.len() != 64
            || !revision.bytes().all(|b| b.is_ascii_hexdigit())
            || !dispatch.is_finite()
            || dispatch < 0.0
        {
            return Err(Error::Invalid);
        }
        let _guard = self.transaction.lock().map_err(|_| Error::Unavailable)?;
        let key = format!("instinct:{id}");
        let mut snapshot = self.snapshot()?;
        match (snapshot.get(&key), snapshot.get(id)) {
            (Some(_), Some(_)) => return Err(Error::Conflict), // Ambiguous legacy key. Never guess.
            (None, Some(_)) => return Err(Error::Conflict), // Read or migrate legacy by explicit policy, not at startup.
            (Some(turn), None)
                if turn["state"] != "removed"
                    && turn["id"] == id
                    && turn["lane_config"] == json!({"kind":"imessage","endpoint":null})
                    && turn["text"] == text
                    && turn["lane"] == "instinct"
                    && turn["reply_revision"] == revision
                    && turn["reply_to"] == reply_to
                    && turn["upload"] == *upload
                    && (turn["app_history"] == true) == app_history =>
            {
                return Ok(Reservation::Existing(turn.clone()));
            }
            (Some(_), None) => return Err(Error::Conflict),
            (None, None) => (),
        }
        if parent.is_some_and(|parent| {
            !parent.matches_scope(&snapshot, id, revision, dispatch, app_history)
        }) {
            return Err(Error::Conflict);
        }
        let mut turn = json!({"id":id,"lane":"instinct","text":text,"reply":null,
            "state":"uncertain","media":[],"lane_config":{"kind":"imessage","endpoint":null},
            "reply_revision":revision,"reply_to":reply_to,"upload":upload,"timeline":{"dispatch":dispatch}});
        if app_history {
            turn["app_history"] = json!(true);
        }
        snapshot.insert(key.clone(), turn);
        self.publish(&snapshot)?;
        Ok(Reservation::Reserved(Dispatch {
            key,
            revision: revision.to_owned(),
        }))
    }

    /// An adapter acceptance receipt is required to move uncertain → pending.
    /// A denied readiness or a crash never calls this and never resends.
    pub(crate) fn mark_accepted(&self, dispatch: Dispatch, accepted: f64) -> Result<(), Error> {
        if !accepted.is_finite() || accepted < 0.0 {
            return Err(Error::Invalid);
        }
        let _guard = self.transaction.lock().map_err(|_| Error::Unavailable)?;
        let mut snapshot = self.snapshot()?;
        let turn = snapshot.get_mut(&dispatch.key).ok_or(Error::Conflict)?;
        if turn["state"] != "uncertain" || turn["reply_revision"] != dispatch.revision {
            return Err(Error::Conflict);
        }
        let timeline = turn
            .get_mut("timeline")
            .and_then(Value::as_object_mut)
            .ok_or(Error::Conflict)?;
        let started = timeline
            .get("dispatch")
            .and_then(Value::as_f64)
            .ok_or(Error::Conflict)?;
        if accepted < started {
            return Err(Error::Invalid);
        }
        timeline
            .entry("accepted")
            .or_insert_with(|| json!(accepted));
        turn["state"] = json!("pending");
        self.publish(&snapshot)
    }

    pub(crate) fn record_delivery_failure(
        &self,
        dispatch: Dispatch,
        failure: super::send_receipt::Failure,
        observed: f64,
    ) -> Result<(), Error> {
        if !observed.is_finite() || observed < 0.0 {
            return Err(Error::Invalid);
        }
        let _guard = self.transaction.lock().map_err(|_| Error::Unavailable)?;
        let mut snapshot = self.snapshot()?;
        let turn = snapshot.get_mut(&dispatch.key).ok_or(Error::Conflict)?;
        if turn["state"] != "uncertain"
            || turn["reply_revision"] != dispatch.revision
            || !turn["delivery_failure"].is_null()
            || !turn["timeline"]["accepted"].is_null()
        {
            return Err(Error::Conflict);
        }
        let start = turn["timeline"]["dispatch"]
            .as_f64()
            .ok_or(Error::Conflict)?;
        if observed < start {
            return Err(Error::Invalid);
        }
        let definitive = failure.definitive();
        turn["delivery_failure"] = serde_json::to_value(failure).map_err(|_| Error::Unavailable)?;
        if definitive {
            turn["state"] = json!("failed");
            turn["timeline"]["failed"] = json!(observed);
        }
        self.publish(&snapshot)
    }

    /// Adopt a local acceptance proof already verified against the outgoing
    /// Messages row for this exact held turn. It never asserts delivery.
    pub(crate) fn pin_native_acceptance(
        &self,
        id: &str,
        revision: &str,
        guid: &str,
        accepted: f64,
    ) -> Result<bool, Error> {
        if !canonical_uuid(id)
            || guid.trim().is_empty()
            || guid.len() > 128
            || guid.chars().any(char::is_control)
            || !accepted.is_finite()
            || accepted < 0.0
        {
            return Err(Error::Invalid);
        }
        let _guard = self.transaction.lock().map_err(|_| Error::Unavailable)?;
        let mut state = self.snapshot()?;
        if state.contains_key(id) {
            return Ok(false);
        }
        let Some(row) = state.get_mut(&format!("instinct:{id}")) else {
            return Ok(false);
        };
        if row["id"] != id
            || row["lane"] != "instinct"
            || row["reply_revision"] != revision
            || row["lane_config"] != json!({"kind":"imessage","endpoint":null})
            || !matches!(row["state"].as_str(), Some("uncertain" | "pending"))
        {
            return Ok(false);
        }
        if !row["message_guid"].is_null() {
            return Ok(row["message_guid"] == guid);
        }
        let time = row
            .get_mut("timeline")
            .and_then(Value::as_object_mut)
            .ok_or(Error::Conflict)?;
        if !time
            .get("dispatch")
            .and_then(Value::as_f64)
            .is_some_and(|stamp| stamp.is_finite() && stamp <= accepted)
        {
            return Err(Error::Invalid);
        }
        time.entry("accepted").or_insert_with(|| json!(accepted));
        row["message_guid"] = json!(guid);
        row["state"] = json!("pending");
        self.publish(&state)?;
        Ok(true)
    }

    /// Apply only a plain reply read from the exact configured peer and turn.
    /// This transitions a receipt; it never calls any dispatch or adapter code.
    pub(crate) fn record_plain_reply(
        &self,
        id: &str,
        revision: &str,
        reply: &str,
        track: Option<&str>,
        received: f64,
    ) -> Result<bool, Error> {
        self.record_native_reply(id, revision, reply, track, received, None)
    }

    pub(crate) fn record_native_reply(
        &self,
        id: &str,
        revision: &str,
        reply: &str,
        track: Option<&str>,
        received: f64,
        reply_guid: Option<&str>,
    ) -> Result<bool, Error> {
        self.record_native_reply_with_media(id, revision, reply, track, received, reply_guid, &[])
    }

    pub(crate) fn record_native_reply_with_media(
        &self,
        id: &str,
        revision: &str,
        reply: &str,
        track: Option<&str>,
        received: f64,
        reply_guid: Option<&str>,
        media: &[Value],
    ) -> Result<bool, Error> {
        if !media.is_empty()
            && (reply_guid.is_none()
                || super::reply_assets::validate_descriptors(&json!(media)).is_none())
        {
            return Err(Error::Invalid);
        }
        if reply_guid.is_some_and(|guid| {
            guid.trim().is_empty() || guid.len() > 128 || guid.chars().any(char::is_control)
        }) {
            return Err(Error::Invalid);
        }
        if !canonical_uuid(id)
            || !received.is_finite()
            || received < 0.0
            || (reply.trim().is_empty() && media.is_empty())
            || reply.len() > 65536
        {
            return Err(Error::Invalid);
        }
        let _guard = self.transaction.lock().map_err(|_| Error::Unavailable)?;
        let mut state = self.snapshot()?;
        if state.contains_key(id) {
            return Ok(false);
        }
        let Some(turn) = state.get_mut(&format!("instinct:{id}")) else {
            return Ok(false);
        };
        if turn["id"] != id
            || turn["lane"] != "instinct"
            || turn["reply_revision"] != revision
            || turn["lane_config"] != json!({"kind":"imessage","endpoint":null})
            || !matches!(turn["state"].as_str(), Some("pending" | "uncertain"))
        {
            return Ok(false);
        }
        if let Some(guid) = reply_guid {
            if !turn["reply_guid"].is_null() && turn["reply_guid"] != guid {
                return Ok(false);
            }
            turn["reply_guid"] = json!(guid);
        }
        let app = turn["app_history"] == true;
        if app && !media.is_empty() {
            return Ok(false);
        }
        let timeline = turn
            .get_mut("timeline")
            .and_then(Value::as_object_mut)
            .ok_or(Error::Conflict)?;
        let dispatched = timeline
            .get("dispatch")
            .and_then(Value::as_f64)
            .ok_or(Error::Conflict)?;
        if received < dispatched
            || timeline
                .get("accepted")
                .and_then(Value::as_f64)
                .is_some_and(|accepted| received < accepted)
        {
            return Err(Error::Invalid);
        }
        if app {
            timeline
                .entry("accepted")
                .or_insert_with(|| json!(received));
        }
        timeline.entry("replied").or_insert_with(|| json!(received));
        turn["reply"] = json!(reply);
        if !media.is_empty() {
            turn["media"] = json!(media);
        }
        if let Some(track) = track {
            turn["track"] = json!(track);
        }
        turn["state"] = json!("replied");
        self.publish(&state)?;
        Ok(true)
    }

    /// Remove only the accepted saved-app projection. Keep a minimal tombstone
    /// under the same key so this id cannot be replayed or accidentally reused.
    pub(crate) fn remove_saved(&self, id: &str, revision: &str) -> Result<bool, Error> {
        let _guard = self.transaction.lock().map_err(|_| Error::Unavailable)?;
        let mut state = self.snapshot()?;
        if state.contains_key(id) {
            return Ok(false);
        }
        let key = format!("instinct:{id}");
        let Some(turn) = state.get(&key) else {
            return Ok(false);
        };
        if turn["id"] != id
            || turn["lane"] != "instinct"
            || turn["reply_revision"] != revision
            || turn["app_history"] != true
            || super::app_history::app_history_entry(turn)
                .map_err(|_| Error::Unavailable)?
                .is_none()
        {
            return Ok(false);
        }
        if turn["state"] == "removed" {
            return Ok(true);
        }
        let mut tombstone = json!({"id":id,"lane":"instinct","reply_revision":revision,"app_history":true,
            "state":"removed","timeline":{"accepted":turn["timeline"]["accepted"]}});
        if turn["reply_to"].is_object() {
            tombstone["reply_to"] = turn["reply_to"].clone();
        }
        state.insert(key, tombstone);
        self.publish(&state)?;
        Ok(true)
    }

    /// Claim one specific, authenticated external draft before invoking the
    /// adapter. Replays always observe the held row; no endpoint or payload
    /// from a replay can update the route. The caller holds the owner lock.
    pub(crate) fn reserve_external(
        &self,
        lane: &super::destinations::Destination,
        pairing: &[u8],
        expected_revision: &str,
        draft: &super::external_send::Draft<'_>,
        dispatch: f64,
        may_create: bool,
    ) -> Result<bool, Error> {
        let (id, text) = (draft.id(), draft.text());
        if !canonical_uuid(id)
            || (text.trim().is_empty() && draft.signature.is_null())
            || !super::chat_upload::valid_signature(&draft.signature)
            || !super::external_send::valid_parent(draft.parent, lane.id())
            || text.chars().count() > 12_000
            || text.contains('\0')
            || lane.id() == "instinct"
            || expected_revision.len() != 64
            || !expected_revision.bytes().all(|b| b.is_ascii_hexdigit())
            || (lane.dot_account().is_none() && lane.revision(pairing) != expected_revision)
            || !dispatch.is_finite()
            || dispatch < 0.0
        {
            return Err(Error::Invalid);
        }
        let _guard = self.transaction.lock().map_err(|_| Error::Unavailable)?;
        let mut state = self.snapshot()?;
        let key = format!("{}:{id}", lane.id());
        if state.contains_key(id) {
            return Err(Error::Conflict);
        }
        if let Some(held) = state.get(&key) {
            if held["id"] != id
                || held["lane"] != lane.id()
                || held["text"] != text
                || held["reply_revision"] != expected_revision
                || held["lane_config"] != lane.ledger_config()
                || held["app_history"] == true
                || held["upload"] != draft.signature
                || held["reply_to"] != *draft.parent
                || !matches!(
                    held["state"].as_str(),
                    Some("uncertain" | "pending" | "replied")
                )
            {
                return Err(Error::Conflict);
            }
            return Ok(false);
        }
        if !may_create {
            return Err(Error::Conflict);
        }
        if !draft.parent.is_null() {
            let field = draft.parent["kind"].as_str().ok_or(Error::Invalid)?;
            let identity = &draft.parent["id"];
            let prefix = format!("{}:", lane.id());
            let mut matching = state.iter().filter(|(key, row)| {
                key.starts_with(&prefix)
                    && row[field] == *identity
                    && row["lane"] == lane.id()
                    && row["reply_revision"] == expected_revision
                    && row["lane_config"] == lane.ledger_config()
                    && matches!(row["state"].as_str(), Some("pending" | "replied"))
                    && (field != "reply_id" || row["state"] == "replied")
                    && row["id"] != id
            });
            if matching.next().is_none() || matching.next().is_some() {
                return Err(Error::Conflict);
            }
        }
        state.insert(key,json!({"id":id,"lane":lane.id(),"text":text,"reply":null,"state":"uncertain","media":[],
            "lane_config":lane.ledger_config(),"reply_revision":expected_revision,"upload":draft.signature,"reply_to":draft.parent,"timeline":{"dispatch":dispatch}}));
        self.publish(&state)?;
        Ok(true)
    }

    /// Apply only to the exact record captured before a bounded external read.
    /// A concurrent reconcile or removal wins rather than being overwritten.
    pub(crate) fn replace_held(
        &self,
        key: &str,
        expected: &Value,
        updated: Value,
    ) -> Result<(), Error> {
        let _guard = self.transaction.lock().map_err(|_| Error::Unavailable)?;
        let mut snapshot = self.snapshot()?;
        let current = snapshot.get_mut(key).ok_or(Error::Conflict)?;
        if current != expected {
            return Err(Error::Conflict);
        }
        if *current != updated {
            *current = updated;
            self.publish(&snapshot)?;
        }
        Ok(())
    }

    pub(crate) fn snapshot(&self) -> Result<Map<String, Value>, Error> {
        let file = match OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_CLOEXEC | libc::O_NONBLOCK)
            .open(self.directory.join("chat-ledger.json"))
        {
            Ok(file) => file,
            Err(e) if e.kind() == ErrorKind::NotFound => return Ok(Map::new()),
            Err(_) => return Err(Error::Unavailable),
        };
        let meta = file.metadata().map_err(|_| Error::Unavailable)?;
        if !meta.is_file()
            || meta.nlink() != 1
            || meta.mode() & 0o077 != 0
            || meta.uid() != unsafe { libc::getuid() }
        {
            return Err(Error::Unavailable);
        }
        serde_json::from_reader(file).map_err(|_| Error::Unavailable)
    }

    fn publish(&self, state: &Map<String, Value>) -> Result<(), Error> {
        // The temporary file stays in private state, not /tmp. A crash while
        // writing cannot replace/clear the authoritative ledger.
        let temp = loop {
            let n = TEMP.fetch_add(1, Ordering::Relaxed);
            let path = self
                .directory
                .join(format!(".rust-chat-ledger-{}-{n}", std::process::id()));
            match OpenOptions::new()
                .create_new(true)
                .write(true)
                .mode(0o600)
                .open(&path)
            {
                Ok(mut file) => {
                    let write = serde_json::to_writer(&mut file, state)
                        .map_err(|_| Error::Unavailable)
                        .and_then(|_| {
                            file.flush()
                                .and_then(|_| file.sync_all())
                                .map_err(|_| Error::Unavailable)
                        });
                    if write.is_err() {
                        let _ = fs::remove_file(&path);
                        write?;
                    }
                    break path;
                }
                Err(e) if e.kind() == ErrorKind::AlreadyExists => continue,
                Err(_) => return Err(Error::Unavailable),
            }
        };
        if fs::rename(&temp, self.directory.join("chat-ledger.json")).is_err() {
            let _ = fs::remove_file(&temp);
            return Err(Error::Unavailable);
        }
        File::open(&self.directory)
            .and_then(|dir| dir.sync_all())
            .map_err(|_| Error::Unavailable)?;
        // A wake means the new value is durable, never merely pending a write.
        self.changes
            .send_modify(|counter| *counter = counter.wrapping_add(1));
        Ok(())
    }
}

pub(crate) fn canonical_uuid(id: &str) -> bool {
    id.len() == 36
        && id.bytes().enumerate().all(|(index, b)| {
            if matches!(index, 8 | 13 | 18 | 23) {
                b == b'-'
            } else {
                b.is_ascii_digit() || (b'a'..=b'f').contains(&b)
            }
        })
}
