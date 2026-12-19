use serde_json::Value;
use std::collections::HashSet;

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    InvalidRecord,
    Ambiguous,
}

// These details come from the held turn, never from the new status request.
// The exact lane and original body stop a same-ID marker in a different
// conversation from becoming the anchor for this turn.
pub(crate) struct Turn<'a> {
    pub(crate) lane: &'a str,
    pub(crate) id: &'a str,
    pub(crate) text: &'a str,
}

#[derive(Debug, Eq, PartialEq)]
pub(crate) struct Reply {
    pub(crate) provider_message_id: String,
    pub(crate) text: String,
}

impl Turn<'_> {
    pub(crate) fn outbound(&self) -> String {
        format!(
            "MAIRON-DIRECT lane={} id={}\n{}\n\nIf you reply, begin with the exact line MAIRON-REPLY {}. Keep the reply scoped to this work item.",
            self.lane, self.id, self.text, self.id
        )
    }
}

pub(crate) fn from_structured_read(
    output: &[u8],
    nonce: &str,
    held: &Turn<'_>,
) -> Result<Option<Reply>, Error> {
    if nonce.len() != 32 || !nonce.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(Error::InvalidRecord);
    }
    let output = std::str::from_utf8(output).map_err(|_| Error::InvalidRecord)?;
    let mut frames = output
        .lines()
        .filter_map(|line| line.strip_prefix("DOT_READ_MESSAGES "));
    let frame = frames.next().ok_or(Error::InvalidRecord)?;
    if frames.next().is_some() {
        return Err(Error::Ambiguous);
    }
    let payload = frame
        .strip_prefix(nonce)
        .and_then(|frame| frame.strip_prefix(' '))
        .ok_or(Error::InvalidRecord)?;
    let decoded: Value = serde_json::from_str(payload).map_err(|_| Error::InvalidRecord)?;
    let messages = decoded["messages"].as_array().ok_or(Error::InvalidRecord)?;
    if messages.len() > 512 || messages.iter().any(|row| !row.is_object()) {
        return Err(Error::InvalidRecord);
    }
    let expected = held.outbound().replace("\r\n", "\n");
    let mut anchors = messages.iter().enumerate().filter(|(_, message)| {
        typed(message, "user")
            && message["text"]
                .as_str()
                .is_some_and(|s| s.replace("\r\n", "\n") == expected)
    });
    let Some((index, anchor)) = anchors.next() else {
        return Ok(None);
    };
    if anchors.next().is_some() {
        return Err(Error::Ambiguous);
    }
    let anchor_id = message_id(anchor).ok_or(Error::InvalidRecord)?;
    let marker = format!("MAIRON-REPLY {}", held.id);
    let mut matching = None;
    let mut ids = HashSet::new();
    for (position, message) in messages.iter().enumerate() {
        let Some(id) = message_id(message) else {
            continue;
        };
        if !ids.insert(id) {
            return Err(Error::Ambiguous);
        }
        if position <= index || id == anchor_id || !typed(message, "assistant") {
            continue;
        }
        let Some(text) = message["text"].as_str() else {
            continue;
        };
        let Some((head, body)) = text.split_once('\n') else {
            continue;
        };
        if head.trim_end_matches('\r') != marker || body.trim().is_empty() {
            continue;
        }
        if let (Some(sent), Some(replied)) =
            (anchor["timestamp"].as_f64(), message["timestamp"].as_f64())
        {
            if replied < sent {
                return Err(Error::Ambiguous);
            }
        }
        if matching.is_some() {
            return Err(Error::Ambiguous);
        }
        matching = Some(Reply {
            provider_message_id: id.to_owned(),
            text: body.trim().to_owned(),
        });
    }
    Ok(matching)
}

fn typed(row: &Value, who: &str) -> bool {
    row["role"] == who && row["sender"] == who
}

fn message_id(row: &Value) -> Option<&str> {
    row["message_id"]
        .as_str()
        .filter(|id| !id.trim().is_empty() && id.len() <= 512 && !id.chars().any(char::is_control))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    const NONCE: &str = "deadbeefdeadbeefdeadbeefdeadbeef";

    fn frame(messages: Vec<Value>) -> String {
        format!(
            "DOT_READ_MESSAGES {NONCE} {}\n",
            json!({"messages":messages})
        )
    }

    fn msg(id: &str, role: &str, text: &str, timestamp: u64) -> Value {
        json!({"message_id":id,"role":role,"sender":role,"text":text,"timestamp":timestamp})
    }

    fn turn() -> Turn<'static> {
        Turn {
            lane: "fixture-dot",
            id: "3fa85f64-5717-4562-b3fc-2c963f66afa6",
            text: "Exact fixture draft",
        }
    }

    #[test]
    fn requires_exact_held_draft_and_assistant_record_after_unique_anchor() {
        let turn = turn();
        let body = format!("MAIRON-REPLY {}\nSynthetic reply", turn.id);
        let anchor = msg("sent-1", "user", &turn.outbound(), 2);
        let prior = msg("old-1", "assistant", &body, 1);
        let wrong_role = msg("user-2", "user", &body, 3);
        let wrong_lane = msg(
            "sent-9",
            "user",
            &turn.outbound().replace("lane=fixture-dot", "lane=other"),
            2,
        );
        let quoted = msg("reply-2", "assistant", &format!("Quoted:\n{body}"), 3);
        let valid = msg("reply-1", "assistant", &body, 4);
        assert_eq!(
            from_structured_read(
                frame(vec![prior.clone(), wrong_lane, valid.clone()]).as_bytes(),
                NONCE,
                &turn
            ),
            Ok(None)
        );
        assert_eq!(
            from_structured_read(
                frame(vec![
                    prior,
                    anchor.clone(),
                    wrong_role,
                    quoted,
                    valid.clone()
                ])
                .as_bytes(),
                NONCE,
                &turn
            ),
            Ok(Some(Reply {
                provider_message_id: "reply-1".into(),
                text: "Synthetic reply".into()
            }))
        );
        let second = msg("reply-3", "assistant", &body, 5);
        assert_eq!(
            from_structured_read(
                frame(vec![anchor.clone(), valid, second]).as_bytes(),
                NONCE,
                &turn
            ),
            Err(Error::Ambiguous)
        );
        assert_eq!(
            from_structured_read(
                frame(vec![anchor, msg("reply-4", "assistant", &body, 1)]).as_bytes(),
                NONCE,
                &turn
            ),
            Err(Error::Ambiguous)
        );
    }

    #[test]
    fn refuses_nonce_reuse_wrong_nonce_and_invalid_message_list() {
        let turn = turn();
        let good = frame(vec![]);
        assert_eq!(
            from_structured_read(good.as_bytes(), "feedfacefeedfacefeedfacefeedface", &turn),
            Err(Error::InvalidRecord)
        );
        assert_eq!(
            from_structured_read(format!("{good}{good}").as_bytes(), NONCE, &turn),
            Err(Error::Ambiguous)
        );
        assert_eq!(
            from_structured_read(frame(vec![json!("not-an-object")]).as_bytes(), NONCE, &turn),
            Err(Error::InvalidRecord)
        );
    }
}
