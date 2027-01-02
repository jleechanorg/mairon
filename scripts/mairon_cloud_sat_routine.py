#!/usr/bin/env python3
"""10-minute Cloud Sat routine: capture cloud seat state and alert coord on problems."""
from __future__ import annotations
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import nullcontext
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mairon_dispatch_receipt as dispatch
import mairon_refill as refill
import mairon_refill_live as live

ORCH = Path(os.path.expanduser("~/.local/state/mairon-orch"))
COORD = "surface:1000510275"
STAMP = ORCH / "cloud-sat-routine.json"


def fleet_disposition(row: dict) -> dict:
    """Return one advisory per-seat disposition from current verified inputs."""
    seat = row["seat"]
    observation = row["observation"]
    attempt = row.get("attempt")
    offer = row.get("offer")
    if not row["live"]:
        action, ref = "inactive", None
    elif observation != "idle":
        action, ref = observation, attempt
    elif attempt is not None:
        action, ref = "reconcile", attempt
    elif offer:
        action, ref = "propose", offer
    else:
        action, ref = "refresh", None
    return {"seat": seat, "action": action, "ref": ref}


def _load(p: Path):
    try:
        data = json.loads(p.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _cmux(*args, timeout=20):
    try:
        return subprocess.run(
            ["/Applications/cmux.app/Contents/Resources/bin/cmux", *args],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def _coord_window(now_iso: str) -> tuple[bool, str]:
    """True when coord surface has a live/idle window we can message."""
    res = _cmux("capture-pane", "--workspace", "workspace:1000510002",
                "--surface", COORD, "--lines", "12")
    text = (res.stdout or "").strip()
    if res.returncode != 0 or not text:
        return False, "coord_unreadable"
    return True, "ok"


def _assignments(directory):
    """Read coordinator records only. A P0 delivery status isn't a work event."""
    if not directory.is_dir():
        return
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith(".") or not path.is_file():
            continue
        try:
            record = json.loads(path.read_text(), object_pairs_hook=dispatch._unique_json)
        except (OSError, ValueError, RecursionError):
            yield path.name, None, {}, None
            continue
        if not isinstance(record, dict):
            continue
        if path.name == "p0-review-assignments.json":
            assignments = record.get("assignments")
            if not isinstance(assignments, dict):
                yield path.name, None, {}, None
                continue
            for key, entries in assignments.items():
                for entry in entries if isinstance(entries, list) else [None]:
                    if not isinstance(entry, dict):
                        yield path.name, key, {}, None
                    elif not dispatch._is_completed(entry):
                        yield path.name, key, entry, entry.get("sent_at")
        elif ("dispatched_at" in record or "comparison" in record) and not dispatch._is_completed(record):
            yield path.name, record.get("backlog_id"), record, record.get("dispatched_at")


def _comparisons(now, assignments=None):
    directory = ORCH / "dispatches"
    try:
        legacy = {item["file"] for item in dispatch.list_overdue_dispatches(
            dispatches_dir=directory, seats_path=ORCH / "seats.json", now=now)}
    except (OSError, ValueError, OverflowError, RecursionError):
        legacy = None
    minute = int(now.timestamp() // 60)
    if assignments is None:
        assignments = list(_assignments(directory))
    tracked = {name: (key, rec.get("seat"), sent) for name, key, rec, sent in assignments
               if name != "p0-review-assignments.json" and "comparison" in rec}
    for source, key, record, sent_at in assignments:
        # A P0 index entry can point to the same immutable receipt. Do not
        # count delivery a second time or use it as an acknowledgment.
        if source == "p0-review-assignments.json" and isinstance(record.get("dispatch_ref"), str):
            if tracked.get(record["dispatch_ref"]) == (record.get("backlog_id", key), record.get("seat"), sent_at):
                continue
        row = {"source": source, "seat": record.get("seat"), "id": key, "sent_at": sent_at,
               "proof": "unknown", "action": None, "legacy_overdue": None}
        if not record:
            yield dict(row, missing=["readable assignment"])
            continue
        sample = record.get("comparison")
        if not isinstance(sample, dict):
            missing = ["comparison"] + [k for k in ("attempt_id", "check", "events") if k not in record]
            if not record.get("owner"):
                missing.append("owner")
            yield dict(row, missing=missing)
            continue
        try:
            # Validate the original observation before advancing the clock. Never
            # turn a future-dated event into evidence on a later tick.
            result = dispatch.compare_work(sample)
            work = sample["work"]
            observation = directory / "observations" / source
            if source != "p0-review-assignments.json" and observation.exists():
                _, latest = dispatch.read_observation(observation)
                result = dispatch.compare_work(latest)
                if latest["work"] != work or latest["now"] < sample["now"] or work["attempt_id"] != source:
                    raise ValueError("observation binding")
                sample = latest
            sent = dispatch.parse_iso_utc(sent_at)
            if (not key or key != work["id"] or not record.get("seat")
                    or record["seat"] != work["seat"] or not sent
                    or int(sent.timestamp() // 60) != work["sent"]
                    or any(record[k] != work[k] for k in ("owner", "attempt_id", "repo", "head", "finding_ref")
                           if k in record)
                    or sample["now"] > minute):
                raise ValueError("dispatch binding")
            probe = sample["probe"]
            current = dict(sample, now=minute,
                           events=[e for e in sample["events"] if e["at"] <= sample["now"]],
                           probe=probe if probe and probe["at"] <= sample["now"] else None)
            if minute != sample["now"]:
                result = dispatch.compare_work(current)
        except (OSError, ValueError, OverflowError, TypeError, RecursionError):
            yield dict(row, missing=["valid, bound comparison"])
            continue
        if legacy is not None and source != "p0-review-assignments.json":
            row["legacy_overdue"] = source in legacy
        yield {**row, **result}


def _work_alerts(rows):
    """Send counts only. Keep task text and identifiers out of the agent inbox."""
    alerts = {}
    for row in rows:
        action = "unknown" if row["proof"] == "unknown" else row["action"]
        if action in ("respect_hold", "wait_for_check"):
            continue
        signature = json.dumps(row, sort_keys=True).encode()
        alerts[hashlib.sha256(signature).hexdigest()] = action
    return alerts


def _review_results(now, assignments):
    """Jeffrey, Dec 30: reconcile results before refill. Only Cloud Sat closes claims."""
    journal = ORCH / "refill-live.jsonl"
    if not journal.exists():
        return {}
    with live.locked_journal(journal):
        claims = live.replay(journal)[0]
    if not claims:
        return {}
    results = {}
    # Keep GitHub I/O outside the journal lock. Join the actual send, not a seat guess.
    for name, _, record, _ in assignments:
        comparison = record.get("comparison")
        work = comparison.get("work") if isinstance(comparison, dict) else None
        if not isinstance(work, dict) or work.get("expected") != "review" or work.get("attempt_id") != name:
            continue
        for attempt, claim in claims.items():
            if any(record.get(k) != claim[k] or work.get(k) != claim[k] for k in ("owner", "seat")):
                continue
            if record.get("backlog_id") != claim["job"] or work.get("id") != claim["job"]:
                continue
            target = re.fullmatch(r"([\w.-]+/[\w.-]+)#([0-9]+)@([0-9a-f]{40})", claim["target"])
            if not target or (work.get("repo"), work.get("head")) != (target[1], target[3]):
                continue
            sent = dispatch.parse_iso_utc(record.get("dispatched_at"))
            if not sent or sent > now or int(sent.timestamp() // 60) != work.get("sent") or work["sent"] < claim["pass"]:
                continue
            marker = f"{claim['seat']}-LIVE-{attempt}"
            endpoint = f"repos/{target[1]}/issues/{target[2]}/comments?since={sent.strftime('%Y-%m-%dT%H:%M:%SZ')}&per_page=100"
            try:
                raw = subprocess.check_output(["gh", "api", endpoint, "--paginate", "--slurp"],
                                              text=True, stderr=subprocess.DEVNULL, timeout=20)
                for page in json.loads(raw):
                    for item in page:
                        body = item["body"]
                        if (sent <= dispatch.parse_iso_utc(item["created_at"]) <= now
                                and body.partition("\n")[0].strip() == marker and target[3] in body):
                            results[str(attempt)] = dict(seat=claim["seat"], target=claim["target"],
                                                         source=item["html_url"], author=item["user"]["login"])
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
                results[str(attempt)] = dict(seat=claim["seat"], error="review lookup unverified")
    with live.locked_journal(journal):
        current = live.replay(journal)[0]
    return {k: v for k, v in results.items() if current.get(int(k)) == claims[int(k)]}


def _idle_handoff(cloud, now, root: Path | None = None, *, journal_locked: bool = False):
    """Advisory only. Coord owns the eligible edges; Cloud Sat verifies before claiming."""
    root = root or ORCH
    deadline = _load(root / "refill-live-window.json").get("until")
    end = (dt.datetime.fromtimestamp(deadline, dt.timezone.utc)
           if type(deadline) is int else dispatch.parse_iso_utc(deadline))
    seats = cloud.get("seats")
    if not end or now >= end:
        configured = bool(seats) or any((root / f).exists() for f in ("refill-live-window.json", "refill-idle.json", "refill-live.jsonl"))
        return {}, {"idle_status": "inactive", "idle_work": {}, "lease_needs_refresh": configured}
    journal = root / "refill-live.jsonl"
    finishes, retries, idle = {}, {}, {}
    try:
        with (nullcontext() if journal_locked else live.locked_journal(journal)):
            _, busy, targets, reserved, _ = live.replay(journal, finishes=finishes, retries=retries)
        idle = {k: finishes.get(k, 0) for k, v in seats.items()
                if k not in busy and isinstance(v, dict) and v.get("s") == "IDLE"}
        feed = live.load((root / "refill-idle.json").read_text())
        start = dispatch.parse_iso_utc(feed["generated_at"])
        until = dispatch.parse_iso_utc(feed["until"])
        if (feed.get("producer") == "automatic" or type(feed["version"]) is not int or feed["version"] != 1 or feed["scope"] != "P0"
                or not isinstance(feed["jobs"], list) or feed["complete"] is not True or not start <= now < until <= end):
            raise ValueError("refresh owner snapshot")
        revision = live.text(feed["revision"])
        jobs, seen = {}, set()
        for job in feed["jobs"]:
            key = refill._identifier(job["id"])
            for field in ("owner", "target", "task", "first_action", "stream", "evidence"):
                live.text(job[field])
            eligible = job["eligible"]
            if (key in seen or job["owner"] != "coord" or not isinstance(eligible, list)
                    or not all(isinstance(s, str) and s in seats for s in eligible)
                    or len(set(eligible)) != len(eligible) or targets.get(key, job["target"]) != job["target"]):
                raise ValueError("invalid owner job")
            seen.add(key)
            ack = job.get("retry_after_attempt")
            if key in reserved or ((key in retries or ack is not None) and (type(ack) is not int or ack != retries.get(key))):
                continue
            jobs[key] = job
        matches, _ = refill.allocate({s: "free" if s in idle else "busy" for s in seats}, list(jobs.values()))
        work = {seat: jobs[row[1]] for seat, row in matches.items() if row[0] == "propose"}
        for seat, generation in idle.items():
            eligible_jobs = [j for j in jobs.values() if seat in j["eligible"]]
            data = json.dumps([generation, eligible_jobs, work.get(seat)], sort_keys=True)
            idle[seat] = hashlib.sha256(data.encode()).hexdigest()
        return idle, {"idle_status": "ready", "idle_work": work, "idle_revision": revision}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return idle, {"idle_status": "refresh", "idle_work": {}}


def assess(root: Path, input_path: Path, now: int) -> list[dict]:
    """Evaluate current pass observations against the locked journal and ranked owner feed."""
    import mairon_fleet as fleet
    anchor = fleet.anchor(root)
    if now >= fleet.end(root, anchor) or fleet.paused(root,anchor):
        raise ValueError("inactive window")
    sample = fleet.read(input_path)
    due = fleet.slot(anchor, now)
    if set(sample) != {"owner", "revision", "until", "due", "observations"}:
        raise ValueError("invalid observation envelope")
    if fleet.identity(sample) != fleet.identity(anchor) or sample["due"] != due:
        raise ValueError("observation window or slot mismatch")
    observations = sample["observations"]
    if not isinstance(observations, list) or len({r.get("seat") for r in observations if isinstance(r, dict)}) != len(observations):
        raise ValueError("duplicate or invalid observations")
    # CLI owns the one journal lock and passes this routine a consistent replay.
    # Re-taking flock here would deadlock the same process.
    checked, finishes, proofs = {}, {}, {}
    active = live.replay(root / "refill-live.jsonl", finishes=finishes, proofs=proofs)[0]
    dispatches = dispatch._iter_dispatches(root / "dispatches") if active else []
    for row in observations:
        seat = row.get("seat")
        if seat not in anchor["seats"] or type(row.get("at")) is not int or row["at"] < due or row["at"] > now:
            raise ValueError("stale or unrostered observation")
        attempt = next((a for a in active.values() if a["seat"] == seat), None)
        expected = None if attempt is None else attempt["attempt"]
        status = fleet.observation(input_path.parent, row, anchor, due, now, expected, finishes.get(seat, 0))
        if status == "idle" and attempt:
            sent = [dispatch.parse_iso_utc(r.get("dispatched_at")) for _, r in dispatches
                    if r.get("seat") == seat and r.get("backlog_id") == attempt["job"]
                    and r.get("owner") == attempt["owner"]]
            if not any(t and attempt["pass"]*60 <= t.timestamp() < row["at"] for t in sent):
                status = "unknown"
            if any(t and t.timestamp() >= row["at"] for t in sent):
                status = "unknown"
        if status == "idle" and seat in proofs:
            path = proofs[seat]
            if not path.is_file() or path.is_symlink() or path.stat().st_mtime >= row["at"]:
                status = "unknown"
        checked[seat] = status
    cloud = {"seats": {s: {"s": "IDLE" if checked.get(s) == "idle" else "UNVERIFIED"}
                        for s in anchor["seats"]}}
    # Reuse the locked replay and owner-feed checks without re-entering flock.
    _, handoff = _idle_handoff(cloud, dt.datetime.fromtimestamp(now, dt.timezone.utc), root,
                               journal_locked=True)
    offers = {seat: job["id"] for seat, job in handoff.get("idle_work", {}).items()}
    result = []
    for seat in anchor["seats"]:
        attempt = next((a["attempt"] for a in active.values() if a["seat"] == seat), None)
        result.append(fleet_disposition({"live": now < fleet.end(root, anchor), "seat": seat,
            "observation": checked.get(seat, "unknown"), "attempt": attempt,
            "offer": offers.get(seat)}))
    return result

def main() -> int:
    tick = dt.datetime.now(dt.timezone.utc)
    now = tick.strftime("%Y-%m-%dT%H:%M:%SZ")
    cloud = _load(ORCH / "cloud.json")
    watchdog = _load(ORCH / "watchdog.json")
    alarms = list(cloud.get("alerts", [])) if cloud else ["cloud_missing"]
    for alert in watchdog.get("alerts", []):
        if alert.startswith(("ORCH_STALE", "TAILSCALE", "gemini_", "orch_")):
            alarms.append(f"wd:{alert}")
    alarms = sorted(set(alarms))
    prev = _load(STAMP)
    changed = alarms != prev.get("alarms", [])
    health_due = alarms and (changed or prev.get("last_alert") != now[:16])
    assignments = list(_assignments(ORCH / "dispatches"))
    rows = list(_comparisons(tick, assignments))
    alerts = _work_alerts(rows)
    try:
        results = _review_results(tick, assignments)
    except (OSError, ValueError, TypeError, RecursionError):
        results = {"journal": {"error": "unverified journal"}}
    if os.path.lexists(ORCH / "idle-settings.last-good.json"):
        import mairon_idle_work as producer
        try:
            automatic = producer.settings(ORCH)["producer"] != "manual"
        except (OSError, ValueError, TypeError, KeyError):
            automatic = True
    else:
        automatic = False
    if automatic:
        try:
            idle, handoff = producer.tick(ORCH, int(tick.timestamp()), prev, alerts)
        except (ValueError, KeyError, TypeError, OSError) as error:
            idle, handoff = {}, {"idle_status":"refresh","idle_work":{}, "discovery_error":str(error)}
            alerts["handoff"] = "check_automatic_handoff"
    elif not (ORCH / "cloud-sat-anchor.json").exists():
        idle, handoff = _idle_handoff(cloud, tick)
    else:
        try:
            import mairon_fleet as fleet
            obj = fleet.anchor(ORCH)
            clock = int(tick.timestamp())
            active = obj["anchor"] <= clock < fleet.end(ORCH, obj) and not fleet.paused(ORCH,obj)
            states = {"IDLE":"idle","BUSY_BLOCKED":"blocked","QUOTA_EXHAUSTED":"quota","HELD":"held"}
            observed = {}
            for seat in obj["seats"]:
                rec = cloud.get("seats",{}).get(seat,{})
                kind = states.get(rec.get("s"), "unknown")
                if rec.get("progressing"):
                    kind = "busy"
                if kind in ("idle","busy") and not (active and fleet.slot(obj,clock) <= rec.get("observed",-1) <= clock):
                    kind = "unknown"
                observed[seat] = kind
            sample = {"seats":{seat:{"s":value.upper()} for seat,value in observed.items()}}
            with live.locked_journal(ORCH / "refill-live.jsonl"):
                attempts = {c["seat"]: n for n,c in live.replay(ORCH / "refill-live.jsonl")[0].items()}
                idle, handoff = (_idle_handoff(sample,tick,ORCH,journal_locked=True) if active
                                 else ({},{"idle_status":"inactive","idle_work":{}}))
            handoff["fleet_actions"] = {
                seat: fleet_disposition(dict(seat=seat,live=active,attempt=attempts.get(seat),
                    observation=observed[seat], offer=handoff["idle_work"].get(seat,{}).get("id")))
                for seat in obj["seats"]}
            for seat, action in handoff["fleet_actions"].items():
                if action["action"] == "reconcile":
                    idle[seat] = f"reconcile-{action['ref']}"
        except (ValueError, KeyError, TypeError, OSError, AttributeError):
            idle, handoff = {}, {"idle_status":"refresh","idle_work":{},"fleet_actions":{}}
    handoff["review_results"] = results
    if handoff.get("lease_needs_refresh"):
        alerts["lease"] = "refresh_sender_lease"
    if handoff["idle_status"] == "refresh":
        alerts["owner-feed"] = "refresh_owner_feed"
    for attempt, evidence in results.items():
        signature = hashlib.sha256(json.dumps([attempt, evidence], sort_keys=True).encode()).hexdigest()
        alerts[signature] = "verify_review" if "source" in evidence else "check_receipt"
    prior = prev.get("idle_generation", {})
    prior = prior if isinstance(prior, dict) else {}
    idle_pending = sorted(seat for seat in idle if idle[seat] != prior.get(seat))
    notified = prev.get("work_notified")
    delivered = {v for v in notified if isinstance(v, str)} if isinstance(notified, list) else set()
    pending = alerts.keys() - delivered
    # Make the referenced rows readable before notifying. A failed send remains pending.
    idle_delivered = {k: v for k, v in idle.items() if k not in idle_pending}
    stamp = {**handoff, "at": now, "alarms": alarms, "last_alert": now[:16], "util": cloud.get("util"),
             "comparisons": rows, "work_notified": sorted(delivered.intersection(alerts)),
             "idle_notified": sorted(idle_delivered), "idle_generation": idle_delivered}
    dispatch._write_json_atomic(STAMP, stamp)
    if health_due or pending or idle_pending:
        ok, why = _coord_window(now)
        msg = f"CloudSat routine {now}: alerts={alarms} util={cloud.get('util')} seats={ {k: v.get('s') for k, v in cloud.get('seats', {}).items()} }"
        if pending:
            counts = dict(Counter(alerts[key] for key in sorted(pending)))
            msg += f" Advisory compare-work changes: {counts}. See cloud-sat-routine.json comparisons."
            if "discover" in counts:
                msg += (" Coord: read idle-request.json and docs/operations/idle-refill.md, refresh authorized "
                        "sources, publish the packet with mairon_idle_work.py publish, notify the sole Cloud Sat "
                        "sender immediately. Cloud Sat: refresh provider observations and reconcile open attempts.")
            if "check_automatic_handoff" in counts:
                msg += " Check discovery_error, verify the existing window and roster, and complete the fleet handoff."
            if "refresh_sender_lease" in counts:
                msg += " Renew the sole sender lease and ranked feed. Independent cloud work continues."
            if "refresh_owner_feed" in counts:
                msg += " Refresh the ranked owner feed even when all seats are reserved."
            if "verify_review" in counts:
                msg += " Cloud Sat: verify review_results against source, drain and finish matching attempts before refill."
        if idle_pending:
            offers = {seat: job["id"] for seat, job in handoff["idle_work"].items()}
            reconcile = {k:v["ref"] for k,v in handoff.get("fleet_actions",{}).items() if v["action"]=="reconcile"}
            if reconcile:
                msg += f" Verify results before refilling reserved seats {reconcile}."
            msg += (f" Cloud Sat idle_work in cloud-sat-routine.json: {offers}. "
                    "Root-cause Gmail/Slack alerts, then audit PRs and main against human intent (48h then 7d each), then WorldAI rewrite. "
                    f"Newly observed idle cloud seats {idle_pending} require a fresh ranked backlog, immutable targets, "
                    "hold and sender checks, then a serialized live claim before any send. "
                    "Refresh ranked targets and have the sole Cloud Sat operator run the live claim after source verification.")
        if ok:
            sent = _cmux("agent", "message", COORD, "--from", "Cloud Sat routine", msg)
            if sent.returncode == 0 and pending:
                stamp["work_notified"] = sorted(alerts)
            if sent.returncode == 0 and idle_pending:
                stamp["idle_notified"] = sorted(idle)
                stamp["idle_generation"] = idle
            if sent.returncode == 0 and (pending or idle_pending):
                dispatch._write_json_atomic(STAMP, stamp)
        else:
            print("coord unreadable:", why, msg)
    print(json.dumps({"at": now, "alarms": alarms, "changed": changed, "util": cloud.get("util"),
                      "comparisons": len(rows), "unknown": sum(r["proof"] == "unknown" for r in rows),
                      "idle_notified": stamp["idle_notified"]}))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        import mairon_fleet
        sys.exit(mairon_fleet.cli(ORCH, sys.argv[1:], assess))
    sys.exit(main())
