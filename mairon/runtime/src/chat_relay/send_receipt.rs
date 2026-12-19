use super::{
    imsg_process::{Error as ProcessError, Rejection},
    ledger::{Error, Ledger, Reservation},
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
        matches!(
            self.kind,
            Cause::InvalidAdapter
                | Cause::AdapterNotStarted
                | Cause::ChatTarget
                | Cause::DatabaseAccess
                | Cause::AttachmentMissing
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
    let started = clock();
    match ledger.reserve_plain(id, text, revision, started)? {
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
