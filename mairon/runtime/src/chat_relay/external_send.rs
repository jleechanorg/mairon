//! One external send admission. Subprocess and network adapters may never
//! receive a turn unless it has won the durable exact-scope reservation.
use super::{
    destinations::Destination,
    external_status::Held,
    ledger::{canonical_uuid, Ledger},
    status::Error,
};
use serde_json::{json, Value};

pub(crate) struct Draft<'a> {
    id: &'a str,
    text: &'a str,
}

impl<'a> Draft<'a> {
    pub(crate) fn parse(
        body: &'a Value,
        lane: &Destination,
        revision: &str,
    ) -> Result<Self, Error> {
        let invalid = || Error(400, "invalid request");
        if body["op"] != "send"
            || body["lane"] != lane.id()
            || body.as_object().is_none_or(|map| {
                map.keys().any(|key| {
                    !matches!(
                        key.as_str(),
                        "op" | "lane"
                            | "id"
                            | "text"
                            | "revision"
                            | "attachment"
                            | "attachments"
                            | "reply_to"
                    )
                })
            })
        {
            return Err(invalid());
        }
        if body.get("revision").is_some_and(|given| given != revision) {
            return Err(Error(409, "Destination changed"));
        }
        if body.get("attachment").is_some()
            || body.get("attachments").is_some()
            || !body["reply_to"].is_null()
        {
            return Err(Error(
                422,
                "external attachments or reply targets are not ready",
            ));
        }
        let id = body["id"]
            .as_str()
            .filter(|id| canonical_uuid(id))
            .ok_or_else(invalid)?;
        let text = body["text"]
            .as_str()
            .filter(|text| {
                !text.trim().is_empty() && text.chars().count() <= 12_000 && !text.contains('\0')
            })
            .ok_or_else(invalid)?;
        Ok(Self { id, text })
    }
    pub(crate) fn id(&self) -> &str {
        self.id
    }
    pub(crate) fn text(&self) -> &str {
        self.text
    }
}

/// Exact configured HTTPS sender. The auth value never crosses an origin,
/// and the request excludes caller-selected origins or credential paths.
pub(crate) fn https_text(
    lane: &Destination,
    profile: &super::lifecycle::Profile,
    ledger: &Ledger,
    pairing: &[u8],
    revision: &str,
    body: &Value,
    now: f64,
) -> Result<Value, Error> {
    use super::https_lane::HttpsLane;
    let draft = Draft::parse(body, lane, revision)?;
    let unavailable = || Error(503, "chat destination is unavailable");
    let check_scope = || {
        let registry = Destination::read(profile).map_err(|_| unavailable())?;
        if profile.token().map_err(|_| unavailable())?.as_bytes() != pairing
            || !registry
                .iter()
                .any(|item| item.id() == lane.id() && item.revision(pairing) == revision)
        {
            return Err(Error(409, "Destination changed"));
        }
        Ok(())
    };
    execute_text(
        lane,
        ledger,
        pairing,
        revision,
        &draft,
        now,
        || {
            check_scope()?;
            let lane = HttpsLane::from_registry(lane, profile, pairing, revision)
                .map_err(|_| unavailable())?;
            let caps = lane.ping().map_err(|_| unavailable())?;
            if caps["busy"] == true {
                return Err(Error(503, "destination is busy"));
            }
            Ok(lane)
        },
        |bound| {
            check_scope()?;
            let actual = bound
                .send_text(lane, profile, &draft)
                .map_err(|_| Error(502, "delivery status unknown"))?;
            check_scope()?;
            if !bound.same_credential(lane, profile) {
                return Err(Error(409, "Destination changed"));
            }
            Ok(actual)
        },
    )
}

/// The adapter is an injected seam in fixtures, and never retried here. A
/// missing or unverifiable response leaves a durable uncertain turn.
pub(crate) fn execute_text<T>(
    lane: &Destination,
    ledger: &Ledger,
    pairing: &[u8],
    revision: &str,
    draft: &Draft<'_>,
    now: f64,
    preflight: impl FnOnce() -> Result<T, Error>,
    adapter: impl FnOnce(T) -> Result<Value, Error>,
) -> Result<Value, Error> {
    let unavailable = || Error(503, "chat unavailable");
    let request = json!({"op":"status","id":draft.id,"lane":lane.id(),"revision":revision});
    let map_ledger = |error| match error {
        super::ledger::Error::Conflict => Error(409, "message ID is already bound to another turn"),
        _ => unavailable(),
    };
    let prefix = format!("{}:{}", lane.id(), draft.id);
    let saved = ledger.snapshot().map_err(|_| unavailable())?;
    if saved.contains_key(&prefix) || saved.contains_key(draft.id) {
        let fresh = ledger
            .reserve_external_text(lane, pairing, revision, draft.id, draft.text, now, false)
            .map_err(map_ledger)?;
        if fresh {
            return Err(unavailable());
        } // A held ID must never be newly created here.
        return Held::from_status(ledger, &request, lane, pairing)?.observe(ledger);
    }
    let prepared = preflight()?;
    if !ledger
        .reserve_external_text(lane, pairing, revision, draft.id, draft.text, now, true)
        .map_err(map_ledger)?
    {
        return Held::from_status(ledger, &request, lane, pairing)?.observe(ledger);
    }
    let held = Held::from_status(ledger, &request, lane, pairing)?;
    let returned = match adapter(prepared) {
        Ok(receipt) => receipt,
        Err(_) => return Held::from_status(ledger, &request, lane, pairing)?.observe(ledger),
    };
    match held.persist(ledger, &returned) {
        Ok(result) => Ok(result),
        Err(_) => Held::from_status(ledger, &request, lane, pairing)?.observe(ledger),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chat_relay::lifecycle::Owner;
    use std::{
        fs,
        os::unix::fs::{DirBuilderExt, PermissionsExt},
    };
    #[test]
    fn ambiguous_exact_external_send_never_uses_adapter_again_after_restart() {
        let root = crate::chat_relay::tests::fixture_temp_root()
            .join(format!("mairon-external-send-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        struct Cleanup(std::path::PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        let registry = root.join("destinations.json");
        fs::write(&registry,br#"{"fixture-external":{"kind":"https","name":"Fixture","endpoint":"https://fixture.example.invalid","credential":"fixture-secret"}}"#).unwrap();
        fs::set_permissions(&registry, fs::Permissions::from_mode(0o600)).unwrap();
        let owner = Owner::acquire(&root).unwrap();
        let lane = Destination::read(owner.profile()).unwrap().pop().unwrap();
        let pairing = b"isolated-external-pairing-never-production";
        let rev = lane.revision(pairing);
        let id = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
        let request =
            json!({"op":"send","id":id,"lane":lane.id(),"revision":rev,"text":"Fabricated draft"});
        let draft = Draft::parse(&request, &lane, &rev).unwrap();
        let ledger = Ledger::new(&root);
        let key = format!("{}:{id}", lane.id());
        assert_eq!(
            execute_text(
                &lane,
                &ledger,
                pairing,
                &rev,
                &draft,
                1.0,
                || Err(Error(503, "offline")),
                |(): ()| panic!("no send after failed preflight")
            ),
            Err(Error(503, "offline"))
        );
        assert!(!ledger.snapshot().unwrap().contains_key(&key));
        let result = execute_text(
            &lane,
            &ledger,
            pairing,
            &rev,
            &draft,
            1.0,
            || Ok(()),
            |()| {
                let saved = ledger.snapshot().unwrap();
                assert_eq!(saved[&key]["state"], "uncertain");
                assert_eq!(saved[&key]["text"], draft.text());
                Err(Error(502, "timed out"))
            },
        )
        .unwrap();
        assert_eq!(result["state"], "uncertain");
        drop((ledger, owner));
        let _owner = Owner::acquire(&root).unwrap();
        let ledger = Ledger::new(&root);
        assert_eq!(
            execute_text(
                &lane,
                &ledger,
                pairing,
                &rev,
                &draft,
                2.0,
                || panic!("held turns never repeat preflight"),
                |(): ()| panic!("held turns never repeat I/O")
            )
            .unwrap(),
            result
        );
        let changed =
            json!({"op":"send","id":id,"lane":lane.id(),"revision":rev,"text":"Different body"});
        let draft = Draft::parse(&changed, &lane, &rev).unwrap();
        assert_eq!(
            execute_text(
                &lane,
                &ledger,
                pairing,
                &rev,
                &draft,
                2.0,
                || panic!("unexpected preflight"),
                |(): ()| panic!("unexpected adapter")
            ),
            Err(Error(409, "message ID is already bound to another turn"))
        );
    }
}
