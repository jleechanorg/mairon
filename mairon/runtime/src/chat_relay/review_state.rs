//! Local review contracts. No path or write command comes from the wire.
use super::lifecycle::Profile;
use serde_json::{json, Map, Value};
use std::{collections::HashSet, ffi::CStr};

const MAX_REVIEW_FILE: usize = 4 * 1024 * 1024;
pub(crate) type Failure = (u16, &'static str);
const UNAVAILABLE: Failure = (500, "Review state is unavailable");
const CLOSED: Failure = (
    409,
    "Pull request is closed, draft, or its head has changed",
);
const INVALID_REQUESTS: Failure = (
    409,
    "Explicit decision request needs repair. Refresh the review card.",
);

pub(crate) fn valid_sha(sha: &str) -> bool {
    matches!(sha.len(), 40 | 64) && sha.bytes().all(|byte| byte.is_ascii_hexdigit())
}

pub(crate) fn valid_repo(repo: &str) -> bool {
    let part = |part: &str| {
        !matches!(part, "" | "." | "..")
            && part.len() <= 100
            && part
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"_.-".contains(&b))
    };
    repo.split_once('/')
        .is_some_and(|(owner, name)| part(owner) && part(name))
}

pub(crate) fn text(text: &Value, limit: usize) -> String {
    // Strip external links and probable credentials from human text that
    // originated on a repository. Never grant its claims workflow authority.
    let Some(text) = text.as_str() else {
        return String::new();
    };
    let mut hidden = false;
    let words = text
        .split_whitespace()
        .map(|word| {
            let lower = word.to_ascii_lowercase();
            if hidden {
                hidden = lower.bytes().all(|byte| matches!(byte, b':' | b'='));
                return "[redacted]";
            }
            if [
                "bearer",
                "token",
                "secret",
                "password",
                "credential",
                "api_key",
                "access_token",
                "api-key",
                "access-token",
            ]
            .contains(&lower.trim_matches(|c: char| !c.is_alphanumeric() && c != '_' && c != '-'))
            {
                hidden = true;
            }
            let sensitive = lower.contains("http://")
                || lower.contains("https://")
                || lower.contains("github_pat_")
                || [
                    "ghp_",
                    "gho_",
                    "ghu_",
                    "ghs_",
                    "ghr_",
                    "token=",
                    "token:",
                    "secret=",
                    "password=",
                    "apikey=",
                    "credential=",
                ]
                .iter()
                .any(|token| lower.contains(token));
            if sensitive {
                "[redacted]"
            } else {
                word
            }
        })
        .collect::<Vec<_>>()
        .join(" ");
    words
        .chars()
        .filter(|c| !c.is_control())
        .take(limit)
        .collect()
}

pub(crate) fn read(profile: &Profile, name: &CStr) -> Result<Option<Value>, Failure> {
    profile
        .read_private_file(name, MAX_REVIEW_FILE)
        .map_err(|_| UNAVAILABLE)?
        .map(|data| serde_json::from_slice(&data).map_err(|_| UNAVAILABLE))
        .transpose()
}

pub(crate) fn repositories(root: &Profile) -> Result<Map<String, Value>, Failure> {
    let Value::Object(config) = read(root, c"repositories.json")?
        .ok_or((500, "Review repository configuration is unavailable"))?
    else {
        return Err((500, "Review repository configuration is invalid"));
    };
    if config.is_empty()
        || config.len() > 32
        || config.iter().any(|(repo, settings)| {
            !valid_repo(repo)
                || !settings["workflow"].as_str().is_some_and(|workflow| {
                    !workflow.trim().is_empty() && workflow.chars().count() <= 120
                })
                || !settings["decisions"].is_boolean()
                || (!settings["rules"].is_null()
                    && !settings["rules"].as_object().is_some_and(|rules| {
                        rules.len() == 1
                            && rules
                                .get("requiredChecks")
                                .and_then(Value::as_array)
                                .is_some_and(|checks| {
                                    checks.len() <= 20
                                        && checks.iter().all(|name| {
                                            name.as_str().is_some_and(|name| {
                                                !name.is_empty() && name.chars().count() <= 80
                                            })
                                        })
                                })
                    }))
        })
    {
        return Err((500, "Review repository configuration is invalid"));
    }
    Ok(config)
}

pub(crate) fn requests(root: &Profile, config: &Map<String, Value>) -> Result<Vec<Value>, Failure> {
    let Value::Array(items) = read(root, c"decision-requests.json")
        .map_err(|_| INVALID_REQUESTS)?
        .unwrap_or(json!([]))
    else {
        return Err(INVALID_REQUESTS);
    };
    if items.len() > 5000 {
        return Err(INVALID_REQUESTS);
    }
    let mut seen = HashSet::new();
    for row in &items {
        let repo = row["repository"]
            .as_str()
            .filter(|repo| config.contains_key(*repo))
            .ok_or(INVALID_REQUESTS)?;
        let number = row["number"]
            .as_u64()
            .filter(|n| *n > 0)
            .ok_or(INVALID_REQUESTS)?;
        let head = row["head"]
            .as_str()
            .filter(|head| valid_sha(head))
            .ok_or(INVALID_REQUESTS)?;
        if row.as_object().is_none_or(|item| item.len() != 6)
            || row["ownerType"] != "human"
            || !row["owner"].as_str().is_some_and(|owner| {
                !owner.trim().is_empty() && owner.trim().chars().count() <= 120
            })
            || !matches!(
                row["state"].as_str(),
                Some("unresolved" | "resolved" | "cancelled")
            )
            || !seen.insert((repo, number, head.to_ascii_lowercase()))
        {
            return Err(INVALID_REQUESTS);
        }
    }
    Ok(items)
}

pub(crate) fn history(root: &Profile) -> Result<Vec<Value>, Failure> {
    let Some(child) = root.child(c"reviews", false).map_err(|_| UNAVAILABLE)? else {
        return Ok(Vec::new());
    };
    read_history(&child)
}

fn read_history(directory: &Profile) -> Result<Vec<Value>, Failure> {
    let Value::Array(items) = read(directory, c"history.json")?.unwrap_or(json!([])) else {
        return Err((500, "Local review history is invalid"));
    };
    if items.len() > 10_000
        || items.iter().any(|item| {
            !item["repository"].as_str().is_some_and(valid_repo)
                || !item["number"].as_u64().is_some_and(|n| n > 0)
                || !item["head"].as_str().is_some_and(valid_sha)
                || !matches!(item["action"].as_str(), Some("approve" | "request changes"))
                || item["at"].as_u64().is_none()
        })
    {
        return Err((500, "Local review history is invalid"));
    }
    Ok(items)
}

pub(crate) fn matches(row: &Value, repo: &str, number: u64, head: &str) -> bool {
    row["repository"] == repo
        && row["number"] == number
        && row["head"]
            .as_str()
            .is_some_and(|id| id.eq_ignore_ascii_case(head))
}

pub(crate) fn decide(
    root: &Profile,
    body: &Value,
    now: u64,
    mut pull: impl FnMut(&str, u64) -> Result<Value, Failure>,
) -> Result<Value, Failure> {
    if !body.as_object().is_some_and(|items| {
        items.keys().all(|name| {
            matches!(
                name.as_str(),
                "op" | "repository" | "number" | "head" | "action" | "workflow"
            )
        })
    }) || body["op"] != "decide"
    {
        return Err((400, "Unexpected review decision fields"));
    }
    let config = repositories(root)?;
    let repo = body["repository"]
        .as_str()
        .filter(|repo| {
            config
                .get(*repo)
                .is_some_and(|settings| settings["decisions"] == true)
        })
        .ok_or((403, "Review decisions are disabled for this repository"))?;
    let invalid = (400, "Review decision fields are invalid");
    let number = body["number"].as_u64().filter(|n| *n > 0).ok_or(invalid)?;
    let head = body["head"]
        .as_str()
        .filter(|head| valid_sha(head))
        .ok_or(invalid)?;
    let action = body["action"]
        .as_str()
        .filter(|action| matches!(*action, "approve" | "request changes"))
        .ok_or(invalid)?;
    let workflow = text(&config[repo]["workflow"], 120);
    if body
        .get("workflow")
        .is_some_and(|requested| requested != &workflow)
    {
        return Err((409, "Workflow changed. Refresh the review card."));
    }
    let active = |rows: &[Value]| {
        rows.iter()
            .any(|row| matches(row, repo, number, head) && row["state"] == "unresolved")
    };
    let recorded = |history: &[Value]| {
        history
            .iter()
            .rev()
            .find(|row| matches(row, repo, number, head) && row["workflow"] == workflow)
            .map(|row| json!({"ok":true,"already_recorded":true,"decision":row["action"]}))
    };
    let requests_before = requests(root, &config)?;
    if let Some(known) = recorded(&history(root)?) {
        return Ok(known);
    }
    if !active(&requests_before) {
        return Err((
            409,
            "No unresolved human decision request exists for this revision",
        ));
    }
    let confirm = |pr: Value| {
        if pr["state"] == "open" && pr["draft"] == false && pr["head"]["sha"] == head {
            Ok(())
        } else {
            Err(CLOSED)
        }
    };
    confirm(pull(repo, number)?)?;
    let reviews = root
        .child(c"reviews", true)
        .map_err(|_| UNAVAILABLE)?
        .ok_or(UNAVAILABLE)?;
    let _hold = reviews
        .lock_private(c"history.lock")
        .map_err(|_| (503, "Review history is busy"))?;
    let current = repositories(root)?;
    if current.get(repo) != config.get(repo) {
        return Err((409, "Repository rules changed while checking the revision"));
    }
    let mut history = read_history(&reviews)?;
    if let Some(known) = recorded(&history) {
        return Ok(known);
    }
    let mut outstanding = requests(root, &current)?;
    if !active(&outstanding) {
        return Err((409, "Decision request changed. Refresh the review card."));
    }
    confirm(pull(repo, number)?)?;
    if repositories(root)?.get(repo) != current.get(repo)
        || requests(root, &current)? != outstanding
    {
        return Err((409, "Decision request changed. Refresh the review card."));
    }
    history.push(json!({"repository":repo,"number":number,"head":head,"action":action,"workflow":workflow,"at":now}));
    // The immutable history is the authority; a crash before resolving the
    // request cannot result in a second decision for this exact head.
    reviews
        .replace_private_file(
            c"history.json",
            &serde_json::to_vec(&history).map_err(|_| UNAVAILABLE)?,
        )
        .map_err(|_| UNAVAILABLE)?;
    if let Some(row) = outstanding
        .iter_mut()
        .find(|row| matches(row, repo, number, head))
    {
        row["state"] = json!("resolved");
    }
    root.replace_private_file(
        c"decision-requests.json",
        &serde_json::to_vec(&outstanding).map_err(|_| UNAVAILABLE)?,
    )
    .map_err(|_| UNAVAILABLE)?;
    drop(_hold);
    let _ = super::review_delivery::resolve(root, repo, number, head);
    Ok(json!({"ok":true}))
}
