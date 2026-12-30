"""Deterministic missed-slot accounting and acknowledgment verification."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import mairon_fleet


def missed_slots(*, now: int, anchor: int, until: int, valid_due: list[int]) -> list[int]:
    if now >= until:
        return []
    end = now
    valid = set(valid_due)
    return [due for due in range(anchor, end - 599, 600) if due not in valid]


def retrospective(*, anchor: int, until: int, valid_due: list[int]) -> dict[str, Any]:
    missed = []
    shortened = []
    due = anchor
    while due < until:
        if due not in valid_due:
            missed.append(due)
        if due + 600 > until:
            shortened.append(due)
        due += 600
    return {"anchor": anchor, "until": until, "missed": missed, "shortened": shortened}


def _regular_file(root: Path, name: str) -> Path | None:
    if not isinstance(name, str) or not name or Path(name).name != name:
        return None
    path = root / name
    if path.is_symlink() or not path.is_file():
        return None
    return path


def valid_ack(
    root: Path, anchor: dict, due: int, *, now: int, open_attempt: int | None, used_refs: set[str]
) -> bool:
    """Suppress one slot only after an independently checked matching action."""
    try:
        identity = {key: anchor[key] for key in ("owner", "revision", "until")}
        archive = mairon_fleet.archive(root, identity)
        action_path = _regular_file(archive, f"action-{due}.json")
        ack_path = _regular_file(archive, f"ack-{due}.json")
        if action_path is None or ack_path is None:
            return False
        action = mairon_fleet.read(action_path)
        ack = mairon_fleet.read(ack_path)
        if set(action) != set(identity) | {"due", "action", "seat", "attempt", "source", "ref", "at"} or set(
            ack
        ) != set(identity) | {"due", "by", "at", "action", "proof"}:
            return False
        if any(action.get(k) != v for k, v in identity.items()):
            return False
        if (
            action["due"] != due
            or action["action"] not in ("reconcile", "refresh")
            or not isinstance(action["seat"], str)
            or not action["seat"]
            or not isinstance(action["source"], str)
            or not action["source"]
            or not isinstance(action["ref"], str)
            or not action["ref"]
            or action["ref"] in used_refs
        ):
            return False
        if type(action["at"]) is not int or not due + 600 <= action["at"] <= now:
            return False
        if action["seat"] not in anchor["seats"] or action["source"] not in (
            "provider-activity",
            "provider-tasks",
        ):
            return False
        if action["action"] == "reconcile" and (
            type(action["attempt"]) is not int or action["attempt"] != open_attempt
        ):
            return False
        if action["action"] == "refresh" and (open_attempt is not None or action["attempt"] is not None):
            return False
        # Bind the operator's ref to the observation copied into a verified
        # pass archive. An action file alone is only a self-asserted claim.
        import mairon_fleet_archive

        pass_due = mairon_fleet.slot(anchor, action["at"])
        pass_path = archive / f"pass-{pass_due}"
        if not mairon_fleet_archive.valid_receipt(
            archive, anchor, pass_due, now, mairon_fleet.end(root, anchor)
        ):
            return False
        request = mairon_fleet.read(pass_path / "input.json")
        receipt = mairon_fleet.read(archive / f"pass-{pass_due}.json")
        row = next(r for r in receipt["rows"] if r["seat"] == action["seat"])
        if row["action"] != action["action"] or row["ref"] != action["attempt"]:
            return False
        item = next(r for r in request["observations"] if r["seat"] == action["seat"])
        proof = mairon_fleet.read(pass_path / item["evidence"])
        if (proof["at"], proof["source"], proof["proof"], proof["attempt"]) != (
            action["at"], action["source"], action["ref"], action["attempt"]
        ):
            return False
        if any(
            ack.get(k) != v
            for k, v in {
                **identity,
                "due": due,
                "by": "coord",
                "action": action["action"],
                "proof": f"action-{due}.json",
            }.items()
        ):
            return False
        return type(ack["at"]) is int and action["at"] <= ack["at"] <= now
    except (KeyError, TypeError, ValueError, OSError, AttributeError):
        return False


def alerts_to_send(snapshot_path: Path, *, missed: list[int], verified: list[int]) -> list[str]:
    """Retry a missed-slot alert each watchdog pass until action is verified."""
    acknowledged = set(verified)
    return [f"cloud_sat_missed:{due}" for due in missed if due not in acknowledged]


def monitor(root, now):
    """Return durable gaps separately from the specific slots needing another notification."""
    import mairon_fleet_archive as receipts
    import mairon_refill_live as live

    if not (root / "refill-live-window.json").exists():
        return [], []
    missing = ["cloud_sat_anchor_missing"]
    try:
        if mairon_fleet.window(root)["until"] <= now:
            return [], []
        obj = mairon_fleet.anchor(root)
        end = mairon_fleet.end(root, obj)
        if now >= end:
            return [], []
        directory = mairon_fleet.archive(root, obj)
        slots = range(obj["anchor"], now - 599, 600)
        gaps = [s for s in slots if not receipts.valid_receipt(directory, obj, s, now, end)]
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        return missing, missing
    verified = []
    if gaps:
        try:
            with live.locked_journal(root / "refill-live.jsonl"):
                active = {c["seat"]: n for n, c in live.replay(root / "refill-live.jsonl")[0].items()}
            seen = set()
            for file in (root / "passes").glob("*/action-*.json"):
                if file.parent.is_symlink() or file.parent == directory:
                    continue
                seen.add(mairon_fleet.read(file)["ref"])
            for due in slots:
                try:
                    action = mairon_fleet.read(directory / f"action-{due}.json")
                    if due in gaps and valid_ack(
                        root, obj, due, now=now, open_attempt=active.get(action["seat"]), used_refs=seen
                    ):
                        verified.append(due)
                    seen.add(action["ref"])
                except (ValueError, OSError, KeyError, TypeError):
                    continue
        except (ValueError, OSError, KeyError, TypeError):
            verified = []
    return (
        [f"cloud_sat_missed:{s}" for s in gaps],
        alerts_to_send(directory, missed=gaps, verified=verified),
    )
