use super::ledger::canonical_uuid;
use serde_json::{json, Map, Value};

#[derive(Debug, Eq, PartialEq)]
pub(crate) struct Error(pub u16, pub &'static str);

/// Fixture-only, ledger-only receipt lookup. A request cannot probe Messages,
/// release an uncertain reservation, or dispatch a turn.
pub(crate) fn cached(
    ledger: &Map<String, Value>,
    body: &Value,
    revision: &str,
) -> Result<Value, Error> {
    let bad = Error(400, "invalid request");
    let Some(fields) = body.as_object() else {
        return Err(bad);
    };
    if fields
        .keys()
        .any(|key| !matches!(key.as_str(), "op" | "lane" | "id" | "revision" | "wait_ms"))
        || body.get("lane").is_some_and(|lane| lane != "instinct")
        || body
            .get("wait_ms")
            .is_some_and(|wait| !wait.as_u64().is_some_and(|ms| ms <= 10_000))
    {
        return Err(bad);
    }
    let Some(id) = body["id"].as_str().filter(|id| canonical_uuid(id)) else {
        return Err(bad);
    };
    // Legacy bare UUID keys and rebind/migration require their own dedicated tests.
    if ledger.contains_key(id) {
        return Err(Error(501, "legacy status not implemented in fixture"));
    }
    let turn = ledger
        .get(&format!("instinct:{id}"))
        .ok_or(Error(404, "message not found"))?;
    let app = turn["app_history"] == true;
    let tombstone = app && turn["state"] == "removed";
    if turn["id"] != id
        || turn["lane"] != "instinct"
        || (!tombstone && turn["lane_config"] != json!({"kind":"imessage","endpoint":null}))
    {
        return Err(Error(503, "chat destination is unavailable"));
    }
    if (app && (body["revision"] != revision || turn["reply_revision"] != revision))
        || body
            .get("revision")
            .is_some_and(|supplied| supplied != revision)
    {
        return Err(Error(409, "Destination changed"));
    }
    let Some(state @ ("uncertain" | "pending" | "replied" | "removed" | "failed")) =
        turn["state"].as_str()
    else {
        return Err(Error(503, "chat destination is unavailable"));
    };
    let media = if app {
        &[][..]
    } else {
        let media = super::reply_assets::validate_descriptors(&turn["media"])
            .ok_or(Error(503, "reply media cannot be verified"))?;
        if state == "removed"
            || (!media.is_empty()
                && (state != "replied"
                    || turn["reply_revision"] != revision
                    || turn["reply_guid"].is_null()))
        {
            return Err(Error(
                501,
                "status media or removal behavior not implemented in fixture",
            ));
        }
        media
    };
    let timeline = &turn["timeline"];
    let accepted = timeline
        .get("accepted")
        .filter(|time| time.as_f64().is_some_and(f64::is_finite));
    let dispatched = timeline
        .get("dispatch")
        .filter(|time| time.as_f64().is_some_and(f64::is_finite));
    let mut receipt = json!({"id":id,"lane":"instinct","state":state});
    if app {
        receipt["revision"] = json!(revision);
        if matches!(state, "pending" | "replied") {
            if let Some(time) = accepted {
                receipt["sent_at"] = time.clone();
            }
        }
    } else {
        let text = turn["text"]
            .as_str()
            .ok_or(Error(503, "chat destination is unavailable"))?;
        if !turn["reply"].is_null() && !turn["reply"].is_string() {
            return Err(Error(503, "chat destination is unavailable"));
        }
        receipt["text"] = json!(text);
        receipt["reply"] = turn["reply"].clone();
        receipt["media"] = json!(media);
        if let Some(time) = accepted.or(dispatched) {
            receipt["sent_at"] = time.clone();
        }
    }
    if turn["reply_revision"] == revision
        && accepted.is_some()
        && matches!(state, "pending" | "replied")
    {
        receipt["message_id"] = json!(id);
        if state == "replied"
            && turn["reply"]
                .as_str()
                .is_some_and(|value| !value.is_empty())
        {
            receipt["reply_id"] = json!(format!("{id}:reply"));
        }
    }
    if turn["reply_revision"] == revision && matches!(state, "failed" | "uncertain") {
        // A legacy or malformed row cannot project arbitrary child output.
        if let Ok(failure) =
            serde_json::from_value::<super::send_receipt::Failure>(turn["delivery_failure"].clone())
        {
            if failure.definitive() == (state == "failed") {
                receipt["delivery_failure"] = failure.public();
            }
        }
    }
    Ok(receipt)
}
