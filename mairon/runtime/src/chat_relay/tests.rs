use super::{
    lifecycle::{Owner, OwnerError},
    messages::{self, Readiness},
    wire::{self, Operation, Rejection},
};
use rusqlite::{params, Connection};
use serde_json::json;
use std::{
    fs,
    io::ErrorKind,
    os::unix::fs::{DirBuilderExt, PermissionsExt},
    path::PathBuf,
};

const PEER: &str = "+12025550103";
const TOKEN: &str = "synthetic-bearer-32-chars-minimum";

// macOS supplies TMPDIR through /var, an OS symlink. SQLite's NOFOLLOW
// intentionally rejects symlinked ancestors. Canonicalize only the test temp
// root; do not relax traversal rules for live Messages or attachment paths.
pub(crate) fn fixture_temp_root() -> PathBuf {
    std::env::temp_dir()
        .canonicalize()
        .expect("canonical fixture temp root")
}

struct Fixture(PathBuf);
impl Fixture {
    fn new() -> Self {
        let n = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path =
            fixture_temp_root().join(format!("mairon-rust-relay-{}-{n}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
        Self(path)
    }
}
impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn wrong_bearer_and_unknown_path_never_consume_body() {
    let body = |_| panic!("unauthorized request tried to read a body");
    let routes = [
        (
            "POST",
            "/v1/chat",
            Some("Bearer wrong"),
            Rejection(401, "unauthorized"),
        ),
        (
            "POST",
            "/v1/chat?escape=true",
            None,
            Rejection(404, "not found"),
        ),
        ("GET", "/v1/chat", None, Rejection(404, "not found")),
        ("GET", "/v1/readiness", None, Rejection(401, "unauthorized")),
    ];
    for (method, path, auth, expected) in routes {
        assert_eq!(
            wire::decode(method, path, auth, TOKEN, body).err(),
            Some(expected)
        );
    }
}

#[test]
fn existing_operations_keep_distinct_wire_names() {
    let auth = format!("Bearer {TOKEN}");
    let readiness = wire::decode("GET", "/v1/readiness", Some(&auth), TOKEN, |_| {
        panic!("readiness is bodyless")
    })
    .unwrap();
    assert_eq!(readiness.operation, Operation::Readiness);
    for (name, want) in [
        ("ping", Operation::Ping),
        ("thread", Operation::Thread),
        ("lanes", Operation::Lanes),
        ("send", Operation::Send),
        ("status", Operation::Status),
        ("app_send", Operation::AppSend),
        ("app_history", Operation::AppHistory),
        ("app_remove", Operation::AppRemove),
        ("media", Operation::Media),
        ("reviews", Operation::Reviews),
        ("decide", Operation::Decide),
    ] {
        let body = json!({"op": name});
        let got = wire::decode("POST", "/v1/chat", Some(&auth), TOKEN, |_| {
            Some(serde_json::to_vec(&body).unwrap())
        })
        .unwrap();
        assert_eq!(got.operation, want);
        assert_eq!(got.payload, body);
    }
}

#[test]
fn owner_guard_preserves_pairing_and_ledger_and_recovers_after_exit() {
    let fixture = Fixture::new();
    let state = &fixture.0;
    let write = |name: &str, data: &str| {
        let path = state.join(name);
        fs::write(&path, data.as_bytes()).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    };
    write("bearer", TOKEN);
    write("peer", PEER);
    write("chat-ledger.json", "{\"pending\": true}\n");
    write("decision.lock", "old lock");
    {
        let first = Owner::acquire(state).unwrap();
        assert_eq!(first.token().unwrap(), TOKEN);
        assert_eq!(first.peer().unwrap().as_deref(), Some(PEER));
        assert_eq!(Owner::acquire(state).err(), Some(OwnerError::AlreadyOwned));
    }
    assert!(Owner::acquire(state).is_ok());
    fs::set_permissions(state.join("bearer"), fs::Permissions::from_mode(0o640)).unwrap();
    assert_eq!(
        Owner::acquire(state).unwrap().token().err(),
        Some(OwnerError::UnsafeState)
    );
    assert_eq!(
        fs::read_to_string(state.join("chat-ledger.json")).unwrap(),
        "{\"pending\": true}\n"
    );
    assert_eq!(
        fs::read_to_string(state.join("decision.lock")).unwrap(),
        "old lock"
    );
}

#[test]
fn messages_readiness_checks_only_a_unique_exact_private_destination() {
    let fixture = Fixture::new();
    let path = fixture.0.join("chat.db");
    assert_eq!(
        messages::readiness(&path, Some(PEER)),
        Readiness::MissingStore
    );
    assert_eq!(messages::readiness(&path, None), Readiness::Unconfigured);
    assert_eq!(
        messages::classify_open(ErrorKind::PermissionDenied).wire(),
        (503, "messages_access_denied")
    );
    assert_eq!(
        messages::classify_open(ErrorKind::Other),
        Readiness::StoreUnavailable
    );
    let db = Connection::open(&path).unwrap();
    db.execute_batch("CREATE TABLE chat(chat_identifier, service_name, style, guid)")
        .unwrap();
    db.execute(
        "INSERT INTO chat VALUES (?1, 'iMessage', 43, 'group')",
        params![PEER],
    )
    .unwrap();
    db.execute(
        "INSERT INTO chat VALUES (?1, 'SMS', 45, 'sms')",
        params![PEER],
    )
    .unwrap();
    assert_eq!(
        messages::readiness(&path, Some(PEER)),
        Readiness::DestinationUnavailable
    );
    db.execute(
        "INSERT INTO chat VALUES (?1, 'iMessage', 45, 'right')",
        params![PEER],
    )
    .unwrap();
    assert_eq!(messages::one_to_one(&path, PEER), Ok((3, "right".into())));
    assert_eq!(
        messages::readiness(&path, Some(PEER)).wire(),
        (200, "ready")
    );
    db.execute(
        "INSERT INTO chat VALUES (?1, 'iMessage', 45, 'ambiguous')",
        params![PEER],
    )
    .unwrap();
    assert_eq!(
        messages::readiness(&path, Some(PEER)),
        Readiness::DestinationUnavailable
    );
}

#[test]
fn discovery_returns_completed_local_lane_without_waiting_on_slow_remote_lane() {
    use super::lane_cache::LaneCache;
    let mut cache = LaneCache::new(5, 15, 30);
    let configured = [
        (String::from("instinct"), String::from("one")),
        (String::from("dot"), String::from("two")),
    ];
    let mut pending = cache.prepare(&configured, 0);
    assert_eq!(pending.len(), 2);
    let local = pending.remove(0);
    assert!(cache.finish(local, 1, true));
    assert_eq!(cache.peek("instinct", "one", 2), Some(&true));
    assert_eq!(cache.peek("dot", "two", 2), None);
    assert!(cache.prepare(&configured, 2).is_empty());
    let local_refresh = cache.prepare(&configured, 6).pop().unwrap();
    assert_eq!(cache.peek("instinct", "one", 6), Some(&true));
    assert!(cache.finish(local_refresh, 7, false));
    assert_eq!(cache.peek("instinct", "one", 7), Some(&false));
    assert_eq!(cache.peek("instinct", "one", 22), None);
    assert!(cache.finish(pending.remove(0), 24, true));
    assert_eq!(cache.peek("dot", "two", 24), Some(&true));
}

#[test]
fn cached_lane_never_survives_scope_change_or_accepts_obsolete_refresh() {
    use super::lane_cache::LaneCache;
    let mut cache = LaneCache::new(5, 15, 30);
    let first = [(String::from("instinct"), String::from("old"))];
    let changed = [(String::from("instinct"), String::from("new"))];
    let obsolete = cache.prepare(&first, 0).pop().unwrap();
    let current = cache.prepare(&changed, 1).pop().unwrap();
    assert!(!cache.finish(obsolete, 2, true));
    assert_eq!(cache.peek("instinct", "new", 2), None);
    assert!(cache.finish(current, 3, false));
    assert_eq!(cache.peek("instinct", "old", 3), None);
    assert_eq!(cache.peek("instinct", "new", 3), Some(&false));
    assert!(cache.prepare(&[], 4).is_empty());
    assert_eq!(cache.peek("instinct", "new", 4), None);
}

#[test]
fn relay_restart_reports_messages_state_separately_and_preserves_pairing() {
    use super::http::{BindError, FixtureHttp};
    use std::{
        io::{Read, Write},
        net::{TcpListener, TcpStream},
        time::Duration,
    };
    let fixture = Fixture::new();
    let root = &fixture.0;
    let path = root.join("chat.db");
    let ledger = "{\"instinct:old-turn\":{\"state\":\"pending\",\"timeline\":{\"dispatch\":42}}}\n";
    for (name, body) in [
        ("bearer", TOKEN),
        ("peer", PEER),
        ("chat-ledger.json", ledger),
    ] {
        fs::write(root.join(name), body).unwrap();
        fs::set_permissions(root.join(name), fs::Permissions::from_mode(0o600)).unwrap();
    }
    let incumbent = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0)).unwrap();
    assert_eq!(
        FixtureHttp::bind(root, incumbent.local_addr().unwrap().port()).err(),
        Some(BindError::Occupied)
    );
    drop(incumbent);
    let relay = FixtureHttp::bind(root, 0).unwrap();
    assert_eq!(
        FixtureHttp::bind(root, 0).err(),
        Some(BindError::Owner(OwnerError::AlreadyOwned))
    );
    let serve_once = |relay: &FixtureHttp, request: String, now: u64| {
        let addr = relay.server.server_addr().to_ip().unwrap();
        assert!(addr.ip().is_loopback());
        let mut client = TcpStream::connect(addr).unwrap();
        client
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        client.write_all(request.as_bytes()).unwrap();
        relay.reply(
            relay
                .server
                .recv_timeout(Duration::from_secs(2))
                .unwrap()
                .unwrap(),
            &path,
            now,
        );
        let mut wire = String::new();
        client.read_to_string(&mut wire).unwrap();
        let (head, body) = wire.split_once("\r\n\r\n").unwrap();
        assert!(head
            .to_ascii_lowercase()
            .contains("cache-control: no-store"));
        (
            head.split_whitespace()
                .nth(1)
                .unwrap()
                .parse::<u16>()
                .unwrap(),
            serde_json::from_str::<serde_json::Value>(body).unwrap(),
        )
    };
    let ready_get = || {
        format!("GET /v1/readiness HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {TOKEN}\r\nConnection: close\r\n\r\n")
    };
    assert_eq!(
        serve_once(&relay, ready_get(), 0),
        (
            503,
            json!({"listener":"ready", "messages":"messages_store_missing"})
        )
    );
    drop(relay);
    let db = Connection::open(&path).unwrap();
    db.execute_batch("CREATE TABLE chat (chat_identifier, service_name, style, guid)")
        .unwrap();
    db.execute(
        "INSERT INTO chat VALUES (?1, 'iMessage', 45, 'right')",
        params![PEER],
    )
    .unwrap();
    drop(db);
    let relay = FixtureHttp::bind(root, 0).unwrap();
    assert_eq!(
        serve_once(&relay, ready_get(), 0),
        (200, json!({"listener":"ready", "messages":"ready"}))
    );
    let body = r#"{"op":"ping","lane":"instinct"}"#;
    let post = format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {TOKEN}\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{body}",body.len());
    assert_eq!(serve_once(&relay, post, 0), (200, json!({"ok":true})));
    let lanes = |now| {
        let payload = r#"{"op":"lanes"}"#;
        let request = format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {TOKEN}\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{payload}",payload.len());
        let (status, body) = serve_once(&relay, request, now);
        assert_eq!(status, 200);
        assert_eq!(body["lanes"][0]["id"], "instinct");
        assert_eq!(body["lanes"][0]["threaded_replies"], true);
        assert_eq!(body["lanes"][0]["app_history"], true);
        let lane = &body["lanes"][0];
        // Native readiness alone does not attest a provider account or row associations.
        assert!(lane.get("transcript_scope").is_none());
        (
            lane["online"].as_bool().unwrap(),
            lane["presence_state"].as_str().unwrap().to_owned(),
        )
    };
    // A ready database does not get queried by the request path.
    assert_eq!(lanes(0), (false, "unverified".to_owned()));
    // Even when a configured background probe is blocked before its result,
    // the authenticated HTTP lane read delivers a cold snapshot immediately.
    std::thread::scope(|scope| {
        let (started_tx, started_rx) = std::sync::mpsc::channel();
        let (finish_tx, finish_rx) = std::sync::mpsc::channel();
        let refresh = scope.spawn(|| {
            relay.refresh_instinct_with(
                || 1,
                move || {
                    started_tx.send(()).unwrap();
                    finish_rx.recv_timeout(Duration::from_secs(2)).unwrap();
                    super::messages::Readiness::Ready
                },
            );
        });
        started_rx.recv_timeout(Duration::from_secs(2)).unwrap();
        let cold = lanes(1);
        finish_tx.send(()).unwrap();
        refresh.join().unwrap();
        assert_eq!(cold, (false, "unverified".to_owned()));
    });
    assert_eq!(lanes(2), (true, "online".to_owned()));
    fs::rename(&path, path.with_extension("fixture-hold")).unwrap();
    assert_eq!(lanes(3), (true, "online".to_owned()));
    assert_eq!(lanes(17), (false, "unverified".to_owned()));
    relay.refresh_instinct_presence(&path, || 18);
    assert_eq!(lanes(19), (false, "offline".to_owned()));
    fs::rename(path.with_extension("fixture-hold"), &path).unwrap();
    relay.refresh_instinct_presence(&path, || 24);
    assert_eq!(lanes(25), (true, "online".to_owned()));
    let unknown_status = r#"{"op":"status","id":"01234567-89ab-cdef-0123-456789abcdef"}"#;
    let status_post = format!("POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {TOKEN}\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{unknown_status}", unknown_status.len());
    assert_eq!(
        serve_once(&relay, status_post, 26),
        (404, json!({"error":"message not found"}))
    );
    assert_eq!(
        fs::read_to_string(root.join("chat-ledger.json")).unwrap(),
        ledger
    );
}

#[test]
fn reader_keeps_python_epoch_and_tokens_and_rejects_cross_lane_cursors() {
    use super::thread_codec::{attachment_token, epoch, Cursor, InvalidThread, ThreadQuery};
    assert_eq!(
        epoch(TOKEN.as_bytes(), 29, "test-chat-☃️\ndelegate"),
        "a5d13c95c0fcc1d8c18734e930ef6334ae626cf9fd4249a84008bd2844b1c0fe"
    );
    assert_eq!(
        attachment_token(TOKEN.as_bytes(), "reply-guid", 43),
        "38fedaba27cfb1b1415fcac3239e894b"
    );
    let cursor = "v3:8:00000000000000aa";
    assert_eq!(Cursor::from_wire(cursor).unwrap().wire(), cursor);
    for invalid in [
        "v2:8:00000000000000aa",
        "v3:-1:00000000000000aa",
        "v3:8:00000000000000AA",
        "v3:8:00000000000000aa:extra",
        "v3:9999999999999999:00000000000000aa",
    ] {
        assert_eq!(Cursor::from_wire(invalid), Err(InvalidThread));
    }
    let valid =
        ThreadQuery::parse(&json!({"op":"thread","after":cursor,"wait_ms":10000,"limit":200}))
            .unwrap();
    assert!(valid.before.is_none());
    assert_eq!(valid.after.unwrap().row_id, 8);
    assert_eq!((valid.wait_ms, valid.limit), (10000, 200));
    assert!(!valid.scope_receipts);
    for contract in [json!(null), json!("unknown"), json!("🟢".repeat(64))] {
        assert!(!ThreadQuery::parse(&json!({"op":"thread","transcript_contract":contract})).unwrap().scope_receipts);
    }
    assert!(ThreadQuery::parse(&json!({"op":"thread","transcript_contract":"scope-receipts-v1"})).unwrap().scope_receipts);
    for invalid in [
        json!({"op":"thread","transcript_contract":true}),
        json!({"op":"thread","transcript_contract":[]}),
        json!({"op":"thread","transcript_contract":"🟢".repeat(65)}),
        json!({"op":"thread","lane":"dot"}),
        json!({"op":"thread","wait_ms":1}),
        json!({"op":"thread","limit":true}),
        json!({"op":"thread","before":cursor,"after":cursor}),
        json!({"op":"thread","after":cursor,"wait_ms":10001}),
        json!({"op":"thread","peer":"unscoped"}),
    ] {
        assert_eq!(ThreadQuery::parse(&invalid), Err(InvalidThread));
    }
}

#[test]
fn text_thread_matches_scope_epoch_and_cursor_contract() {
    use super::{
        history::{plain_fixture_page, HistoryError},
        thread_codec::{epoch, ThreadQuery},
    };
    let fixture = Fixture::new();
    let path = fixture.0.join("chat.db");
    let db = Connection::open(&path).unwrap();
    db.execute_batch("CREATE TABLE chat(chat_identifier, service_name, style, guid);
        CREATE TABLE handle(id);
        CREATE TABLE chat_message_join(chat_id, message_id);
        CREATE TABLE message(guid,date,is_from_me,text,attributedBody,handle_id,cache_has_attachments,
           thread_originator_guid,date_edited,date_retracted,associated_message_type);").unwrap();
    db.execute(
        "INSERT INTO chat VALUES (?1, 'iMessage', 45, 'right')",
        [PEER],
    )
    .unwrap();
    db.execute(
        "INSERT INTO chat VALUES ('other', 'iMessage', 45, 'wrong')",
        [],
    )
    .unwrap();
    db.execute("INSERT INTO handle VALUES (?1)", [PEER])
        .unwrap();
    for (id, chat, guid, message) in [
        (1, 1, "a", "first"),
        (2, 2, "z", "do not expose"),
        (3, 1, "b", "second"),
    ] {
        db.execute(
            "INSERT INTO message VALUES (?1, ?2, 0, ?3, NULL, 1, 0, NULL, 0, 0, 0)",
            params![guid, id, message],
        )
        .unwrap();
        db.execute(
            "INSERT INTO chat_message_join VALUES (?1, ?2)",
            params![chat, id],
        )
        .unwrap();
    }
    let read = |value| {
        plain_fixture_page(
            &path,
            PEER,
            TOKEN.as_bytes(),
            &ThreadQuery::parse(&value).unwrap(),
        )
    };
    let latest = read(json!({"op":"thread","limit":1})).unwrap();
    assert_eq!(latest["items"][0]["guid"], "b");
    assert_eq!(latest["epoch"], epoch(TOKEN.as_bytes(), 1, "right"));
    assert_eq!(latest["next_after"], "v3:3:e3b0c44298fc1c14");
    assert_eq!(latest["prev_before"], "v3:3:e3b0c44298fc1c14");
    assert_eq!(latest["has_earlier"], true);
    let older = read(json!({"op":"thread","before":"v3:3:e3b0c44298fc1c14","limit":1})).unwrap();
    assert_eq!(older["items"][0]["guid"], "a");
    assert_eq!(older["next_after"], serde_json::Value::Null);
    let next = read(json!({"op":"thread","after":"v3:1:e3b0c44298fc1c14","limit":1})).unwrap();
    assert_eq!(next["items"][0]["guid"], "b");
    assert_eq!(next["has_more"], false);
    assert_eq!(
        read(json!({"op":"thread","after":"v3:4:e3b0c44298fc1c14"})).unwrap()["reset"],
        true
    );
    db.execute(
        "UPDATE message SET cache_has_attachments = 1 WHERE guid='b'",
        [],
    )
    .unwrap();
    assert_eq!(
        read(json!({"op":"thread"})),
        Err(HistoryError::UnportedFixture)
    );
}

#[test]
fn one_reservation_survives_a_crash_without_redispatch_or_old_ledger_rewrite() {
    use super::ledger::{Error, Ledger, Reservation};
    const ID: &str = "f0a1640d-9c12-41ba-884c-2b3d591b0241";
    let fixture = Fixture::new();
    let path = fixture.0.join("chat-ledger.json");
    let old = json!({"instinct:older-turn":{"state":"pending","timeline":{"dispatch":17},"unknown":true}});
    fs::write(&path, old.to_string()).unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    let revision = "a".repeat(64);
    {
        let _first = Owner::acquire(&fixture.0).unwrap();
        let ledger = Ledger::new(&fixture.0);
        assert!(matches!(
            ledger.reserve_plain(ID, "message", &revision, 123.),
            Ok(Reservation::Reserved(_))
        ));
        // No acceptance: this represents a crash after reserve, before durable receipt.
    }
    let _after_restart = Owner::acquire(&fixture.0).unwrap();
    let ledger = Ledger::new(&fixture.0);
    let Ok(Reservation::Existing(held)) = ledger.reserve_plain(ID, "message", &revision, 0.) else {
        panic!("the original idempotency key must not redispatch");
    };
    assert_eq!(held["state"], "uncertain");
    assert_eq!(held["timeline"]["dispatch"], 123.);
    assert_eq!(
        ledger.reserve_plain(ID, "changed", &revision, 124.),
        Err(Error::Conflict)
    );
    assert_eq!(
        ledger.reserve_plain(ID, "message", &"b".repeat(64), 124.),
        Err(Error::Conflict)
    );
    let saved: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
    assert_eq!(saved["instinct:older-turn"], old["instinct:older-turn"]);
    let other = "abcd0000-0000-0000-0000-000000000001";
    let Ok(Reservation::Reserved(dispatch)) =
        ledger.reserve_plain(other, "second", &revision, 134.)
    else {
        panic!("new turn was not reserved");
    };
    ledger.mark_accepted(dispatch, 135.).unwrap();
    let Ok(Reservation::Existing(accepted)) =
        ledger.reserve_plain(other, "second", &revision, 155.)
    else {
        panic!("a completed local acceptance must never redispatch either");
    };
    assert_eq!(accepted["state"], "pending");
    assert_eq!(
        accepted["timeline"],
        json!({"dispatch":134., "accepted":135.})
    );
}

#[test]
fn existing_messages_cli_contract_keeps_payload_one_argument_and_filters_replies() {
    use super::imsg_contract::{self, TaggedReply};
    let content = "Literal text with $ and quotes ' and a\nnew line";
    let argv = imsg_contract::send_argv(12, content, Some(std::path::Path::new("/fixture/a file")))
        .unwrap();
    assert_eq!(
        argv,
        [
            "send",
            "--chat-id",
            "12",
            "--service",
            "imessage",
            "--text",
            content,
            "--file",
            "/fixture/a file",
            "--json"
        ]
    );
    assert!(imsg_contract::history_argv(0).is_err());
    assert_eq!(
        imsg_contract::history_argv(12).unwrap(),
        [
            "history",
            "--chat-id",
            "12",
            "--limit",
            "100",
            "--attachments",
            "--json"
        ]
    );
    let id = "f0a1640d-9c12-41ba-884c-2b3d591b0241";
    let rows = [
        json!({"is_from_me":false,"sender":"unrelated","text":format!("MAIRON {id} | wrong peer")}),
        json!({"is_from_me":true,"sender":PEER,"text":format!("MAIRON {id} | mine")}),
        json!({"is_from_me":false,"sender":PEER,"text":"MAIRON a1b2c3d4-0000-0000-0000-000000000001 | different turn"}),
        json!({"is_from_me":false,"sender":PEER,"text":format!("MAIRON {id} | correct"),"attachments":[
             {"id":"image","path":"/fixture/image"},{"id":"no path"}]}),
    ];
    let output = rows
        .iter()
        .map(serde_json::Value::to_string)
        .collect::<Vec<_>>()
        .join("\n");
    assert_eq!(
        imsg_contract::tagged_reply(output.as_bytes(), PEER, id).unwrap(),
        Some(TaggedReply {
            text: "correct".into(),
            attachment_ids: vec!["image".into()],
            saw_attachments: true
        })
    );
}

#[test]
fn app_history_only_projects_current_accepted_scope_with_python_snapshot() {
    use super::app_history::{self, Error};
    let revision = app_history::instinct_revision(TOKEN.as_bytes(), PEER);
    assert_eq!(
        revision,
        "61ccac65f4eed876649840cd597f774028525e9d6c960f5185137c9f94c858bc"
    );
    let ledger = json!({"instinct:keep":{"id":"keep","lane":"instinct","reply_revision":revision,
          "app_history":true,"state":"pending","text":"☃️ question","timeline":{"accepted":1800000000.125}},
          "instinct:uncertain":{"id":"uncertain","lane":"instinct","reply_revision":revision,
          "app_history":true,"state":"uncertain","text":"not accepted","timeline":{"dispatch":1800000000.0}},
          "instinct:wrong":{"id":"wrong","lane":"instinct","reply_revision":"previous",
          "app_history":true,"state":"pending","text":"private other scope","timeline":{"accepted":1799999999}}});
    let map = ledger.as_object().unwrap();
    let res = app_history::read(
        map,
        &json!({"op":"app_history","lane":"instinct","revision":revision}),
        &revision,
        TOKEN.as_bytes(),
    )
    .unwrap();
    assert_eq!(
        res["snapshot"],
        "c1698bab6b75d62226b855b580dc37373e8cf51e25db17b637c6bd3178b3b130"
    );
    assert_eq!(res["entries"].as_array().unwrap().len(), 1);
    assert_eq!(res["entries"][0]["id"], "keep");
    assert_eq!(
        app_history::read(
            map,
            &json!({"op":"app_history","lane":"instinct","revision":"bad"}),
            &revision,
            TOKEN.as_bytes()
        ),
        Err(Error(409, "Destination changed"))
    );
    assert_eq!(
        app_history::read(
            map,
            &json!({"op":"app_history","lane":"instinct"}),
            &revision,
            TOKEN.as_bytes()
        ),
        Err(Error(400, "invalid request"))
    );
}

#[test]
fn timed_out_lane_probe_can_be_reissued_without_accepting_late_result() {
    use super::lane_cache::LaneCache;
    let lanes = [(String::from("instinct"), String::from("revision"))];
    let mut cache = LaneCache::new(5, 15, 20);
    let expired = cache.prepare(&lanes, 0).pop().unwrap();
    assert!(cache.prepare(&lanes, 19).is_empty());
    let current = cache.prepare(&lanes, 20).pop().unwrap();
    assert!(!cache.finish(expired, 21, true));
    assert_eq!(cache.peek("instinct", "revision", 21), None);
    assert!(cache.finish(current, 22, false));
    assert_eq!(cache.peek("instinct", "revision", 22), Some(&false));
}

#[test]
fn saved_history_cursor_rejects_tampering_and_a_changed_snapshot() {
    use super::app_history::{self, Error};
    let revision = app_history::instinct_revision(TOKEN.as_bytes(), PEER);
    let mut ledger = serde_json::Map::new();
    let text = "🧪".repeat(11000); // ASCII-escaped wire form is deliberately large.
    for index in 0..16 {
        let id = format!("test-{index:02}");
        ledger.insert(format!("instinct:{id}"), json!({
            "id":id, "lane":"instinct", "reply_revision":revision, "app_history":true,
            "state":"replied", "text":text, "reply":"readback", "timeline":{"accepted":1800000000 + index}
        }));
    }
    let read = |rows, cursor: Option<&str>| {
        let mut body = json!({"op":"app_history","lane":"instinct","revision":revision});
        if let Some(cursor) = cursor {
            body["cursor"] = json!(cursor);
        }
        app_history::read(rows, &body, &revision, TOKEN.as_bytes())
    };
    let first = read(&ledger, None).unwrap();
    let cursor = first["next"].as_str().unwrap();
    let second = read(&ledger, Some(cursor)).unwrap();
    assert_eq!(second["snapshot"], first["snapshot"]);
    assert_ne!(first["entries"][0]["id"], second["entries"][0]["id"]);
    assert_eq!(
        first["entries"].as_array().unwrap().len() + second["entries"].as_array().unwrap().len(),
        16
    );
    let mut tampered = cursor.to_owned();
    let last = tampered.pop().unwrap();
    tampered.push(if last == 'a' { 'b' } else { 'a' });
    assert_eq!(
        read(&ledger, Some(&tampered)),
        Err(Error(409, "Saved history changed"))
    );
    let mut changed = ledger.clone();
    changed.get_mut("instinct:test-00").unwrap()["reply"] = json!("changed after paging");
    assert_eq!(
        read(&changed, Some(cursor)),
        Err(Error(409, "Saved history changed"))
    );
}

#[test]
fn cached_turn_status_never_promotes_uncertainty_or_leaks_provider_identity() {
    use super::{
        app_history,
        status::{self, Error},
    };
    let id = "01234567-89ab-cdef-0123-456789abcdef";
    let revision = app_history::instinct_revision(TOKEN.as_bytes(), PEER);
    let mut turn = json!({"id":id,"lane":"instinct","state":"uncertain","text":"fixture draft",
        "reply":null,"media":[],"lane_config":{"kind":"imessage","endpoint":null},
        "reply_revision":revision,"timeline":{"dispatch":42},"message_guid":"private-guid",
        "message_id":"not-an-authoritative-association"});
    let key = format!("instinct:{id}");
    let request = json!({"op":"status","lane":"instinct","id":id,"wait_ms":10000});
    let observe = |turn: &serde_json::Value, request: &serde_json::Value| {
        status::cached(
            &serde_json::Map::from_iter([(key.clone(), turn.clone())]),
            request,
            &revision,
        )
    };
    assert_eq!(
        observe(&turn, &request).unwrap(),
        json!({"id":id,"lane":"instinct","state":"uncertain",
        "text":"fixture draft","reply":null,"media":[],"sent_at":42})
    );
    turn["state"] = json!("pending");
    turn["app_history"] = json!(true);
    turn["timeline"]["accepted"] = json!(43);
    assert_eq!(
        observe(&turn, &request),
        Err(Error(409, "Destination changed"))
    );
    let mut matching = request.clone();
    matching["revision"] = json!(revision);
    assert_eq!(
        observe(&turn, &matching).unwrap(),
        json!({"id":id,"lane":"instinct","state":"pending",
        "revision":revision,"message_id":id,"sent_at":43})
    );
    turn["state"] = json!("removed");
    assert_eq!(
        observe(&turn, &matching).unwrap(),
        json!({"id":id,"lane":"instinct","state":"removed",
        "revision":revision})
    );
    matching["wait_ms"] = json!(10001);
    assert_eq!(
        observe(&turn, &matching),
        Err(Error(400, "invalid request"))
    );
}

#[test]
fn process_adapter_preserves_literal_argv_and_bounds_a_stalled_or_flooding_child() {
    use super::imsg_process::{self, Error, Rejection};
    use std::{
        ffi::OsString,
        path::Path,
        time::{Duration, Instant},
    };
    let sh = Path::new("/bin/sh");
    let string = "literal $dollar $(is-not-run) and spaces\nsecond line";
    let timeout = Duration::from_secs(2);
    let args = |values: &[&str]| values.iter().map(OsString::from).collect::<Vec<_>>();
    assert_eq!(
        imsg_process::run(
            sh,
            &args(&[
                "-c",
                "printf '%s' \"$1\"; printf 'omitted' >&2",
                "fixture",
                string
            ]),
            timeout,
            80
        ),
        Ok(string.as_bytes().to_vec())
    );
    assert_eq!(
        imsg_process::run(
            sh,
            &args(&["-c", "printf 'omitted exact failure' >&2; exit 7"]),
            timeout,
            80
        ),
        Err(Error::Failed {
            code: Some(7),
            signal: None,
            kind: Rejection::Other
        })
    );
    assert_eq!(
        imsg_process::run(sh, &args(&["-c", "printf 'too large'"]), timeout, 3),
        Err(Error::OutputLimit)
    );
    let start = Instant::now();
    assert_eq!(
        imsg_process::run(
            sh,
            &args(&["-c", "exec /bin/sleep 10"]),
            Duration::from_millis(60),
            80
        ),
        Err(Error::Deadline)
    );
    assert!(start.elapsed() < Duration::from_secs(2));
    assert_eq!(
        imsg_process::run(Path::new("imsg"), &[], timeout, 80),
        Err(Error::InvalidProgram)
    );
}

#[test]
fn dispatched_adapter_result_survives_restart_without_redispatch_or_private_output() {
    use super::{app_history, imsg_process, ledger::Ledger, send_receipt, status};
    use std::{ffi::OsString, path::Path, time::Duration};
    let fixture = Fixture::new();
    let revision = app_history::instinct_revision(TOKEN.as_bytes(), PEER);
    let cases = [
        (
            "printf 'invalidChatTarget(private@example.invalid)'; exit 7",
            "failed",
            "chat_target",
            Some(7),
        ),
        (
            "printf 'appleScriptFailure(private@example.invalid)' >&2; exit 1",
            "uncertain",
            "apple_script",
            Some(1),
        ),
        (
            "printf 'private@example.invalid'",
            "uncertain",
            "receipt_missing",
            Some(0),
        ),
        ("exec /bin/sleep 10", "uncertain", "adapter_timeout", None),
        ("printf '{\"status\":\"sent\"}'", "pending", "", None),
    ];
    for (index, (script, state, kind, code)) in cases.into_iter().enumerate() {
        let id = format!("01234567-89ab-cdef-0123-{index:012x}");
        let body = json!({"op":"status","lane":"instinct","id":id,"revision":revision});
        {
            let _owner = Owner::acquire(&fixture.0).unwrap();
            let ledger = Ledger::new(&fixture.0);
            send_receipt::dispatch_plain(
                &ledger,
                &id,
                "fixture",
                &revision,
                || 42.,
                || {
                    imsg_process::run(
                        Path::new("/bin/sh"),
                        &[OsString::from("-c"), OsString::from(script)],
                        if kind == "adapter_timeout" {
                            Duration::from_millis(120)
                        } else {
                            Duration::from_secs(3)
                        },
                        1024,
                    )
                },
            )
            .unwrap();
        }
        let _owner = Owner::acquire(&fixture.0).unwrap();
        let ledger = Ledger::new(&fixture.0);
        send_receipt::dispatch_plain(
            &ledger,
            &id,
            "fixture",
            &revision,
            || 44.,
            || panic!("no redispatch"),
        )
        .unwrap();
        let snapshot = ledger.snapshot().unwrap();
        let saved = &snapshot[&format!("instinct:{id}")];
        let receipt = status::cached(&snapshot, &body, &revision).unwrap();
        assert_eq!(receipt["state"], state);
        assert!(!saved.to_string().contains("private@example.invalid"));
        assert!(!receipt.to_string().contains("private@example.invalid"));
        if state == "pending" {
            assert_eq!(receipt["message_id"], id);
            assert!(receipt.get("delivery_failure").is_none());
        } else {
            assert!(receipt.get("message_id").is_none());
            assert_eq!(receipt["delivery_failure"]["kind"], kind);
            assert_eq!(receipt["delivery_failure"]["exit"], json!(code));
            assert!(receipt["delivery_failure"]["message"].is_string());
            assert_eq!(saved["timeline"].get("failed").is_some(), state == "failed");
        }
    }
}

#[test]
fn executable_readiness_reuses_pairing_without_owning_or_rewriting_state() {
    use super::verification::profile_readiness;
    let fixture = Fixture::new();
    let state = &fixture.0;
    let db_path = state.join("chat.db");
    assert_eq!(
        profile_readiness(state, &db_path),
        (
            503,
            json!({"listener":"not_started","messages":"existing_pairing_unavailable"})
        )
    );
    for (name, contents) in [
        ("bearer", TOKEN),
        ("peer", PEER),
        ("chat-ledger.json", "{}"),
        ("decision.lock", "old decision lock"),
    ] {
        let path = state.join(name);
        fs::write(&path, contents).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let db = Connection::open(&db_path).unwrap();
    db.execute_batch("CREATE TABLE chat(chat_identifier, service_name, style, guid)")
        .unwrap();
    db.execute(
        "INSERT INTO chat VALUES (?1, 'iMessage', 45, 'synthetic-guid')",
        params![PEER],
    )
    .unwrap();
    drop(db);
    let required = json!({"listener":"not_started","messages":"ready"});
    assert_eq!(profile_readiness(state, &db_path), (200, required.clone()));
    assert!(!state.join(".relay-owner.lock").exists());
    let current = Owner::acquire(state).unwrap();
    assert_eq!(profile_readiness(state, &db_path), (200, required));
    assert_eq!(Owner::acquire(state).err(), Some(OwnerError::AlreadyOwned));
    assert_eq!(current.token().unwrap(), TOKEN);
    assert_eq!(
        fs::read_to_string(state.join("chat-ledger.json")).unwrap(),
        "{}"
    );
    assert_eq!(
        fs::read_to_string(state.join("decision.lock")).unwrap(),
        "old decision lock"
    );
}

#[test]
fn authenticated_http_replays_failed_app_send_and_scoped_status_without_resending() {
    use super::{app_history, http::FixtureHttp, imsg_process};
    use std::{
        cell::Cell,
        io::{Read, Write},
        net::TcpStream,
        time::Duration,
    };
    let fixture = Fixture::new();
    let state = &fixture.0;
    for (name, contents) in [("bearer", TOKEN), ("peer", PEER)] {
        let path = state.join(name);
        fs::write(&path, contents).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    }
    let db_path = state.join("chat.db");
    let db = Connection::open(&db_path).unwrap();
    db.execute_batch("CREATE TABLE chat(chat_identifier, service_name, style, guid)")
        .unwrap();
    db.execute(
        "INSERT INTO chat VALUES (?1, 'iMessage', 45, 'synthetic-guid')",
        params![PEER],
    )
    .unwrap();
    drop(db);
    let id = "01234567-89ab-cdef-0123-0123456789ab";
    let revision = app_history::instinct_revision(TOKEN.as_bytes(), PEER);
    let payload = json!({"id":id,"op":"app_send","lane":"instinct","revision":revision,"text":"synthetic draft"});
    let calls = Cell::new(0);
    let adapter = |chat: i64, text: &str| {
        assert_eq!((chat, text), (1, "synthetic draft"));
        calls.set(calls.get() + 1);
        Err(imsg_process::Error::Failed {
            code: Some(7),
            signal: None,
            kind: imsg_process::Rejection::ChatTarget,
        })
    };
    let post = |relay: &FixtureHttp, token: &str, payload: &serde_json::Value| {
        let mut stream = TcpStream::connect(relay.server.server_addr().to_ip().unwrap()).unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(3)))
            .unwrap();
        let body = payload.to_string();
        write!(stream,"POST /v1/chat HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {token}\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{body}",body.len()).unwrap();
        relay.reply_with_adapter(
            relay
                .server
                .recv_timeout(Duration::from_secs(3))
                .unwrap()
                .unwrap(),
            &db_path,
            42,
            Some(&adapter),
        );
        let mut wire = String::new();
        stream.read_to_string(&mut wire).unwrap();
        let (head, body) = wire.split_once("\r\n\r\n").unwrap();
        (
            head.split_whitespace()
                .nth(1)
                .unwrap()
                .parse::<u16>()
                .unwrap(),
            serde_json::from_str::<serde_json::Value>(body).unwrap(),
        )
    };
    let first = FixtureHttp::bind(state, 0).unwrap();
    assert_eq!(post(&first, "wrong", &payload).0, 401);
    let wrong = json!({"id":id,"op":"app_send","lane":"instinct","revision":"wrong","text":"synthetic draft"});
    assert_eq!(post(&first, TOKEN, &wrong).0, 409);
    let mut unsupported = payload.clone();
    unsupported["attachment"] = json!({});
    assert_eq!(post(&first, TOKEN, &unsupported).0, 422);
    assert_eq!(calls.get(), 0);
    let (status, receipt) = post(&first, TOKEN, &payload);
    assert_eq!(status, 200);
    assert_eq!(receipt["id"], id);
    assert_eq!(receipt["state"], "failed");
    assert_eq!(receipt["revision"], revision);
    assert!(receipt.get("text").is_none());
    assert_eq!(receipt["delivery_failure"]["kind"], "chat_target");
    assert_eq!(receipt["delivery_failure"]["exit"], 7);
    assert_eq!(calls.get(), 1);
    drop(first);
    let next = FixtureHttp::bind(state, 0).unwrap();
    assert_eq!(post(&next, TOKEN, &payload), (200, receipt.clone()));
    let status_query = json!({"id":id,"op":"status","lane":"instinct","revision":revision});
    assert_eq!(post(&next, TOKEN, &status_query), (200, receipt));
    let mut legacy = payload.clone();
    legacy["op"] = json!("send");
    assert_eq!(post(&next, TOKEN, &legacy).0, 409);
    assert_eq!(calls.get(), 1);
}

#[test]
fn saved_removal_retains_parent_stamp_and_idempotency_without_deleting_messages() {
    use super::{
        app_history::{self, Error},
        ledger::Ledger,
        status,
    };
    let fixture = Fixture::new();
    let state = &fixture.0;
    let rev = "a".repeat(64);
    let id = "a0000000-0000-4000-8000-000000000001";
    let pending = "a0000000-0000-4000-8000-000000000002";
    let key = |id| format!("instinct:{id}");
    let parent = json!({"lane":"instinct","kind":"reply_id","id":"a0000000-0000-4000-8000-000000000003:reply"});
    let accepted = json!({"id":id,"lane":"instinct","state":"replied","reply_revision":rev,
        "app_history":true,"timeline":{"dispatch":41,"accepted":42},"text":"discard synthetic draft",
        "reply":"discard synthetic reply","reply_to":parent});
    let uncertain = json!({"id":pending,"lane":"instinct","state":"uncertain","reply_revision":rev,
        "app_history":true,"timeline":{"dispatch":43},"text":"preserve this uncertain turn"});
    let rows = serde_json::Map::from_iter([(key(id), accepted), (key(pending), uncertain.clone())]);
    let path = state.join("chat-ledger.json");
    fs::write(&path, serde_json::to_vec(&rows).unwrap()).unwrap();
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
    let marker = state.join("chat.db");
    fs::write(
        &marker,
        b"real Messages table stands in for untouched store",
    )
    .unwrap();
    let _guard = Owner::acquire(state).unwrap();
    let ledger = Ledger::new(state);
    let request = |id, revision: &str| json!({"op":"app_remove","lane":"instinct","id":id,"revision":revision});
    assert_eq!(
        app_history::remove(&ledger, &request(id, &"b".repeat(64)), &rev),
        Err(Error(409, "Destination changed"))
    );
    assert_eq!(
        app_history::remove(&ledger, &request(pending, &rev), &rev),
        Err(Error(404, "Saved message not found"))
    );
    let receipt = json!({"revision":rev,"id":id,"state":"removed"});
    assert_eq!(
        app_history::remove(&ledger, &request(id, &rev), &rev).unwrap(),
        receipt
    );
    assert_eq!(
        app_history::remove(&ledger, &request(id, &rev), &rev).unwrap(),
        receipt
    );
    let later = ledger.snapshot().unwrap();
    let status = status::cached(
        &later,
        &json!({"op":"status","lane":"instinct","id":id,"revision":rev}),
        &rev,
    )
    .unwrap();
    assert_eq!(status["state"], "removed");
    assert_eq!(
        later[&key(id)],
        json!({"id":id,"lane":"instinct","state":"removed","reply_revision":rev,
        "app_history":true,"timeline":{"accepted":42},"reply_to":parent})
    );
    assert_eq!(later[&key(pending)], uncertain);
    assert_eq!(
        fs::read(marker).unwrap(),
        b"real Messages table stands in for untouched store"
    );
}

#[test]
fn pending_scoped_reply_survives_restart_and_resolves_only_from_exact_peer() {
    use super::{
        app_history,
        ledger::Ledger,
        reconciliation::{self, Error},
        status,
    };
    let fixture = Fixture::new();
    let state = &fixture.0;
    let revision = app_history::instinct_revision(TOKEN.as_bytes(), PEER);
    let id = "01234567-89ab-cdef-0123-abcdeffedcba";
    {
        let _current = Owner::acquire(state).unwrap();
        let ledger = Ledger::new(state);
        ledger
            .reserve(id, "synthetic outgoing", &revision, 42., true)
            .unwrap();
    }
    let _next = Owner::acquire(state).unwrap();
    let ledger = Ledger::new(state);
    let reply = |sender: &str, attachments: serde_json::Value| {
        json!({"is_from_me":false,"sender":sender,
        "text":format!("MAIRON {id} | verified answer\n\nTrack: bd-fixture"),"attachments":attachments}).to_string()
    };
    let replay = |sender, attachments, scope: &str| {
        reconciliation::replay_plain_reply(
            &ledger,
            reply(sender, attachments).as_bytes(),
            PEER,
            id,
            scope,
            43.,
        )
    };
    assert!(!replay("wrong-peer", json!([]), &revision).unwrap());
    assert!(!replay(PEER, json!([]), &"b".repeat(64)).unwrap());
    assert_eq!(
        replay(PEER, json!([{"guid":"missing-path"}]), &revision),
        Err(Error::UnportedAttachment)
    );
    assert!(replay(PEER, json!([]), &revision).unwrap());
    assert!(!replay(PEER, json!([]), &revision).unwrap());
    let rows = ledger.snapshot().unwrap();
    assert_eq!(
        rows[&format!("instinct:{id}")]["timeline"],
        json!({"dispatch":42.,"accepted":43.,"replied":43.})
    );
    assert_eq!(rows[&format!("instinct:{id}")]["track"], "bd-fixture");
    let view = app_history::read(
        &rows,
        &json!({"op":"app_history","lane":"instinct","revision":revision}),
        &revision,
        TOKEN.as_bytes(),
    )
    .unwrap();
    assert_eq!(view["entries"][0]["answer"], "verified answer");
    let receipt = status::cached(
        &rows,
        &json!({"op":"status","lane":"instinct","revision":revision,"id":id}),
        &revision,
    )
    .unwrap();
    assert_eq!(receipt["state"], "replied");
    assert_eq!(receipt["reply_id"], format!("{id}:reply"));
}

#[test]
fn deployed_destination_registry_matches_python_revision_and_keeps_routing_private() {
    use super::{
        destinations::{Destination, Error},
        lifecycle::Profile,
    };
    use std::os::unix::fs::symlink;
    let fixture = Fixture::new();
    let state = &fixture.0;
    let config = state.join("destinations.json");
    let write = |path: &std::path::Path, bytes: &str| {
        fs::write(path, bytes).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
    };
    let profile = Profile::open(state).unwrap();
    assert!(Destination::read(&profile).unwrap().is_empty());
    write(
        &config,
        r#"{"instinct":{"name":"not replaceable"},"z-dot":{"name":" Work Dot ","kind":"dot","account":"test-dot"},"a-https":{"name":"Mac helper","kind":"https","endpoint":"https://fixture.invalid:10000/","credential":"fixture-token","account_email":"test@example.invalid"}}"#,
    );
    let rows = Destination::read(&profile).unwrap();
    assert_eq!(rows.len(), 2);
    let dot = rows[0].unverified(TOKEN.as_bytes());
    let https = rows[1].unverified(TOKEN.as_bytes());
    assert_eq!(dot["id"], "z-dot");
    assert_eq!(https["id"], "a-https");
    assert_eq!(
        dot["revision"],
        "475ec401cca8d3cad7d1da4a306d10e464db3fb245c1bf3cda0062d76eae7484"
    );
    assert_eq!(
        https["revision"],
        "e0c899a9f5b8fbdc66aaaf5fa3aaa6daf12252f171fae274adbbea8226cd2904"
    );
    assert_eq!(https["presence_state"], "unverified");
    assert_eq!(https["online"], false);
    assert!(
        !dot.to_string().contains("test-dot")
            && !https.to_string().contains("fixture-token")
            && !https.to_string().contains("fixture.invalid")
    );
    assert_eq!(rows[0].https_pair(&profile), Err(Error::NoCredential));
    let token = state.join("fixture-token");
    let elsewhere = state.join("actual-token");
    write(&elsewhere, "fixture-credential-12345\n");
    symlink(&elsewhere, &token).unwrap();
    assert_eq!(rows[1].https_pair(&profile), Err(Error::NoCredential));
    fs::remove_file(&token).unwrap();
    write(&token, "fixture-credential-12345\n");
    assert_eq!(
        rows[1].https_pair(&profile).unwrap(),
        (
            "https://fixture.invalid:10000",
            "fixture-credential-12345".into()
        )
    );
    for endpoint in [
        "http://fixture.invalid",
        "https://@fixture.invalid",
        "https://fixture.invalid/relay",
        "https://fixture.invalid/?token=secret",
        "https://fixture.invalid/#other",
        "https://fixture.invalid/a/..",
        "https://fixture.invalid\\other.invalid",
    ] {
        write(&config,&json!({"https":{"name":"Fixture","kind":"https","endpoint":endpoint,"credential":"fixture-token"}}).to_string());
        assert_eq!(
            Destination::read(&profile).err(),
            Some(Error::InvalidOrigin)
        );
    }
    write(
        &config,
        r#"{"same":{"kind":"dot","account":"one","name":"First"},"same":{"kind":"dot","account":"two","name":"Second"}}"#,
    );
    assert_eq!(
        Destination::read(&profile).err(),
        Some(Error::InvalidRegistry)
    );
    write(
        &config,
        r#"{"https":{"name":"Fixture","kind":"https","endpoint":"https://fixture.invalid","credential":".."}}"#,
    );
    assert_eq!(
        Destination::read(&profile).err(),
        Some(Error::InvalidRegistry)
    );
}
