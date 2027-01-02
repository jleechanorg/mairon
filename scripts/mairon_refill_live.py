#!/usr/bin/env python3
"""Serialize live refill intents; Cloud Sat remains the source-checking sender."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sys
import time

import mairon_refill as refill
import mairon_dispatch_receipt as dispatch

DEFAULT_JOURNAL = Path.home() / ".local/state/mairon-orch/refill-live.jsonl"


def load(raw):
    return json.loads(raw, object_pairs_hook=refill._unique, parse_constant=refill._no_constant)


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected nonblank string")
    return value


def projection(raw):
    document = load(raw.decode("utf-8"))
    refill._object(document, refill.SAMPLE_KEYS, "sample")
    if not isinstance(document["jobs"], list):
        raise ValueError("jobs")
    targets = {}
    for job in document["jobs"]:
        refill._object(job, refill.JOB_KEYS | {"target"}, "live job")
        targets[refill._identifier(job["id"])] = text(job.pop("target"))
    return refill.parse(json.dumps(document)), targets


def replay(path, *, finishes=None, retries=None, proofs=None):
    """Reconstruct reservations from the durable decisions, never from mutable evidence."""
    active, seats, targets, reserved = {}, set(), {}, set()
    count = 0
    if path.exists():
        with path.open(encoding="utf-8", newline="") as stream:
            for line in stream:
                if not line.endswith("\n"):
                    raise ValueError("torn journal row")
                row = load(line)
                if not isinstance(row, dict):
                    raise ValueError("journal row")
                if "finish" in row:
                    retry = row.get("undelivered", False)
                    keys = {"finish", "evidence"}
                    if retry is True:
                        keys.add("undelivered")
                    refill._object(row, keys, "finish")
                    text(row["evidence"])
                    prior = active.pop(refill._minute(row["finish"], "finish"), None)
                    if not prior:
                        raise ValueError("attempt not open")
                    seats.remove(prior["seat"])
                    if finishes is not None:
                        finishes[prior["seat"]] = prior["attempt"]
                    if proofs is not None:
                        proofs[prior["seat"]] = Path(row["evidence"])
                    if retry and retries is not None:
                        retries[prior["job"]] = prior["attempt"]
                    if retry:
                        reserved.remove(prior["job"])
                    continue
                refill._object(row, {"attempt", "job", "seat", "owner", "pass", "target"}, "claim")
                count += 1
                for field in ("job", "owner", "seat"):
                    refill._identifier(row[field])
                refill._minute(row["pass"], "pass")
                job = row["job"]
                if (refill._minute(row["attempt"], "attempt") != count or job in reserved
                        or row["seat"] in seats or targets.setdefault(job, text(row["target"])) != row["target"]):
                    raise ValueError("inconsistent claim")
                active[count] = row
                reserved.add(job)
                seats.add(row["seat"])
    return active, seats, targets, reserved, count


def claim(sample, targets, state):
    _, seats, prior, reserved, count = state
    if not sample["pass"] <= time.time() // 60 < sample["check"]:
        raise ValueError("expired or future projection")
    if any(prior.get(key, value) != value for key, value in targets.items()):
        raise ValueError("job target changed")
    sample["jobs"] = [j for j in sample["jobs"] if j["id"] not in reserved]
    for seat in seats.intersection(sample["seats"]):
        sample["seats"][seat] = "pending"
    matches = {v[1]: s for s, v in refill.board(sample)["seats"].items() if v[0] == "propose"}
    for job in sample["jobs"]:
        key = job["id"]
        if key in matches:
            return {"attempt": count + 1, "job": key, "seat": matches[key], "owner": job["owner"],
                    "pass": sample["pass"], "target": targets[key]}
    return {}


def finish(args, active):
    original = active.get(args.attempt)
    if not original:
        raise ValueError("attempt not open")
    proof = load(args.proof.read_text(encoding="utf-8"))
    refill._object(proof, set(original) | {"verifier", "source", "disposition"}, "proof")
    text(proof["verifier"])
    text(proof["source"])
    if any(type(proof[k]) is not type(v) or proof[k] != v for k, v in original.items()):
        raise ValueError("proof does not match claim")
    if proof["disposition"] != ("undelivered" if args.undelivered else "completed"):
        raise ValueError("proof disposition mismatch")
    if args.undelivered:
        reconcile_tracked_receipt(args.journal, original, args.proof)
    row = {"finish": args.attempt, "evidence": str(args.proof.absolute())}
    if args.undelivered:
        row["undelivered"] = True
    return row


def reconcile_tracked_receipt(journal: Path, claim: dict, proof_path: Path) -> None:
    """Close only the tracked receipt whose immutable work exactly matches this intent."""
    directory = journal.parent / "dispatches"
    if not directory.is_dir():
        return
    matched = []
    with (directory / ".write.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        mismatched_attempt = False
        for receipt_path, receipt in dispatch._iter_dispatches(directory):
            if receipt.get("backlog_id") != claim["job"] or dispatch._is_completed(receipt):
                continue
            if receipt_path.is_symlink():
                raise ValueError("ambiguous receipt")
            receipt = load(receipt_path.read_text(encoding="utf-8"))
            comparison = receipt.get("comparison") if isinstance(receipt, dict) else None
            work = comparison.get("work") if isinstance(comparison, dict) else None
            if not isinstance(work, dict):
                raise ValueError("untracked receipt for this job")
            tracked_target = work.get("finding_ref")
            if tracked_target is None and work.get("repo") and work.get("head"):
                repo, head = work["repo"], work["head"]
                target = claim["target"]
                if target == f"{repo}@{head}":
                    tracked_target = target
                elif target.startswith(f"{repo}#") and target.endswith(f"@{head}"):
                    tracked_target = target
            same_dispatch = (receipt.get("backlog_id") == claim["job"]
                             and receipt.get("owner") == claim["owner"]
                             and receipt.get("seat") == claim["seat"])
            if (not same_dispatch or tracked_target != claim["target"] or type(work.get("sent")) is not int
                    or work["sent"] < claim["pass"] or work.get("id") != claim["job"]
                    or work.get("owner") != claim["owner"] or work.get("seat") != claim["seat"]
                    or work.get("attempt_id") != receipt_path.name):
                mismatched_attempt = True
                continue
            matched.append((receipt_path, receipt))
        if len(matched) > 1:
            raise ValueError("multiple matching tracked receipts")
        if mismatched_attempt:
            raise ValueError("tracked receipt does not match undelivered intent")
        if matched:
            receipt_path, receipt = matched[0]
            receipt["completed"] = True
            receipt["completed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            receipt["disposition"] = "undelivered"
            receipt["disposition_evidence"] = str(proof_path.absolute())
            dispatch._write_json_atomic(receipt_path, receipt)


@contextmanager
def locked_journal(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _append(path, row):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
        stream.flush()
        os.fsync(fd)


def append_claim(path, row, state, now):
    """Called under journal then sender exclusion, for both manual and idle work."""
    import mairon_fleet as fleet
    root = path.parent
    index = root / "idle-job-keys.json"
    keys = fleet.read(index) if index.exists() else {}
    key = keys.get(row["job"], row["target"])
    for claim_row in state[0].values():
        if (claim_row["target"] == row["target"] or
                keys.get(claim_row["job"], claim_row["target"]) == key):
            raise ValueError("target already reserved")
    if (root / "cloud-sat-anchor.json").exists():
        fleet.admit(root, row, now, journal_count=state[4])
    _append(path, row)


def execute(args):
    # Jeffrey, Dec 29 live refill request. Serialize before the sole sender acts (P0 brief).
    data = projection(sys.stdin.buffer.read()) if args.command == "claim" else None
    path = args.journal
    import mairon_fleet
    with locked_journal(path), mairon_fleet.sender_lock(path.parent):
        state = replay(path)
        row = claim(*data, state) if data else finish(args, state[0])
        if row:
            if data:
                append_claim(path, row, state, int(time.time()))
            else:
                _append(path, row)
        return row


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--journal", type=Path, default=DEFAULT_JOURNAL)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("claim")
    finish = sub.add_parser("finish")
    finish.add_argument("attempt", type=int)
    finish.add_argument("proof", type=Path)
    finish.add_argument("--undelivered", action="store_true")
    args = parser.parse_args()
    try:
        result = execute(args)
    except (ValueError, OSError, RecursionError, KeyError, TypeError) as error:
        print(f"invalid refill operation: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
