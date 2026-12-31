"""Cloud Sat's private, window-scoped records. Times are UTC epoch seconds."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import mairon_dispatch_receipt as dispatch
import mairon_refill_live as live


def read(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing or unsafe {path.name}")
    obj = live.load(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise TypeError("expected object")
    return obj


def identity(obj):
    until = obj["until"]
    if type(until) is not int or until <= 0:
        raise ValueError("invalid window end")
    return {"owner": live.text(obj["owner"]), "revision": live.text(obj["revision"]), "until": until}


def key(obj):
    fields = list(identity(obj).values())
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def window(root):
    obj = read(root / "refill-live-window.json")
    if isinstance(obj["until"], str):
        expiry = dispatch.parse_iso_utc(obj["until"])
        if not expiry:
            raise ValueError("invalid deadline")
        obj["until"] = int(expiry.timestamp())
    return identity(obj)


def archive(root, obj):
    directory = root / "passes" / key(obj)
    if directory.parent.is_symlink() or directory.is_symlink():
        raise ValueError("linked archive")
    return directory


def validate_anchor(obj):
    seats = obj["seats"]
    if (
        set(obj) != set(identity(obj)) | {"anchor", "seats"}
        or type(obj["anchor"]) is not int
        or not 0 <= obj["anchor"] < obj["until"]
        or not isinstance(seats, list)
        or not seats
        or seats != sorted({live.text(s) for s in seats})
    ):
        raise ValueError("invalid anchor")
    return obj


def anchor(root):
    path = root / "cloud-sat-anchor.json"
    obj = validate_anchor(read(path))
    archived = archive(root, obj) / "anchor.json"
    if identity(obj) != window(root) or archived.is_symlink() or archived.read_bytes() != path.read_bytes():
        raise ValueError("anchor does not match window")
    return obj


def slot(obj, now):
    if not obj["anchor"] <= now < obj["until"]:
        raise ValueError("outside scheduled window")
    return now - (now - obj["anchor"]) % 600


def end(root, obj):
    path = archive(root, obj) / "cutoff.json"
    if not os.path.lexists(path):
        return obj["until"]
    row = read(path)
    if (
        identity(row) != identity(obj)
        or row.get("reason") != "superseded"
        or type(row["cutoff"]) is not int
        or not obj["anchor"] <= row["cutoff"] < obj["until"]
    ):
        raise ValueError("invalid cutoff")
    return row["cutoff"]


def observation(directory, row, obj, due, now, attempt, finished):
    """Verify the mechanical link to the operator's provider observation."""
    try:
        name = row["evidence"]
        if not isinstance(name, str) or Path(name).name != name:
            return "unknown"
        proof = read(directory / name)
        kind = row["observation"]
        if (
            kind not in ("busy", "blocked", "held", "quota", "unknown", "idle")
            or identity(proof) != identity(obj)
            or proof["due"] != due
            or type(row["at"]) is not int
            or not due <= row["at"] <= now
            or any(proof[k] != row[k] for k in ("seat", "at", "observation"))
            or proof["source"] not in ("provider-activity", "provider-tasks")
            or not live.text(proof["proof"])
            or proof["attempt"] != attempt
            or type(proof["attempt"]) is not type(attempt)
            or type(proof["finished"]) is not int
            or proof["finished"] != finished
        ):
            return "unknown"
        if kind == "idle" and any(type(proof[k]) is not int or proof[k] != 0 for k in ("active", "pending")):
            return "unknown"
        return kind
    except (OSError, TypeError, KeyError, ValueError):
        return "unknown"


def paused(root, obj):
    if (root.parent / "gemini-agent" / "paused").exists():
        return True
    path = archive(root, obj) / "pause.json"
    if not os.path.lexists(path):
        return any(path.parent.glob("pause-*-on.json"))
    state = read(path)
    if identity(state) != identity(obj) or state.get("active") is not False:
        return True
    start = state["paused_at"]
    return read(path.parent / f"pause-{start}-off.json") != state or any(
        int(p.name.split("-")[1]) > start for p in path.parent.glob("pause-*-on.json")
    )


def admit(root, row, now, *, journal_count=None, duet_credit=None):
    """Bind the sender to this window before the journal append under its lock."""
    from mairon_fleet_archive import _bytes, _exclusive

    obj = anchor(root)
    if not obj["anchor"] <= now < end(root, obj) or paused(root, obj) or row["seat"] not in obj["seats"]:
        raise ValueError("inactive sender or seat")
    if row["seat"] == "Duet":
        if (root / "p0.json").exists() and read(root / "p0.json").get("duet_dispatch_hold"):
            raise ValueError("Duet dispatch held")
        import mairon_duet_credit
        probe = duet_credit
        if probe is None and (root / "duet-credit.json").exists():
            probe = read(root / "duet-credit.json")
        if not isinstance(probe, dict):
            raise ValueError("Duet credit denied: unknown")
        decision = mairon_duet_credit.evaluate_credit(
            {**probe, "held": probe.get("held") is True, "automatic": True},
            now=now,
        )
        if not decision["allow"]:
            raise ValueError(f"Duet credit denied: {decision['reason']}")
    proof = {**identity(obj), **{k: row[k] for k in ("attempt", "seat", "target", "job")}}
    directory = archive(root, obj)
    path = directory / f"claim-{row['attempt']}.json"
    raw = _bytes(proof)
    if journal_count is not None and row["attempt"] == journal_count + 1 and path.exists():
        # The journal is authoritative. Keep a stale pre-journal claim intact,
        # then free its canonical attempt name for the next durable decision.
        if path.is_symlink() or not path.is_file():
            raise ValueError("unsafe claim archive")
        prior = path.read_bytes()
        if prior == raw:
            return
        orphan = directory / f"orphan-claim-{row['attempt']}-{hashlib.sha256(prior).hexdigest()}.json"
        if not orphan.exists():
            os.link(path, orphan)
        elif orphan.is_symlink() or orphan.read_bytes() != path.read_bytes():
            raise ValueError("claim archive conflict")
        path.unlink()
    _exclusive(path, raw)


def control(root, op, source, now):
    """Coord records a physical pause. Cloud Sat attests drain before cutoff."""
    from mairon_fleet_archive import _bytes, _exclusive

    obj, req = anchor(root), read(source)
    directory = archive(root, obj)
    start = req["paused_at"]
    if identity(obj) != identity(req) or type(start) is not int:
        raise ValueError("wrong pause identity")
    cutoff = directory / "cutoff.json"
    if op == "--cutoff" and cutoff.exists() and read(cutoff) == req:
        return req
    if not (
        obj["anchor"] <= start <= now < end(root, obj) and (root.parent / "gemini-agent" / "paused").exists()
    ):
        raise ValueError("physical pause required in live window")
    common = {**identity(obj), "paused_at": start}
    path = directory / "pause.json"
    state = read(path) if path.exists() else {}
    on = {**common, "active": True}
    if op in ("--pause", "--resume"):
        enable = op == "--pause"
        if req != {**common, "active": enable} or req["active"] is not enable:
            raise ValueError("invalid transition")
        if state != req:
            if enable and (start != now or state.get("active") or state.get("paused_at", -1) >= start):
                raise ValueError("stale pause")
            if not enable and state != on:
                raise ValueError("not paused")
        suffix = "on" if enable else "off"
        _exclusive(directory / f"pause-{start}-{suffix}.json", _bytes(req))
        dispatch._write_json_atomic(path, req)
        return req
    if (
        state != on
        or read(directory / f"pause-{start}-on.json") != on
        or (directory / f"pause-{start}-off.json").exists()
    ):
        raise ValueError("interrupted pause")
    journal = root / "refill-live.jsonl"
    digest = hashlib.sha256(journal.read_bytes() if journal.exists() else b"").hexdigest()
    proof = directory / f"drain-{start}-{digest}.json"
    drain = req if op == "--drain" else read(proof)
    checked = drain["checked"]
    expected = {
        **common,
        "checked": checked,
        "workers": 0,
        "pending_browser_calls": 0,
        "pending_intent_writes": 0,
        "open_attempts": sorted(live.replay(journal)[0]),
    }
    if type(checked) is not int or not start <= checked <= now or _bytes(drain) != _bytes(expected):
        raise ValueError("unverified drain")
    if op == "--drain":
        _exclusive(proof, _bytes(req))
    elif op == "--cutoff" and req == {**common, "cutoff": now, "reason": "superseded"}:
        _exclusive(cutoff, _bytes(req))
    else:
        raise ValueError("invalid cutoff")
    return req


def sender_lock(root):
    """Acquire before mutating owner or claim state. Never wait on a browser."""
    fd = os.open(root / "sender.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            owner = os.pread(fd, 32, 0).strip()
            if not owner.isdigit() or not 0 < int(owner) < 2**31:
                raise
            try:
                os.kill(int(owner), 0)
            except ProcessLookupError:
                # A child can inherit the descriptor. Never replace a locked inode.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                raise
        os.ftruncate(fd, 0)
        os.pwrite(fd, str(os.getpid()).encode(), 0)
        return os.fdopen(fd, "r+")
    except OSError:
        os.close(fd)
        raise


def cli(root, args, assess):
    import mairon_fleet_archive as receipts

    try:
        op, name = args
        source = Path(name)
        from contextlib import nullcontext

        guard = nullcontext() if op in ("--assess", "--record-pass") else sender_lock(root)
        with guard, live.locked_journal(root / "refill-live.jsonl"):
            now = int(time.time())
            if op == "--assess":
                result = assess(root, source, now)
            elif op == "--record-pass":
                result = receipts.record_pass(root, source, now, assess)
            elif op == "--handoff":
                result = receipts.handoff(root, source, now)
            elif op in ("--pause", "--resume", "--drain", "--cutoff"):
                result = control(root, op, source, now)
            else:
                raise ValueError("unknown operation")
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except BlockingIOError:
        print("sender busy, pause pending" if op == "--pause" else "sender busy", file=sys.stderr)
        return 2
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError) as exc:
        print(f"invalid fleet operation: {exc}", file=sys.stderr)
        return 2
