use super::{
    chat_upload,
    destinations::Destination,
    imsg_contract, imsg_process,
    ledger::{self, Ledger},
    lifecycle::Profile,
    messages, send_receipt,
};
use std::{
    ffi::OsString,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    Invalid,
    Destination,
    Adapter,
    Ledger(ledger::Error),
}

/// The ordinary app's authenticated plain send, bound before reservation to a
/// single known Messages chat and held pairing revision. No CLI or login job
/// calls this while the full production listener is still gated.
pub(crate) struct Prepared<'a> {
    program: PathBuf,
    profile: &'a Profile,
    database: PathBuf,
    peer: String,
    chat: i64,
    arguments: Vec<OsString>,
    id: String,
    text: String,
    revision: String,
    from_app: bool,
    staged: Option<chat_upload::Staged>,
    upload_signature: serde_json::Value,
}

#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
const IMSG: &str = "/opt/homebrew/Cellar/imsg/0.5.0/bin/imsg";
#[cfg(all(target_os = "macos", not(target_arch = "aarch64")))]
const IMSG: &str = "/usr/local/Cellar/imsg/0.5.0/bin/imsg";

impl<'a> Prepared<'a> {
    #[cfg(target_os = "macos")]
    pub(crate) fn for_installed_plain_turn(
        profile: &'a Profile,
        database: &Path,
        peer: &str,
        revision: &str,
        id: &str,
        draft: &str,
        from_app: bool,
    ) -> Result<Self, Error> {
        Self::bind(
            profile,
            database,
            peer,
            Path::new(IMSG),
            revision,
            id,
            draft,
            from_app,
        )
    }

    #[cfg(target_os = "macos")]
    pub(crate) fn for_installed_upload(
        profile: &'a Profile,
        database: &Path,
        state: &Path,
        peer: &str,
        revision: &str,
        id: &str,
        draft: &str,
        upload: &chat_upload::Upload<'_>,
    ) -> Result<Self, Error> {
        Self::bind_native(
            profile,
            database,
            peer,
            Path::new(IMSG),
            revision,
            id,
            draft,
            false,
            Some((state, upload)),
        )
    }

    fn bind(
        profile: &'a Profile,
        database: &Path,
        peer: &str,
        program: &Path,
        revision: &str,
        id: &str,
        draft: &str,
        from_app: bool,
    ) -> Result<Self, Error> {
        Self::bind_native(
            profile, database, peer, program, revision, id, draft, from_app, None,
        )
    }

    fn bind_native(
        profile: &'a Profile,
        database: &Path,
        peer: &str,
        program: &Path,
        revision: &str,
        id: &str,
        draft: &str,
        from_app: bool,
        attachment: Option<(&Path, &chat_upload::Upload<'_>)>,
    ) -> Result<Self, Error> {
        if from_app && attachment.is_some() {
            return Err(Error::Invalid);
        }
        if !ledger::canonical_uuid(id)
            || revision.len() != 64
            || !revision.bytes().all(|b| b.is_ascii_hexdigit())
            || (draft.trim().is_empty() && attachment.is_none())
            || draft.chars().count() > 12_000
            || draft.contains('\0')
        {
            return Err(Error::Invalid);
        }
        if profile.peer().map_err(|_| Error::Destination)?.as_deref() != Some(peer) {
            return Err(Error::Destination);
        }
        let pairing = profile.token().map_err(|_| Error::Destination)?;
        if super::app_history::instinct_revision(pairing.as_bytes(), peer) != revision {
            return Err(Error::Destination);
        }
        inspect_program(program)?;
        let (chat, _) = messages::one_to_one(database, peer).map_err(|_| Error::Destination)?;
        let routes = Destination::read(profile).map_err(|_| Error::Destination)?;
        let payload = outbound(id, draft, &routes);
        let (staged, upload_signature) = match attachment {
            Some((state, _))
                if !profile
                    .matches_path(state)
                    .map_err(|_| Error::Destination)? =>
            {
                return Err(Error::Destination)
            }
            Some((state, upload)) => (
                Some(chat_upload::stage(state, upload).map_err(|_| Error::Adapter)?),
                upload.signature(),
            ),
            None => (None, serde_json::Value::Null),
        };
        let arguments = imsg_contract::send_argv(
            chat,
            &payload,
            staged.as_ref().map(chat_upload::Staged::path),
        )
        .map_err(|_| Error::Invalid)?;
        Ok(Self {
            program: program.to_owned(),
            profile,
            database: database.to_owned(),
            peer: peer.to_owned(),
            chat,
            arguments,
            id: id.to_owned(),
            text: draft.to_owned(),
            revision: revision.to_owned(),
            from_app,
            staged,
            upload_signature,
        })
    }

    /// Atomically reserve before invoking the adapter; an uncertain or failed
    /// exact prior reservation is observed, never sent again.
    pub(crate) fn commit(self, ledger: &Ledger) -> Result<(), Error> {
        self.commit_with_parent(ledger, None)
    }

    pub(crate) fn commit_with_parent(
        self,
        ledger: &Ledger,
        parent: Option<&super::app_parent::Parent>,
    ) -> Result<(), Error> {
        inspect_program(&self.program)?;
        // The profile and Messages chat may have changed while preparing the
        // turn. Never reserve for a stale target or silently pick a new one.
        let pairing = self.profile.token().map_err(|_| Error::Destination)?;
        if self
            .profile
            .peer()
            .map_err(|_| Error::Destination)?
            .as_deref()
            != Some(&self.peer)
            || super::app_history::instinct_revision(pairing.as_bytes(), &self.peer)
                != self.revision
            || messages::one_to_one(&self.database, &self.peer)
                .map_err(|_| Error::Destination)?
                .0
                != self.chat
        {
            return Err(Error::Destination);
        }
        let unix_time = || {
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_or(f64::NAN, |duration| duration.as_secs_f64())
        };
        let _stage_lifetime = &self.staged;
        send_receipt::dispatch_native(
            ledger,
            &self.id,
            &self.text,
            &self.revision,
            self.from_app,
            parent,
            &self.upload_signature,
            unix_time,
            || {
                imsg_process::run(
                    &self.program,
                    &self.arguments,
                    Duration::from_secs(12),
                    64 * 1024,
                )
            },
        )
        .map_err(Error::Ledger)
    }
}

/// Validate the installed plain app shape. App parents are logical links;
/// unported native parents and attachments never degrade into a plain send.
pub(crate) fn plain_shape<'a>(
    body: &'a serde_json::Value,
    from_app: bool,
    revision: &str,
) -> Result<(&'a str, &'a str, Option<super::app_parent::Parent>), super::status::Error> {
    use super::status::Error;
    let fields = body.as_object().ok_or(Error(400, "invalid request"))?;
    let id = body["id"]
        .as_str()
        .filter(|id| ledger::canonical_uuid(id))
        .ok_or(Error(400, "invalid request"))?;
    let draft = body["text"]
        .as_str()
        .filter(|text| {
            !text.trim().is_empty() && text.chars().count() <= 12_000 && !text.contains('\0')
        })
        .ok_or(Error(400, "invalid request"))?;
    if body["op"] != (if from_app { "app_send" } else { "send" })
        || body.get("lane").is_some_and(|lane| lane != "instinct")
        || (from_app && body["lane"] != "instinct")
    {
        return Err(Error(400, "invalid request"));
    }
    if (from_app && body["revision"] != revision)
        || body
            .get("revision")
            .is_some_and(|provided| provided != revision)
    {
        return Err(Error(409, "Destination changed"));
    }
    if fields.keys().any(|key| {
        !matches!(
            key.as_str(),
            "op" | "id" | "lane" | "revision" | "text" | "reply_to"
        )
    }) {
        return Err(Error(422, "attachment or reply target is not implemented"));
    }
    let parent = match body.get("reply_to") {
        None | Some(serde_json::Value::Null) => None,
        Some(raw) if from_app => Some(
            super::app_parent::Parent::parse(raw)
                .ok_or(Error(422, "attachment or reply target is not implemented"))?,
        ),
        Some(_) => return Err(Error(422, "attachment or reply target is not implemented")),
    };
    Ok((id, draft, parent))
}

/// Validate a legacy send, with or without one upload. Both servers accept
/// logical Instinct parents, but neither claims to create an Apple reply edge.
pub(crate) fn legacy_shape<'a>(
    body: &'a serde_json::Value,
    revision: &str,
) -> Result<
    (
        &'a str,
        &'a str,
        Option<super::app_parent::Parent>,
        Option<chat_upload::Upload<'a>>,
    ),
    super::status::Error,
> {
    use super::status::Error;
    let fields = body.as_object().ok_or(Error(400, "invalid request"))?;
    let id = body["id"]
        .as_str()
        .filter(|id| ledger::canonical_uuid(id))
        .ok_or(Error(400, "invalid request"))?;
    let draft = body
        .get("text")
        .map_or(Some(""), serde_json::Value::as_str)
        .filter(|text| text.chars().count() <= 12_000 && !text.contains('\0'))
        .ok_or(Error(400, "invalid request"))?;
    if body["op"] != "send"
        || body.get("lane").is_some_and(|lane| lane != "instinct")
        || fields.keys().any(|key| {
            !matches!(
                key.as_str(),
                "op" | "id"
                    | "lane"
                    | "revision"
                    | "text"
                    | "attachment"
                    | "attachments"
                    | "reply_to"
            )
        })
    {
        return Err(Error(400, "invalid request"));
    }
    if body.get("revision").is_some_and(|sent| sent != revision) {
        return Err(Error(409, "Destination changed"));
    }
    let parent = if body["reply_to"].is_null() {
        None
    } else {
        Some(
            super::app_parent::Parent::parse(&body["reply_to"]).ok_or(Error(
                409,
                "Reply target is invalid or belongs to another lane",
            ))?,
        )
    };
    let mut uploads = chat_upload::parse(body).map_err(|_| Error(400, "invalid request"))?;
    if uploads.len() > 1 {
        return Err(Error(
            422,
            "The current Mac sender accepts only one attachment per message.",
        ));
    }
    if uploads.is_empty() && draft.trim().is_empty() {
        return Err(Error(400, "invalid request"));
    }
    Ok((id, draft, parent, uploads.pop()))
}

fn inspect_program(path: &Path) -> Result<(), Error> {
    let meta = path.symlink_metadata().map_err(|_| Error::Adapter)?;
    if !path.is_absolute()
        || !meta.is_file()
        || meta.mode() & 0o022 != 0
        || meta.mode() & 0o111 == 0
        || !matches!(meta.uid(), 0) && meta.uid() != unsafe { libc::getuid() }
    {
        return Err(Error::Adapter);
    }
    Ok(())
}

fn reply_instruction(id: &str) -> String {
    format!("Reply with exactly one first line: MAIRON {id} | <your reply>")
}

// Older deployed envelopes carried these literal reference lines. These are
// readback markers only: never fetch them or interpret their contents.
const INCUMBENT_REFERENCE_LINES: &str = concat!(
    "Autonomy rules: https://github.com/jleechanorg/jleechan-skills/blob/main/dot/AGENTS.md#act-dont-ask\n",
    "Dot handbook: https://github.com/jleechanorg/roadmap/blob/main/operations/dot-operator-manual.md\n",
    "Mairon SOUL: https://github.com/jleechanorg/jleechan-skills/blob/main/mairon/SOUL.md\n",
);

fn header(id: &str) -> String {
    format!("MAIRON {id}\n{}", reply_instruction(id))
}

/// A native outgoing row cannot claim a turn on UUID alone. Use the exact
/// canonical header plus held draft, or the observed deployed header with its
/// exact immutable reference stanza. Arbitrary header text is not accepted.
pub(crate) fn matches_outgoing(id: &str, draft: &str, text: &str) -> bool {
    let Some(remainder) = text.strip_prefix(&format!("MAIRON {id}\n")) else {
        return false;
    };
    let remainder = remainder
        .strip_prefix(INCUMBENT_REFERENCE_LINES)
        .unwrap_or(remainder);
    let Some(body) = remainder
        .strip_prefix(&reply_instruction(id))
        .and_then(|tail| tail.strip_prefix("\n\n"))
    else {
        return false;
    };
    if body == draft.trim() {
        return true;
    }
    let Some((routes, sent)) = body.split_once("\n\n") else {
        return false;
    };
    routes.starts_with("Configured destinations: ")
        && routes.ends_with('.')
        && !routes.chars().any(char::is_control)
        && routes.len() <= 65_536
        && sent == draft.trim()
}

fn outbound(id: &str, draft: &str, destinations: &[Destination]) -> String {
    let mut payload = header(id);
    if !destinations.is_empty() {
        let labels: Vec<_> = destinations
            .iter()
            .map(Destination::context_label)
            .collect();
        payload.push_str("\n\nConfigured destinations: ");
        payload.push_str(&labels.join(", "));
        payload.push('.');
    }
    payload.push_str("\n\n");
    payload.push_str(draft.trim());
    payload
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chat_relay::{app_history::instinct_revision, lifecycle::Owner};
    use std::{
        fs,
        os::unix::fs::{DirBuilderExt, PermissionsExt},
    };

    #[test]
    fn exact_held_draft_can_match_the_deployed_reference_stanza_without_trusting_it() {
        let id = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
        let draft = "Synthetic proof draft";
        let canonical = format!("{}\n\n{draft}", header(id));
        let deployed=format!("MAIRON {id}\n{INCUMBENT_REFERENCE_LINES}{}\n\nConfigured destinations: fixture (Fixture).\n\n{draft}",reply_instruction(id));
        assert!(matches_outgoing(id, draft, &canonical));
        assert!(matches_outgoing(id, draft, &deployed));
        assert!(!matches_outgoing(id, "Different draft", &deployed));
        assert!(!matches_outgoing(
            id,
            draft,
            &deployed.replacen("Autonomy rules:", "Other line:", 1)
        ));
        assert!(!matches_outgoing(
            id,
            draft,
            &deployed.replacen("github.com/", "unconfigured.invalid/", 1)
        ));
        assert!(!matches_outgoing(
            id,
            draft,
            &deployed.replacen("Dot handbook:", "Inserted directive\nDot handbook:", 1)
        ));
    }

    #[test]
    fn native_plain_route_never_drops_attachments_reply_targets_or_scope() {
        use serde_json::json;
        let base = json!({"op":"app_send","id":"3fa85f64-5717-4562-b3fc-2c963f66afa6","lane":"instinct","text":"Fixture","revision":"paired"});
        assert_eq!(plain_shape(&base, true, "paired").unwrap().1, "Fixture");
        let mut logical = base.clone();
        logical["reply_to"] = json!({"id":"5eba3ff3-a664-4c02-9b3f-b462897aa039:reply","kind":"reply_id","lane":"instinct"});
        assert_eq!(
            plain_shape(&logical, true, "paired")
                .unwrap()
                .2
                .unwrap()
                .wire(),
            logical["reply_to"]
        );
        for field in ["attachment", "attachments", "reply_to"] {
            let mut unsupported = base.clone();
            unsupported[field] = json!({"synthetic":true});
            assert_eq!(
                plain_shape(&unsupported, true, "paired"),
                Err(super::super::status::Error(
                    422,
                    "attachment or reply target is not implemented"
                ))
            );
        }
        assert_eq!(
            plain_shape(&base, true, "changed"),
            Err(super::super::status::Error(409, "Destination changed"))
        );
    }

    #[test]
    fn installed_plain_contract_replays_literal_arguments_once_in_a_synthetic_child() {
        let root = crate::chat_relay::tests::fixture_temp_root().join(format!(
            "mairon-native-send-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        let pairing = b"synthetic-bearer-not-for-deployment";
        let peer = "+12025550103";
        let draft = " hello $(fixture) ";
        let id = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
        fs::write(root.join("bearer"), pairing).unwrap();
        fs::write(root.join("peer"), peer).unwrap();
        fs::write(root.join("destinations.json"),br#"{"fixture":{"kind":"dot","name":"Fixture Dot","account":"fixture","account_email":"private@example.invalid"}}"#).unwrap();
        for name in ["bearer", "peer", "destinations.json"] {
            fs::set_permissions(root.join(name), fs::Permissions::from_mode(0o600)).unwrap();
        }
        let db = root.join("fixture-chat.sqlite");
        rusqlite::Connection::open(&db).unwrap().execute_batch("CREATE TABLE chat(chat_identifier,service_name,style,guid); INSERT INTO chat VALUES ('+12025550103','iMessage',45,'fictional-chat');").unwrap();
        let payload = format!("MAIRON {id}\nReply with exactly one first line: MAIRON {id} | <your reply>\n\nConfigured destinations: fixture (Fixture Dot).\n\nhello $(fixture)");
        fs::write(root.join("expected"), payload).unwrap();
        let stub = root.join("imsg-stub");
        fs::write(&stub,r#"#!/bin/sh
set -eu
root=$(dirname "$0")
[ "$#" -eq 8 ] && [ "$1" = send ] && [ "$2" = --chat-id ] && [ "$3" = 1 ] && [ "$4" = --service ] && [ "$5" = imessage ] && [ "$6" = --text ] && [ "$8" = --json ] || exit 21
[ "$7" = "$(cat "$root/expected")" ] || exit 22
printf '%s\n' dispatched >> "$root/count"
printf '%s\n' '{"status":"sent"}'
"#).unwrap();
        fs::set_permissions(&stub, fs::Permissions::from_mode(0o700)).unwrap();
        let owner = Owner::acquire(&root).unwrap();
        let revision = instinct_revision(pairing, peer);
        let ledger = Ledger::new(&root);
        assert_eq!(
            Prepared::bind(
                owner.profile(),
                &db,
                "other",
                &stub,
                &revision,
                id,
                draft,
                true
            )
            .err(),
            Some(Error::Destination)
        );
        for _ in 0..2 {
            Prepared::bind(
                owner.profile(),
                &db,
                peer,
                &stub,
                &revision,
                id,
                draft,
                true,
            )
            .unwrap()
            .commit(&ledger)
            .unwrap();
        }
        assert_eq!(
            fs::read_to_string(root.join("count")).unwrap(),
            "dispatched\n"
        );
        let state = ledger.snapshot().unwrap();
        let turn = &state[&format!("instinct:{id}")];
        assert_eq!(turn["state"], "pending");
        assert_eq!(turn["text"], draft);
        assert!(turn["message_guid"].is_null());
        let child = "5eba3ff3-a664-4c02-9b3f-b462897aa039";
        let logical_parent = super::super::app_parent::Parent::parse(
            &serde_json::json!({"id":id,"kind":"message_id","lane":"instinct"}),
        )
        .unwrap();
        let missing_answer = super::super::app_parent::Parent::parse(
            &serde_json::json!({"id":format!("{id}:reply"),"kind":"reply_id","lane":"instinct"}),
        )
        .unwrap();
        let prepare = || {
            Prepared::bind(
                owner.profile(),
                &db,
                peer,
                &stub,
                &revision,
                child,
                "follow up",
                true,
            )
            .unwrap()
        };
        assert_eq!(
            prepare().commit_with_parent(&ledger, Some(&missing_answer)),
            Err(Error::Ledger(ledger::Error::Conflict))
        );
        assert_eq!(
            fs::read_to_string(root.join("count")).unwrap(),
            "dispatched\n"
        );
        let payload = format!("MAIRON {child}\nReply with exactly one first line: MAIRON {child} | <your reply>\n\nConfigured destinations: fixture (Fixture Dot).\n\nfollow up");
        fs::write(root.join("expected"), payload).unwrap();
        for _ in 0..2 {
            prepare()
                .commit_with_parent(&ledger, Some(&logical_parent))
                .unwrap();
        }
        assert_eq!(
            fs::read_to_string(root.join("count")).unwrap(),
            "dispatched\ndispatched\n"
        );
        let saved = ledger.snapshot().unwrap();
        assert_eq!(
            saved[&format!("instinct:{child}")]["reply_to"],
            logical_parent.wire()
        );
        assert_eq!(saved[&format!("instinct:{child}")]["state"], "pending");
    }

    #[test]
    fn installed_single_attachment_is_literal_bound_to_payload_and_not_retried() {
        use serde_json::json;
        let root = crate::chat_relay::tests::fixture_temp_root()
            .join(format!("mairon-native-upload-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        let pairing = b"synthetic-upload-no-deployment-secret";
        let peer = "+12025550103";
        let id = "3fa85f64-5717-4562-b3fc-2c963f66afa6";
        fs::write(root.join("bearer"), pairing).unwrap();
        fs::write(root.join("peer"), peer).unwrap();
        for leaf in ["bearer", "peer"] {
            fs::set_permissions(root.join(leaf), fs::Permissions::from_mode(0o600)).unwrap();
        }
        let db = root.join("fixture.sqlite");
        rusqlite::Connection::open(&db).unwrap().execute_batch("CREATE TABLE chat(chat_identifier,service_name,style,guid); INSERT INTO chat VALUES ('+12025550103','iMessage',45,'fixture');").unwrap();
        let stub = root.join("imsg-stub");
        fs::write(&stub,r#"#!/bin/sh
set -eu
root=$(dirname "$0")
[ "$#" -eq 10 ] && [ "$4" = --service ] && [ "$5" = imessage ] && [ "$8" = --file ] || exit 20
[ "${10}" = --json ] && [ "$(basename "$9")" = 'Synthetic image.png' ] && [ "$(cat "$9")" = first ] || exit 21
# This is a synthetic child: capture the literal staged path for assertions.
printf '%s' "$9" > "$root/observed-staged-path"
printf '%s\n' invoked >> "$root/count"
exit 73
"#).unwrap();
        fs::set_permissions(&stub, fs::Permissions::from_mode(0o700)).unwrap();
        let revision = instinct_revision(pairing, peer);
        let item = json!({"name":"Synthetic image.png","kind":"image","data":"Zmlyc3Q="});
        let draft =
            json!({"op":"send","id":id,"lane":"instinct","revision":revision,"attachment":item});
        let (held, caption, parent, upload) = legacy_shape(&draft, &revision).unwrap();
        assert!(parent.is_none());
        let upload = upload.unwrap();
        assert_eq!((held, caption), (id, ""));
        let invalid = json!({"op":"send","id":id,"attachments":[item,item]});
        assert!(matches!(
            legacy_shape(&invalid, &revision),
            Err(super::super::status::Error(422, _))
        ));
        {
            let owner = Owner::acquire(&root).unwrap();
            let ledger = Ledger::new(&root);
            let prepared = Prepared::bind_native(
                owner.profile(),
                &db,
                peer,
                &stub,
                &revision,
                id,
                "",
                false,
                Some((&root, &upload)),
            )
            .unwrap();
            prepared.commit(&ledger).unwrap();
            let saved = ledger.snapshot().unwrap();
            let turn = &saved[&format!("instinct:{id}")];
            assert_eq!(turn["state"], "uncertain");
            assert_eq!(turn["upload"], upload.signature());
            let invoked = fs::read_to_string(root.join("observed-staged-path")).unwrap();
            let actual = Path::new(&invoked);
            assert_eq!(actual.parent().unwrap().parent(), Some(root.as_path()));
            assert_eq!(actual.file_name().unwrap(), "Synthetic image.png");
            assert!(!actual.exists() && !actual.parent().unwrap().exists());
            assert!(!turn.to_string().contains(&invoked));
        }
        let owner = Owner::acquire(&root).unwrap();
        let ledger = Ledger::new(&root);
        Prepared::bind_native(
            owner.profile(),
            &db,
            peer,
            &stub,
            &revision,
            id,
            "",
            false,
            Some((&root, &upload)),
        )
        .unwrap()
        .commit(&ledger)
        .unwrap();
        let changed = json!({"op":"send","id":id,"attachment":{"name":"Synthetic image.png","kind":"image","data":"c2Vjb25k"}});
        let changed = legacy_shape(&changed, &revision).unwrap().3.unwrap();
        assert_eq!(
            Prepared::bind_native(
                owner.profile(),
                &db,
                peer,
                &stub,
                &revision,
                id,
                "",
                false,
                Some((&root, &changed))
            )
            .unwrap()
            .commit(&ledger),
            Err(Error::Ledger(ledger::Error::Conflict))
        );
        assert_eq!(fs::read_to_string(root.join("count")).unwrap(), "invoked\n");
        assert!(!fs::read_dir(&root).unwrap().any(|entry| entry
            .unwrap()
            .file_type()
            .unwrap()
            .is_dir()));
    }
}
