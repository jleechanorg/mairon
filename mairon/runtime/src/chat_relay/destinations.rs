use super::{
    lifecycle::Profile,
    thread_codec::{python_sorted_json, sign_hex},
};
use serde::{de, Deserialize, Deserializer};
use serde_json::{json, Value};
use std::{collections::HashSet, ffi::CString, fmt};
use url::Url;

const MAX_REGISTRY: usize = 64 * 1024;
const MAX_TOKEN: usize = 8192;

#[derive(Debug, Eq, PartialEq)]
pub(crate) enum Error {
    InvalidRegistry,
    InvalidOrigin,
    NoCredential,
}

pub(crate) struct Destination {
    id: String,
    name: String,
    account_name: Option<String>,
    account_email: Option<String>,
    target: Target,
}

enum Target {
    Dot {
        account: String,
    },
    Https {
        origin: String,
        credential_file: String,
    },
}

// Preserve the Python registry's recipient order. Ambiguous duplicate keys
// fail closed rather than selecting a different endpoint in another parser.
struct OrderedRegistry(Vec<(String, Value)>);
impl<'de> Deserialize<'de> for OrderedRegistry {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct RegistryVisitor;
        impl<'de> de::Visitor<'de> for RegistryVisitor {
            type Value = OrderedRegistry;
            fn expecting(&self, formatter: &mut fmt::Formatter) -> fmt::Result {
                formatter.write_str("a destination object")
            }
            fn visit_map<M: de::MapAccess<'de>>(
                self,
                mut map: M,
            ) -> Result<OrderedRegistry, M::Error> {
                let mut output = Vec::new();
                let mut seen = HashSet::new();
                while let Some((key, value)) = map.next_entry::<String, Value>()? {
                    if !seen.insert(key.clone()) || output.len() == 128 {
                        return Err(de::Error::custom(
                            "duplicate or oversized destination registry",
                        ));
                    }
                    output.push((key, value));
                }
                Ok(OrderedRegistry(output))
            }
        }
        deserializer.deserialize_map(RegistryVisitor)
    }
}

impl Destination {
    pub(crate) fn read(profile: &Profile) -> Result<Vec<Self>, Error> {
        let registry = profile
            .read_private_file(c"destinations.json", MAX_REGISTRY)
            .map_err(|_| Error::InvalidRegistry)?;
        registry
            .as_deref()
            .map(parse)
            .transpose()
            .map(Option::unwrap_or_default)
    }

    pub(crate) fn id(&self) -> &str {
        &self.id
    }

    pub(crate) fn context_label(&self) -> String {
        format!("{} ({})", self.id, self.name)
    }

    pub(crate) fn dot_account(&self) -> Option<&str> {
        match &self.target {
            Target::Dot { account } => Some(account),
            Target::Https { .. } => None,
        }
    }

    pub(crate) fn ledger_config(&self) -> Value {
        match &self.target {
            Target::Dot { account } => json!({"kind":"dot","endpoint":format!("dot:{account}")}),
            Target::Https { origin, .. } => json!({"kind":"https","endpoint":origin}),
        }
    }

    /// Exact byte representation for compatibility with Python's paired
    /// lane revision. The target, token filename, and Dot account stay private.
    pub(crate) fn revision(&self, bearer: &[u8]) -> String {
        let identity = match &self.target {
            Target::Dot { account } => {
                json!({"id":self.id,"name":self.name,"kind":"dot","account":account,"endpoint":format!("dot:{account}")})
            }
            Target::Https {
                origin,
                credential_file,
            } => {
                json!({"id":self.id,"name":self.name,"kind":"https","endpoint":origin,"credential":credential_file})
            }
        };
        sign_hex(bearer, python_sorted_json(&identity).as_bytes())
    }

    pub(crate) fn unverified(&self, bearer: &[u8]) -> Value {
        let kind = match self.target {
            Target::Dot { .. } => "dot",
            Target::Https { .. } => "https",
        };
        let mut row = json!({"id":self.id,"name":self.name,"kind":kind,"revision":self.revision(bearer),
            "online":false,"presence_state":"unverified","busy":false,"attachments":false,
            "multiple_attachments":false,"max_attachments":0,"attachment_kinds":[],"threaded_replies":false});
        if let Some(name) = &self.account_name {
            row["account_name"] = json!(name);
        }
        if let Some(email) = &self.account_email {
            row["account_email"] = json!(email);
        }
        row
    }

    /// Resolve a credential only for the exact configured lane and origin.
    /// There is deliberately no transport here; never forward to a redirect.
    pub(crate) fn https_pair(&self, profile: &Profile) -> Result<(&str, String), Error> {
        let Target::Https {
            origin,
            credential_file,
        } = &self.target
        else {
            return Err(Error::NoCredential);
        };
        let leaf = CString::new(credential_file.as_bytes()).map_err(|_| Error::NoCredential)?;
        let bytes = profile
            .read_private_file(&leaf, MAX_TOKEN)
            .map_err(|_| Error::NoCredential)?
            .ok_or(Error::NoCredential)?;
        let token = String::from_utf8(bytes).map_err(|_| Error::NoCredential)?;
        let token = token.trim();
        if token.len() < 16 || !token.bytes().all(|byte| (33..=126).contains(&byte)) {
            return Err(Error::NoCredential);
        }
        Ok((origin, token.to_owned()))
    }
}

fn parse(bytes: &[u8]) -> Result<Vec<Destination>, Error> {
    let OrderedRegistry(items) =
        serde_json::from_slice(bytes).map_err(|_| Error::InvalidRegistry)?;
    let mut rows = Vec::new();
    for (id, item) in items {
        if id == "instinct" {
            continue;
        }
        if !valid_id(&id) {
            return Err(Error::InvalidRegistry);
        }
        let name = label(&item["name"], 256).ok_or(Error::InvalidRegistry)?;
        let target = match item["kind"].as_str() {
            Some("dot") => {
                let account = item["account"]
                    .as_str()
                    .filter(|a| valid_id(a))
                    .ok_or(Error::InvalidRegistry)?;
                Target::Dot {
                    account: account.to_owned(),
                }
            }
            Some("https") => {
                let origin = item["endpoint"].as_str().ok_or(Error::InvalidOrigin)?;
                let credential_file = item["credential"]
                    .as_str()
                    .filter(|s| basename(s))
                    .ok_or(Error::InvalidRegistry)?;
                Target::Https {
                    origin: validate_origin(origin)?.to_owned(),
                    credential_file: credential_file.to_owned(),
                }
            }
            _ => return Err(Error::InvalidRegistry),
        };
        rows.push(Destination {
            id,
            name,
            account_name: label(&item["account_name"], 120),
            account_email: label(&item["account_email"], 254),
            target,
        });
    }
    Ok(rows)
}

fn label(value: &Value, limit: usize) -> Option<String> {
    value
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty() && s.chars().count() <= limit && !s.chars().any(char::is_control))
        .map(str::to_owned)
}
fn valid_id(id: &str) -> bool {
    (1..=64).contains(&id.len())
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
}
fn basename(name: &str) -> bool {
    !matches!(name, "" | "." | "..")
        && name.len() <= 255
        && !name
            .bytes()
            .any(|b| matches!(b, b'/' | b'\\' | 0) || b.is_ascii_control())
}
fn validate_origin(raw: &str) -> Result<&str, Error> {
    let parsed = Url::parse(raw).map_err(|_| Error::InvalidOrigin)?;
    let (scheme, rest) = raw.split_once("://").ok_or(Error::InvalidOrigin)?;
    let authority = rest.strip_suffix('/').unwrap_or(rest);
    if !scheme.eq_ignore_ascii_case("https")
        || parsed.scheme() != "https"
        || parsed.host().is_none()
        || parsed.query().is_some()
        || parsed.fragment().is_some()
        || parsed.path() != "/"
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || authority.is_empty()
        || authority.bytes().any(|b| {
            matches!(b, b'@' | b'/' | b'\\' | b'%' | b'?' | b'#')
                || b.is_ascii_whitespace()
                || b.is_ascii_control()
        })
    {
        return Err(Error::InvalidOrigin);
    }
    Ok(raw.strip_suffix('/').unwrap_or(raw))
}
