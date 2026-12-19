use super::{
    destinations::Destination,
    ledger::{canonical_uuid, Ledger},
    status::Error,
};
use serde_json::{json, Value};

/// A copy of the exact authorized record held before issuing an external read.
/// The private endpoint binding is never included in the public receipt.
pub(crate) struct Held {
    key: String,
    prior: Value,
    final_receipt: bool,
}

impl Held {
    pub(crate) fn from_status(
        ledger: &Ledger,
        request: &Value,
        lane: &Destination,
        revision: &str,
    ) -> Result<Self, Error> {
        let bad = Error(400, "invalid request");
        let fields = request.as_object().ok_or(Error(400, "invalid request"))?;
        if fields.keys().any(|field| {
            !matches!(
                field.as_str(),
                "op" | "lane" | "id" | "revision" | "wait_ms"
            )
        }) || request["op"] != "status"
            || request["lane"] != lane.id()
            || request
                .get("wait_ms")
                .is_some_and(|time| !time.as_u64().is_some_and(|ms| ms <= 10_000))
        {
            return Err(bad);
        }
        let id = request["id"]
            .as_str()
            .filter(|id| canonical_uuid(id))
            .ok_or(bad)?;
        if request
            .get("revision")
            .is_some_and(|given| given != revision)
        {
            return Err(Error(409, "Destination changed"));
        }
        let key = format!("{}:{id}", lane.id());
        let snapshot = ledger
            .snapshot()
            .map_err(|_| Error(503, "chat unavailable"))?;
        if snapshot.contains_key(id) {
            return Err(Error(409, "Legacy receipt requires verification"));
        }
        let prior = snapshot.get(&key).ok_or(Error(404, "message not found"))?;
        if prior["lane"] != lane.id()
            || prior["id"] != id
            || prior["lane_config"] != lane.ledger_config()
        {
            return Err(Error(409, "Destination changed"));
        }
        // A legacy row's endpoint alone does not prove its credential/profile
        // binding. Do not promote or overwrite that row on a speculative read.
        if prior["reply_revision"] != revision {
            return Err(Error(409, "Receipt pairing requires verification"));
        }
        if prior["app_history"] == true
            || !super::chat_upload::valid_signature(&prior["upload"])
            || !super::external_send::valid_parent(&prior["reply_to"], lane.id())
            || (lane.dot_account().is_some()
                && (!prior["upload"].is_null() || !prior["reply_to"].is_null()))
            || clean_media(&prior["media"]).is_none()
        {
            return Err(Error(503, "external receipt is not verified"));
        }
        if !prior["text"].as_str().is_some_and(|text| {
            (!text.trim().is_empty() || !prior["upload"].is_null())
                && text.chars().count() <= 12_000
        }) || !matches!(
            prior["state"].as_str(),
            Some("uncertain" | "pending" | "replied")
        ) {
            return Err(Error(503, "chat unavailable"));
        }
        let held = Self {
            key,
            prior: prior.clone(),
            final_receipt: prior["state"] == "replied",
        };
        validate_receipt(&held.prior, &held.prior)?;
        Ok(held)
    }

    pub(crate) fn id(&self) -> &str {
        self.prior["id"].as_str().unwrap_or_default()
    }
    pub(crate) fn text(&self) -> &str {
        self.prior["text"].as_str().unwrap_or_default()
    }

    pub(crate) fn cached_final(&self) -> Option<Value> {
        self.final_receipt.then(|| public_receipt(&self.prior))
    }

    pub(crate) fn media_kind(&self, attachment: &str) -> Option<String> {
        if !self.final_receipt {
            return None;
        }
        clean_media(&self.prior["media"])?
            .into_iter()
            .find(|item| item["id"] == attachment)?["kind"]
            .as_str()
            .map(str::to_owned)
    }

    pub(crate) fn observe(self, ledger: &Ledger) -> Result<Value, Error> {
        let current = ledger
            .snapshot()
            .map_err(|_| Error(503, "chat unavailable"))?;
        if current.get(&self.key) != Some(&self.prior) {
            return Err(Error(409, "receipt changed"));
        }
        Ok(public_receipt(&self.prior))
    }

    /// Only an adapter-verified result from the already-bound request may be
    /// passed here. The exact turn and previously saved state still have to
    /// match on disk. A transient read cannot retract a known acceptance.
    pub(crate) fn persist(self, ledger: &Ledger, result: &Value) -> Result<Value, Error> {
        if self.final_receipt {
            return Err(Error(409, "receipt already settled"));
        }
        let state = validate_receipt(&self.prior, result)?;
        let mut updated = self.prior.clone();
        if state != "uncertain" {
            updated["state"] = json!(state);
            for field in ["message_id", "reply_id"] {
                if let Some(id) = result[field].as_str() {
                    if updated[field].as_str().is_some_and(|saved| saved != id) {
                        return Err(Error(502, "destination returned another receipt"));
                    }
                    updated[field] = json!(id);
                }
            }
            if state == "replied" {
                updated["reply"] = result["reply"].clone();
                updated["media"] = json!(clean_media(&result["media"])
                    .ok_or(Error(502, "destination returned unverified media"))?);
                if let Some(track) = result["track"].as_str().filter(|track| safe_track(track)) {
                    updated["track"] = json!(track);
                }
            }
        }
        ledger
            .replace_held(&self.key, &self.prior, updated.clone())
            .map_err(|error| match error {
                super::ledger::Error::Conflict => Error(409, "receipt changed"),
                _ => Error(503, "chat unavailable"),
            })?;
        Ok(public_receipt(&updated))
    }
}

/// Legacy records without a revision are historical local evidence only.
/// Pairing to the current remote account could not be proven, so never query
/// a provider, mint a new logical parent ID, or serve bytes using these rows.
pub(crate) fn archived(
    ledger: &Ledger,
    body: &Value,
    lane: &Destination,
    current_revision: &str,
) -> Result<Option<Value>, Error> {
    let Some(id) = body["id"].as_str().filter(|id| canonical_uuid(id)) else {
        return Ok(None);
    };
    let state = ledger
        .snapshot()
        .map_err(|_| Error(503, "chat unavailable"))?;
    if state.contains_key(id) {
        return Ok(None);
    }
    let Some(row) = state
        .get(&format!("{}:{id}", lane.id()))
        .filter(|row| row["reply_revision"].is_null())
    else {
        return Ok(None);
    };
    if body["op"] != "status"
        || body["lane"] != lane.id()
        || body.as_object().is_none_or(|keys| {
            keys.keys()
                .any(|key| !matches!(key.as_str(), "op" | "lane" | "id" | "revision" | "wait_ms"))
        })
        || body
            .get("wait_ms")
            .is_some_and(|wait| !wait.as_u64().is_some_and(|ms| ms <= 10000))
    {
        return Err(Error(400, "invalid request"));
    }
    if body
        .get("revision")
        .is_some_and(|provided| provided != current_revision)
        || row["id"] != id
        || row["lane"] != lane.id()
        || row["lane_config"] != lane.ledger_config()
    {
        return Err(Error(409, "Destination changed"));
    }
    if row["app_history"] == true
        || !row["upload"].is_null()
        || !row["reply_to"].is_null()
        || clean_media(&row["media"]).is_none_or(|media| !media.is_empty())
    {
        return Err(Error(409, "Archived external receipt cannot be verified"));
    }
    if !row["text"]
        .as_str()
        .is_some_and(|text| !text.trim().is_empty() && text.chars().count() <= 12_000)
    {
        return Err(Error(409, "Archived external receipt cannot be verified"));
    }
    let status = row["state"]
        .as_str()
        .filter(|status| matches!(*status, "uncertain" | "pending" | "replied"))
        .ok_or(Error(409, "Archived external receipt cannot be verified"))?;
    let reply = if status == "replied" {
        json!(row["reply"]
            .as_str()
            .filter(|reply| !reply.trim().is_empty() && reply.len() <= 65_536)
            .ok_or(Error(409, "Archived external receipt cannot be verified"))?)
    } else {
        Value::Null
    };
    let mut view = json!({"id":id,"lane":lane.id(),"text":row["text"],"state":status,"reply":reply,"media":[],"verification":"archived"});
    if status == "replied" && row["track"].as_str().is_some_and(safe_track) {
        view["track"] = row["track"].clone();
    }
    Ok(Some(view))
}

fn validate_receipt<'a>(prior: &Value, result: &'a Value) -> Result<&'a str, Error> {
    let invalid = Error(502, "destination returned an invalid receipt");
    if result["id"] != prior["id"]
        || result["lane"] != prior["lane"]
        || result["text"] != prior["text"]
    {
        return Err(invalid);
    }
    let media = clean_media(&result["media"])
        .ok_or(Error(502, "destination returned an invalid receipt"))?;
    let state = result["state"]
        .as_str()
        .filter(|state| matches!(*state, "pending" | "uncertain" | "replied"))
        .ok_or(Error(502, "destination returned an invalid state"))?;
    if (state == "replied"
        && !result["reply"].as_str().is_some_and(|text| {
            text.len() <= 65_536 && (!text.trim().is_empty() || !media.is_empty())
        }))
        || (state != "replied"
            && (!result["reply"].is_null() || !result["reply_id"].is_null() || !media.is_empty()))
    {
        return Err(invalid);
    }
    for field in ["message_id", "reply_id"] {
        if !result[field].is_null()
            && !result[field].as_str().is_some_and(|id| {
                !id.trim().is_empty() && id.len() <= 512 && !id.chars().any(char::is_control)
            })
        {
            return Err(invalid);
        }
    }
    Ok(state)
}

pub(crate) fn valid_attachment_id(id: &str) -> bool {
    !id.trim().is_empty() && id.len() <= 256 && id == id.trim() && !id.chars().any(char::is_control)
}

pub(crate) fn clean_media(raw: &Value) -> Option<Vec<Value>> {
    if raw.is_null() {
        return Some(Vec::new());
    }
    let entries = raw.as_array().filter(|items| items.len() <= 32)?;
    let mut ids = std::collections::BTreeSet::new();
    let mut output = Vec::new();
    for item in entries {
        let id = item["id"].as_str().filter(|id| valid_attachment_id(id))?;
        let kind = item["kind"]
            .as_str()
            .filter(|kind| matches!(*kind, "image" | "video" | "file"))?;
        if !ids.insert(id)
            || (!item["label"].is_null()
                && !matches!(item["label"].as_str(), Some("before" | "after")))
        {
            return None;
        }
        output.push(json!({"id":id,"kind":kind,"label":item["label"]}));
    }
    Some(output)
}

fn safe_track(track: &str) -> bool {
    let mut bytes = track.bytes();
    (2..=81).contains(&track.len())
        && bytes
            .next()
            .is_some_and(|byte| byte.is_ascii_alphanumeric())
        && bytes.all(|byte| byte.is_ascii_alphanumeric() || b"._-".contains(&byte))
}

fn public_receipt(row: &Value) -> Value {
    let mut receipt = json!({"id":row["id"],"lane":row["lane"],"text":row["text"],"state":row["state"],"reply":row["reply"],"media":clean_media(&row["media"]).unwrap_or_default()});
    for field in ["message_id", "reply_id"] {
        if row[field].is_string() {
            receipt[field] = row[field].clone();
        }
    }
    if row["track"].as_str().is_some_and(safe_track) {
        receipt["track"] = row["track"].clone();
    }
    receipt
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chat_relay::lifecycle::{Owner, Profile};
    use std::{
        fs,
        io::Write,
        os::unix::fs::{DirBuilderExt, OpenOptionsExt},
        path::{Path, PathBuf},
    };

    const ID: &str = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
    const LANE: &str = "synthetic-lane";
    const ENDPOINT: &str = "https://relay.example.invalid";
    const PAIRING: &str = "synthetic-pairing-not-for-deployment";
    const TEXT: &str = "A held synthetic message";

    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!(
                "mairon-external-status-{}-{}",
                std::process::id(),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos()
            ));
            fs::DirBuilder::new().mode(0o700).create(&path).unwrap();
            write(
                &path,
                "destinations.json",
                &json!({(LANE):{"kind":"https","name":"Synthetic lane","endpoint":ENDPOINT,"credential":"private-credential"}}),
            );
            Self(path)
        }

        fn route(&self) -> Destination {
            Destination::read(&Profile::open(&self.0).unwrap())
                .unwrap()
                .pop()
                .unwrap()
        }

        fn seed(&self, turn: &Value) {
            write(
                &self.0,
                "chat-ledger.json",
                &json!({(format!("{LANE}:{ID}")):turn}),
            );
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn write(dir: &Path, name: &str, json: &Value) {
        fs::OpenOptions::new()
            .mode(0o600)
            .write(true)
            .create(true)
            .truncate(true)
            .open(dir.join(name))
            .unwrap()
            .write_all(json.to_string().as_bytes())
            .unwrap();
    }

    fn request(lane: &Destination) -> Value {
        json!({"op":"status","lane":LANE,"revision":lane.revision(PAIRING.as_bytes()),"id":ID})
    }

    fn stored(lane: &Destination) -> Value {
        json!({"id":ID,"lane":LANE,"text":TEXT,"state":"pending","reply":null,"media":[],"message_id":"provider-held","lane_config":lane.ledger_config(),"reply_revision":lane.revision(PAIRING.as_bytes()),"timeline":{"dispatch":1,"accepted":2}})
    }

    #[test]
    fn status_survives_restart_and_cannot_overwrite_a_concurrent_result() {
        let fixture = Fixture::new();
        let lane = fixture.route();
        fixture.seed(&stored(&lane));
        let owner = Owner::acquire(&fixture.0).unwrap();
        let ledger = Ledger::new(&fixture.0);
        let request = request(&lane);
        let held = || {
            Held::from_status(&ledger, &request, &lane, &lane.revision(PAIRING.as_bytes())).unwrap()
        };
        let uncertain = json!({"id":ID,"lane":LANE,"text":TEXT,"state":"uncertain"});
        assert_eq!(
            held().persist(&ledger, &uncertain).unwrap()["state"],
            "pending"
        );
        let first = held();
        let stale = held();
        assert_eq!(first.id(), ID);
        assert_eq!(first.text(), TEXT);
        let mut reply = json!({"id":ID,"lane":LANE,"text":TEXT,"state":"replied","reply":"A synthetic answer","reply_id":"provider-reply","track":"work-01","endpoint":"never project"});
        let receipt = first.persist(&ledger, &reply).unwrap();
        assert_eq!(receipt["message_id"], "provider-held");
        assert_eq!(receipt["reply"], "A synthetic answer");
        assert!(receipt.get("endpoint").is_none());
        assert!(receipt.get("lane_config").is_none());
        assert!(receipt.get("reply_revision").is_none());
        reply["reply"] = json!("A different answer");
        assert_eq!(
            stale.persist(&ledger, &reply),
            Err(Error(409, "receipt changed"))
        );
        drop(ledger);
        drop(owner);
        let _owner = Owner::acquire(&fixture.0).unwrap();
        let ledger = Ledger::new(&fixture.0);
        let reopened =
            Held::from_status(&ledger, &request, &lane, &lane.revision(PAIRING.as_bytes()))
                .unwrap();
        assert_eq!(reopened.cached_final(), Some(receipt));
    }

    #[test]
    fn missing_pairing_and_changed_receipt_have_no_state_effect() {
        let fixture = Fixture::new();
        let lane = fixture.route();
        let _owner = Owner::acquire(&fixture.0).unwrap();
        let ledger = Ledger::new(&fixture.0);
        let req = request(&lane);
        let mut prior = stored(&lane);
        prior.as_object_mut().unwrap().remove("reply_revision");
        fixture.seed(&prior);
        assert_eq!(
            Held::from_status(&ledger, &req, &lane, &lane.revision(PAIRING.as_bytes())).err(),
            Some(Error(409, "Receipt pairing requires verification"))
        );
        fixture.seed(&stored(&lane));
        let before = ledger.snapshot().unwrap();
        let wrong =
            json!({"id":ID,"lane":LANE,"text":TEXT,"state":"pending","message_id":"different"});
        let held =
            || Held::from_status(&ledger, &req, &lane, &lane.revision(PAIRING.as_bytes())).unwrap();
        assert_eq!(
            held().persist(&ledger, &wrong),
            Err(Error(502, "destination returned another receipt"))
        );
        let partial = json!({"id":ID,"lane":LANE,"text":TEXT,"state":"replied","reply":"Media omitted","media":[{"id":"unported"}]});
        assert_eq!(
            held().persist(&ledger, &partial),
            Err(Error(502, "destination returned an invalid receipt"))
        );
        assert_eq!(ledger.snapshot().unwrap(), before);
    }
}
