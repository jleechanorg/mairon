"""Immutable, replay-safe fleet handoff and operator pass archives."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile

import mairon_fleet as fleet


def _bytes(obj: object) -> bytes:
    return (
        json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n"
    ).encode()


def _exclusive(path: Path, raw: bytes) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as stream:
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(stream.name, path)
        except FileExistsError:
            if path.is_symlink() or not path.is_file() or path.read_bytes() != raw:
                raise ValueError(f"archive conflict: {path.name}")
            return False
    return True


def handoff(root: Path, input_path: Path, now: int) -> dict:
    obj = fleet.validate_anchor(fleet.read(input_path))
    raw = input_path.read_bytes()
    current = fleet.read(root / "refill-live-window.json")
    directory = fleet.archive(root, obj)
    archived = directory / "anchor.json"
    if (
        fleet.window(root) != fleet.identity(obj)
        or now >= fleet.end(root, obj)
        or obj["seats"] != sorted(fleet.read(root / "cloud.json")["seats"])
        or not archived.exists()
        and obj["anchor"] != current.get("anchor", now)
    ):
        raise ValueError("handoff does not match schedule or roster")
    latest = root / "cloud-sat-anchor.json"
    if latest.exists():
        prior = fleet.validate_anchor(fleet.read(latest))
        if fleet.identity(prior) != fleet.identity(obj) and now < fleet.end(root, prior):
            raise ValueError("previous window has not drained")
        if fleet.identity(prior) == fleet.identity(obj) and latest.read_bytes() != raw:
            raise ValueError("conflicting handoff")
    _exclusive(archived, raw)
    if not latest.exists() or latest.read_bytes() != raw:
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, latest)
    return obj


def _safe_file(base, name):
    if not isinstance(name, str) or not name or Path(name).name != name or base.is_symlink():
        raise ValueError("unsafe pass path")
    path = base / name
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing or linked evidence")
    return path


def _report(raw, receipt):
    lines = raw.decode().splitlines()
    if not lines or lines[0] != "```json" or sum(line.startswith("```") for line in lines) != 2:
        raise ValueError("expected a single report block")
    block = fleet.live.load("\n".join(lines[1 : lines.index("```", 1)]))
    expected = {k: receipt[k] for k in ("owner", "revision", "until", "due", "rows")}
    if _bytes(block) != _bytes(expected):
        raise ValueError("report mismatch")


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _fingerprint(raw, report):
    return f"{_digest(raw)} {_digest(report)}\n".encode()


def _check_request(obj, anchor, due, rows):
    if (
        set(obj) != {"owner", "revision", "until", "due", "observations"}
        or fleet.identity(obj) != fleet.identity(anchor)
        or obj["due"] != due
        or [r["seat"] for r in rows] != anchor["seats"]
        or sorted(r["seat"] for r in obj["observations"]) != anchor["seats"]
    ):
        raise ValueError("wrong roster, slot or owner")
    for row in rows:
        if set(row) != {"seat", "action", "ref"}:
            raise ValueError("invalid action")
    names = [obs["evidence"] for obs in obj["observations"]]
    if len(set(names)) != len(names) or set(names) & {"input.json", "evidence.json"}:
        raise ValueError("evidence filename collision")


def _sources(directory, request, anchor, checked, rows):
    files = {}
    actions = {row["seat"]: row for row in rows}
    for obs in request["observations"]:
        name = obs["evidence"]
        path = _safe_file(directory, name)
        proof = fleet.read(path)
        kind = fleet.observation(
            directory, obs, anchor, request["due"], checked, proof["attempt"], proof["finished"]
        )
        row = actions[obs["seat"]]
        if row["action"] == "unknown":
            # The locked assessment can lack a dispatch time even with a valid idle card.
            files[name] = path.read_bytes()
            continue
        if kind == "unknown":
            raise ValueError("unverified observation")
        elif kind == "idle":
            if proof["attempt"] is None:
                if row["action"] not in ("propose", "refresh"):
                    raise ValueError("incorrect free-seat disposition")
            elif row["action"] != "reconcile" or row["ref"] != proof["attempt"]:
                raise ValueError("unresolved reservation")
        elif row["action"] != kind:
            raise ValueError("inconsistent activity")
        files[name] = path.read_bytes()
    return files


def valid_receipt(directory, anchor, due, now, end):
    try:
        name = f"pass-{due}"
        base = directory / name
        receipt = fleet.read(_safe_file(directory, name + ".json"))
        checked = receipt["checked"]
        if (
            set(receipt) != {"owner", "revision", "until", "due", "checked", "report", "rows"}
            or fleet.identity(receipt) != fleet.identity(anchor)
            or receipt["due"] != due
            or type(checked) is not int
            or checked > now
            or checked >= end
            or fleet.slot(anchor, checked) != due
            or receipt["report"] != name + ".md"
        ):
            return False
        raw = _safe_file(base, "input.json").read_bytes()
        request = fleet.live.load(raw)
        _check_request(request, anchor, due, receipt["rows"])
        report = _safe_file(directory, name + ".md").read_bytes()
        _report(report, receipt)
        files = _sources(base, request, anchor, checked, receipt["rows"])
        return (
            {p.name for p in base.iterdir()} == set(files) | {"input.json", "evidence.json"}
            and fleet.read(base / "evidence.json") == {k: _digest(v) for k, v in files.items()}
            and _safe_file(directory, name + ".sha256").read_bytes() == _fingerprint(raw, report)
        )
    except (KeyError, ValueError, TypeError, OSError, AttributeError, RecursionError):
        return False


def record_pass(root, input_path, now, assess):
    anchor = fleet.anchor(root)
    due = fleet.slot(anchor, now)
    end = fleet.end(root, anchor)
    if now >= end:
        raise ValueError("expired")
    directory = fleet.archive(root, anchor)
    raw = _safe_file(input_path.parent, input_path.name).read_bytes()
    report = _safe_file(input_path.parent, input_path.with_suffix(".md").name).read_bytes()
    fingerprint = _fingerprint(raw, report)
    request = fleet.live.load(raw)
    current = due
    due = request["due"]
    if type(due) is not int or not anchor["anchor"] <= due <= current:
        raise ValueError("invalid slot")
    name = f"pass-{due}"
    base = directory / name
    path = directory / (name + ".json")
    digest = directory / (name + ".sha256")
    intent = directory / (name + ".intent.json")
    if due != current and not intent.exists():
        raise ValueError("no prior assessment")
    if path.exists():
        if not valid_receipt(directory, anchor, due, now, end) or digest.read_bytes() != fingerprint:
            raise ValueError("conflicting replay")
        receipt = fleet.read(path)
    else:
        if intent.exists():
            saved = fleet.read(_safe_file(directory, intent.name))
            checked, rows = saved["checked"], saved["rows"]
            if type(checked) is not int or checked > now or fleet.slot(anchor, checked) != due:
                raise ValueError("invalid assessment time")
        else:
            checked, rows = now, assess(root, input_path, now)
        _check_request(request, anchor, due, rows)
        receipt = {**fleet.identity(anchor), "due": due, "checked": checked, "report": name + ".md", "rows": rows}
        _report(report, receipt)
        files = _sources(input_path.parent, request, anchor, checked, rows)
        if base.is_symlink():
            raise ValueError("linked archive")
        hashes = {k: _digest(v) for k, v in files.items()}
        # Comparing the complete intent also binds retries to the original evidence.
        _exclusive(intent, _bytes({**receipt, "fingerprint": _digest(fingerprint), "evidence": hashes}))
        _exclusive(digest, fingerprint)
        _exclusive(base / "input.json", raw)
        for file, content in files.items():
            _exclusive(base / file, content)
        _exclusive(base / "evidence.json", _bytes(hashes))
        _exclusive(directory / (name + ".md"), report)
        _exclusive(path, _bytes(receipt))
    latest = root / "cloud-sat-pass.json"
    if not latest.exists() or fleet.read(latest)["due"] <= due:
        fleet.dispatch._write_json_atomic(latest, receipt)
    return receipt
