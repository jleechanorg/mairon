use super::ledger::canonical_uuid;
use serde_json::{json, Map, Value};

#[derive(Clone, Debug, Eq, PartialEq)]
pub(crate) struct Parent {
    id: String,
    side: Side,
}
#[derive(Clone, Debug, Eq, PartialEq)]
enum Side {
    Message,
    Answer,
}

impl Parent {
    pub(crate) fn parse(raw: &Value) -> Option<Self> {
        if raw.as_object()?.len() != 3 || raw["lane"] != "instinct" {
            return None;
        }
        let target = raw["id"].as_str()?;
        let (side, id) = match raw["kind"].as_str()? {
            "message_id" => (Side::Message, target),
            "reply_id" => (Side::Answer, target.strip_suffix(":reply")?),
            _ => return None,
        };
        canonical_uuid(id).then(|| Self {
            id: id.to_owned(),
            side,
        })
    }

    pub(crate) fn wire(&self) -> Value {
        match self.side {
            Side::Message => json!({"id":self.id,"kind":"message_id","lane":"instinct"}),
            Side::Answer => {
                json!({"id":format!("{}:reply",self.id),"kind":"reply_id","lane":"instinct"})
            }
        }
    }

    pub(crate) fn matches(
        &self,
        rows: &Map<String, Value>,
        child: &str,
        revision: &str,
        dispatch: f64,
    ) -> bool {
        self.matches_scope(rows, child, revision, dispatch, true)
    }

    pub(crate) fn matches_scope(
        &self,
        rows: &Map<String, Value>,
        child: &str,
        revision: &str,
        dispatch: f64,
        app_only: bool,
    ) -> bool {
        if self.id == child || rows.contains_key(&self.id) {
            return false;
        }
        let Some(parent) = rows.get(&format!("instinct:{}", self.id)) else {
            return false;
        };
        if parent["id"] != self.id
            || parent["lane"] != "instinct"
            || (app_only && parent["app_history"] != true)
            || parent["reply_revision"] != revision
            || parent["lane_config"] != json!({"kind":"imessage","endpoint":null})
            || !matches!(parent["state"].as_str(), Some("pending" | "replied"))
            || !parent["timeline"]["accepted"]
                .as_f64()
                .is_some_and(|stamp| stamp.is_finite() && stamp >= 0.0 && stamp <= dispatch)
        {
            return false;
        }
        match self.side {
            Side::Message => true,
            Side::Answer => {
                parent["state"] == "replied"
                    && parent["reply"]
                        .as_str()
                        .is_some_and(|response| !response.trim().is_empty())
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chat_relay::{
        ledger::{Error, Ledger, Reservation},
        lifecycle::Owner,
    };
    use std::{
        fs,
        os::unix::fs::DirBuilderExt,
        time::{SystemTime, UNIX_EPOCH},
    };
    const PARENT: &str = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
    const CHILD: &str = "5eba3ff3-a664-4c02-9b3f-b462897aa039";
    const REV: &str = "a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1a3b1";

    #[test]
    fn exact_server_issued_parent_is_reserved_once_and_survives_reacquire() {
        let root = crate::chat_relay::tests::fixture_temp_root().join(format!(
            "mairon-parent-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        struct Cleanup(std::path::PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        let owner = Owner::acquire(&root).unwrap();
        let ledger = Ledger::new(&root);
        let message =
            Parent::parse(&json!({"lane":"instinct","kind":"message_id","id":PARENT})).unwrap();
        let answer = Parent::parse(
            &json!({"lane":"instinct","kind":"reply_id","id":format!("{PARENT}:reply")}),
        )
        .unwrap();
        assert!(Parent::parse(&json!({"lane":"other","kind":"message_id","id":PARENT})).is_none());
        assert!(Parent::parse(&json!({"lane":"instinct","kind":"reply_id","id":PARENT})).is_none());
        assert_eq!(
            ledger.reserve_with_parent(CHILD, "followup", REV, 4.0, true, Some(&message)),
            Err(Error::Conflict)
        );
        let Reservation::Reserved(held) = ledger.reserve(PARENT, "first", REV, 1.0, true).unwrap()
        else {
            panic!("fresh parent")
        };
        assert_eq!(
            ledger.reserve_with_parent(CHILD, "followup", REV, 4.0, true, Some(&message)),
            Err(Error::Conflict)
        );
        ledger.mark_accepted(held, 2.0).unwrap();
        assert_eq!(
            ledger.reserve_with_parent(CHILD, "followup", REV, 4.0, true, Some(&answer)),
            Err(Error::Conflict)
        );
        ledger
            .record_plain_reply(PARENT, REV, "an answer", None, 3.0)
            .unwrap();
        assert!(matches!(
            ledger.reserve_with_parent(CHILD, "followup", REV, 4.0, true, Some(&answer)),
            Ok(Reservation::Reserved(_))
        ));
        assert_eq!(
            ledger.reserve_with_parent(CHILD, "followup", REV, 4.0, true, Some(&message)),
            Err(Error::Conflict)
        );
        drop(owner);
        let _owner = Owner::acquire(&root).unwrap();
        let ledger = Ledger::new(&root);
        assert!(
            matches!(ledger.reserve_with_parent(CHILD,"followup",REV,5.0,true,Some(&answer)),Ok(Reservation::Existing(row)) if row["reply_to"]==answer.wire())
        );
        assert_eq!(
            ledger.reserve_with_parent(PARENT, "new", REV, 5.0, true, Some(&message)),
            Err(Error::Conflict)
        );
    }
    #[test]
    fn legacy_parent_cannot_expand_the_native_app_parent_scope() {
        let old = json!({"id":PARENT,"lane":"instinct","lane_config":{"kind":"imessage","endpoint":null},"state":"pending","reply_revision":REV,"timeline":{"accepted":2}});
        let parent =
            Parent::parse(&json!({"lane":"instinct","kind":"message_id","id":PARENT})).unwrap();
        let mut holds = Map::new();
        holds.insert(format!("instinct:{PARENT}"), old);
        assert!(parent.matches_scope(&holds, CHILD, REV, 4.0, false));
        assert!(!parent.matches(&holds, CHILD, REV, 4.0));
        assert!(!parent.matches_scope(&holds, CHILD, "old revision", 4.0, false));
        assert!(!parent.matches_scope(&holds, PARENT, REV, 4.0, false));
    }
}
