"""Durable cache for authorized, already-normalized idle work source pages."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

SOURCES = ("gmail", "slack", "pr", "main", "worldai")
JOB_KEYS = {"id", "owner", "target", "eligible", "task", "first_action", "stream", "evidence",
            "source", "event", "key", "provider_id"}


def _bytes(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                       allow_nan=False) + "\n").encode()


def _replace_source_state(path: Path, payload: bytes):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        dfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        tmp.unlink(missing_ok=True)


def _path(root, source, binding):
    digest = hashlib.sha256(binding.encode()).hexdigest()[:20]
    return Path(root) / "idle-sources" / f"{source}-{digest}.json"


def _load(path):
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    expected = {"version", "source", "binding", "from", "to", "prior", "next", "rows", "complete",
                "snapshot_id", "inventory_ids", "stable_snapshot", "aliases", "keys"}
    return state if isinstance(state, dict) and set(state) == expected and state["version"] == 1 else None


def _valid_job(row, source):
    if not isinstance(row, dict) or ("source" in row and row["source"] != source):
        return None
    row = dict(row, source=source)
    if not JOB_KEYS <= set(row) or set(row) - JOB_KEYS - {"retry_after_attempt"}:
        return None
    if not all(isinstance(row.get(k), str) and row[k] for k in ("id", "target", "task", "first_action",
                                                                 "stream", "evidence", "key", "provider_id")):
        return None
    if row["owner"] != "coord" or not re.fullmatch(r"[A-Za-z0-9._/-]+", row["id"]):
        return None
    if isinstance(row["event"], bool) or not isinstance(row["event"], int) or row["event"] < 0:
        return None
    retry = row.get("retry_after_attempt")
    if retry is not None and (isinstance(retry, bool) or not isinstance(retry, int) or retry < 1):
        return None
    if (not isinstance(row["eligible"], list) or
            not all(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9._/-]+", s) for s in row["eligible"]) or
            len(set(row["eligible"])) != len(row["eligible"])):
        return None
    return dict(row)


def ingest(root: Path, page: dict, policy: dict, now: int) -> dict:
    """Atomically merge one page and return {status, rows, next}.

    Page fields: source, binding, from, to, prior, next, rows, complete,
    snapshot_id, inventory_ids and stable_snapshot. A page alone never proves
    completeness unless it exhausts the provider and gives a stable snapshot
    or independently verified inventory of all normalized IDs in the interval.
    """
    if not isinstance(page, dict) or not isinstance(policy, dict):
        raise ValueError("invalid source page")
    source, binding = page.get("source"), page.get("binding")
    configured = {s for group in policy["sources"].values() for s in group}
    if source not in SOURCES or source not in configured or not isinstance(binding, str) or not binding:
        raise ValueError("unconfigured source binding")
    start, end = page.get("from"), page.get("to")
    if any(isinstance(x, bool) or not isinstance(x, int) for x in (start, end, now)) or start < 0 or end < start:
        raise ValueError("invalid source interval")
    # A provider scan pins its upper/lower bound once. It may finish during a
    # later routine tick, so compare the lower bound to the pinned end, not the
    # wall clock at the last page.
    if end > now or start < end - int(policy["hours"][1]) * 3600:
        raise ValueError("source interval outside configured window")
    rows = page.get("rows")
    if not isinstance(rows, list) or not isinstance(page.get("complete"), bool):
        raise ValueError("invalid source rows")
    prior, cursor = page.get("prior"), page.get("next")
    if (prior is not None and not isinstance(prior, str)) or (cursor is not None and not isinstance(cursor, str)):
        raise ValueError("invalid page cursor")
    inventory = page.get("inventory_ids")
    if inventory is not None and (not isinstance(inventory, list) or
                                  not all(isinstance(x, str) and x for x in inventory)):
        raise ValueError("invalid inventory")
    path = _path(root, source, binding)
    old = _load(path)
    interval_replaced = old is not None and (old["from"], old["to"]) != (start, end)
    if interval_replaced:
        # Keep stable provider-ID aliases across overlapping/backfilled ranges,
        # but never carry old interval rows into the new interval as fresh data.
        if prior is not None:
            return {"status": "partial", "rows": old["rows"], "next": old["next"]}
        old = dict(old, rows=[], next=None, complete=False)
        old["from"], old["to"] = start, end
    expected_prior = old["next"] if old else None
    if prior != expected_prior:
        return {"status": "partial", "rows": old["rows"] if old else [], "next": expected_prior}
    aliases = dict(old["aliases"]) if old else {}
    keys = dict(old["keys"]) if old else {}
    merged = {r["provider_id"]: r for r in old["rows"]} if old and prior is not None else {}
    identity_conflict = False
    invalid_row = False
    observed_ids = set(merged)
    for raw in rows:
        row = _valid_job(raw, source)
        if row is None:
            invalid_row = True
            continue
        pid, key = row["provider_id"], row["key"]
        observed_ids.add(pid)
        previous = aliases.get(pid)
        if previous is not None and previous != key:
            # Revision changes need coord reconciliation, not alias overwrite.
            identity_conflict = True
            continue
        known = keys.get(key)
        if known is not None and known != row["id"]:
            identity_conflict = True
            continue
        aliases[pid] = key
        keys[key] = row["id"]
        if row["event"] <= end and (start <= row["event"] or source in policy["sources"]["rewrite"]):
            merged[pid] = row
    snapshot_id = page.get("snapshot_id")
    stable = page.get("stable_snapshot") is True
    if stable and old and old.get("snapshot_id") not in (None, snapshot_id) and prior is not None:
        # The old offset belongs to the prior provider snapshot. Retain every
        # cached row, but explicitly require a bounded replay from offset zero.
        prior_state = dict(old, complete=False, next=None, snapshot_id=None)
        _replace_source_state(path, _bytes(prior_state))
        return {"status": "partial", "rows": prior_state["rows"], "next": None, "restart": True}
    done = bool(not identity_conflict and not invalid_row and page["complete"] and cursor is None and (stable or inventory is not None))
    if done and inventory is not None:
        wanted = set(inventory)
        if wanted != observed_ids:
            done = False
        else:
            merged = {pid: row for pid, row in merged.items() if pid in wanted}
    state = {"version": 1, "source": source, "binding": binding, "from": start, "to": end,
             "prior": prior, "next": cursor,
             "rows": sorted(merged.values(), key=lambda r: (r["event"], r["provider_id"])),
             "complete": done, "snapshot_id": snapshot_id, "inventory_ids": inventory,
             "stable_snapshot": stable, "aliases": aliases, "keys": keys}
    _replace_source_state(path, _bytes(state))
    return {"status": "complete" if done else "partial", "rows": state["rows"], "next": cursor}


def collect(root: Path, policy: dict, now: int) -> tuple[list[dict], dict[str, str]]:
    configured = {s: family for family, members in policy["sources"].items() for s in members}
    coverage = {s: "unavailable" for s in SOURCES if s in configured}
    low, high = now - int(policy["hours"][1]) * 3600, now
    jobs = []
    directory = Path(root) / "idle-sources"
    if directory.is_dir():
        for source in coverage:
            states = [s for f in directory.glob(source + "-*.json") if (s := _load(f)) is not None]
            if not states:
                continue
            coverage[source] = ("complete" if all(
                s["complete"] and s["from"] <= low and s["to"] <= now and
                0 <= now - s["to"] <= 600 for s in states
            ) else "partial")
            for state in states:
                # Partial caches do not prove current target state. The scan
                # owner must complete/reverify before rows become offers.
                if not state["complete"] or now - state["to"] > 600:
                    continue
                for row in state["rows"]:
                    eligible_time = row["event"] <= high and (
                        configured[row["source"]] == "rewrite" or row["event"] >= low
                    )
                    if eligible_time:
                        # Keep cross-family alternatives intact. The policy
                        # selector owns priority-aware identity reconciliation.
                        jobs.append(row)
    recent = int(policy["hours"][0]) * 3600
    rank = {name: i for i, name in enumerate(policy["order"])}
    def tier(row):
        family = configured[row["source"]]
        return family if family == "rewrite" else family + (".recent" if now - row["event"] <= recent else ".older")
    jobs.sort(key=lambda r: (rank.get(tier(r), len(rank)), -r["event"], r["id"], r["source"]))
    return jobs, coverage
