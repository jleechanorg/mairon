//! Decode provider capabilities once for both discovery and admission. Missing
//! legacy fields use their historical defaults; malformed fields never expand
//! what the bridge advertises or accepts.
use serde_json::{json, Value};

const KINDS: [&str; 3] = ["image", "video", "file"];

pub(crate) struct Capabilities {
    pub(crate) busy: bool,
    pub(crate) threaded: bool,
    pub(crate) limit: u64,
    pub(crate) kinds: Vec<&'static str>,
}

impl Capabilities {
    pub(crate) fn from_ping(raw: &Value) -> Self {
        let (limit, kinds) = if raw["attachments"] == true {
            let kinds = match raw.get("attachment_kinds") {
                None => KINDS.to_vec(),
                Some(value) => value
                    .as_array()
                    .filter(|kinds| kinds.iter().all(Value::is_string))
                    .map(|incoming| {
                        KINDS
                            .iter()
                            .copied()
                            .filter(|kind| {
                                incoming
                                    .iter()
                                    .any(|candidate| candidate.as_str() == Some(*kind))
                            })
                            .collect()
                    })
                    .unwrap_or_default(),
            };
            let limit = if kinds.is_empty() {
                0
            } else if raw["multiple_attachments"] != true {
                1
            } else {
                raw.get("max_attachments").map_or(10, |value| {
                    value.as_u64().filter(|n| (1..=20).contains(n)).unwrap_or(1)
                })
            };
            (limit, kinds)
        } else {
            (0, Vec::new())
        };
        Self {
            busy: raw["busy"] == true,
            threaded: raw["threaded_replies"] == true,
            limit,
            kinds,
        }
    }
    pub(crate) fn write_wire(&self, wire: &mut Value) {
        wire["busy"] = json!(self.busy);
        wire["threaded_replies"] = json!(self.threaded);
        wire["attachments"] = json!(self.limit > 0);
        wire["multiple_attachments"] = json!(self.limit > 1);
        wire["max_attachments"] = json!(self.limit);
        wire["attachment_kinds"] = json!(self.kinds);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn omitted_limits_are_legacy_defaults_and_malformed_limits_do_not_gain_capability() {
        let mut raw = json!({"attachments":true,"multiple_attachments":true});
        assert_eq!(Capabilities::from_ping(&raw).limit, 10);
        raw["max_attachments"] = json!("many");
        let one = Capabilities::from_ping(&raw);
        assert_eq!(one.limit, 1);
        let mut wire = json!({});
        one.write_wire(&mut wire);
        assert_eq!(wire["max_attachments"], 1);
        assert_eq!(Capabilities::from_ping(&wire).limit, 1);
        raw["attachment_kinds"] = json!(["image", true]);
        let none = Capabilities::from_ping(&raw);
        none.write_wire(&mut wire);
        assert_eq!(wire["attachments"], false);
        assert!(none.kinds.is_empty());
        assert_eq!(Capabilities::from_ping(&wire).limit, 0);
    }
}
