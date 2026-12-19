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
    pub(crate) signature: Value,
    pub(crate) parent: &'a Value,
    upload_wire: Option<(&'static str, &'a Value)>,
    upload_kinds: Vec<&'static str>,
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
        if (lane.dot_account().is_some() && body["revision"] != revision)
            || body.get("revision").is_some_and(|given| given != revision)
        {
            return Err(Error(409, "Destination changed"));
        }
        if !valid_parent(&body["reply_to"], lane.id()) {
            return Err(Error(
                409,
                "Reply target is invalid or belongs to another lane",
            ));
        }
        let uploads = super::chat_upload::parse(body).map_err(|_| invalid())?;
        if lane.dot_account().is_some() && (!uploads.is_empty() || !body["reply_to"].is_null()) {
            return Err(Error(422, "this Dot transport supports plain drafts only"));
        }
        let upload_wire = ["attachment", "attachments"]
            .into_iter()
            .find_map(|key| body.get(key).map(|value| (key, value)));
        let id = body["id"]
            .as_str()
            .filter(|id| canonical_uuid(id))
            .ok_or_else(invalid)?;
        let text = body
            .get("text")
            .map_or(Some(""), Value::as_str)
            .filter(|text| {
                (!text.trim().is_empty() || !uploads.is_empty())
                    && text.chars().count() <= 12_000
                    && !text.contains('\0')
            })
            .ok_or_else(invalid)?;
        let signature = super::chat_upload::signature(&uploads);
        let upload_kinds = uploads
            .iter()
            .map(|upload| match upload.kind() {
                "image" => "image",
                "video" => "video",
                _ => "file",
            })
            .collect();
        Ok(Self {
            id,
            text,
            signature,
            parent: &body["reply_to"],
            upload_wire,
            upload_kinds,
        })
    }
    pub(crate) fn id(&self) -> &str {
        self.id
    }
    pub(crate) fn text(&self) -> &str {
        self.text
    }
}

pub(crate) fn valid_parent(value: &Value, lane: &str) -> bool {
    value.is_null()
        || (value.as_object().is_some_and(|fields| fields.len() == 3)
            && value["lane"] == lane
            && matches!(value["kind"].as_str(), Some("message_id" | "reply_id"))
            && value["id"].as_str().is_some_and(|id| {
                !id.trim().is_empty() && id.len() <= 512 && !id.chars().any(char::is_control)
            }))
}

impl Draft<'_> {
    pub(crate) fn http_body(&self, lane: &str) -> Value {
        let mut body = json!({"op":"send","id":self.id,"lane":lane,"text":self.text});
        if let Some((field, upload)) = self.upload_wire {
            body[field] = upload.clone();
        }
        if !self.parent.is_null() {
            body["reply_to"] = self.parent.clone();
        }
        body
    }
    fn verify_caps(&self, raw: &Value) -> Result<(), Error> {
        let caps = super::external_caps::Capabilities::from_ping(raw);
        if caps.busy {
            return Err(Error(503, "destination is busy"));
        }
        if !self.parent.is_null() && !caps.threaded {
            return Err(Error(422, "destination does not support threaded replies"));
        }
        if !self.upload_kinds.is_empty() {
            if caps.limit == 0 {
                return Err(Error(422, "attachments unsupported for this destination"));
            }
            if self.upload_kinds.len() > caps.limit as usize {
                return Err(Error(422, "too many attachments for this destination"));
            }
            if !self
                .upload_kinds
                .iter()
                .all(|kind| caps.kinds.contains(kind))
            {
                return Err(Error(
                    422,
                    "destination does not support these attachment types",
                ));
            }
        }
        Ok(())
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
            draft.verify_caps(&caps)?;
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

pub(crate) fn dot_text(
    lane: &Destination,
    profile: &super::lifecycle::Profile,
    ledger: &Ledger,
    pairing: &[u8],
    revision: &str,
    body: &Value,
    home: &std::path::Path,
    state: &std::path::Path,
    now: f64,
) -> Result<Value, Error> {
    use super::{dot_lane, dot_reply};
    if super::external_read::bound_revision(lane, pairing, home)? != revision {
        return Err(Error(409, "Destination changed"));
    }
    let draft = Draft::parse(body, lane, revision)?;
    let scope = || {
        profile.matches_path(state).is_ok_and(|same| same)
            && profile
                .token()
                .is_ok_and(|token| token.as_bytes() == pairing)
            && Destination::read(profile).is_ok_and(|configured| {
                configured.iter().any(|route| {
                    route.id() == lane.id()
                        && super::external_read::bound_revision(route, pairing, home)
                            .is_ok_and(|actual| actual == revision)
                })
            })
    };
    execute_text(
        lane,
        ledger,
        pairing,
        revision,
        &draft,
        now,
        || {
            if !scope() {
                return Err(Error(409, "Destination changed"));
            }
            let bound = dot_lane::DotLane::from_registry(lane, pairing, revision, home)
                .map_err(|_| Error(503, "chat destination is unavailable"))?;
            bound
                .prepare_send(
                    state,
                    &dot_reply::Turn {
                        lane: lane.id(),
                        id: draft.id,
                        text: draft.text,
                    },
                )
                .map_err(|reason| match reason {
                    dot_lane::Error::UnpinnedDestination => {
                        Error(409, "Dot lane has no verified private chat destination")
                    }
                    dot_lane::Error::Busy => Error(503, "destination is busy"),
                    _ => Error(503, "chat destination is unavailable"),
                })
        },
        |prepared| {
            if !scope() {
                return Err(Error(409, "Destination changed"));
            }
            prepared
                .commit(scope)
                .map_err(|_| Error(502, "delivery status unknown"))?;
            if !scope() {
                return Err(Error(409, "Destination changed"));
            }
            Ok(
                json!({"id":draft.id,"lane":lane.id(),"text":draft.text,"state":"pending","reply":null}),
            )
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
    if let Some(held) = saved
        .get(&prefix)
        .filter(|held| held["reply_revision"].is_null())
    {
        if held["text"] != draft.text
            || held["upload"] != draft.signature
            || held["reply_to"] != *draft.parent
        {
            return Err(Error(409, "message ID is already bound to another turn"));
        }
        if let Some(receipt) = super::external_status::archived(ledger, &request, lane, revision)? {
            return Ok(receipt);
        }
    }
    if saved.contains_key(&prefix) || saved.contains_key(draft.id) {
        let fresh = ledger
            .reserve_external(lane, pairing, revision, draft, now, false)
            .map_err(map_ledger)?;
        if fresh {
            return Err(unavailable());
        } // A held ID must never be newly created here.
        return Held::from_status(ledger, &request, lane, revision)?.observe(ledger);
    }
    let prepared = preflight()?;
    if !ledger
        .reserve_external(lane, pairing, revision, draft, now, true)
        .map_err(map_ledger)?
    {
        return Held::from_status(ledger, &request, lane, revision)?.observe(ledger);
    }
    let held = Held::from_status(ledger, &request, lane, revision)?;
    let returned = match adapter(prepared) {
        Ok(receipt) => receipt,
        Err(_) => return Held::from_status(ledger, &request, lane, revision)?.observe(ledger),
    };
    match held.persist(ledger, &returned) {
        Ok(result) => Ok(result),
        Err(_) => Held::from_status(ledger, &request, lane, revision)?.observe(ledger),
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
    fn attachments_and_reply_require_caps_and_an_exact_server_issued_parent() {
        let root = crate::chat_relay::tests::fixture_temp_root()
            .join(format!("mairon-external-attachment-{}", std::process::id()));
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
        let parent = "5eba3ff3-a664-4c02-9b3f-b462897aa039";
        let request = json!({"op":"send","id":id,"lane":lane.id(),"revision":rev,"attachments":[{"name":"one.png","kind":"image","data":"aQ=="},{"name":"two.txt","kind":"file","data":"Zg=="}],"reply_to":{"lane":lane.id(),"kind":"reply_id","id":"provider-reply-fixture"}});
        let draft = Draft::parse(&request, &lane, &rev).unwrap();
        let approved = json!({"ok":true,"attachments":true,"multiple_attachments":true,"max_attachments":2,"attachment_kinds":["image","file"],"threaded_replies":true});
        let mut denied = approved.clone();
        denied["max_attachments"] = json!(1);
        assert_eq!(
            draft.verify_caps(&denied),
            Err(Error(422, "too many attachments for this destination"))
        );
        denied = approved.clone();
        denied["attachment_kinds"] = json!(["image"]);
        assert_eq!(
            draft.verify_caps(&denied),
            Err(Error(
                422,
                "destination does not support these attachment types"
            ))
        );
        denied = approved.clone();
        denied["threaded_replies"] = json!(false);
        assert_eq!(
            draft.verify_caps(&denied),
            Err(Error(422, "destination does not support threaded replies"))
        );
        let ledger = Ledger::new(&root);
        assert!(matches!(
            execute_text(
                &lane,
                &ledger,
                pairing,
                &rev,
                &draft,
                4.0,
                || draft.verify_caps(&approved),
                |()| panic!("no send without true parent")
            ),
            Err(Error(409, _))
        ));
        let saved = json!({(format!("{}:{parent}",lane.id())):{"id":parent,"lane":lane.id(),"state":"replied","text":"parent","reply":"parent response","reply_id":"provider-reply-fixture","reply_revision":rev,"lane_config":lane.ledger_config()}});
        let path = root.join("chat-ledger.json");
        fs::write(&path, saved.to_string()).unwrap();
        fs::set_permissions(&path, fs::Permissions::from_mode(0o600)).unwrap();
        let receipt=execute_text(&lane,&ledger,pairing,&rev,&draft,4.0,||draft.verify_caps(&approved),|()|{
            let held=ledger.snapshot().unwrap();
            let saved=&held[&format!("{}:{id}",lane.id())];
            assert_eq!(saved["upload"],draft.signature);
            assert_eq!(saved["reply_to"],request["reply_to"]);
            assert!(saved.get("attachments").is_none());
            assert_eq!(draft.http_body(lane.id())["attachments"],request["attachments"]);
            Ok(json!({"id":id,"lane":lane.id(),"text":"","state":"replied","reply":"","media":[{"id":"fixture.download","kind":"image","label":"after","private_path":"not part of wire receipt"}]}))
        }).unwrap();
        assert_eq!(
            receipt["media"],
            json!([{"id":"fixture.download","kind":"image","label":"after"}])
        );
        let held = Held::from_status(
            &ledger,
            &json!({"op":"status","id":id,"lane":lane.id(),"revision":rev}),
            &lane,
            &rev,
        )
        .unwrap();
        assert_eq!(
            held.media_kind("fixture.download").as_deref(),
            Some("image")
        );
        assert!(held.media_kind("different-attachment").is_none());
    }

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
