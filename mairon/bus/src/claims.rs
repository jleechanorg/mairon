//! Lease claims and releases under `bus.lock` (`bd-7q7u` Slice 2).
use crate::{acquire_lock, check_clean, is_hex40, open_board_file};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashSet};
use std::fs::OpenOptions;
use std::io::{BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::path::Path;

pub const REVIEW_LEASE_MS: u64 = 45 * 60 * 1000;
pub const DONE_HOLD_MS: u64 = 24 * 60 * 60 * 1000;
pub const EDIT_LEASE_MS: u64 = 45 * 60 * 1000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LeaseState {
    Active,
    Done,
    Abandoned,
}

impl LeaseState {
    pub fn as_str(&self) -> &'static str {
        match self {
            LeaseState::Active => "active",
            LeaseState::Done => "done",
            LeaseState::Abandoned => "abandoned",
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ClaimEntry {
    pub lease_id: String,
    pub key: String,
    pub seat: String,
    /// Optional routing lane; legacy claims may have none.
    pub lane: Option<String>,
    /// Stable 1-based slot; zero marks an ambiguous legacy/corrupt record.
    pub slot: usize,
    pub ts: u64,
    /// Board cursor for new-format records; zero means legacy snapshot-only.
    pub cursor_ts: u64,
    pub expires_at: u64,
    pub state: LeaseState,
    pub hold_until: u64,
}

impl ClaimEntry {
    pub fn render(&self) -> String {
        let status = match self.state {
            LeaseState::Active => format!("active expires={}", self.expires_at),
            LeaseState::Done => format!("done hold_until={}", self.hold_until),
            LeaseState::Abandoned => "abandoned".into(),
        };
        let lane = self.lane.as_deref().map(|l| format!(" lane={l}")).unwrap_or_default();
        format!("[claim] {} {} {} slot={} {}{}", self.lease_id, self.seat, self.key, self.slot, status, lane)
    }

    pub fn is_holding(&self, now_ms: u64) -> bool {
        match self.state {
            LeaseState::Active => self.expires_at > now_ms,
            LeaseState::Done => self.hold_until > now_ms,
            LeaseState::Abandoned => false,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ClaimOutcome {
    Granted {
        lease_id: String,
        key: String,
        seat: String,
        slot: usize,
        expires_at: u64,
        previous_holder: Option<String>,
    },
    Denied {
        key: String,
        seat: String,
        reason: String,
    },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReleaseOutcome {
    pub applied: bool,
    pub lease_id: String,
    pub key: String,
    pub state: LeaseState,
}

fn parse_key_spec(key: &str) -> Result<(usize, u64, bool), String> {
    check_clean("key", key, false)?;
    if let Some(rest) = key.strip_prefix("review:") {
        let (pr, sha) = rest.split_once('@').ok_or("review key must be review:<repo>#<n>@<40sha>")?;
        if !is_hex40(sha) {
            return Err("review key SHA must be 40 hex chars".into());
        }
        let (repo, num) = pr.split_once('#').ok_or("review key must contain repo#n")?;
        if repo.is_empty() || num.is_empty() || !num.bytes().all(|b| b.is_ascii_digit()) {
            return Err("invalid review key repo#n".into());
        }
        return Ok((2, REVIEW_LEASE_MS, true));
    }
    if let Some(rest) = key.strip_prefix("edit:") {
        let (repo, branch) = rest.split_once(':').ok_or("edit key must be edit:<repo>:<branch>")?;
        if repo.is_empty() || branch.is_empty() {
            return Err("invalid edit key".into());
        }
        return Ok((1, EDIT_LEASE_MS, false));
    }
    Err("key must start with review: or edit:".into())
}

fn claims_path(dir: &Path) -> std::path::PathBuf {
    dir.join("claims.jsonl")
}

#[derive(Default)]
pub(crate) struct ClaimCursors {
    pub high: u64,
    pub seen: HashSet<u64>,
    pub fault: bool,
}
impl ClaimCursors {
    fn observe(&mut self, value: Option<&Value>, damaged: &mut usize) -> u64 {
        match value {
            None => 0, // legacy: snapshot only
            Some(value) => match value.as_u64() {
                Some(ts) if ts > self.high => {
                    self.high = ts;
                    self.seen.insert(ts);
                    ts
                }
                _ => {
                    *damaged += 1;
                    self.fault = true;
                    0
                }
            },
        }
    }
}
fn read_claims_unlocked(dir: &Path) -> Result<(Vec<ClaimEntry>, usize, u64, ClaimCursors), String> {
    let path = claims_path(dir);
    let file = match open_board_file(OpenOptions::new().read(true), &path) {
        Ok(file) => file,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
            return Ok((Vec::new(), 0, 0, ClaimCursors::default()));
        }
        Err(e) => return Err(format!("open claims: {e}")),
    };
    let mut by_id: BTreeMap<String, ClaimEntry> = BTreeMap::new();
    let mut order: Vec<String> = Vec::new();
    let mut damaged = 0usize;
    let mut high_water = 0u64;
    let mut cursors = ClaimCursors::default();

    for line in BufReader::new(file).lines() {
        let line = match line {
            Ok(l) => l,
            Err(_) => { damaged += 1; continue; }
        };
        if line.is_empty() { continue; }
        let val: Value = match serde_json::from_str(&line) {
            Ok(v) => v,
            Err(_) => { damaged += 1; continue; }
        };
        let Some(m) = val.as_object() else { damaged += 1; continue; };
        let op = m.get("op").and_then(Value::as_str);
        let cursor_ts = if matches!(op, Some("claim" | "release")) {
            cursors.observe(m.get("cursor_ts"), &mut damaged)
        } else { 0 };
        match op {
            Some("claim") => {
                let (Some(lease_id), Some(key), Some(seat), Some(ts), Some(expires_at)) = (
                    m.get("lease_id").and_then(Value::as_str),
                    m.get("key").and_then(Value::as_str),
                    m.get("seat").and_then(Value::as_str),
                    m.get("ts").and_then(Value::as_u64),
                    m.get("expires_at").and_then(Value::as_u64),
                ) else { damaged += 1; continue; };
                let prior_lane = by_id.get(lease_id).and_then(|entry| entry.lane.clone());
                let lane = match m.get("lane") {
                    None | Some(Value::Null) => prior_lane.clone(),
                    Some(Value::String(value)) if check_clean("lane", value, false).is_ok()
                        && prior_lane.as_ref().is_none_or(|prior| prior == value) => Some(value.clone()),
                    Some(_) => { damaged += 1; prior_lane.clone() }
                };
                high_water = high_water.max(ts);
                let max_slots = parse_key_spec(key).map_or(0, |(n, _, _)| n);
                // Legacy records have no slot. Replay allocation against holders
                // at the event time, and preserve the same ID's slot on renewal.
                let old_slot = by_id.get(lease_id).map(|entry| entry.slot);
                let slot = match m.get("slot") {
                    Some(value) => value.as_u64()
                        .and_then(|n| usize::try_from(n).ok())
                        .filter(|&n| n > 0 && n <= max_slots
                            && old_slot.is_none_or(|old| old == n))
                        .unwrap_or(0),
                    None => old_slot.unwrap_or_else(|| (1..=max_slots)
                        .find(|&n| !by_id.values().any(|entry| entry.key == key
                            && entry.is_holding(high_water) && entry.slot == n))
                        .unwrap_or(0)),
                };
                if slot == 0 { damaged += 1; }
                if !by_id.contains_key(lease_id) {
                    order.push(lease_id.to_string());
                }
                by_id.insert(lease_id.to_string(), ClaimEntry {
                    lease_id: lease_id.to_string(),
                    key: key.to_string(),
                    seat: seat.to_string(),
                    lane,
                    slot,
                    ts,
                    cursor_ts,
                    expires_at,
                    state: LeaseState::Active,
                    hold_until: expires_at,
                });
            }
            Some("release") => {
                let (Some(lease_id), Some(key), Some(state_s), Some(hold_until)) = (
                    m.get("lease_id").and_then(Value::as_str),
                    m.get("key").and_then(Value::as_str),
                    m.get("state").and_then(Value::as_str),
                    m.get("hold_until").and_then(Value::as_u64),
                ) else { damaged += 1; continue; };
                let state = match state_s {
                    "done" => LeaseState::Done,
                    "abandoned" => LeaseState::Abandoned,
                    _ => { damaged += 1; continue; }
                };
                if let Some(entry) = by_id.get_mut(lease_id) {
                    if entry.key == key && entry.state == LeaseState::Active {
                        // Older logs already carry the release timestamp. Fall back
                        // to the event time implied by hold_until for legacy records.
                        let event_ts = m.get("ts").and_then(Value::as_u64).unwrap_or_else(|| {
                            if state == LeaseState::Done { hold_until.saturating_sub(DONE_HOLD_MS) } else { hold_until }
                        });
                        high_water = high_water.max(event_ts);
                        entry.cursor_ts = cursor_ts;
                        entry.state = state;
                        entry.hold_until = hold_until;
                    }
                }
            }
            _ => damaged += 1,
        }
    }
    let entries = order.into_iter().filter_map(|id| by_id.remove(&id)).collect();
    Ok((entries, damaged, high_water, cursors))
}

fn append_record(dir: &Path, val: &Value) -> Result<(), String> {
    let mut file = open_board_file(OpenOptions::new().read(true).create(true).append(true), &claims_path(dir))
        .map_err(|e| format!("open claims for append: {e}"))?;
    let mut line = String::new();
    if file.metadata().map_err(|e| e.to_string())?.len() > 0 {
        file.seek(SeekFrom::End(-1)).map_err(|e| e.to_string())?;
        let mut last = [0u8; 1];
        file.read_exact(&mut last).map_err(|e| e.to_string())?;
        if last[0] != b'\n' { line.push('\n'); }
    }
    line.push_str(&val.to_string());
    line.push('\n');
    file.write_all(line.as_bytes()).map_err(|e| format!("write claim: {e}"))?;
    file.sync_all().map_err(|e| format!("sync claims: {e}"))
}

fn make_lease_id(key: &str, seat: &str, ts: u64, seq: usize) -> String {
    let mut h = Sha256::new();
    h.update(key.as_bytes());
    h.update([0]);
    h.update(seat.as_bytes());
    h.update([0]);
    h.update(ts.to_le_bytes());
    h.update(seq.to_le_bytes());
    h.finalize()[..8].iter().map(|b| format!("{b:02x}")).collect()
}

pub fn claim(dir: &Path, key: &str, seat: &str, now_ms: u64) -> Result<ClaimOutcome, String> {
    claim_with_lane(dir, key, seat, None, now_ms)
}

pub fn claim_with_lane(dir: &Path, key: &str, seat: &str, lane: Option<&str>, now_ms: u64) -> Result<ClaimOutcome, String> {
    let (max_slots, lease_ms, one_per_seat) = parse_key_spec(key)?;
    if let Some(l) = lane { check_clean("lane", l, false)?; }
    check_clean("seat", seat, false)?;
    let _guard = acquire_lock(dir, true)?;
    let (entries, _, high_water, cursors) = read_claims_unlocked(dir)?;
    // The caller samples time before the lock. Persisted event order fences
    // older wall-clock samples from reviving a lease superseded by a takeover.
    let now_ms = now_ms.max(high_water);

    let holding: Vec<_> = entries.iter().filter(|e| e.key == key && e.is_holding(now_ms)).collect();
    let holders: Vec<_> = holding.iter().map(|e| format!("{} ({})", e.seat, e.state.as_str())).collect();
    let distinct_seats: std::collections::HashSet<_> = holding.iter().map(|e| e.seat.as_str()).collect();
    let occupied: std::collections::HashSet<_> = holding.iter().map(|e| e.slot).collect();
    if holding.len() > max_slots || occupied.len() != holding.len()
        || occupied.iter().any(|&n| n == 0 || n > max_slots)
        || (one_per_seat && distinct_seats.len() != holding.len()) {
        return Ok(ClaimOutcome::Denied {
            key: key.to_string(), seat: seat.to_string(),
            reason: format!("conflicting held slots: {}", holders.join(", ")),
        });
    }
    let mut previous_holder: Option<String> = None;
    for e in entries.iter().filter(|e| e.key == key) {
        if e.is_holding(now_ms) {
            if e.seat == seat && e.state == LeaseState::Active {
                // Re-append the same lease ID under the lock. Legacy claim readers
                // already update entries by ID; no additional slot is allocated.
                if let (Some(old), Some(new)) = (e.lane.as_deref(), lane) {
                    if old != new {
                        return Ok(ClaimOutcome::Denied { key: key.into(), seat: seat.into(),
                            reason: "active lease already has a different lane".into() });
                    }
                }
                let lane = e.lane.as_deref().or(lane);
                let expires_at = e.expires_at.max(now_ms.saturating_add(lease_ms));
                let cursor_ts = crate::next_board_cursor(dir, now_ms, cursors.high)?;
                let rec = json!({
                    "op": "claim",
                    "lease_id": e.lease_id,
                    "key": key,
                    "seat": seat,
                    "slot": e.slot,
                    "lane": lane,
                    "ts": now_ms,
                    "cursor_ts": cursor_ts,
                    "expires_at": expires_at,
                });
                append_record(dir, &rec)?;
                return Ok(ClaimOutcome::Granted {
                    lease_id: e.lease_id.clone(),
                    key: key.to_string(),
                    seat: seat.to_string(),
                    slot: e.slot,
                    expires_at,
                    previous_holder: None,
                });
            }
            if one_per_seat && e.seat == seat {
                return Ok(ClaimOutcome::Denied {
                    key: key.to_string(),
                    seat: seat.to_string(),
                    reason: format!("seat {} already holds a {} slot on this key", e.seat, e.state.as_str()),
                });
            }
        } else if e.state == LeaseState::Active && e.expires_at <= now_ms {
            previous_holder = Some(e.seat.clone());
        }
    }
    if holders.len() >= max_slots {
        return Ok(ClaimOutcome::Denied {
            key: key.to_string(),
            seat: seat.to_string(),
            reason: format!("all {max_slots} slot(s) occupied: {}", holders.join(", ")),
        });
    }
    let slot = (1..=max_slots).find(|n| !occupied.contains(n))
        .ok_or("no free lease slot")?;
    let lease_id = make_lease_id(key, seat, now_ms, entries.len());
    let expires_at = now_ms.saturating_add(lease_ms);
    let cursor_ts = crate::next_board_cursor(dir, now_ms, cursors.high)?;
    let rec = json!({
        "op": "claim",
        "lease_id": lease_id,
        "key": key,
        "seat": seat,
        "slot": slot,
        "lane": lane,
        "ts": now_ms,
        "cursor_ts": cursor_ts,
        "expires_at": expires_at,
    });
    append_record(dir, &rec)?;
    Ok(ClaimOutcome::Granted {
        lease_id,
        key: key.to_string(),
        seat: seat.to_string(),
        slot,
        expires_at,
        previous_holder,
    })
}

pub fn release(
    dir: &Path,
    key: &str,
    lease_id: &str,
    seat: Option<&str>,
    state: LeaseState,
    now_ms: u64,
) -> Result<ReleaseOutcome, String> {
    parse_key_spec(key)?;
    check_clean("lease_id", lease_id, false)?;
    if let Some(s) = seat { check_clean("seat", s, false)?; }
    if state == LeaseState::Active {
        return Err("release state must be done or abandoned".into());
    }
    let _guard = acquire_lock(dir, true)?;
    let (entries, _, high_water, cursors) = read_claims_unlocked(dir)?;
    // The caller samples time before the lock. Persisted event order fences
    // older wall-clock samples from reviving a lease superseded by a takeover.
    let now_ms = now_ms.max(high_water);
    let matched = entries.iter().find(|e| {
        e.lease_id == lease_id
            && e.key == key
            && e.state == LeaseState::Active
            && e.expires_at > now_ms
            && seat.is_none_or(|s| e.seat == s)
    });
    let Some(entry) = matched else {
        return Ok(ReleaseOutcome {
            applied: false,
            lease_id: lease_id.to_string(),
            key: key.to_string(),
            state,
        });
    };
    let hold_until = match state {
        LeaseState::Done => now_ms.saturating_add(DONE_HOLD_MS),
        LeaseState::Abandoned => now_ms,
        LeaseState::Active => unreachable!(),
    };
    let cursor_ts = crate::next_board_cursor(dir, now_ms, cursors.high)?;
    let rec = json!({
        "op": "release",
        "lease_id": lease_id,
        "key": key,
        "seat": entry.seat,
        "slot": entry.slot,
        "state": state.as_str(),
        "ts": now_ms,
        "cursor_ts": cursor_ts,
        "hold_until": hold_until,
    });
    append_record(dir, &rec)?;
    Ok(ReleaseOutcome {
        applied: true,
        lease_id: lease_id.to_string(),
        key: key.to_string(),
        state,
    })
}

pub fn active_claims(dir: &Path, now_ms: u64) -> Result<Vec<ClaimEntry>, String> {
    let _guard = acquire_lock(dir, false)?;
    active_claims_unlocked(dir, now_ms)
}

pub(crate) fn active_claims_unlocked(dir: &Path, now_ms: u64) -> Result<Vec<ClaimEntry>, String> {
    Ok(claim_view_unlocked(dir, now_ms)?.0)
}

pub(crate) fn claim_view_unlocked(dir: &Path, now_ms: u64) -> Result<(Vec<ClaimEntry>, usize, ClaimCursors), String> {
    let (entries, damaged, high_water, cursors) = read_claims_unlocked(dir)?;
    let now_ms = now_ms.max(high_water);
    Ok((entries.into_iter().filter(|e| e.is_holding(now_ms)).collect(), damaged, cursors))
}
