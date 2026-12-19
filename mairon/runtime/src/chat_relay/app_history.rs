use super::{
    ledger::{canonical_uuid, Ledger},
    thread_codec::{python_sorted_json, sign_hex},
};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

const BUDGET: usize = 1536 * 1024;

#[derive(Debug, Eq, PartialEq)]
pub(crate) struct Error(pub u16, pub &'static str);

pub(crate) fn instinct_revision(bearer: &[u8], peer: &str) -> String {
    let lane = json!({"id":"instinct","kind":"imessage","name":"Instinct","peer":peer});
    sign_hex(bearer, python_sorted_json(&lane).as_bytes())
}

pub(crate) fn read(
    ledger: &Map<String, Value>,
    body: &Value,
    revision: &str,
    bearer: &[u8],
) -> Result<Value, Error> {
    let request = body.as_object().ok_or(Error(400, "invalid request"))?;
    if request
        .keys()
        .any(|k| !matches!(k.as_str(), "op" | "lane" | "revision" | "cursor"))
        || request.get("lane").and_then(Value::as_str) != Some("instinct")
        || request.get("op").and_then(Value::as_str) != Some("app_history")
    {
        return Err(Error(400, "invalid request"));
    }
    let supplied = request
        .get("revision")
        .and_then(Value::as_str)
        .ok_or(Error(400, "invalid request"))?;
    let cursor = request
        .get("cursor")
        .map(|v| v.as_str().ok_or(Error(400, "invalid request")))
        .transpose()?;
    if supplied != revision {
        return Err(Error(409, "Destination changed"));
    }
    page(ledger, revision, cursor, bearer)
}

pub(crate) fn remove(ledger: &Ledger, body: &Value, revision: &str) -> Result<Value, Error> {
    let request = body.as_object().ok_or(Error(400, "invalid request"))?;
    if request
        .keys()
        .any(|k| !matches!(k.as_str(), "op" | "lane" | "revision" | "id"))
        || body["lane"] != "instinct"
        || body["op"] != "app_remove"
    {
        return Err(Error(400, "invalid request"));
    }
    let supplied = body["revision"]
        .as_str()
        .ok_or(Error(400, "invalid request"))?;
    let id = body["id"]
        .as_str()
        .filter(|id| canonical_uuid(id))
        .ok_or(Error(400, "invalid request"))?;
    if supplied != revision {
        return Err(Error(409, "Destination changed"));
    }
    match ledger.remove_saved(id, revision) {
        Ok(true) => Ok(json!({"revision":revision,"id":id,"state":"removed"})),
        Ok(false) => Err(Error(404, "Saved message not found")),
        Err(_) => Err(Error(503, "Saved history is unavailable")),
    }
}

pub(crate) fn app_history_entry(turn: &Value) -> Result<Option<Value>, Error> {
    let unavailable = Error(503, "Saved history is unavailable");
    let state = turn["state"].as_str().unwrap_or_default();
    let removed = state == "removed";
    let accepted = turn["timeline"]
        .get("accepted")
        .filter(|v| v.as_f64().is_some_and(f64::is_finite));
    let Some(accepted) = accepted else {
        return if removed { Err(unavailable) } else { Ok(None) };
    };
    if !removed && !matches!(state, "pending" | "replied") {
        return Ok(None);
    }
    let kind = turn["reply_to"]["kind"].as_str();
    let parent = turn["reply_to"]["id"].as_str();
    let parent = if kind == Some("reply_id") {
        parent.map(|id| id.strip_suffix(":reply").unwrap_or(id))
    } else {
        parent
    };
    let mut entry = json!({"id":turn["id"],"accepted_at":accepted,"parent_id":parent,"parent_kind":kind,
                           "state": if removed { "removed" } else { "accepted" }});
    if !removed {
        let text = turn["text"]
            .as_str()
            .filter(|s| !s.trim().is_empty() && s.chars().count() <= 12000)
            .ok_or(Error(503, "Saved history is unavailable"))?;
        let answer = if state == "replied" && !turn["reply"].is_null() {
            Some(
                turn["reply"]
                    .as_str()
                    .filter(|s| s.len() <= 65536)
                    .ok_or(unavailable)?,
            )
        } else {
            None
        };
        entry["text"] = json!(text);
        entry["answer"] = json!(answer);
    }
    Ok(Some(entry))
}

fn page(
    ledger: &Map<String, Value>,
    revision: &str,
    cursor: Option<&str>,
    bearer: &[u8],
) -> Result<Value, Error> {
    let mut entries = Vec::new();
    for (key, turn) in ledger {
        let Some(id) = turn["id"].as_str() else {
            continue;
        };
        if turn["app_history"] == true
            && turn["lane"] == "instinct"
            && turn["reply_revision"] == revision
            && key.strip_prefix("instinct:") == Some(id)
        {
            if let Some(entry) = app_history_entry(turn)? {
                entries.push(entry);
            }
        }
    }
    entries.sort_by(|a, b| {
        a["accepted_at"]
            .as_f64()
            .unwrap()
            .total_cmp(&b["accepted_at"].as_f64().unwrap())
            .then_with(|| a["id"].as_str().cmp(&b["id"].as_str()))
    });
    let wire = entries.iter().map(python_sorted_json).collect::<Vec<_>>();
    let mut digest = Sha256::new();
    digest.update(revision.as_bytes());
    for bytes in &wire {
        if bytes.len() + 1024 > BUDGET {
            return Err(Error(503, "Saved history is unavailable"));
        }
        digest.update(bytes.as_bytes());
        digest.update([0]);
    }
    let snapshot: String = digest
        .finalize()
        .iter()
        .map(|n| format!("{n:02x}"))
        .collect();
    let token = |sha, offset| {
        format!(
            "{sha}.{offset}.{}",
            sign_hex(bearer, format!("{revision}:{sha}:{offset}").as_bytes())
        )
    };
    let start: usize = if let Some(cursor) = cursor {
        let fields = cursor.split('.').collect::<Vec<_>>();
        if fields.len() != 3
            || !lower_hex_64(fields[0])
            || !lower_hex_64(fields[2])
            || !(1..=12).contains(&fields[1].len())
            || !fields[1].bytes().all(|b| b.is_ascii_digit())
        {
            return Err(Error(400, "invalid request"));
        }
        let start = fields[1]
            .parse()
            .map_err(|_| Error(400, "invalid request"))?;
        let want = token(fields[0], start);
        let matches = want.len() == cursor.len()
            && want
                .bytes()
                .zip(cursor.bytes())
                .fold(0u8, |n, (a, b)| n | (a ^ b))
                == 0;
        if !matches || fields[0] != snapshot || start == 0 || start >= entries.len() {
            return Err(Error(409, "Saved history changed"));
        }
        start
    } else {
        0
    };
    let mut end = start;
    let mut used = 1024;
    while end < entries.len() && used + wire[end].len() + 2 <= BUDGET {
        used += wire[end].len() + 2;
        end += 1;
    }
    let response = json!({"revision":revision,"snapshot":snapshot,"entries":&entries[start..end],
                          "next": (end < entries.len()).then(|| token(&snapshot, end))});
    if python_sorted_json(&response).len() > BUDGET {
        return Err(Error(503, "Saved history is unavailable"));
    }
    Ok(response)
}

fn lower_hex_64(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}
