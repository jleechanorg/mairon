//! Compatible local decision receipts. This native relay has no alert
//! transport. It never registers, requests credentials, or sends alerts.
use super::{
    lifecycle::Profile,
    review_state::{self, Failure},
};
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const UNAVAILABLE: Failure = (500, "Local decision delivery status is unavailable");
const CHANNELS: [&str; 2] = ["ios_push", "instinct_imessage"];

fn journal(root: &Profile) -> Result<Value, Failure> {
    let value = review_state::read(root, c"decision-deliveries.json")?
        .unwrap_or(json!({"version":1,"decisions":{}}));
    let entries = value["decisions"]
        .as_object()
        .filter(|items| items.len() <= 6000)
        .ok_or(UNAVAILABLE)?;
    if value["version"] != 1 {
        return Err(UNAVAILABLE);
    }
    for (key, item) in entries {
        let repo = item["repository"]
            .as_str()
            .filter(|repo| review_state::valid_repo(repo))
            .ok_or(UNAVAILABLE)?;
        let number = item["number"]
            .as_u64()
            .filter(|n| *n > 0)
            .ok_or(UNAVAILABLE)?;
        let head = item["head"]
            .as_str()
            .filter(|head| review_state::valid_sha(head))
            .ok_or(UNAVAILABLE)?;
        if key != &decision_id(repo, number, head)
            || item["id"] != *key
            || !matches!(
                item["state"].as_str(),
                Some("pending" | "resolved" | "cancelled")
            )
            || item["channels"].as_object().is_none_or(|values| {
                values.len() != 2
                    || CHANNELS.iter().any(|name| {
                        !matches!(
                            values.get(*name).and_then(|v| v["state"].as_str()),
                            Some(
                                "not_attempted"
                                    | "dispatching"
                                    | "uncertain"
                                    | "accepted"
                                    | "failed"
                                    | "unavailable"
                            )
                        )
                    })
            })
        {
            return Err(UNAVAILABLE);
        }
    }
    Ok(value)
}

fn save(root: &Profile, value: &Value) -> Result<(), Failure> {
    let bytes = serde_json::to_vec(value).map_err(|_| UNAVAILABLE)?;
    if bytes.len() > 4 * 1024 * 1024 {
        return Err(UNAVAILABLE);
    }
    root.replace_private_file(c"decision-deliveries.json", &bytes)
        .map_err(|_| UNAVAILABLE)
}

pub(crate) fn synchronize(
    root: &Profile,
    config: &Map<String, Value>,
    complete: Option<&[&Value]>,
) -> Result<Vec<Value>, Failure> {
    let _lock = root
        .lock_private(c"decision-deliveries.lock")
        .map_err(|_| UNAVAILABLE)?;
    let mut data = journal(root)?;
    if let Some(current) = complete {
        let mut active = HashSet::new();
        let entries = data["decisions"].as_object_mut().ok_or(UNAVAILABLE)?;
        for card in current {
            let repo = card["repository"].as_str().ok_or(UNAVAILABLE)?;
            let number = card["number"].as_u64().ok_or(UNAVAILABLE)?;
            let head = card["head"].as_str().ok_or(UNAVAILABLE)?;
            let id = decision_id(repo, number, head);
            entries.entry(id.clone()).or_insert_with(||json!({"id":id,"repository":repo,"number":number,"head":head.to_ascii_lowercase(),"state":"pending",
                "channels":{"ios_push":{"state":"unavailable"},"instinct_imessage":{"state":"unavailable"}}}));
            active.insert(id);
        }
        for (key, item) in entries {
            if item["state"] == "pending" && !active.contains(key) {
                item["state"] = json!("resolved");
            }
            for channel in CHANNELS {
                match item["channels"][channel]["state"].as_str() {
                    Some("dispatching") => item["channels"][channel] = json!({"state":"uncertain"}),
                    Some("not_attempted") if item["state"] == "pending" => {
                        item["channels"][channel] = json!({"state":"unavailable"})
                    }
                    _ => (),
                }
            }
        }
        save(root, &data)?;
    }
    Ok(data["decisions"].as_object().ok_or(UNAVAILABLE)?.values().filter(|item|item["state"]=="pending"&&item["repository"].as_str().is_some_and(|repo|config.contains_key(repo)))
        .map(|item|json!({"id":item["id"],"repository":item["repository"],"number":item["number"],"head":item["head"],"state":item["state"],
            "channels":{"instinct_imessage":{"state":item["channels"]["instinct_imessage"]["state"]},"ios_push":{"state":item["channels"]["ios_push"]["state"]}}})).collect())
}

pub(crate) fn resolve(root: &Profile, repo: &str, number: u64, head: &str) -> Result<(), Failure> {
    let _lock = root
        .lock_private(c"decision-deliveries.lock")
        .map_err(|_| UNAVAILABLE)?;
    let mut data = journal(root)?;
    let id = decision_id(repo, number, head);
    if let Some(item) = data["decisions"].get_mut(id) {
        if item["state"] == "pending" {
            item["state"] = json!("resolved");
            save(root, &data)?;
        }
    }
    Ok(())
}

fn decision_id(repo: &str, number: u64, head: &str) -> String {
    let mut message = vec![
        0x5a, 0x6d, 0x05, 0xe7, 0x3f, 0x1d, 0x47, 0xfb, 0x9e, 0x04, 0x91, 0x72, 0xb1, 0xbb, 0x03,
        0x58,
    ];
    message.extend(format!("{repo}#{number}@{}", head.to_ascii_lowercase()).bytes());
    let mut id = sha1(message);
    id[6] = (id[6] & 0x0f) | 0x50;
    id[8] = (id[8] & 0x3f) | 0x80;
    let mut output = String::new();
    for (i, byte) in id[..16].iter().enumerate() {
        if matches!(i, 4 | 6 | 8 | 10) {
            output.push('-');
        }
        output.push_str(&format!("{byte:02x}"));
    }
    output
}

// Standard SHA-1 only for the incumbent's deterministic UUIDv5 data format,
// never for authentication, signing or evidence of integrity.
fn sha1(mut data: Vec<u8>) -> [u8; 20] {
    let bits = (data.len() as u64) * 8;
    data.push(0x80);
    while data.len() % 64 != 56 {
        data.push(0);
    }
    data.extend(bits.to_be_bytes());
    let mut sum = [
        0x67452301_u32,
        0xefcdab89,
        0x98badcfe,
        0x10325476,
        0xc3d2e1f0,
    ];
    for block in data.chunks_exact(64) {
        let mut words = [0_u32; 80];
        for (i, n) in block.chunks_exact(4).enumerate() {
            words[i] = u32::from_be_bytes([n[0], n[1], n[2], n[3]]);
        }
        for i in 16..80 {
            words[i] = (words[i - 3] ^ words[i - 8] ^ words[i - 14] ^ words[i - 16]).rotate_left(1);
        }
        let [mut a, mut b, mut c, mut d, mut e] = sum;
        for (i, w) in words.into_iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | (!b & d), 0x5a827999),
                20..=39 => (b ^ c ^ d, 0x6ed9eba1),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8f1bbcdc),
                _ => (b ^ c ^ d, 0xca62c1d6),
            };
            let t = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(w);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = t;
        }
        for (total, n) in sum.iter_mut().zip([a, b, c, d, e]) {
            *total = total.wrapping_add(n);
        }
    }
    let mut bytes = [0; 20];
    for (to, from) in bytes.chunks_exact_mut(4).zip(sum) {
        to.copy_from_slice(&from.to_be_bytes());
    }
    bytes
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stable_uuid_matches_incumbent_and_normalizes_head_case() {
        assert_eq!(
            decision_id("fixture/repo", 7, &"A".repeat(40)),
            "da10379f-5770-51cd-b250-c4177c32051e"
        );
    }
}
