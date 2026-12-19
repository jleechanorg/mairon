use super::{
    app_history, history,
    ledger::Ledger,
    lifecycle::{Owner, OwnerError},
    messages,
    thread_codec::ThreadQuery,
    wire::{self, Operation},
};
use serde_json::{json, Value};
use std::{
    io::{ErrorKind, Read},
    net::TcpListener,
    path::Path,
};
use tiny_http::{Header, Request, Response, Server};

/// Fixture-only adapter for proving request, auth and lifecycle parity without
/// starting the incomplete replacement against any live configuration.
pub(crate) struct FixtureHttp {
    pub(crate) server: Server,
    bearer: String,
    peer: Option<String>,
    ledger: Ledger,
    // Kept after the server so server shutdown completes before relinquishing ownership.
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
        let bearer = owner.token().map_err(BindError::Owner)?;
        let peer = owner.peer().map_err(BindError::Owner)?;
        let listener = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, port)).map_err(|err| {
            if err.kind() == ErrorKind::AddrInUse {
                BindError::Occupied
            } else {
                BindError::Unavailable
            }
        })?;
        let server = Server::from_listener(listener, None).map_err(|_| BindError::Unavailable)?;
        Ok(Self {
            server,
            bearer,
            peer,
            ledger: Ledger::new(state),
            _owner: owner,
        })
    }

    pub(crate) fn reply(&self, mut req: Request, database: &Path) {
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
        let parsed = wire::decode(&method, &path, bearer.as_deref(), &self.bearer, |bound| {
            let mut body = Vec::new();
            req.as_reader()
                .take(bound as u64)
                .read_to_end(&mut body)
                .ok()
                .map(|_| body)
        });
        let (status, body) = match parsed {
            Err(wire::Rejection(code, error)) => (code, json!({"error": error})),
            Ok(action) => self.respond_to_fixture_action(action, database),
        };
        let response = Response::from_string(body.to_string())
            .with_status_code(status)
            .with_header(Header::from_bytes("Content-Type", "application/json").unwrap())
            .with_header(Header::from_bytes("Cache-Control", "no-store").unwrap());
        let _ = req.respond(response);
    }

    fn respond_to_fixture_action(&self, action: wire::Request, database: &Path) -> (u16, Value) {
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
