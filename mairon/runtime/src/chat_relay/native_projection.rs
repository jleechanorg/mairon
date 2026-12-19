use super::{ledger::canonical_uuid, reconciliation::track_trailer};
use serde_json::{json, Map, Value};

const MAX_TEXT: usize = 64 * 1024;

pub(crate) struct RowView {
    pub(crate) guid: String,
    pub(crate) timestamp: i64,
    pub(crate) from_me: bool,
    pub(crate) text: Option<String>,
    pub(crate) edited: bool,
    pub(crate) retracted: bool,
    pub(crate) quote: Option<Value>,
    pub(crate) reactions: Vec<Value>,
    pub(crate) attachments: Vec<Value>,
}

/// Construct just one client row. The caller restricts the underlying SQL to
/// the exact chat and verified direction. Physical identifiers come only from
/// the observed Messages row; they are never synthesized from app IDs.
pub(crate) fn project(row: RowView, ledger: &Map<String, Value>, revision: &str) -> Value {
    let mut text = row.text.filter(|value| !value.trim().is_empty());
    let tag = text.as_deref().and_then(exact_tag);
    let protected = tag.is_some();
    let held = tag.as_ref().and_then(|tag| {
        if row.from_me != matches!(tag, Tag::Outgoing(_)) {
            return None;
        }
        let id = tag.id();
        let turn = owned(ledger, id, revision)?;
        let pinned = if row.from_me {
            "message_guid"
        } else {
            "reply_guid"
        };
        (turn[pinned] == row.guid).then_some((id, turn))
    });
    // A native reply may not carry a textual tag. In that case, only a
    // uniquely pinned inbound GUID in the same ledger scope may adopt it.
    let pinned_reply = (!row.from_me && !protected)
        .then(|| {
            let mut candidates = ledger.iter().filter_map(|(key, turn)| {
                let id = key.strip_prefix("instinct:")?;
                (turn["reply_guid"] == row.guid && turn["state"] == "replied")
                    .then(|| owned(ledger, id, revision))
                    .flatten()
                    .map(|turn| (id, turn))
            });
            let first = candidates.next()?;
            candidates.next().is_none().then_some(first)
        })
        .flatten();
    let mut view = json!({"guid":row.guid,"ts":row.timestamp,"from_me":row.from_me,"text":null,
        "edited":row.edited,"retracted":row.retracted,"reply_to":row.quote,"turn":null,
        "reactions":row.reactions,"attachments":row.attachments,"origin":"external"});
    if protected {
        // Raw route prompts or unverified peer envelopes must never be
        // returned to the application, even if the saved turn is missing.
        text = None;
    }
    if let Some((id, turn)) = held.or(pinned_reply) {
        if row.from_me {
            view["origin"] = json!("mairon");
            text = turn["text"].as_str().map(str::to_owned);
            view["turn"] = json!({"id":id,"state":turn["state"],"answers":null});
        } else {
            let reply = match &tag {
                Some(Tag::Incoming(_, body)) => Some(body.trim().to_owned()),
                _ => text.take(),
            };
            if let Some(answer) = reply {
                let (clean, track) = track_trailer(&answer);
                text = Some(clean.to_owned());
                if let Some(track) = track.filter(|_| !row.retracted) {
                    view["track"] = json!(track);
                }
            }
            view["turn"] = json!({"id":null,"state":turn["state"],"answers":id});
        }
    }
    if row.retracted {
        text = None;
        view["attachments"] = json!([]);
    }
    if let Some(text) = &mut text {
        if text.len() > MAX_TEXT {
            let mut index = MAX_TEXT;
            while !text.is_char_boundary(index) {
                index -= 1;
            }
            text.truncate(index);
            view["truncated"] = json!(true);
        }
    }
    view["text"] = json!(text);
    view
}

pub(crate) fn placeholder(id: &str, ledger: &Map<String, Value>, revision: &str) -> Option<Value> {
    let turn = owned(ledger, id, revision)?;
    if !turn["message_guid"].is_null() {
        return None;
    }
    let text = turn["text"]
        .as_str()
        .filter(|body| !body.trim().is_empty() && body.len() <= MAX_TEXT)?;
    let ts = turn["timeline"]["dispatch"]
        .as_f64()
        .or_else(|| turn["timeline"]["accepted"].as_f64())
        .filter(|value| value.is_finite() && *value >= 0.0)?;
    Some(
        json!({"guid":format!("turn:{id}"),"ts":(ts*1000.0) as i64,"from_me":true,
        "text":text,"reply_to":null,"reactions":[],"attachments":[],"edited":false,"retracted":false,
        "origin":"mairon","turn":{"id":id,"state":turn["state"],"answers":null}}),
    )
}

fn owned<'a>(ledger: &'a Map<String, Value>, id: &str, revision: &str) -> Option<&'a Value> {
    if !canonical_uuid(id) || ledger.contains_key(id) {
        return None;
    }
    let turn = ledger.get(&format!("instinct:{id}"))?;
    (turn["id"] == id
        && turn["lane"] == "instinct"
        && turn["reply_revision"] == revision
        && turn["lane_config"] == json!({"kind":"imessage","endpoint":null})
        && matches!(
            turn["state"].as_str(),
            Some("pending" | "uncertain" | "replied" | "failed")
        ))
    .then_some(turn)
}

pub(crate) fn logical_hint(text: &str) -> Option<String> {
    exact_tag(text).map(|tag| tag.id().to_owned())
}

enum Tag {
    Outgoing(String),
    Incoming(String, String),
}
impl Tag {
    fn id(&self) -> &str {
        match self {
            Self::Outgoing(id) | Self::Incoming(id, _) => id,
        }
    }
}
fn exact_tag(text: &str) -> Option<Tag> {
    let first = text.lines().next()?.trim();
    let (prefix, rest) = first.split_once(char::is_whitespace)?;
    if !prefix.eq_ignore_ascii_case("MAIRON") {
        return None;
    }
    if let Some((id, _)) = rest.split_once('|') {
        let id = id.trim().to_ascii_lowercase();
        let (_, body) = text.split_once('|')?;
        return canonical_uuid(&id).then_some(Tag::Incoming(id, body.to_owned()));
    }
    let id = rest.trim().to_ascii_lowercase();
    canonical_uuid(&id).then_some(Tag::Outgoing(id))
}

#[cfg(test)]
mod tests {
    use super::*;
    const ID: &str = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
    fn row(guid: &str, from_me: bool, text: String) -> RowView {
        RowView {
            guid: guid.into(),
            timestamp: 20,
            from_me,
            text: Some(text),
            edited: false,
            retracted: false,
            quote: None,
            reactions: vec![],
            attachments: vec![],
        }
    }
    #[test]
    fn replay_shows_only_pinned_scoped_draft_and_actual_reply() {
        let turns = json!({(format!("instinct:{ID}")):{"id":ID,"lane":"instinct","text":"Held draft", "state":"replied","reply_revision":"paired","lane_config":{"kind":"imessage","endpoint":null},"message_guid":"outbound","reply_guid":"inbound","timeline":{"dispatch":1}}});
        let ledger = turns.as_object().unwrap();
        let raw = format!("MAIRON {ID}\nPrivate route directive\n\nHeld draft");
        let sent = project(row("outbound", true, raw.clone()), ledger, "paired");
        assert_eq!(sent["text"], "Held draft");
        assert_eq!(sent["turn"]["id"], ID);
        assert!(
            project(row("another-guid", true, raw.clone()), ledger, "paired")["text"].is_null()
        );
        assert!(project(row("outbound", true, raw), ledger, "new-pairing")["text"].is_null());
        let answer = project(
            row(
                "inbound",
                false,
                format!("MAIRON {ID} | Real answer\nTrack: evidence-01"),
            ),
            ledger,
            "paired",
        );
        assert_eq!(answer["text"], "Real answer");
        assert_eq!(answer["turn"]["answers"], ID);
        assert_eq!(answer["track"], "evidence-01");
        let reply = project(
            row("inbound", false, "Native plain reply".into()),
            ledger,
            "paired",
        );
        assert_eq!(reply["turn"]["answers"], ID);
        assert!(placeholder(ID, ledger, "paired").is_none());
    }
}
