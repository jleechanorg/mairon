use serde_json::Value;
use std::{ffi::OsString, path::Path};

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Error {
    InvalidChat,
    InvalidText,
    MalformedHistory,
}

// Keep delivery on the installed, supported imsg CLI. Build argv, never shell
// strings. A real launch adapter may use only the fixed installed executable and
// a chat row resolved from the authenticated owner's exact one-to-one peer.
pub(crate) fn send_argv(
    chat: i64,
    text: &str,
    attachment: Option<&Path>,
) -> Result<Vec<OsString>, Error> {
    if chat <= 0 {
        return Err(Error::InvalidChat);
    }
    if (text.is_empty() && attachment.is_none()) || text.contains('\0') {
        return Err(Error::InvalidText);
    }
    let mut arguments = vec![
        "send".into(),
        "--chat-id".into(),
        chat.to_string().into(),
        "--service".into(),
        "imessage".into(),
        "--text".into(),
        text.into(),
    ];
    if let Some(file) = attachment {
        arguments.extend(["--file".into(), file.as_os_str().to_owned()]);
    }
    arguments.push("--json".into());
    Ok(arguments)
}

pub(crate) fn history_argv(chat: i64) -> Result<Vec<OsString>, Error> {
    if chat <= 0 {
        return Err(Error::InvalidChat);
    }
    Ok(vec![
        "history".into(),
        "--chat-id".into(),
        chat.to_string().into(),
        "--limit".into(),
        "100".into(),
        "--attachments".into(),
        "--json".into(),
    ])
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) struct TaggedReply {
    pub text: String,
    pub attachment_ids: Vec<String>,
    pub saw_attachments: bool,
}

/// A bounded history fetch may contain rows for both directions. Only an
/// exact from-peer reply tagged with THIS turn can resolve its pending row.
/// Media IDs are not path authority: the file-serving layer must independently
/// scope exact chat/turn and verify the attachment root like the Python relay.
pub(crate) fn tagged_reply(
    output: &[u8],
    peer: &str,
    id: &str,
) -> Result<Option<TaggedReply>, Error> {
    if output.len() > (8 << 20) {
        return Err(Error::MalformedHistory);
    }
    let lines = std::str::from_utf8(output).map_err(|_| Error::MalformedHistory)?;
    for (offset, line) in lines.lines().filter(|l| !l.trim().is_empty()).enumerate() {
        if offset >= 100 {
            return Err(Error::MalformedHistory);
        }
        let row: Value = serde_json::from_str(line).map_err(|_| Error::MalformedHistory)?;
        if row["is_from_me"] != false || row["sender"].as_str() != Some(peer) {
            continue;
        }
        let Some(payload) = row["text"]
            .as_str()
            .and_then(|t| t.trim().strip_prefix("MAIRON"))
        else {
            continue;
        };
        if !payload.starts_with(char::is_whitespace) {
            continue;
        }
        let Some((candidate, answer)) = payload.split_once('|') else {
            continue;
        };
        let answer = answer.trim();
        if !candidate.trim().eq_ignore_ascii_case(id) || answer.is_empty() {
            continue;
        }
        let mut attachment_ids = Vec::new();
        let saw_attachments = match row.get("attachments") {
            None | Some(Value::Null) => false,
            Some(Value::Array(items)) => !items.is_empty(),
            Some(_) => true,
        };
        if let Some(files) = row["attachments"].as_array() {
            for file in files {
                let value = file.get("guid").or_else(|| file.get("id"));
                if file
                    .get("path")
                    .or_else(|| file.get("filename"))
                    .and_then(Value::as_str)
                    .is_none()
                {
                    continue;
                }
                if let Some(id) = value.and_then(|value| match value {
                    Value::String(s) if !s.is_empty() => Some(s.clone()),
                    Value::Number(n) if n.is_i64() || n.is_u64() => Some(n.to_string()),
                    _ => None,
                }) {
                    attachment_ids.push(id);
                }
            }
        }
        return Ok(Some(TaggedReply {
            text: answer.to_owned(),
            attachment_ids,
            saw_attachments,
        }));
    }
    Ok(None)
}
