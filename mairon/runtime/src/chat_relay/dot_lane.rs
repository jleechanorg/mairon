use super::{destinations::Destination, imsg_process, lifecycle::Profile};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    ffi::OsString,
    os::unix::fs::MetadataExt,
    path::{Path, PathBuf},
    time::Duration,
};

const MAX_CONFIG: usize = 64 * 1024;
const MAX_PROBE: usize = 65_536;

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    Scope,
    Unavailable,
}

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Presence {
    Available,
    Busy,
    Unverified,
}

// Deliberately omit Debug from local account binding and digests.
struct Identity {
    account: String,
    digest: String,
}

pub(crate) struct DotLane {
    program: PathBuf,
    config: PathBuf,
    identity: Identity,
}

impl DotLane {
    pub(crate) fn from_registry(
        lane: &Destination,
        pairing: &[u8],
        revision: &str,
        owner_home: &Path,
    ) -> Result<Self, Error> {
        if !owner_home.is_absolute() || lane.revision(pairing) != revision {
            return Err(Error::Scope);
        }
        let alias = lane.dot_account().ok_or(Error::Scope)?;
        let directory = owner_home.join(".config/dot");
        let profile = Profile::open_config_directory(&directory).map_err(|_| Error::Unavailable)?;
        let bytes = profile
            .read_private_file(c"config.json", MAX_CONFIG)
            .map_err(|_| Error::Unavailable)?
            .ok_or(Error::Unavailable)?;
        let identity = resolve(&bytes, alias)?;
        let program = owner_home.join(".claude/skills/dot/scripts/dot.sh");
        let metadata = program.symlink_metadata().map_err(|_| Error::Unavailable)?;
        if !metadata.is_file()
            || metadata.uid() != unsafe { libc::getuid() }
            || metadata.mode() & 0o022 != 0
            || metadata.mode() & 0o100 == 0
        {
            return Err(Error::Unavailable);
        }
        Ok(Self {
            program,
            config: directory.join("config.json"),
            identity,
        })
    }

    /// Readiness only. A recognized account alias and a successful exit alone
    /// never prove a live authenticated session or writable composer.
    pub(crate) fn probe(&self) -> Presence {
        let mut args: Vec<OsString> = ["--account", &self.identity.account]
            .into_iter()
            .map(OsString::from)
            .collect();
        let help = imsg_process::run_dot(
            &self.program,
            &args,
            &self.config,
            Duration::from_secs(8),
            MAX_PROBE,
        );
        if !help.is_ok_and(|h| structured_capability(&h.stdout, &h.stderr)) {
            return Presence::Unverified;
        }
        args.extend(
            ["probe", &self.identity.digest]
                .into_iter()
                .map(OsString::from),
        );
        match imsg_process::run_dot(
            &self.program,
            &args,
            &self.config,
            Duration::from_secs(33),
            MAX_PROBE,
        ) {
            Ok(result) if result.status.success() => parse_probe(&result.stdout),
            _ => Presence::Unverified,
        }
    }
}

fn resolve(bytes: &[u8], alias: &str) -> Result<Identity, Error> {
    let config: Value = serde_json::from_slice(bytes).map_err(|_| Error::Unavailable)?;
    let accounts = config["accounts"].as_object().ok_or(Error::Unavailable)?;
    let aliases = config["aliases"].as_object().ok_or(Error::Unavailable)?;
    let account = match aliases.get(alias) {
        Some(value) => value.as_str().ok_or(Error::Unavailable)?,
        None => alias,
    };
    if !(1..=64).contains(&account.len())
        || !account
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
        || !accounts.contains_key(account)
    {
        return Err(Error::Unavailable);
    }
    let mut addresses = aliases
        .iter()
        .filter(|(key, value)| key.contains('@') && *value == account);
    let (identity, _) = addresses.next().ok_or(Error::Unavailable)?;
    if addresses.next().is_some() || identity.chars().any(char::is_control) {
        return Err(Error::Unavailable);
    }
    let digest = Sha256::digest(identity.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect();
    Ok(Identity {
        account: account.to_owned(),
        digest,
    })
}

fn structured_capability(stdout: &[u8], stderr: &[u8]) -> bool {
    let advertised = |token: &[u8]| {
        [stdout, stderr]
            .iter()
            .any(|bytes| bytes.windows(token.len()).any(|window| window == token))
    };
    advertised(b"read-structured <nonce>") && advertised(b"DOT_READ_MESSAGES <nonce> ")
}

fn parse_probe(stdout: &[u8]) -> Presence {
    let Ok(output) = std::str::from_utf8(stdout) else {
        return Presence::Unverified;
    };
    let mut records = output
        .lines()
        .filter_map(|line| line.strip_prefix("DOT_SESSION_PROBE "));
    let Some(payload) = records.next() else {
        return Presence::Unverified;
    };
    if records.next().is_some() {
        return Presence::Unverified;
    }
    let Ok(response) = serde_json::from_str::<Value>(payload) else {
        return Presence::Unverified;
    };
    match response["status"].as_str() {
        Some("busy") => Presence::Busy,
        Some("authenticated")
            if response["identity_match"] == true && response["composer_available"] == true =>
        {
            Presence::Available
        }
        _ => Presence::Unverified,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chat_relay::{destinations::Destination, lifecycle::Profile};
    use std::{fs, os::unix::fs::PermissionsExt};

    #[test]
    fn exact_dot_binding_calls_only_the_configured_cli_probe_and_disables_rotation() {
        let root = std::env::temp_dir().join(format!(
            "mairon-dot-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        let config = root.join(".config/dot");
        let scripts = root.join(".claude/skills/dot/scripts");
        fs::create_dir_all(&config).unwrap();
        fs::create_dir_all(&scripts).unwrap();
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700)).unwrap();
        fs::set_permissions(&config, fs::Permissions::from_mode(0o755)).unwrap();
        let cfg = config.join("config.json");
        let destinations = root.join("destinations.json");
        fs::write(&cfg, r#"{"accounts":{"fixture-account":{}},"aliases":{"configured":"fixture-account","probe@example.invalid":"fixture-account"}}"#).unwrap();
        fs::write(
            &destinations,
            r#"{"dot-lane":{"kind":"dot","name":"Test Dot","account":"configured"}}"#,
        )
        .unwrap();
        for path in [&cfg, &destinations] {
            fs::set_permissions(path, fs::Permissions::from_mode(0o600)).unwrap();
        }
        let script = scripts.join("dot.sh");
        fs::write(&script, r#"#!/bin/sh
set -eu
[ "$1" = --account ] && [ "$2" = fixture-account ] && [ "$DOT_ROTATE_ON_LIMIT" = 0 ]
case "$DOT_CONFIG_FILE" in */.config/dot/config.json) ;; *) exit 15;; esac
if [ "$#" -eq 2 ]; then
 printf '%s\n' 'read-structured <nonce>' 'DOT_READ_MESSAGES <nonce> ' >&2
 exit 2
fi
[ "$3" = probe ] && [ "$#" -eq 4 ] && [ "${#4}" -eq 64 ]
printf '%s\n' 'DOT_SESSION_PROBE {"status":"authenticated","identity_match":true,"composer_available":true}'
"#).unwrap();
        fs::set_permissions(&script, fs::Permissions::from_mode(0o700)).unwrap();
        let profile = Profile::open(&root).unwrap();
        let lanes = Destination::read(&profile).unwrap();
        let lane = lanes.first().unwrap();
        let paired = b"fixture-only-bearer";
        assert_eq!(
            DotLane::from_registry(lane, paired, "wrong", &root).err(),
            Some(Error::Scope)
        );
        assert_eq!(
            DotLane::from_registry(lane, paired, &lane.revision(paired), &root)
                .unwrap()
                .probe(),
            Presence::Available
        );
        fs::set_permissions(&config, fs::Permissions::from_mode(0o777)).unwrap();
        assert_eq!(
            DotLane::from_registry(lane, paired, &lane.revision(paired), &root).err(),
            Some(Error::Unavailable)
        );
        fs::set_permissions(&config, fs::Permissions::from_mode(0o755)).unwrap();
        fs::write(&cfg, r#"{"accounts":{"fixture-account":{}},"aliases":{"configured":"fixture-account","probe@example.invalid":"fixture-account","wrong@example.invalid":"fixture-account"}}"#).unwrap();
        assert_eq!(
            DotLane::from_registry(lane, paired, &lane.revision(paired), &root).err(),
            Some(Error::Unavailable)
        );
    }

    #[test]
    fn only_one_structured_authenticated_probe_can_verify_presence() {
        assert_eq!(
            parse_probe(b"DOT_SESSION_PROBE {\"status\":\"busy\"}\n"),
            Presence::Busy
        );
        assert_eq!(parse_probe(b"DOT_SESSION_PROBE {\"status\":\"authenticated\",\"identity_match\":false,\"composer_available\":true}\n"), Presence::Unverified);
        assert_eq!(parse_probe(b"DOT_SESSION_PROBE {\"status\":\"authenticated\",\"identity_match\":true,\"composer_available\":false}\n"), Presence::Unverified);
        assert_eq!(parse_probe(b"DOT_SESSION_PROBE {\"status\":\"busy\"}\nDOT_SESSION_PROBE {\"status\":\"busy\"}\n"), Presence::Unverified);
    }
}
