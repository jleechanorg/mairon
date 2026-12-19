use super::{
    destinations::Destination, dot_lane, dot_reply, external_status::Held, https_lane,
    ledger::Ledger, lifecycle::Profile, status::Error,
};
use serde_json::{json, Value};
use std::path::Path;

const UNAVAILABLE: &str = "chat destination is unavailable";

pub(crate) fn ping(
    lane: &Destination,
    profile: &Profile,
    pairing: &[u8],
    revision: &str,
    home: &Path,
) -> Result<Value, Error> {
    if lane.dot_account().is_some() {
        let bound = dot_lane::DotLane::from_registry(lane, pairing, revision, home)
            .map_err(|_| Error(503, UNAVAILABLE))?;
        return match bound.probe() {
            dot_lane::Presence::Available => Ok(json!({"ok":true})),
            dot_lane::Presence::Busy => Ok(json!({"ok":true,"busy":true})),
            dot_lane::Presence::Unverified => Err(Error(503, UNAVAILABLE)),
        };
    }
    let bound = https_lane::HttpsLane::from_registry(lane, profile, pairing, revision)
        .map_err(|_| Error(503, UNAVAILABLE))?;
    bound
        .ping()
        .map(|report| public_capabilities(&report))
        .map_err(|_| Error(503, UNAVAILABLE))
}

pub(crate) fn poll(
    lane: &Destination,
    profile: &Profile,
    pairing: &[u8],
    revision: &str,
    home: &Path,
    ledger: &Ledger,
    request: &Value,
) -> Result<Value, Error> {
    poll_with(lane, ledger, pairing, request, |held| {
        let receipt = if lane.dot_account().is_some() {
            let bound = dot_lane::DotLane::from_registry(lane, pairing, revision, home)
                .map_err(|_| Error(503, UNAVAILABLE))?;
            let turn = dot_reply::Turn {
                lane: lane.id(),
                id: held.id(),
                text: held.text(),
            };
            let found = bound.read_held_reply(&turn).map_err(|issue| match issue {
                dot_lane::Error::Busy => Error(503, "destination is busy"),
                dot_lane::Error::InvalidReply => {
                    Error(502, "destination returned an invalid receipt")
                }
                _ => Error(503, UNAVAILABLE),
            })?;
            // A read that finds no answer says nothing about initial acceptance.
            found.map(|reply|json!({"id":held.id(),"lane":lane.id(),"text":held.text(),"state":"replied","reply":reply.text}))
        } else {
            let bound = https_lane::HttpsLane::from_registry(lane, profile, pairing, revision)
                .map_err(|_| Error(503, UNAVAILABLE))?;
            Some(
                bound
                    .status(held.id(), held.text())
                    .map_err(|issue| match issue {
                        https_lane::Error::InvalidReply => {
                            Error(502, "destination returned an invalid receipt")
                        }
                        _ => Error(503, UNAVAILABLE),
                    })?,
            )
        };
        let registry = Destination::read(profile).map_err(|_| Error(503, UNAVAILABLE))?;
        if profile
            .token()
            .map_err(|_| Error(503, UNAVAILABLE))?
            .as_bytes()
            != pairing
            || !registry.iter().any(|candidate| {
                candidate.id() == lane.id() && candidate.revision(pairing) == revision
            })
        {
            return Err(Error(409, "Destination changed"));
        }
        Ok(receipt)
    })
}

pub(crate) fn lane_wire(lane: &Destination, pairing: &[u8], probe: Option<&Value>) -> Value {
    let mut wire = lane.unverified(pairing);
    let Some(caps) = probe.filter(|caps| caps["ok"] == true) else {
        return wire;
    };
    wire["online"] = json!(true);
    wire["presence_state"] = json!("online");
    wire["busy"] = json!(caps["busy"] == true);
    if caps["attachments"] == true {
        let limit = if caps["multiple_attachments"] == true {
            caps.get("max_attachments").map_or(10, |max| {
                max.as_u64().filter(|n| (1..=20).contains(n)).unwrap_or(1)
            })
        } else {
            1
        };
        wire["attachments"] = json!(true);
        wire["multiple_attachments"] = json!(limit > 1);
        wire["max_attachments"] = json!(limit);
        wire["attachment_kinds"] = caps
            .get("attachment_kinds")
            .cloned()
            .unwrap_or(json!(["image", "video", "file"]));
    }
    wire["threaded_replies"] = json!(caps["threaded_replies"] == true);
    wire
}

pub(crate) fn attachment(
    lane: &Destination,
    profile: &Profile,
    pairing: &[u8],
    ledger: &Ledger,
    request: &Value,
) -> Result<super::native_media::Media, super::native_media::Error> {
    use super::native_media::Error;
    if lane.dot_account().is_some() {
        return Err(Error::Unknown);
    }
    if request["op"] != "media"
        || request["lane"] != lane.id()
        || request.as_object().is_none_or(|obj| obj.len() != 4)
    {
        return Err(Error::Invalid);
    }
    let id = request["id"]
        .as_str()
        .filter(|id| super::ledger::canonical_uuid(id))
        .ok_or(Error::Invalid)?;
    let attachment = request["attachment"]
        .as_str()
        .filter(|id| super::external_status::valid_attachment_id(id))
        .ok_or(Error::Invalid)?;
    let revision = lane.revision(pairing);
    let status = json!({"op":"status","lane":lane.id(),"id":id,"revision":revision});
    let held =
        Held::from_status(ledger, &status, lane, pairing).map_err(|error| match error.0 {
            503 => Error::Unavailable,
            _ => Error::Unknown,
        })?;
    let kind = held.media_kind(attachment).ok_or(Error::Unknown)?;
    let bound = https_lane::HttpsLane::from_registry(lane, profile, pairing, &revision)
        .map_err(|_| Error::Unavailable)?;
    if !profile
        .token()
        .is_ok_and(|token| token.as_bytes() == pairing)
        || !bound.same_credential(lane, profile)
    {
        return Err(Error::Unknown);
    }
    let media = bound
        .attachment(id, attachment, &kind)
        .map_err(|error| match error {
            https_lane::Error::Unavailable => Error::Unavailable,
            _ => Error::Unknown,
        })?;
    let registry = Destination::read(profile).map_err(|_| Error::Unavailable)?;
    if !profile
        .token()
        .is_ok_and(|token| token.as_bytes() == pairing)
        || !bound.same_credential(lane, profile)
        || !registry
            .iter()
            .any(|candidate| candidate.id() == lane.id() && candidate.revision(pairing) == revision)
    {
        return Err(Error::Unknown);
    }
    held.observe(ledger).map_err(|_| Error::Unknown)?;
    Ok(media)
}

fn poll_with(
    lane: &Destination,
    ledger: &Ledger,
    pairing: &[u8],
    request: &Value,
    read: impl FnOnce(&Held) -> Result<Option<Value>, Error>,
) -> Result<Value, Error> {
    let held = Held::from_status(ledger, request, lane, pairing)?;
    if let Some(receipt) = held.cached_final() {
        return Ok(receipt);
    }
    match read(&held)? {
        Some(receipt) => held.persist(ledger, &receipt),
        None => held.observe(ledger),
    }
}

fn public_capabilities(report: &Value) -> Value {
    let mut safe = json!({"ok":true});
    for key in [
        "busy",
        "attachments",
        "multiple_attachments",
        "threaded_replies",
    ] {
        if let Some(value) = report[key].as_bool() {
            safe[key] = json!(value);
        }
    }
    if let Some(max) = report["max_attachments"]
        .as_u64()
        .filter(|max| (1..=20).contains(max))
    {
        safe["max_attachments"] = json!(max);
    }
    if let Some(kinds) = report["attachment_kinds"].as_array().filter(|array| {
        array.len() <= 3
            && array
                .iter()
                .all(|kind| matches!(kind.as_str(), Some("image" | "video" | "file")))
    }) {
        safe["attachment_kinds"] = json!(kinds);
    }
    safe
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn capabilities_omit_unknown_fields_and_unusable_claims() {
        assert_eq!(
            public_capabilities(
                &json!({"ok":true,"private":"not a capability","busy":true,"attachments":true,"max_attachments":21,"attachment_kinds":["image","other"],"threaded_replies":false})
            ),
            json!({"ok":true,"busy":true,"attachments":true,"threaded_replies":false})
        );
    }

    #[test]
    fn held_external_read_can_observe_or_settle_and_never_calls_after_a_final_receipt() {
        use crate::chat_relay::lifecycle::Owner;
        use std::{
            fs,
            os::unix::fs::{DirBuilderExt, PermissionsExt},
        };
        let state = crate::chat_relay::tests::fixture_temp_root()
            .join(format!("mairon-gated-external-read-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&state).unwrap();
        struct Cleanup(std::path::PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(state.clone());
        let registry = state.join("destinations.json");
        fs::write(&registry,br#"{"fixture-external":{"kind":"https","name":"Fixture","endpoint":"https://fixture.example.invalid","credential":"fixture-secret"}}"#).unwrap();
        fs::set_permissions(&registry, fs::Permissions::from_mode(0o600)).unwrap();
        let owner = Owner::acquire(&state).unwrap();
        let lane = Destination::read(owner.profile()).unwrap().pop().unwrap();
        let pairing = b"fabricated-pairing-for-tests-not-deployment";
        let id = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
        let rev = lane.revision(pairing);
        let received = json!({"op":"status","id":id,"lane":lane.id(),"revision":rev});
        let ledger = Ledger::new(&state);
        assert_eq!(
            poll_with(&lane, &ledger, pairing, &received, |_| panic!(
                "unknown state cannot contact an adapter"
            )),
            Err(Error(404, "message not found"))
        );
        let data = json!({(format!("{}:{id}",lane.id())):{"id":id,"text":"Known fixture draft","reply":null,"lane":lane.id(),"state":"uncertain","reply_revision":rev,"lane_config":lane.ledger_config()}});
        let stored = state.join("chat-ledger.json");
        fs::write(&stored, data.to_string()).unwrap();
        fs::set_permissions(&stored, fs::Permissions::from_mode(0o600)).unwrap();
        assert_eq!(
            poll_with(&lane, &ledger, pairing, &received, |_| Ok(None)).unwrap()["state"],
            "uncertain"
        );
        assert_eq!(fs::read_to_string(&stored).unwrap(), data.to_string());
        let answer=poll_with(&lane,&ledger,pairing,&received,|held|Ok(Some(json!({"id":held.id(),"lane":lane.id(),"text":held.text(),"state":"replied","reply":"Verified fixture response"})))).unwrap();
        assert_eq!(answer["state"], "replied");
        assert!(answer.get("lane_config").is_none());
        assert_eq!(
            poll_with(&lane, &ledger, pairing, &received, |_| panic!(
                "final receipt cannot call an adapter"
            ))
            .unwrap(),
            answer
        );
    }
}
