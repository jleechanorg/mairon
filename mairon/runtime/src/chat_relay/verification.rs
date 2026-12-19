use super::{lifecycle::Profile, messages};
use serde_json::{json, Value};
use std::path::Path;

/// The executable's own read-only readiness probe. It never starts a listener,
/// invokes imsg, touches the ledger, or prints the credentials or peer.
pub(crate) fn profile_readiness(state: &Path, database: &Path) -> (u16, Value) {
    let Ok(profile) = Profile::open(state) else {
        return unavailable("state_unavailable");
    };
    if profile.token().is_err() {
        return unavailable("existing_pairing_unavailable");
    }
    let Ok(peer) = profile.peer() else {
        return unavailable("destination_configuration_invalid");
    };
    let (status, messages) = messages::readiness(database, peer.as_deref()).wire();
    (
        status,
        json!({"listener":"not_started","messages":messages}),
    )
}

fn unavailable(reason: &'static str) -> (u16, Value) {
    (503, json!({"listener":"not_started","messages":reason}))
}
