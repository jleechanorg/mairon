#!/usr/bin/env python3
"""Pure local refill board: propose a ranked job for each free seat, or a reason.

Authority: roadmap sq-mairon-refill-design-2026-12-28.md. Reads one UTF-8 JSON
object on stdin, validates it, and prints one compact JSON object on stdout.
Never sends, writes, reads the clock, opens a network connection or changes a
dispatch. Invalid input exits 2 with `invalid refill input` on stderr.
"""
from __future__ import annotations

import json
import re
import sys

ID_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
STATES = ("free", "busy", "held", "pending", "approval", "quota", "route", "unknown")
SAMPLE_KEYS = {"pass", "check", "complete", "seats", "jobs"}
JOB_KEYS = {"id", "owner", "eligible"}


class Invalid(ValueError):
    pass


def _unique(pairs):
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise Invalid("duplicate key")
        seen[key] = value
    return seen


def _no_constant(token):
    raise Invalid("non-finite number")


def _minute(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise Invalid(field)
    return value


def _identifier(value):
    if not isinstance(value, str) or not value or not ID_RE.fullmatch(value):
        raise Invalid("identifier")
    return value


def _object(value, keys, field):
    if not isinstance(value, dict) or set(value) != keys:
        raise Invalid(field)
    return value


def parse(raw):
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        sample = json.loads(text, object_pairs_hook=_unique, parse_constant=_no_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Invalid("json") from None
    _object(sample, SAMPLE_KEYS, "sample")
    pass_min = _minute(sample["pass"], "pass")
    check = _minute(sample["check"], "check")
    if check <= pass_min:
        raise Invalid("check")
    if not isinstance(sample["complete"], bool):
        raise Invalid("complete")
    seats = sample["seats"]
    if not isinstance(seats, dict):
        raise Invalid("seats")
    clean_seats = {}
    for seat, state in seats.items():
        _identifier(seat)
        if not isinstance(state, str) or state not in STATES:
            raise Invalid("state")
        clean_seats[seat] = state
    jobs = sample["jobs"]
    if not isinstance(jobs, list):
        raise Invalid("jobs")
    clean_jobs, seen_jobs = [], set()
    for job in jobs:
        _object(job, JOB_KEYS, "job")
        job_id, owner = _identifier(job["id"]), _identifier(job["owner"])
        if job_id in seen_jobs:
            raise Invalid("duplicate job")
        seen_jobs.add(job_id)
        eligible = job["eligible"]
        if not isinstance(eligible, list):
            raise Invalid("eligible")
        clean_edges = []
        for edge in eligible:
            _identifier(edge)
            if edge not in clean_seats or edge in clean_edges:
                raise Invalid("edge")
            clean_edges.append(edge)
        clean_jobs.append({"id": job_id, "owner": owner, "eligible": clean_edges})
    return {"pass": pass_min, "check": check, "complete": sample["complete"],
            "seats": clean_seats, "jobs": clean_jobs}


def allocate(seats, jobs):
    """Ranked augmenting-path matching. Earlier jobs never lose their seat."""
    free = {seat for seat, state in seats.items() if state == "free"}
    owner_of = {}                     # seat -> job id currently proposed
    job_seat = {}                     # job id -> seat

    job_by_id = {job["id"]: job for job in jobs}

    def augment(job):
        # Iterative DFS (same order and relocation tie-break as the recursive
        # form, without Python recursion depth limits on long chains).
        visited = set()
        stack = [{"job": job, "seats": sorted(s for s in job["eligible"] if s in free),
                  "i": 0, "chosen": None}]
        while stack:
            frame = stack[-1]
            if frame["i"] >= len(frame["seats"]):
                stack.pop()
                continue
            seat = frame["seats"][frame["i"]]
            frame["i"] += 1
            if seat in visited:
                continue
            visited.add(seat)
            holder = owner_of.get(seat)
            frame["chosen"] = seat
            if holder is None:
                for link in stack:
                    owner_of[link["chosen"]] = link["job"]["id"]
                    job_seat[link["job"]["id"]] = link["chosen"]
                return True
            stack.append({"job": job_by_id[holder],
                          "seats": sorted(s for s in job_by_id[holder]["eligible"] if s in free),
                          "i": 0, "chosen": None})
        return False

    for job in jobs:
        augment(job)

    out_seats = {}
    for seat, state in seats.items():
        if state == "free":
            job_id = owner_of.get(seat)
            out_seats[seat] = ["propose", job_id] if job_id else ["no_eligible_work"]
        else:
            out_seats[seat] = [state]
    waiting = {}
    for job in jobs:
        if job["id"] in job_seat:
            continue
        edges = job["eligible"]
        if not edges:
            waiting[job["id"]] = "incompatible"
        elif all(seats[s] != "free" for s in edges):
            waiting[job["id"]] = "unavailable"
        else:
            waiting[job["id"]] = "capacity"
    return out_seats, waiting


def board(sample):
    if not sample["complete"]:
        out_seats = {seat: ["refresh"] if state == "free" else [state]
                     for seat, state in sample["seats"].items()}
        waiting = {job["id"]: "refresh" for job in sample["jobs"]}
    else:
        out_seats, waiting = allocate(sample["seats"], sample["jobs"])
    return {"pass": sample["pass"], "check": sample["check"],
            "seats": out_seats, "waiting": waiting}


def action_ledger_counts(rows):
    """Count sent once per attempt ID and starts once per verified start.

    None (missing ledger in a pilot) reports unknown, never zero.
    """
    if rows is None:
        return {"sent": "unknown", "starts": "unknown", "unresolved_intents": "unknown"}
    def proven(value):
        return isinstance(value, str) and bool(value.strip())

    merged = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        attempt = row.get("attempt_id")
        if not isinstance(attempt, str) or not attempt.strip():
            continue
        evidence = merged.setdefault(attempt.strip(), {"receipt": False, "start": False})
        if proven(row.get("transport_receipt")):
            evidence["receipt"] = True
        if proven(row.get("verified_start")):
            evidence["start"] = True
    sent = [a for a, e in merged.items() if e["receipt"]]
    starts = [a for a, e in merged.items() if e["start"]]
    unresolved = [a for a, e in merged.items() if not e["receipt"] and not e["start"]]
    return {"sent": len(sent), "starts": len(starts), "unresolved_intents": len(unresolved)}


def main() -> int:
    raw = sys.stdin.buffer.read()
    try:
        sample = parse(raw)
    except Invalid:
        sys.stderr.write("invalid refill input\n")
        return 2
    sys.stdout.write(json.dumps(board(sample), sort_keys=True,
                                separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
