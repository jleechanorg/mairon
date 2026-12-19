use serde_json::{json, Value};
use sha2::{Digest, Sha256};

const MAX_ATTACHMENT_BYTES: usize = 32 * 1024 * 1024;
pub(crate) const MAX_BODY: usize = 4 * ((MAX_ATTACHMENT_BYTES + 2) / 3) + 65536;

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Operation {
    Readiness,
    Ping,
    Thread,
    Lanes,
    Send,
    Status,
    AppSend,
    AppHistory,
    AppRemove,
    Media,
    Reviews,
    Decide,
}

pub(crate) struct Request {
    pub operation: Operation,
    pub payload: Value,
}

#[derive(Debug, Eq, PartialEq)]
pub(crate) struct Rejection(pub u16, pub &'static str);

/// Do not run a Messages query or read request bytes before authorization.
pub(crate) fn decode(
    method: &str,
    path: &str,
    bearer: Option<&str>,
    expected: &str,
    read_body: impl FnOnce(usize) -> Option<Vec<u8>>,
) -> Result<Request, Rejection> {
    let readiness = authorize(method, path, bearer, expected)?;
    if readiness {
        return Ok(Request {
            operation: Operation::Readiness,
            payload: json!({}),
        });
    }
    let bytes = read_body(MAX_BODY + 1)
        .filter(|b| b.len() <= MAX_BODY)
        .ok_or(Rejection(400, "invalid request"))?;
    let payload: Value =
        serde_json::from_slice(&bytes).map_err(|_| Rejection(400, "invalid request"))?;
    let operation = match payload.get("op").and_then(Value::as_str) {
        Some("ping") => Operation::Ping,
        Some("thread") => Operation::Thread,
        Some("lanes") => Operation::Lanes,
        Some("send") => Operation::Send,
        Some("status") => Operation::Status,
        Some("app_send") => Operation::AppSend,
        Some("app_history") => Operation::AppHistory,
        Some("app_remove") => Operation::AppRemove,
        Some("media") => Operation::Media,
        Some("reviews") => Operation::Reviews,
        Some("decide") => Operation::Decide,
        _ => return Err(Rejection(400, "invalid operation")),
    };
    Ok(Request { operation, payload })
}

/// Check the exact endpoint and bearer before a streaming caller reads any body.
pub(crate) fn authorize(
    method: &str,
    path: &str,
    bearer: Option<&str>,
    expected: &str,
) -> Result<bool, Rejection> {
    let read_only_probe = match (method, path) {
        ("GET", "/v1/readiness") => true,
        ("POST", "/v1/chat") => false,
        _ => return Err(Rejection(404, "not found")),
    };
    if !bearer.is_some_and(|actual| bearer_matches(actual, expected)) {
        return Err(Rejection(401, "unauthorized"));
    }
    Ok(read_only_probe)
}

fn bearer_matches(actual: &str, token: &str) -> bool {
    if !actual.is_ascii() {
        return false;
    }
    let expected = Sha256::digest(format!("Bearer {token}").as_bytes());
    let actual = Sha256::digest(actual.as_bytes());
    let mut diff = 0;
    for (got, want) in actual.iter().zip(expected.iter()) {
        diff |= got ^ want;
    }
    diff == 0
}
