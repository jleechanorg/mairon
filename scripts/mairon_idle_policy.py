"""Validation, deterministic priority ranking, and refill candidate filtering."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

_POLICY_PATH = Path(__file__).resolve().parents[1] / "mairon" / "idle-work.json"
_STAGES = {"incident.recent", "incident.older", "audit.recent", "audit.older", "rewrite"}
_FAMILIES = {"incident", "audit", "rewrite"}
_JOB_FIELDS = {"id", "key", "source", "event", "owner", "target", "eligible",
               "task", "first_action", "stream", "evidence"}


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key: {key}")
        result[key] = value
    return result


def load(raw: bytes | str) -> dict[str, Any]:
    """Load one JSON policy, rejecting duplicate keys and non-finite values."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        value = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=lambda token: (_ for _ in ()).throw(ValueError(f"invalid constant: {token}")),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid idle-work policy JSON") from exc
    return validate(value)


def validate(config: Any) -> dict[str, Any]:
    """Validate and copy the complete versioned priority policy."""
    if not isinstance(config, dict) or set(config) != {"version", "hours", "order", "sources"}:
        raise ValueError("policy fields")
    if type(config["version"]) is not int or config["version"] != 1:
        raise ValueError("policy version")

    hours = config["hours"]
    if (not isinstance(hours, list) or len(hours) != 2
            or any(type(value) is not int for value in hours)
            or not 0 < hours[0] < hours[1]):
        raise ValueError("policy hours")

    order = config["order"]
    if (not isinstance(order, list) or len(order) != len(_STAGES)
            or any(not isinstance(stage, str) or stage not in _STAGES for stage in order)
            or set(order) != _STAGES):
        raise ValueError("policy order")

    sources = config["sources"]
    if not isinstance(sources, dict) or set(sources) != _FAMILIES:
        raise ValueError("policy source families")
    normalized: dict[str, list[str]] = {}
    all_sources: set[str] = set()
    for family in ("incident", "audit", "rewrite"):
        values = sources[family]
        if (not isinstance(values, list) or not values
                or any(not isinstance(source, str) or not source for source in values)
                or len(values) != len(set(values))):
            raise ValueError(f"policy sources: {family}")
        if all_sources.intersection(values):
            raise ValueError("source appears in multiple families")
        all_sources.update(values)
        normalized[family] = list(values)

    if all_sources - {"gmail","slack","pr","main","worldai"}:
        raise ValueError("unknown provider")
    return {"version": 1, "hours": list(hours), "order": list(order), "sources": normalized}


try:
    DEFAULT = load(_POLICY_PATH.read_bytes())
except OSError as exc:  # A missing checked-in default is a packaging error, not an empty policy.
    raise RuntimeError(f"cannot read default idle-work policy: {_POLICY_PATH}") from exc


def rank(config: Mapping[str, Any], now: int, rows: Iterable[tuple[str, str, int]]) -> list[str]:
    """Rank eligible normalized rows by configured tier, event time, then work ID."""
    policy = validate(dict(config))
    if type(now) is not int:
        raise ValueError("now must be integer epoch seconds")
    recent, oldest = (hours * 3600 for hours in policy["hours"])
    source_family = {
        source: family
        for family, family_sources in policy["sources"].items()
        for source in family_sources
    }
    priority = {stage: index for index, stage in enumerate(policy["order"])}
    best: dict[str, tuple[int, int, str]] = {}

    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 3:
            continue
        key, source, event = row
        if (not isinstance(key, str) or not key or not isinstance(source, str)
                or type(event) is not int or source not in source_family):
            continue
        age = now - event
        if age < 0:
            continue
        family = source_family[source]
        if family != "rewrite" and age > oldest:
            continue
        tier = family if family == "rewrite" else family + (".recent" if age <= recent else ".older")
        score = (priority[tier], -event, key)
        prior = best.get(key)
        if prior is None or score < prior:
            best[key] = score

    return sorted(best, key=best.__getitem__)


def revision(window: Mapping[str, Any], slot: int, policy: Mapping[str, Any], feed: Mapping[str, Any]) -> str:
    """Hash the complete normalized publication envelope, excluding only revision."""
    normalized_policy = validate(dict(policy))
    if type(slot) is not int:
        raise ValueError("slot must be integer epoch seconds")
    if not isinstance(window, Mapping) or not isinstance(feed, Mapping):
        raise ValueError("revision inputs must be mappings")
    body = {key: value for key, value in feed.items() if key != "revision"}
    payload = json.dumps([dict(window), slot, normalized_policy, body], sort_keys=True,
                         separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def select(
    config: Mapping[str, Any],
    now: int,
    jobs: Iterable[Mapping[str, Any]],
    seats: Iterable[str],
    active: Mapping[int, Mapping[str, Any]],
    reserved: Iterable[str],
    retries: Mapping[str, int],
    targets: Mapping[str, str],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Return ranked, currently claimable jobs and deterministic exclusion counts."""
    policy = validate(dict(config))
    roster = set(seats)
    reserved_ids = set(reserved)
    active_claims = list(active.values())
    excluded = {name: 0 for name in (
        "invalid", "stale", "reserved", "active_seat", "duplicate", "no_eligible_seat", "retry" )}
    candidates: list[dict[str, Any]] = []
    ranking_rows: list[tuple[str, str, int]] = []

    for raw in jobs:
        if not isinstance(raw, Mapping) or not _JOB_FIELDS.issubset(raw):
            excluded["invalid"] += 1
            continue
        job = dict(raw)
        if (any(not isinstance(job[name], str) or not job[name] for name in
                ("id", "key", "source", "owner", "target", "task", "first_action", "stream", "evidence"))
                or type(job["event"]) is not int or not isinstance(job["eligible"], list)
                or any(not isinstance(seat, str) or not seat for seat in job["eligible"])):
            excluded["invalid"] += 1
            continue
        family = next((f for f, sources in policy["sources"].items() if job["source"] in sources), None)
        if family is None or job["stream"] != family or job["event"] > now:
            excluded["invalid"] += 1
            continue
        age = now - job["event"]
        if family != "rewrite" and age > policy["hours"][1] * 3600:
            excluded["stale"] += 1
            continue
        if job["id"] in reserved_ids:
            excluded["reserved"] += 1
            continue
        if any(claim.get("job") == job["id"] or claim.get("target") == job["target"] for claim in active_claims):
            excluded["active_seat"] += 1
            continue
        if job["id"] in targets and targets[job["id"]] != job["target"]:
            excluded["stale"] += 1
            continue
        if job["id"] in retries:
            if type(job.get("retry_after_attempt")) is not int or job["retry_after_attempt"] != retries[job["id"]]:
                excluded["retry"] += 1
                continue
        elif job.get("retry_after_attempt") is not None:
            excluded["retry"] += 1
            continue
        active_seats = {claim.get("seat") for claim in active_claims}
        before = list(dict.fromkeys(job["eligible"]))
        job["eligible"] = [seat for seat in before if seat in roster and seat not in active_seats]
        excluded["active_seat"] += sum(1 for seat in before if seat in roster and seat in active_seats)
        if not job["eligible"]:
            excluded["no_eligible_seat"] += 1
            continue
        candidates.append(job)
        ranking_rows.append((job["id"], job["source"], job["event"]))

    ids = rank(policy, now, ranking_rows)
    winner_by_id: dict[str, dict[str, Any]] = {}
    for job in candidates:
        prior = winner_by_id.get(job["id"])
        family = next(f for f, sources in policy["sources"].items() if job["source"] in sources)
        age = now - job["event"]
        tier = family if family == "rewrite" else family + (".recent" if age <= policy["hours"][0] * 3600 else ".older")
        score = (policy["order"].index(tier), -job["event"], job["id"])
        if prior is None:
            winner_by_id[job["id"]] = job
            continue
        prior_family = next(f for f, sources in policy["sources"].items() if prior["source"] in sources)
        prior_age = now - prior["event"]
        prior_tier = prior_family if prior_family == "rewrite" else prior_family + (".recent" if prior_age <= policy["hours"][0] * 3600 else ".older")
        prior_score = (policy["order"].index(prior_tier), -prior["event"], prior["id"])
        if score < prior_score:
            winner_by_id[job["id"]] = job

    selected: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for job_id in ids:
        job = winner_by_id[job_id]
        if job["key"] in seen_keys:
            excluded["duplicate"] += 1
            continue
        seen_keys.add(job["key"])
        selected.append(job)
    excluded["duplicate"] += len(candidates) - len(winner_by_id)
    return selected, excluded
