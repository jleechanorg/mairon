use super::{
    imsg_process::{Error as ProcessError, Rejection},
    ledger::{canonical_uuid, Error, Ledger, Reservation},
    status,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

/// A closed vocabulary for diagnostics that can cross the pairing boundary.
/// Never store the child output, message text, recipient, file path or env here.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
enum Cause {
    InvalidAdapter,
    AdapterNotStarted,
    ReadbackUnavailable,
    AdapterTimeout,
    OutputLimit,
    ReceiptMissing,
    ChatTarget,
    DatabaseAccess,
    AutomationDenied,
    AttachmentMissing,
    AppleScript,
    AdapterExited,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Failure {
    kind: Cause,
    exit: Option<i32>,
    signal: Option<i32>,
}

impl Failure {
    fn from_process(failure: ProcessError) -> Self {
        let (kind, exit, signal) = match failure {
            ProcessError::InvalidProgram => (Cause::InvalidAdapter, None, None),
            ProcessError::NotStarted => (Cause::AdapterNotStarted, None, None),
            ProcessError::Unavailable => (Cause::ReadbackUnavailable, None, None),
            ProcessError::Deadline => (Cause::AdapterTimeout, None, None),
            ProcessError::OutputLimit => (Cause::OutputLimit, None, None),
            ProcessError::Failed { code, signal, kind } => {
                let cause = match kind {
                    Rejection::ChatTarget => Cause::ChatTarget,
                    Rejection::DatabaseAccess => Cause::DatabaseAccess,
                    Rejection::AutomationDenied => Cause::AutomationDenied,
                    Rejection::AttachmentMissing => Cause::AttachmentMissing,
                    Rejection::AppleScript => Cause::AppleScript,
                    Rejection::Other => Cause::AdapterExited,
                };
                (cause, code, signal)
            }
        };
        Self { kind, exit, signal }
    }

    pub(crate) fn definitive(self) -> bool {
        // All are verified before the Messages command can execute. An unknown
        // process exit or AppleScript failure after invocation is NOT proof.
        // An attachment error cannot prove the caption did not already send.
        matches!(
            self.kind,
            Cause::InvalidAdapter
                | Cause::AdapterNotStarted
                | Cause::ChatTarget
                | Cause::DatabaseAccess
        )
    }

    pub(crate) fn public(self) -> Value {
        let message = match self.kind {
            Cause::InvalidAdapter => "The Messages adapter is not configured correctly.",
            Cause::AdapterNotStarted => "The Messages adapter could not start.",
            Cause::ReadbackUnavailable => "The Messages adapter response could not be read.",
            Cause::AdapterTimeout => "The Messages adapter timed out after dispatch.",
            Cause::OutputLimit => "The Messages adapter response exceeded its limit.",
            Cause::ReceiptMissing => {
                "The Messages adapter did not return a valid acceptance receipt."
            }
            Cause::ChatTarget => "Messages could not find the configured conversation.",
            Cause::DatabaseAccess => "The Messages adapter could not read the Messages database.",
            Cause::AutomationDenied => "macOS denied a Messages automation request.",
            Cause::AttachmentMissing => "The Messages adapter could not find the attachment.",
            Cause::AppleScript => "Messages returned an automation error.",
            Cause::AdapterExited => "The Messages adapter exited without confirming delivery.",
        };
        json!({"kind":self.kind,"message":message,"exit":self.exit,"signal":self.signal})
    }
}

/// Only imsg 0.5's explicit send acknowledgment can record local acceptance.
/// The acknowledgment does not prove delivery on the recipient's device.
fn outcome(output: Result<Vec<u8>, ProcessError>) -> Result<(), Failure> {
    match output {
        Ok(bytes)
            if serde_json::from_slice::<Value>(&bytes)
                .is_ok_and(|v| v == json!({"status":"sent"})) =>
        {
            Ok(())
        }
        Ok(_) => Err(Failure {
            kind: Cause::ReceiptMissing,
            exit: Some(0),
            signal: None,
        }),
        Err(failure) => Err(Failure::from_process(failure)),
    }
}

/// Own one exact turn and record the result of one adapter invocation. A
/// retry after a crash, uncertain result, or known failure observes the same
/// row without running the adapter again. Validation/auth belongs upstream.
pub(crate) fn dispatch_plain(
    ledger: &Ledger,
    id: &str,
    text: &str,
    revision: &str,
    clock: impl Fn() -> f64,
    adapter: impl FnOnce() -> Result<Vec<u8>, ProcessError>,
) -> Result<(), Error> {
    dispatch(ledger, id, text, revision, false, clock, adapter)
}

pub(crate) fn dispatch(
    ledger: &Ledger,
    id: &str,
    text: &str,
    revision: &str,
    app: bool,
    clock: impl Fn() -> f64,
    adapter: impl FnOnce() -> Result<Vec<u8>, ProcessError>,
) -> Result<(), Error> {
    dispatch_with_parent(ledger, id, text, revision, app, None, clock, adapter)
}

pub(crate) fn dispatch_with_parent(
    ledger: &Ledger,
    id: &str,
    text: &str,
    revision: &str,
    app: bool,
    parent: Option<&super::app_parent::Parent>,
    clock: impl Fn() -> f64,
    adapter: impl FnOnce() -> Result<Vec<u8>, ProcessError>,
) -> Result<(), Error> {
    dispatch_native(
        ledger,
        id,
        text,
        revision,
        app,
        parent,
        &Value::Null,
        clock,
        adapter,
    )
}

pub(crate) fn dispatch_native(
    ledger: &Ledger,
    id: &str,
    text: &str,
    revision: &str,
    app: bool,
    parent: Option<&super::app_parent::Parent>,
    upload: &Value,
    clock: impl Fn() -> f64,
    adapter: impl FnOnce() -> Result<Vec<u8>, ProcessError>,
) -> Result<(), Error> {
    let started = clock();
    match ledger.reserve_native(id, text, revision, started, app, parent, upload)? {
        Reservation::Existing(_) => Ok(()),
        Reservation::Reserved(dispatch) => {
            let result = outcome(adapter());
            // Wall time can move back while the child is running.
            let observed = clock().max(started);
            match result {
                Ok(()) => ledger.mark_accepted(dispatch, observed),
                Err(failure) => ledger.record_delivery_failure(dispatch, failure, observed),
            }
        }
    }
}

/// Scope and receipt glue for the synthetic authenticated HTTP server. No real
/// adapter is supplied by the runtime until all installed send shapes are ported.
pub(crate) fn submit_fixture(
    body: &Value,
    ledger: &Ledger,
    revision: &str,
    app: bool,
    now: u64,
    adapter: impl FnOnce(&str) -> Result<Vec<u8>, ProcessError>,
) -> (u16, Value) {
    let reject = |code, reason| (code, json!({"error":reason}));
    let Some(id) = body["id"].as_str().filter(|id| canonical_uuid(id)) else {
        return reject(400, "invalid request");
    };
    if body.get("lane").is_some_and(|lane| lane != "instinct")
        || (app && body["lane"] != "instinct")
    {
        return reject(404, "unknown destination");
    }
    let refusal = |code, reason| {
        (
            code,
            json!({"id":id,"lane":"instinct","error":reason,"not_sent":true}),
        )
    };
    if (app && body["revision"] != revision)
        || body
            .get("revision")
            .is_some_and(|candidate| candidate != revision)
    {
        return reject(409, "Destination changed");
    }
    let Some(text) = body["text"].as_str().filter(|text| {
        !text.trim().is_empty() && text.chars().count() <= 12000 && !text.contains('\0')
    }) else {
        return refusal(400, "invalid request");
    };
    if !body.as_object().is_some_and(|fields| {
        fields
            .keys()
            .all(|key| matches!(key.as_str(), "id" | "op" | "lane" | "revision" | "text"))
    }) {
        return refusal(422, "send shape is not implemented in fixture");
    }
    match dispatch(
        ledger,
        id,
        text,
        revision,
        app,
        || now as f64,
        || adapter(text),
    ) {
        // Returning a conflict does not claim an earlier dispatch of this ID was unsent.
        Err(Error::Conflict) => return reject(409, "message id or scope already used"),
        Err(_) => return reject(503, "delivery status is unavailable"),
        Ok(()) => (),
    }
    let query = json!({"op":"status","id":id,"lane":"instinct","revision":revision});
    match ledger
        .snapshot()
        .map_err(|_| status::Error(503, "delivery status is unavailable"))
        .and_then(|state| status::cached(&state, &query, revision))
    {
        Ok(receipt) => (200, receipt),
        Err(status::Error(code, reason)) => reject(code, reason),
    }
}
