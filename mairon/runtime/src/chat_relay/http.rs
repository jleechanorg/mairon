use super::{
    app_history,
    destinations::Destination,
    history, imsg_process,
    lane_cache::LaneCache,
    ledger::Ledger,
    lifecycle::{Owner, OwnerError},
    messages, native_media, send_receipt, status,
    thread_codec::ThreadQuery,
    wire::{self, Operation},
};
use serde_json::{json, Value};
use std::{
    io::{ErrorKind, Read},
    net::TcpListener,
    path::Path,
    sync::Mutex,
};
use tiny_http::{Header, Request, Response, Server};

// This is injected only in isolated replay. The real process adapter is not wired
// into a listening service until the remaining production contracts are ported.
pub(crate) type FixtureAdapter<'a> = &'a dyn Fn(i64, &str) -> Result<Vec<u8>, imsg_process::Error>;

/// Fixture-only adapter for proving request, auth and lifecycle parity without
/// starting the incomplete replacement against any live configuration.
pub(crate) struct FixtureHttp {
    pub(crate) server: Server,
    routes: Routes,
}

pub(crate) struct Routes {
    bearer: String,
    peer: Option<String>,
    ledger: Ledger,
    instinct_presence: Mutex<LaneCache<messages::Readiness>>,
    external_presence: Mutex<LaneCache<Option<Value>>>,
    external_refresh: tokio::sync::Notify,
    instinct_revision: String,
    #[cfg(any(target_os = "macos", test))]
    native_send_lock: Mutex<()>,
    // A listening service owns this guard until it has drained all requests.
    _owner: Owner,
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum BindError {
    Owner(OwnerError),
    Occupied,
    Unavailable,
}

impl FixtureHttp {
    pub(crate) fn bind(state: &Path, port: u16) -> Result<Self, BindError> {
        let owner = Owner::acquire(state).map_err(BindError::Owner)?;
        let routes = Routes::from_owner(owner, state)?;
        let listener = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, port)).map_err(|err| {
            if err.kind() == ErrorKind::AddrInUse {
                BindError::Occupied
            } else {
                BindError::Unavailable
            }
        })?;
        let server = Server::from_listener(listener, None).map_err(|_| BindError::Unavailable)?;
        Ok(Self { server, routes })
    }

    pub(crate) fn refresh_instinct_presence(&self, database: &Path, clock: impl Fn() -> u64) {
        self.routes.refresh_instinct_presence(database, clock);
    }

    pub(crate) fn refresh_instinct_with(
        &self,
        clock: impl Fn() -> u64,
        probe: impl FnOnce() -> messages::Readiness,
    ) {
        self.routes.refresh_instinct_with(clock, probe);
    }

    pub(crate) fn reply(&self, req: Request, database: &Path, now: u64) {
        self.reply_with_adapter(req, database, now, None);
    }

    pub(crate) fn reply_with_adapter(
        &self,
        mut req: Request,
        database: &Path,
        now: u64,
        adapter: Option<FixtureAdapter<'_>>,
    ) {
        let method = req.method().as_str().to_owned();
        let path = req.url().to_owned();
        // Duplicate headers are ambiguous and never authorize a request.
        let mut headers = req
            .headers()
            .iter()
            .filter(|h| h.field.equiv("Authorization"));
        let bearer = headers
            .next()
            .map(|header| header.value.as_str().to_owned());
        let bearer = if headers.next().is_none() {
            bearer
        } else {
            None
        };
        let parsed = wire::decode(
            &method,
            &path,
            bearer.as_deref(),
            &self.routes.bearer,
            |bound| {
                let mut body = Vec::new();
                req.as_reader()
                    .take(bound as u64)
                    .read_to_end(&mut body)
                    .ok()
                    .map(|_| body)
            },
        );
        let (status, body) = match parsed {
            Err(wire::Rejection(code, error)) => (code, json!({"error": error})),
            Ok(action) => self
                .routes
                .respond_to_fixture_action(action, database, now, adapter),
        };
        let response = Response::from_string(body.to_string())
            .with_status_code(status)
            .with_header(Header::from_bytes("Content-Type", "application/json").unwrap())
            .with_header(Header::from_bytes("Cache-Control", "no-store").unwrap());
        let _ = req.respond(response);
    }
}

impl Routes {
    pub(crate) fn from_owner(owner: Owner, state: &Path) -> Result<Self, BindError> {
        let bearer = owner.token().map_err(BindError::Owner)?;
        let peer = owner.peer().map_err(BindError::Owner)?;
        let instinct_revision =
            app_history::instinct_revision(bearer.as_bytes(), peer.as_deref().unwrap_or(""));
        Ok(Self {
            bearer,
            peer,
            ledger: Ledger::new(state),
            instinct_presence: Mutex::new(LaneCache::new(5, 15, 30)),
            external_presence: Mutex::new(LaneCache::new(3600, 3660, 55)),
            external_refresh: tokio::sync::Notify::new(),
            instinct_revision,
            #[cfg(any(target_os = "macos", test))]
            native_send_lock: Mutex::new(()),
            _owner: owner,
        })
    }

    pub(crate) fn bearer(&self) -> &str {
        &self.bearer
    }

    #[cfg(target_os = "macos")]
    pub(crate) fn respond_login_external(
        &self,
        action: wire::Request,
        login: &super::login::LoginProfile,
    ) -> (u16, Value) {
        let reject = |code, reason| (code, json!({"error":reason}));
        let body = action.payload;
        let Some(lane_id) = body["lane"]
            .as_str()
            .filter(|lane| lane.len() <= 64 && !lane.is_empty())
        else {
            return reject(400, "invalid request");
        };
        let profile = self._owner.profile();
        let pairing = self.bearer.as_bytes();
        if !profile
            .token()
            .is_ok_and(|token| token.as_bytes() == pairing)
        {
            return reject(409, "Destination changed");
        }
        let Ok(registry) = Destination::read(profile) else {
            return reject(503, "destination configuration is unavailable");
        };
        let Some(lane) = registry.iter().find(|lane| lane.id() == lane_id) else {
            return reject(503, "chat destination is unavailable");
        };
        let revision = match super::external_read::bound_revision(lane, pairing, &login.home) {
            Ok(revision) => revision,
            Err(status::Error(code, reason)) => return reject(code, reason),
        };
        if body
            .get("revision")
            .is_some_and(|supplied| supplied != &revision)
        {
            return reject(409, "Destination changed");
        }
        let result = match action.operation {
            Operation::Ping
                if body.as_object().is_some_and(|body| {
                    body.keys()
                        .all(|key| matches!(key.as_str(), "op" | "lane" | "revision"))
                }) =>
            {
                super::external_read::ping(lane, profile, pairing, &revision, &login.home)
            }
            Operation::Send if lane.dot_account().is_none() => {
                let now = std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map_or(f64::NAN, |elapsed| elapsed.as_secs_f64());
                super::external_send::https_text(
                    lane,
                    profile,
                    &self.ledger,
                    pairing,
                    &revision,
                    &body,
                    now,
                )
            }
            Operation::Send => {
                let now = std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map_or(f64::NAN, |elapsed| elapsed.as_secs_f64());
                super::external_send::dot_text(
                    lane,
                    profile,
                    &self.ledger,
                    pairing,
                    &revision,
                    &body,
                    &login.home,
                    &login.state,
                    now,
                )
            }
            Operation::Status => super::external_read::poll(
                lane,
                profile,
                pairing,
                &revision,
                &login.home,
                &self.ledger,
                &body,
            ),
            _ => return reject(400, "invalid request"),
        };
        match result {
            Ok(value) => (200, value),
            Err(status::Error(code, reason)) => reject(code, reason),
        }
    }

    #[cfg(target_os = "macos")]
    pub(crate) fn respond_login_review(&self, body: &Value) -> (u16, Value) {
        let profile = self._owner.profile();
        if !profile.token().is_ok_and(|stored| stored == self.bearer) {
            return (409, json!({"error":"Pairing changed"}));
        }
        match super::review_github::respond(profile, body) {
            Ok(response) => (200, response),
            Err((code, error)) => (code, json!({"error":error})),
        }
    }

    pub(crate) fn status_changes(&self) -> tokio::sync::watch::Receiver<u64> {
        self.ledger.changes()
    }

    pub(crate) fn native_status_snapshot(
        &self,
        body: &Value,
        database: &Path,
        home: Option<&Path>,
    ) -> (u16, Value) {
        let Some(peer) = self.peer.as_deref() else {
            return (503, json!({"error":"chat destination is unavailable"}));
        };
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(f64::NAN, |elapsed| elapsed.as_secs_f64());
        match super::native_status::refresh_owned(
            &self.ledger,
            body,
            &self.instinct_revision,
            database,
            home,
            peer,
            now,
        ) {
            Ok(value) => (200, value),
            Err(status::Error(code, message)) => (code, json!({"error":message})),
        }
    }

    /// Bound to the paired Messages store. The only non-test caller passes
    /// the fixed installed adapter from the sealed Mac login entrypoint.
    #[cfg(any(target_os = "macos", test))]
    pub(crate) fn respond_native_send(
        &self,
        action: wire::Request,
        database: &Path,
        state: &Path,
        program: &Path,
    ) -> (u16, Value) {
        let unavailable = || (503, json!({"error":"chat destination is unavailable"}));
        let reject = |code, message| (code, json!({"error":message}));
        let Some(peer) = self.peer.as_deref() else {
            return unavailable();
        };
        let body = action.payload;
        if !matches!(action.operation, Operation::Send | Operation::AppSend) {
            return reject(501, "operation not implemented");
        }
        let from_app = action.operation == Operation::AppSend;
        let (id, draft, parent, upload) = match if from_app {
            super::native_send::plain_shape(&body, true, &self.instinct_revision)
                .map(|(id, text, parent)| (id, text, parent, None))
        } else {
            super::native_send::legacy_shape(&body, &self.instinct_revision)
        } {
            Ok(turn) => turn,
            Err(status::Error(code, message)) => return reject(code, message),
        };
        // Do not block unrelated status reads or claim any held ID was unsent
        // while another request might have its adapter in flight.
        let Ok(_send_in_progress) = self.native_send_lock.try_lock() else {
            return reject(503, "another send is being checked");
        };
        let Ok(saved) = self.ledger.snapshot() else {
            return unavailable();
        };
        if saved.contains_key(id) {
            return reject(409, "legacy message ID requires verification");
        }
        let status_query =
            json!({"op":"status","lane":"instinct","id":id,"revision":self.instinct_revision});
        if let Some(prior) = saved.get(&format!("instinct:{id}")) {
            if prior["text"] != draft
                || (prior["app_history"] == true) != from_app
                || prior["reply_to"]
                    != parent
                        .as_ref()
                        .map_or(Value::Null, super::app_parent::Parent::wire)
                || prior["upload"]
                    != upload
                        .as_ref()
                        .map_or(Value::Null, super::chat_upload::Upload::signature)
                || prior["reply_revision"] != self.instinct_revision
            {
                return reject(409, "message ID is already bound to another turn");
            }
            return match status::cached(&saved, &status_query, &self.instinct_revision) {
                Ok(receipt) => (200, receipt),
                Err(status::Error(code, message)) => reject(code, message),
            };
        }
        let profile = self._owner.profile();
        let preflight = super::native_send::Prepared::bind_native(
            profile, database, peer, program, &self.instinct_revision, id, draft, from_app,
            upload.as_ref().map(|upload| (state, upload)),
        );
        let Ok(prepared) = preflight else {
            return (
                503,
                json!({"error":"Messages send preflight unavailable","id":id,"lane":"instinct","not_sent":true}),
            );
        };
        match prepared.commit_with_parent(&self.ledger, parent.as_ref()) {
            Err(super::native_send::Error::Ledger(super::ledger::Error::Conflict)) => {
                return reject(409, "reply target or held message changed");
            }
            Err(_) => return unavailable(),
            Ok(()) => (),
        }
        self.ledger
            .snapshot()
            .map_err(|_| status::Error(503, "delivery status unavailable"))
            .and_then(|state| status::cached(&state, &status_query, &self.instinct_revision))
            .map_or_else(
                |status::Error(code, message)| reject(code, message),
                |receipt| (200, receipt),
            )
    }

    pub(crate) fn native_thread_probe(
        &self,
        path: &Path,
    ) -> Result<super::thread_codec::Cursor, history::HistoryError> {
        let peer = self
            .peer
            .as_deref()
            .ok_or(history::HistoryError::Unavailable)?;
        super::native_history::probe(path, peer)
    }

    pub(crate) fn native_thread_page(
        &self,
        path: &Path,
        home: &Path,
        query: &ThreadQuery,
    ) -> (u16, Value) {
        // Stock Messages has no independent review receipt adapter.
        self.native_thread_page_with_reviews(path, home, query, None)
    }

    pub(crate) fn native_thread_page_with_reviews(
        &self,
        path: &Path,
        home: &Path,
        query: &ThreadQuery,
        reviews: Option<&dyn super::review_links::ReviewSource>,
    ) -> (u16, Value) {
        let source = || {
            let peer = self.peer.as_deref().ok_or(history::HistoryError::Unavailable)?;
            let snapshot = self.ledger.snapshot().map_err(|_| history::HistoryError::Unavailable)?;
            // Validate the owner before and after the independently typed
            // adapter observation. The native reader binds both row reads to
            // the exact paired database and revision; stock passes None.
            let current_pair = || self._owner.token().is_ok_and(|token| token == self.bearer)
                && self._owner.peer().is_ok_and(|current| current.as_deref() == Some(peer));
            super::native_history::page_with_reviews(
                path, home, peer, self.bearer.as_bytes(), &self.instinct_revision, &snapshot, query, reviews, current_pair,
            )
        };
        match source() {
            Ok(view) => (200, view),
            Err(_) => (503, json!({"error":"chat unavailable"})),
        }
    }

    #[cfg(target_os = "macos")]
    pub(crate) fn native_app_remove(&self, body: &Value) -> (u16, Value) {
        match app_history::remove(&self.ledger, body, &self.instinct_revision) {
            Ok(data) => (200, data),
            Err(app_history::Error(code, message)) => (code, json!({"error":message})),
        }
    }

    /// Driven by the held owner only after the listener is reserved. No
    /// client is required to reopen a conversation before a reply is adopted.
    #[cfg(target_os = "macos")]
    pub(crate) fn scan_login_replies(&self, scan: &mut super::native_status::Scan, db: &Path) {
        let Some(peer) = self.peer.as_deref() else {
            return;
        };
        let observed = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_or(f64::NAN, |duration| duration.as_secs_f64());
        let _ = scan.tick(&self.ledger, &self.instinct_revision, db, peer, observed);
    }

    pub(crate) fn direct_fixture_media(
        &self,
        body: &Value,
        fixture_database: &Path,
    ) -> Result<native_media::Media, native_media::Error> {
        let home = fixture_database
            .parent()
            .ok_or(native_media::Error::Unavailable)?;
        self.direct_media(body, fixture_database, home)
    }

    pub(crate) fn direct_media(
        &self,
        body: &Value,
        database: &Path,
        home: &Path,
    ) -> Result<native_media::Media, native_media::Error> {
        let valid = body.as_object().is_some_and(|fields| fields.len() == 4)
            && body["op"] == "media"
            && body["lane"] == "instinct";
        let (Some(guid), Some(token)) = (body["guid"].as_str(), body["attachment"].as_str()) else {
            return Err(native_media::Error::Invalid);
        };
        if !valid {
            return Err(native_media::Error::Invalid);
        }
        let peer = self
            .peer
            .as_deref()
            .ok_or(native_media::Error::Unavailable)?;
        match native_media::read_direct(database, home, peer, self.bearer.as_bytes(), guid, token) {
            Err(native_media::Error::Unknown) => {
                let ledger = self
                    .ledger
                    .snapshot()
                    .map_err(|_| native_media::Error::Unavailable)?;
                super::native_history::folded_media(
                    database,
                    home,
                    peer,
                    self.bearer.as_bytes(),
                    &self.instinct_revision,
                    &ledger,
                    guid,
                    token,
                )
            }
            other => other,
        }
    }

    #[cfg(target_os = "macos")]
    pub(crate) fn login_media(
        &self,
        body: &Value,
        login: &super::login::LoginProfile,
    ) -> Result<native_media::Media, native_media::Error> {
        if let Some(lane) = body.get("lane").filter(|lane| *lane != "instinct") {
            let id = lane
                .as_str()
                .filter(|id| !id.is_empty() && id.len() <= 64)
                .ok_or(native_media::Error::Invalid)?;
            let profile = self._owner.profile();
            let registry =
                Destination::read(profile).map_err(|_| native_media::Error::Unavailable)?;
            let lane = registry
                .iter()
                .find(|lane| lane.id() == id)
                .ok_or(native_media::Error::Unknown)?;
            return super::external_read::attachment(
                lane,
                profile,
                self.bearer.as_bytes(),
                &self.ledger,
                body,
            );
        }
        if body.get("guid").is_some() {
            return self.direct_media(body, &login.database, &login.home);
        }
        use native_media::Error;
        if body.as_object().is_none_or(|keys| {
            keys.keys()
                .any(|key| !matches!(key.as_str(), "op" | "lane" | "id" | "attachment"))
        }) || body["op"] != "media"
            || body.get("lane").is_some_and(|lane| lane != "instinct")
        {
            return Err(Error::Invalid);
        }
        let (Some(id), Some(attachment)) = (body["id"].as_str(), body["attachment"].as_str())
        else {
            return Err(Error::Invalid);
        };
        let peer = self.peer.as_deref().ok_or(Error::Unavailable)?;
        let state = self.ledger.snapshot().map_err(|_| Error::Unavailable)?;
        super::native_status::read_reply_media(
            &state,
            &login.database,
            &login.home,
            peer,
            &self.instinct_revision,
            id,
            attachment,
        )
    }

    pub(crate) async fn external_refresh_requested(&self) {
        self.external_refresh.notified().await;
    }

    #[cfg(target_os = "macos")]
    pub(crate) fn probe_external_presence(&self, home: &Path, clock: impl Fn() -> u64 + Sync) {
        let profile = self._owner.profile();
        let pairing = self.bearer.as_bytes();
        if !profile
            .token()
            .is_ok_and(|token| token.as_bytes() == pairing)
        {
            return;
        }
        let Ok(configured) = Destination::read(profile) else {
            return;
        };
        let rows: Vec<_> = configured
            .iter()
            .filter_map(|lane| {
                super::external_read::bound_revision(lane, pairing, home)
                    .ok()
                    .map(|revision| (lane.id().to_owned(), revision))
            })
            .collect();
        let tickets = {
            let Ok(mut stored) = self.external_presence.lock() else {
                return;
            };
            stored.prepare_limit(&rows, clock(), 8)
        };
        std::thread::scope(|threads| {
            for ticket in tickets {
                let Some(lane) = configured.iter().find(|lane| lane.id() == ticket.id()) else {
                    continue;
                };
                let clock = &clock;
                threads.spawn(move || {
                    let result =
                        super::external_read::ping(lane, profile, pairing, ticket.revision(), home)
                            .ok();
                    if !profile
                        .token()
                        .is_ok_and(|token| token.as_bytes() == pairing)
                        || !Destination::read(profile).is_ok_and(|routes| {
                            routes.iter().any(|candidate| {
                                candidate.id() == ticket.id()
                                    && super::external_read::bound_revision(
                                        candidate, pairing, home,
                                    )
                                    .is_ok_and(|current| current == ticket.revision())
                            })
                        })
                    {
                        return;
                    }
                    if let Ok(mut stored) = self.external_presence.lock() {
                        stored.finish(ticket, clock(), result);
                    }
                });
            }
        });
    }

    pub(crate) fn lane_snapshot(&self, now: u64, owner_home: Option<&Path>) -> (u16, Value) {
        let Ok(cache) = self.instinct_presence.lock() else {
            return (503, json!({"error":"chat unavailable"}));
        };
        let (online, presence) = match cache.peek("instinct", &self.instinct_revision, now) {
            Some(messages::Readiness::Ready) => (true, "online"),
            Some(_) => (false, "offline"),
            None => (false, "unverified"),
        };
        drop(cache);
        let Ok(configured) = Destination::read(self._owner.profile()) else {
            return (
                503,
                json!({"error":"destination configuration is unavailable"}),
            );
        };
        let mut lanes = vec![
            json!({"id":"instinct","name":"Instinct","kind":"imessage","online":online,"presence_state":presence,"busy":false,
            "revision":self.instinct_revision,"attachments":true,"multiple_attachments":false,"max_attachments":1,"attachment_kinds":["image","video","file"],"threaded_replies":true,"app_history":true}),
        ];
        let pairing = self.bearer.as_bytes();
        if let Some(home) = owner_home {
            // Return the fast local lane before a remote probe finishes. A
            // read only signals demand; the bounded owned worker does I/O.
            self.external_refresh.notify_one();
            if let Ok(cache) = self.external_presence.lock() {
                lanes.extend(configured.iter().map(|lane| {
                    let revision = super::external_read::bound_revision(lane, pairing, home).ok();
                    let cached = revision
                        .as_deref()
                        .and_then(|revision| cache.peek(lane.id(), revision, now))
                        .and_then(Option::as_ref);
                    super::external_read::lane_wire(lane, pairing, revision.as_deref(), cached)
                }));
            } else {
                lanes.extend(configured.iter().map(|lane| lane.unverified(pairing)));
            }
        } else {
            lanes.extend(configured.iter().map(|lane| lane.unverified(pairing)));
        }
        (200, json!({"lanes":lanes}))
    }

    /// Explicit fixture background tick. No request handler calls this method.
    pub(crate) fn refresh_instinct_presence(&self, database: &Path, clock: impl Fn() -> u64) {
        self.refresh_instinct_with(clock, || {
            messages::readiness(database, self.peer.as_deref())
        });
    }

    pub(crate) fn refresh_instinct_with(
        &self,
        clock: impl Fn() -> u64,
        probe: impl FnOnce() -> messages::Readiness,
    ) {
        let configured = [("instinct".to_owned(), self.instinct_revision.clone())];
        let started = clock();
        let Ok(mut cache) = self.instinct_presence.lock() else {
            return;
        };
        let Some(ticket) = cache.prepare(&configured, started).pop() else {
            return;
        };
        drop(cache);
        let observed = probe();
        let finished = clock();
        if let Ok(mut cache) = self.instinct_presence.lock() {
            cache.finish(ticket, finished, observed);
        }
    }

    pub(crate) fn respond_to_fixture_action(
        &self,
        action: wire::Request,
        database: &Path,
        now: u64,
        adapter: Option<FixtureAdapter<'_>>,
    ) -> (u16, Value) {
        match action.operation {
            Operation::Readiness => {
                let (status, messages) = messages::readiness(database, self.peer.as_deref()).wire();
                (status, json!({"listener": "ready", "messages": messages}))
            }
            Operation::Ping
                if action
                    .payload
                    .get("lane")
                    .is_none_or(|lane| lane == "instinct") =>
            {
                if messages::readiness(database, self.peer.as_deref()) == messages::Readiness::Ready
                {
                    (200, json!({"ok": true}))
                } else {
                    (503, json!({"error": "chat destination is unavailable"}))
                }
            }
            Operation::Lanes => self.lane_snapshot(now, None),
            Operation::Thread => match ThreadQuery::parse(&action.payload) {
                Err(_) => (
                    400,
                    json!({"error": "invalid thread request", "code": "thread_invalid"}),
                ),
                Ok(query) => match self
                    .peer
                    .as_deref()
                    .ok_or(history::HistoryError::Unavailable)
                    .and_then(|peer| {
                        history::plain_fixture_page(database, peer, self.bearer.as_bytes(), &query)
                    }) {
                    Ok(page) => (200, page),
                    Err(history::HistoryError::Unavailable) => {
                        (503, json!({"error": "chat unavailable"}))
                    }
                    Err(history::HistoryError::UnportedFixture) => (
                        501,
                        json!({"error": "history behavior not implemented in fixture"}),
                    ),
                },
            },
            Operation::Send | Operation::AppSend if adapter.is_some() => {
                let Some(chat) = self
                    .peer
                    .as_deref()
                    .and_then(|peer| messages::one_to_one(database, peer).ok())
                else {
                    return (503, json!({"error":"chat destination is unavailable"}));
                };
                let Some(adapter) = adapter else {
                    unreachable!("guarded fixture adapter")
                };
                send_receipt::submit_fixture(
                    &action.payload,
                    &self.ledger,
                    &self.instinct_revision,
                    action.operation == Operation::AppSend,
                    now,
                    |text| adapter(chat.0, text),
                )
            }
            Operation::Status
                if action
                    .payload
                    .get("lane")
                    .is_none_or(|lane| lane == "instinct") =>
            {
                match self
                    .ledger
                    .snapshot()
                    .map_err(|_| status::Error(503, "chat destination is unavailable"))
                    .and_then(|ledger| {
                        status::cached(&ledger, &action.payload, &self.instinct_revision)
                    }) {
                    Ok(receipt) => (200, receipt),
                    Err(status::Error(code, error)) => (code, json!({"error":error})),
                }
            }
            Operation::AppRemove if adapter.is_some() => {
                match app_history::remove(&self.ledger, &action.payload, &self.instinct_revision) {
                    Ok(receipt) => (200, receipt),
                    Err(app_history::Error(code, error)) => (code, json!({"error":error})),
                }
            }
            Operation::AppHistory => {
                let revision = app_history::instinct_revision(
                    self.bearer.as_bytes(),
                    self.peer.as_deref().unwrap_or(""),
                );
                match self
                    .ledger
                    .snapshot()
                    .map_err(|_| app_history::Error(503, "Saved history is unavailable"))
                    .and_then(|snapshot| {
                        app_history::read(
                            &snapshot,
                            &action.payload,
                            &revision,
                            self.bearer.as_bytes(),
                        )
                    }) {
                    Ok(page) => (200, page),
                    Err(app_history::Error(code, message)) => (code, json!({"error":message})),
                }
            }
            // Incomplete methods are not routed to Python or to a live backend.
            _ => (
                501,
                json!({"error": "operation not implemented in fixture"}),
            ),
        }
    }
}
