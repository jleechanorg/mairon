use hmac::{Hmac, Mac};
use serde_json::Value;
use sha2::Sha256;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct InvalidThread;

#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) struct Cursor {
    pub row_id: i64,
    pub digest: String,
}

impl Cursor {
    pub(crate) fn from_wire(value: &str) -> Result<Self, InvalidThread> {
        let mut pieces = value.split(':');
        if pieces.next() != Some("v3") {
            return Err(InvalidThread);
        }
        let row = pieces.next().ok_or(InvalidThread)?;
        let digest = pieces.next().ok_or(InvalidThread)?;
        if pieces.next().is_some()
            || !(1..=15).contains(&row.len())
            || !row.bytes().all(|b| b.is_ascii_digit())
            || digest.len() != 16
            || !digest
                .bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        {
            return Err(InvalidThread);
        }
        Ok(Self {
            row_id: row.parse().map_err(|_| InvalidThread)?,
            digest: digest.to_owned(),
        })
    }

    pub(crate) fn wire(&self) -> String {
        format!("v3:{}:{}", self.row_id, self.digest)
    }
}

pub(crate) const SCOPE_RECEIPTS: &str = "scope-receipts-v1";

#[derive(Debug, PartialEq, Eq)]
pub(crate) struct ThreadQuery {
    pub after: Option<Cursor>,
    pub before: Option<Cursor>,
    pub limit: usize,
    pub wait_ms: u64,
    pub scope_receipts: bool,
}

impl ThreadQuery {
    pub(crate) fn parse(value: &Value) -> Result<Self, InvalidThread> {
        let body = value.as_object().ok_or(InvalidThread)?;
        if body.keys().any(|k| {
            !matches!(
                k.as_str(),
                "op" | "lane" | "after" | "before" | "limit" | "wait_ms" | "transcript_contract"
            )
        }) || body.get("op").and_then(Value::as_str) != Some("thread")
            || body.get("lane").is_some_and(|lane| lane != "instinct")
        {
            return Err(InvalidThread);
        }
        if body.get("transcript_contract").is_some_and(|value| {
            !value.is_null()
                && value
                    .as_str()
                    .is_none_or(|contract| contract.chars().count() > 64)
        }) {
            return Err(InvalidThread);
        }
        let cursor = |name| match body.get(name) {
            None | Some(Value::Null) => Ok(None),
            Some(value) => Cursor::from_wire(value.as_str().ok_or(InvalidThread)?).map(Some),
        };
        let after = cursor("after")?;
        let before = cursor("before")?;
        let limit = body
            .get("limit")
            .map_or(Some(100), Value::as_u64)
            .ok_or(InvalidThread)?;
        let wait_ms = body
            .get("wait_ms")
            .map_or(Some(0), Value::as_u64)
            .ok_or(InvalidThread)?;
        if !(1..=200).contains(&limit)
            || wait_ms > 10000
            || (wait_ms != 0 && after.is_none())
            || (after.is_some() && before.is_some())
        {
            return Err(InvalidThread);
        }
        Ok(Self {
            after,
            before,
            limit: limit as usize,
            wait_ms,
            scope_receipts: body.get("transcript_contract").and_then(Value::as_str) == Some(SCOPE_RECEIPTS),
        })
    }
}

// This signs the exact byte form used by scripts/mairon_thread.py, not the
// minified encoding from serde_json. Existing clients must not get a new
// namespace, attachment token, or sequence epoch during a process restart.
pub(crate) fn epoch(bearer: &[u8], chat_row: i64, chat_guid: &str) -> String {
    let input = format!(
        "{{\"chat_guid\": {}, \"chat_rowid\": {chat_row}, \"epoch\": 1}}",
        py_json_string(chat_guid)
    );
    sign_hex(bearer, input.as_bytes())
}

pub(crate) fn attachment_token(bearer: &[u8], guid: &str, row: i64) -> String {
    sign_hex(bearer, format!("{guid}:{row}").as_bytes())[..32].to_owned()
}

pub(crate) fn sign_hex(key: &[u8], input: &[u8]) -> String {
    let mut digest = Hmac::<Sha256>::new_from_slice(key).expect("HMAC accepts any key length");
    digest.update(input);
    digest
        .finalize()
        .into_bytes()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn py_json_string(text: &str) -> String {
    use std::fmt::Write;
    let mut result = String::from("\"");
    for c in text.chars() {
        match c {
            '"' => result.push_str("\\\""),
            '\\' => result.push_str("\\\\"),
            '\n' => result.push_str("\\n"),
            '\r' => result.push_str("\\r"),
            '\t' => result.push_str("\\t"),
            '\u{8}' => result.push_str("\\b"),
            '\u{c}' => result.push_str("\\f"),
            ' '..='~' => result.push(c),
            rest => {
                let mut units = [0u16; 2];
                for unit in rest.encode_utf16(&mut units) {
                    write!(result, "\\u{unit:04x}").unwrap();
                }
            }
        }
    }
    result.push('"');
    result
}

pub(crate) fn python_sorted_json(value: &Value) -> String {
    match value {
        Value::String(s) => py_json_string(s),
        Value::Object(map) => {
            let mut keys = map.keys().collect::<Vec<_>>();
            keys.sort();
            let contents = keys
                .into_iter()
                .map(|key| format!("{}: {}", py_json_string(key), python_sorted_json(&map[key])))
                .collect::<Vec<_>>()
                .join(", ");
            format!("{{{contents}}}")
        }
        Value::Array(items) => format!(
            "[{}]",
            items
                .iter()
                .map(python_sorted_json)
                .collect::<Vec<_>>()
                .join(", ")
        ),
        other => other.to_string(),
    }
}
