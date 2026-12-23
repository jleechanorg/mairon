use super::{
    ledger::canonical_uuid,
    lifecycle::Profile,
    review_delivery,
    review_state::{self, Failure},
};
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::collections::HashMap;

const BAD_MEDIA: &str = "Ignored invalid review media metadata";
const GH_FAILED: [&str; 8] = [
    "failure",
    "failed",
    "error",
    "timed_out",
    "cancelled",
    "action_required",
    "startup_failure",
    "stale",
];


type ReviewKey = (String, u64, String, String);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ProdLoc {
    added: u64,
    deleted: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Blocker {
    kind: String,
    label: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields, rename_all = "camelCase")]
struct ReviewDetails {
    repository: String,
    number: u64,
    head: String,
    workflow: String,
    key_detail: Option<String>,
    prod_loc: Option<ProdLoc>,
    blockers: Option<Vec<Blocker>>,
    verdict: Option<String>,
}

fn bounded_text(value: &str, limit: usize) -> bool {
    !value.trim().is_empty() && value.chars().count() <= limit
}

/// Private owner-managed display metadata, never a route association or
/// decision grant. Missing/invalid/duplicate snapshots keep facts unknown.
fn details_index(root: &Profile) -> HashMap<ReviewKey, Map<String, Value>> {
    let Ok(Some(bytes)) = root.read_private_file(c"review-card-details.json", 1024 * 1024) else {
        return HashMap::new();
    };
    let Ok(records) = serde_json::from_slice::<Vec<ReviewDetails>>(&bytes) else {
        return HashMap::new();
    };
    if records.len() > 1000 {
        return HashMap::new();
    }
    let mut result = HashMap::new();
    for record in records {
        if !review_state::valid_repo(&record.repository)
            || record.number == 0
            || record.number > i64::MAX as u64
            || !review_state::valid_sha(&record.head)
            || !bounded_text(&record.workflow, 120)
            || record.key_detail.as_ref().is_some_and(|value| !bounded_text(value, 800))
            || record.verdict.as_ref().is_some_and(|value| !bounded_text(value, 120))
            || record.prod_loc.as_ref().is_some_and(|loc| loc.added > i64::MAX as u64 || loc.deleted > i64::MAX as u64)
            || record.blockers.as_ref().is_some_and(|rows| {
                rows.len() > 100 || rows.iter().any(|row| !bounded_text(&row.kind, 80) || !bounded_text(&row.label, 800))
            })
        {
            return HashMap::new();
        }
        let key = (record.repository, record.number, record.head, record.workflow);
        let mut details = Map::new();
        if let Some(value) = record.key_detail {
            details.insert("keyDetail".into(), json!(review_state::text(&json!(value), 800)));
        }
        // Display-only; neither the reported verdict nor its absence grants a decision.
        if let Some(value) = record.verdict {
            details.insert("verdict".into(), json!(review_state::text(&json!(value), 120)));
        }
        if let Some(loc) = record.prod_loc {
            details.insert("prodLoc".into(), json!({"added": loc.added, "deleted": loc.deleted}));
        }
        if let Some(rows) = record.blockers {
            details.insert("blockers".into(), json!(rows.into_iter().map(|row| json!({
                "kind": review_state::text(&json!(row.kind), 80),
                "label": review_state::text(&json!(row.label), 800),
            })).collect::<Vec<_>>()));
        }
        if result.insert(key, details).is_some() {
            return HashMap::new();
        }
    }
    result
}

pub(crate) fn list(
    root: &Profile,
    body: &Value,
    mut source: impl FnMut(&str) -> Result<Value, Failure>,
) -> Result<Value, Failure> {
    if body.as_object().is_none_or(|items| items.len() != 1) || body["op"] != "reviews" {
        return Err((400, "Unexpected review request fields"));
    }
    let config = review_state::repositories(root)?;
    let (requests, mut errors) = match review_state::requests(root, &config) {
        Ok(rows) => (rows, Vec::new()),
        Err((_, reason)) => (Vec::new(), vec![reason.to_owned()]),
    };
    let media = media_index(root, &config, &mut errors);
    let details = details_index(root);
    let mut cards = Vec::new();
    for (repository, settings) in &config {
        let incoming = match source(repository) {
            Ok(Value::Array(prs)) if prs.len() <= 100 => prs,
            Ok(_) => {
                errors.push(format!(
                    "{repository}: GitHub returned invalid pull request data"
                ));
                continue;
            }
            Err((_, reason)) => {
                errors.push(format!("{repository}: {reason}"));
                continue;
            }
        };
        for pr in incoming {
            let Some(number) = pr["number"].as_u64().filter(|n| *n > 0) else {
                errors.push(format!(
                    "{repository}: skipped a pull request with invalid metadata"
                ));
                continue;
            };
            let url = format!("https://github.com/{repository}/pull/{number}");
            let Some(head) = pr["headRefOid"]
                .as_str()
                .filter(|head| review_state::valid_sha(head))
            else {
                errors.push(format!(
                    "{repository}: skipped a pull request with invalid metadata"
                ));
                continue;
            };
            if pr["url"] != url || !pr["title"].is_string() {
                errors.push(format!(
                    "{repository}: skipped a pull request with invalid metadata"
                ));
                continue;
            }
            let (mut evidence, broken) = checks(
                &pr["statusCheckRollup"],
                head,
                settings["rules"]["requiredChecks"].as_array(),
            );
            if broken {
                errors.push(format!(
                    "{repository} #{number}: GitHub returned invalid check data"
                ));
            }
            let note = review_state::text(&pr["body"], 800);
            if !note.is_empty() {
                evidence.insert(0, format!("PR body claim (unverified): {note}"));
            }
            let eligible = settings["decisions"] == true
                && pr["isDraft"] == false
                && requests.iter().any(|request| {
                    request["state"] == "unresolved"
                        && review_state::matches(request, repository, number, head)
                });
            let mut card = json!({"repository":repository,"number":number,"title":review_state::text(&pr["title"],200),"head":head,"url":url,
                "workflow":review_state::text(&settings["workflow"],120),"decisions":settings["decisions"],"needsDecision":eligible,"evidence":evidence});
            // Display sanitization may collapse distinct configured workflows.
            // Attach exact facts only when the displayed identity is unchanged.
            if let Some(workflow) = settings["workflow"].as_str().filter(|workflow| card["workflow"] == *workflow) {
                let key = (repository.clone(), number, head.to_owned(), workflow.to_owned());
                if let (Some(facts), Some(object)) = (details.get(&key), card.as_object_mut()) {
                    object.extend(facts.clone());
                }
            }
            if let Some(files) = media.get(&format!("{repository}#{number}@{head}")) {
                card["media"] = files.clone();
            }
            cards.push(card);
        }
    }
    let mut history = review_state::history(root)?;
    history.retain(|row| {
        row["repository"]
            .as_str()
            .is_some_and(|repo| config.contains_key(repo))
    });
    history.reverse();
    history.sort_by_key(|row| std::cmp::Reverse(row["at"].as_u64().unwrap_or_default()));
    for card in &mut cards {
        if let Some(entry) = history.iter().find(|row| {
            row["repository"] == card["repository"]
                && row["number"] == card["number"]
                && row["head"] == card["head"]
                && (row["workflow"].is_null() || row["workflow"] == card["workflow"])
        }) {
            card["decision"] = entry["action"].clone();
        }
    }
    let ready: Vec<_> = cards
        .iter()
        .filter(|card| card["needsDecision"] == true && card["decision"].is_null())
        .collect();
    let pending = review_delivery::synchronize(root, &config, errors.is_empty().then_some(&ready))
        .unwrap_or_else(|_| {
            errors.push("Local decision delivery status is unavailable".to_owned());
            Vec::new()
        });
    history.truncate(100);
    Ok(json!({"cards":cards,"history":history,"errors":errors,"pending_decisions":pending}))
}

fn checks(raw: &Value, head: &str, required: Option<&Vec<Value>>) -> (Vec<String>, bool) {
    let mut failed = Vec::new();
    let mut ordinary = Vec::new();
    let mut malformed = 0;
    let entries = raw.as_array();
    let empty = Vec::new();
    let runs = entries.unwrap_or(&empty);
    let attr = |item: &Value| {
        item.get("headSha")
            .or_else(|| item.get("head_sha"))
            .and_then(Value::as_str)
            .map(str::to_owned)
    };
    let name = |item: &Value| {
        item.get("name")
            .filter(|value| value.as_str().is_some_and(|name| !name.is_empty()))
            .or_else(|| item.get("context"))
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_owned()
    };
    let state = |item: &Value| {
        ["conclusion", "status", "state"]
            .iter()
            .find_map(|key| item[*key].as_str().filter(|state| !state.is_empty()))
            .unwrap_or_default()
            .to_ascii_lowercase()
    };
    for item in runs {
        if !item.is_object() {
            malformed += 1;
            continue;
        }
        let attrib = match attr(item)
            .filter(|id| review_state::valid_sha(id))
            .as_deref()
        {
            Some(rev) if rev == head => format!("at {head}"),
            Some(other) => format!("at different revision {other}"),
            None => "revision unverified".into(),
        };
        let label = review_state::text(&json!(name(item)), 80);
        let status = state(item);
        let line = format!(
            "Check {}: {} ({attrib})",
            if label.is_empty() {
                "Unnamed check"
            } else {
                &label
            },
            if status.is_empty() {
                "unknown".into()
            } else {
                review_state::text(&json!(status), 40)
            }
        );
        if GH_FAILED.contains(&status.as_str()) {
            failed.push(line);
        } else {
            ordinary.push(line);
        }
    }
    let omitted = ordinary.len().saturating_sub(30);
    failed.extend(ordinary.into_iter().take(30));
    if omitted > 0 {
        failed.push(format!("Coverage note: {omitted} additional non-failing check records omitted; all reported failures are shown"));
    }
    if malformed > 0 {
        failed.push(format!(
            "Coverage incomplete: {malformed} malformed check records could not be interpreted"
        ));
    }
    if entries.is_none() {
        failed.push("Checks unavailable for this commit".into());
    } else if runs.is_empty() {
        failed.push(format!("No check runs reported for {head}"));
    }
    for needed in required.into_iter().flatten() {
        let expected = needed.as_str().unwrap_or_default();
        let states: Vec<_> = runs
            .iter()
            .filter(|item| name(item) == expected && attr(item).as_deref() == Some(head))
            .map(state)
            .collect();
        let outcome = if states.is_empty() {
            "missing"
        } else if states
            .iter()
            .any(|state| GH_FAILED.contains(&state.as_str()))
        {
            "failed"
        } else if states
            .iter()
            .all(|state| matches!(state.as_str(), "success" | "neutral" | "skipped"))
        {
            "passed"
        } else {
            "pending"
        };
        failed.push(format!(
            "Required check {}: {outcome} at {head}",
            review_state::text(needed, 80)
        ));
    }
    (failed, entries.is_none())
}

fn media_index(
    root: &Profile,
    config: &Map<String, Value>,
    errors: &mut Vec<String>,
) -> Map<String, Value> {
    let index = match review_state::read(root, c"review-media.json") {
        Ok(None) => return Map::new(),
        Ok(Some(Value::Object(index))) => index,
        _ => {
            errors.push("Review media metadata is invalid".into());
            return Map::new();
        }
    };
    let mut output = Map::new();
    for (key, value) in index {
        let valid = key.split_once('#').is_some_and(|(repo, rest)| {
            config.contains_key(repo)
                && rest.split_once('@').is_some_and(|(number, head)| {
                    number.parse::<u64>().is_ok_and(|n| n > 0) && review_state::valid_sha(head)
                })
        });
        let Some(records) = value
            .as_array()
            .filter(|records| valid && records.len() <= 32)
        else {
            errors.push(BAD_MEDIA.into());
            continue;
        };
        let mut clean = Vec::new();
        for row in records {
            let lane = row["lane"].as_str().map(str::trim).filter(|lane| {
                !lane.is_empty()
                    && lane.len() <= 64
                    && lane
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
            });
            let turn = row["turnID"]
                .as_str()
                .map(str::to_ascii_lowercase)
                .filter(|id| canonical_uuid(id));
            let attachments =
                super::external_status::clean_media(&row["attachments"]).filter(|items| {
                    !items.is_empty()
                        && items.iter().all(|item| {
                            matches!(item["kind"].as_str(), Some("image" | "video"))
                                && item["id"].as_str().is_some_and(|id| {
                                    id.len() <= 160
                                        && id
                                            .bytes()
                                            .next()
                                            .is_some_and(|b| b.is_ascii_alphanumeric())
                                        && id.bytes().all(|b| {
                                            b.is_ascii_alphanumeric() || b"-._".contains(&b)
                                        })
                                })
                        })
                });
            if row.as_object().is_some_and(|object| object.len() == 3) {
                if let (Some(lane), Some(turn), Some(attachments)) = (lane, turn, attachments) {
                    clean.push(json!({"lane":lane,"turnID":turn,"attachments":attachments}));
                    continue;
                }
            }
            errors.push(BAD_MEDIA.into());
        }
        if !clean.is_empty() {
            output.insert(key, json!(clean));
        }
    }
    output
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        os::unix::fs::{DirBuilderExt, PermissionsExt},
        path::{Path, PathBuf},
    };
    const REPO: &str = "fixture/repo";
    fn write(root: &Path, name: &str, value: Value) {
        let file = root.join(name);
        fs::write(&file, serde_json::to_vec(&value).unwrap()).unwrap();
        fs::set_permissions(&file, fs::Permissions::from_mode(0o600)).unwrap();
    }

    #[test]
    fn structured_details_exact_identity_unknown_and_zero() {
        let root = crate::chat_relay::tests::fixture_temp_root()
            .join(format!("mairon-review-details-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
        }
        let _cleanup = Cleanup(root.clone());
        let profile = Profile::open(&root).unwrap();
        let head = "a".repeat(40);
        write(&root, "repositories.json", json!({(REPO):{"workflow":"Review","decisions":false}}));
        let source = |_: &str| Ok(json!([{
            "number":7,"title":"Fixture PR","headRefOid":head,"url":"https://github.com/fixture/repo/pull/7",
            "body":"Prod LOC +999","additions":999,"deletions":99,"isDraft":false,"statusCheckRollup":[]
        }]));
        let card = || list(&profile, &json!({"op":"reviews"}), source).unwrap()["cards"][0].clone();
        let old = card();
        assert!(old.get("prodLoc").is_none());
        assert!(old.get("keyDetail").is_none());
        assert!(old.get("blockers").is_none());
        assert!(old.get("verdict").is_none());
        let record = json!({"repository":REPO,"number":7,"head":head,"workflow":"Review",
            "prodLoc":{"added":0,"deleted":0},"keyDetail":"Exact detail","verdict":"Approved (reported)",
            "blockers":[{"kind":"hold","label":"A"},{"kind":"hold","label":"B"}]});
        write(&root, "review-card-details.json", json!([record]));
        let current = card();
        for key in ["prodLoc", "keyDetail", "blockers", "verdict"] {
            assert_eq!(current[key], record[key]);
        }
        assert_eq!(old["needsDecision"], current["needsDecision"]);
        assert_eq!(old["decisions"], current["decisions"]);
        assert!(current.get("decision").is_none());
        for value in [Value::Null, json!(" "), json!(true), json!("x".repeat(121))] {
            let mut changed = record.clone();
            changed["verdict"] = value;
            write(&root, "review-card-details.json", json!([changed]));
            assert!(card().get("verdict").is_none());
        }
        for (key, value) in [
            ("head", json!("b".repeat(40))), ("workflow", json!("Other")),
            ("prodLoc", Value::Null), ("prodLoc", json!({"added":true,"deleted":0})),
        ] {
            let mut changed = record.clone();
            let keep_verdict = key == "prodLoc" && value.is_null();
            changed[key] = value;
            write(&root, "review-card-details.json", json!([changed]));
            let changed_card = card();
            assert!(changed_card.get("prodLoc").is_none());
            assert_eq!(changed_card.get("verdict").is_some(), keep_verdict);
        }
        write(&root, "review-card-details.json", json!([record, record]));
        assert!(card().get("prodLoc").is_none());
        write(&root, "review-card-details.json", json!([record]));
        let file = root.join("review-card-details.json");
        let repeated = json!([record]).to_string().replace("\"added\":0", "\"added\":0,\"added\":1");
        fs::write(&file, repeated).unwrap();
        assert!(card().get("prodLoc").is_none());
        write(&root, "review-card-details.json", json!([record]));
        fs::set_permissions(file, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(card().get("prodLoc").is_none());
        // The configured identity changed but sanitization yields the old label.
        write(&root, "repositories.json", json!({(REPO):{"workflow":" Review ","decisions":false}}));
        write(&root, "review-card-details.json", json!([record]));
        assert_eq!(card()["workflow"], "Review");
        assert!(card().get("prodLoc").is_none());
        let mut exact_unsanitized = record;
        exact_unsanitized["workflow"] = json!(" Review ");
        write(&root, "review-card-details.json", json!([exact_unsanitized]));
        assert!(card().get("prodLoc").is_none());
    }

    #[test]
    fn exact_review_card_and_local_decision_never_emit_or_record_stale_approval() {
        let root = crate::chat_relay::tests::fixture_temp_root()
            .join(format!("mairon-review-local-{}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(root.clone());
        let profile = Profile::open(&root).unwrap();
        let head = "a".repeat(40);
        let other = "b".repeat(40);
        write(
            &root,
            "repositories.json",
            json!({(REPO):{"workflow":"Fixture Workflow","decisions":true,"rules":{"requiredChecks":["desktop"]}}}),
        );
        write(
            &root,
            "decision-requests.json",
            json!([{"repository":REPO,"number":7,"head":head,"ownerType":"human","owner":"Fixture owner","state":"unresolved"}]),
        );
        let source = |repo: &str| {
            assert_eq!(repo, REPO);
            Ok(
                json!([{"number":7,"title":"Fixture PR","headRefOid":head,"url":"https://github.com/fixture/repo/pull/7","body":"Proof claim token : fixture-secret-value","isDraft":false,
                "statusCheckRollup":[{"name":"desktop","headSha":other,"conclusion":"success"}]}]),
            )
        };
        let card = list(&profile, &json!({"op":"reviews"}), source).unwrap();
        assert_eq!(card["cards"][0]["needsDecision"], true);
        assert_eq!(
            card["pending_decisions"][0]["id"],
            "da10379f-5770-51cd-b250-c4177c32051e"
        );
        assert_eq!(
            card["pending_decisions"][0]["channels"]["ios_push"]["state"],
            "unavailable"
        );
        assert!(!card.to_string().contains("fixture-secret-value"));
        assert!(card.to_string().contains("Required check desktop: missing"));
        let mut called = 0;
        let mut request = json!({"op":"decide","repository":REPO,"number":7,"head":head,"action":"approve","workflow":"Fixture Workflow"});
        assert!(matches!(
            review_state::decide(&profile, &request, 100, |repo, number| {
                assert_eq!((repo, number), (REPO, 7));
                called += 1;
                let current = if called == 1 { &head } else { &other };
                Ok(json!({"state":"open","draft":false,"head":{"sha":current}}))
            }),
            Err((409, _))
        ));
        assert_eq!(called, 2);
        assert!(!root.join("reviews/history.json").exists());
        let partial = list(&profile, &json!({"op":"reviews"}), |_| {
            Err((503, "fixture unreachable"))
        })
        .unwrap();
        assert_eq!(
            partial["pending_decisions"][0]["id"],
            "da10379f-5770-51cd-b250-c4177c32051e"
        );
        assert_eq!(
            review_state::decide(&profile, &request, 101, |_, _| Ok(
                json!({"state":"open","draft":false,"head":{"sha":head}})
            ))
            .unwrap(),
            json!({"ok":true})
        );
        request["action"] = json!("request changes");
        assert_eq!(
            review_state::decide(&profile, &request, 102, |_, _| panic!(
                "no second lookup for recorded decision"
            ))
            .unwrap(),
            json!({"ok":true,"already_recorded":true,"decision":"approve"})
        );
        let final_response = list(&profile, &json!({"op":"reviews"}), source).unwrap();
        assert_eq!(final_response["history"].as_array().unwrap().len(), 1);
        assert_eq!(final_response["cards"][0]["decision"], "approve");
        assert!(final_response["pending_decisions"]
            .as_array()
            .unwrap()
            .is_empty());
    }
}
