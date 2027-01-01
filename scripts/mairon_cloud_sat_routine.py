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
import cmux_steer
import mairon_dispatch_receipt as dispatch
import mairon_refill as refill
import mairon_refill_live as live

ORCH = Path(os.path.expanduser("~/.local/state/mairon-orch"))
COORD_WORKSPACE = "workspace:1000520002"
COORD = "surface:1000520190"
CMUX_BIN = "/Applications/cmux.app/Contents/Resources/bin/cmux"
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
            [CMUX_BIN, *args],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def _cmux_runner(cmd, **kwargs):
    timeout = kwargs.get("timeout", 20)
    return _cmux(*cmd[1:], timeout=timeout)


def _coord_window(now_iso: str) -> tuple[bool, str]:
    """True when coord surface has a live/idle window we can message."""
    target, why = cmux_steer.resolve_target(
        COORD,
        workspace=COORD_WORKSPACE,
        cmux_bin=CMUX_BIN,
        runner=_cmux_runner,
    )
    if target is None:
        return False, why
    res = _cmux("capture-pane", "--workspace", target.workspace,
                "--surface", target.surface, "--lines", "12")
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
    finishes, retries, idle, blocked = {}, {}, {}, {}
    try:
        with (nullcontext() if journal_locked else live.locked_journal(journal)):
            claims, busy, targets, reserved, _ = live.replay(journal, finishes=finishes, retries=retries, blocked=blocked)
        in_flight = {item["target"].split("@")[0] for item in claims.values()}
        idle = {k: finishes.get(k, 0) for k, v in seats.items()
                if k not in busy and isinstance(v, dict) and v.get("s") == "IDLE"}
        feed = live.load((root / "refill-idle.json").read_text())
        start = dispatch.parse_iso_utc(feed["generated_at"])
        until = dispatch.parse_iso_utc(feed["until"])
        if (type(feed["version"]) is not int or feed["version"] != 1 or feed["scope"] != "P0"
                or not isinstance(feed["jobs"], list) or feed["complete"] is not True or not start <= now < until <= end):
            raise ValueError("refresh owner snapshot")
        revision = live.text(feed["revision"])
        jobs, seen = {}, set()
        for job in feed["jobs"]:
            key = refill._identifier(job["id"])
            job.setdefault("first_action", "Verify current target, holds and ownership before starting.")
            for field in ("owner", "target", "task", "first_action", "stream", "evidence"):
                live.text(job[field])
            eligible = job["eligible"]
            if (key in seen or job["owner"] != "coord" or not isinstance(eligible, list)
                    or not all(isinstance(s, str) for s in eligible)
                    or len(set(eligible)) != len(eligible) or targets.get(key, job["target"]) != job["target"]):
                raise ValueError("invalid owner job")
            seen.add(key)
            ack = job.get("retry_after_attempt")
            if key in blocked and ack is None and len(blocked[key]) == 1:
                job["eligible"] = eligible = [s for s in eligible if s != blocked[key][0]]
                job["retry_after_attempt"] = ack = retries[key]
            if job["target"].split("@")[0] in in_flight:
                continue
            if key in reserved or ((key in retries or ack is not None) and (type(ack) is not int or ack != retries.get(key))):
                continue
            job["eligible"] = [s for s in eligible if s in seats]
            jobs[key] = job
        matches, _ = refill.allocate({s: "free" if s in idle else "busy" for s in seats}, list(jobs.values()))
        work = {seat: jobs[row[1]] for seat, row in matches.items() if row[0] == "propose"}
        for seat, generation in idle.items():
            eligible_jobs = [j for j in jobs.values() if seat in j["eligible"]]
            data = json.dumps([generation, eligible_jobs, work.get(seat)], sort_keys=True)
            idle[seat] = hashlib.sha256(data.encode()).hexdigest()
        return idle, {"DELIVERY_BLOCKED": blocked, "unconsumed_jobs": len(seen - reserved), "idle_status": "ready", "idle_work": work, "idle_revision": revision}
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

# Jeffrey, Dec 30 cloud audit. The existing ten-minute pass owns discovery only.
REPOS = ("worldarchitect.ai", "worldai_frontend", "jleechan-skills")
FILL = {"G1", "G2", "G3", "Duet"}


def github(*args):
    return json.loads(subprocess.check_output(["gh", *args], text=True, timeout=25, stderr=subprocess.DEVNULL,
        env=dict(os.environ, PATH=f"{Path.home()}/.local/bin:/opt/homebrew/bin:" + os.environ.get("PATH", ""))))


def review_jobs(seats, targets):
    jobs = []
    for name in REPOS:
        repo = "jleechanorg/" + name
        limit = 100
        while True:
            rows = github("pr", "list", "-R", repo, "--limit", str(limit), "--json",
                          "number,title,isDraft,headRefOid,labels,updatedAt")
            if len(rows) < limit:
                break
            limit *= 2
        for pr in rows:
            ref, sha = f"{repo}#{pr['number']}", pr["headRefOid"]
            if (ref in ("jleechanorg/worldarchitect.ai#13055", "jleechanorg/worldarchitect.ai#12835")
                    or sha.startswith("fcf0a093") or any(label["name"] == "hold:operator" for label in pr["labels"])
                    or ref in targets or ref + "@" + sha in targets):
                continue
            jobs.append(dict(id=f"review/{name}/{pr['number']}/{sha}", owner="coord", target=ref+"@"+sha,
                eligible=sorted(seats), stream="review", task="Read-only code, intent and evidence audit at the pinned SHA.",
                first_action="Verify open head, owner and holds. Skip a previously reviewed head.",
                evidence="Return exact SHA, findings, coverage and proof to Cloud Sat."))
    return jobs


def refill_empty(root, sample, tick, anchor):
    import mairon_fleet as fleet
    idle, status = _idle_handoff(sample, tick, root)
    current = _load(root / "refill-idle.json")
    expired = dispatch.parse_iso_utc(current.get("until"))
    if not FILL.intersection(idle) or status.get("unconsumed_jobs", 0) or (status["idle_status"] != "ready"
            and (root / "refill-idle.json").exists() and not (expired and expired <= tick)):
        return
    journal = root / "refill-live.jsonl"
    with live.locked_journal(journal):
        active, _, targets, _, count = live.replay(journal)
    jobs = review_jobs(FILL.intersection(sample["seats"]), set(targets.values()) |
                       {c["target"].split("@")[0] for c in active.values()})
    with live.locked_journal(journal), fleet.sender_lock(root):
        now = dt.datetime.now(dt.timezone.utc)
        if (not jobs or _load(root / "refill-idle.json") != current or fleet.anchor(root) != anchor or fleet.paused(root, anchor)
                or int(now.timestamp()) >= fleet.end(root, anchor) or fleet.slot(anchor, int(now.timestamp())) != fleet.slot(anchor, int(tick.timestamp()))
                or live.replay(journal)[4] != count
                or _idle_handoff(sample, now, root, journal_locked=True) != (idle, status)):
            return
        dispatch._write_json_atomic(root / "refill-idle.json", dict(version=1, scope="P0", complete=True,
            generated_at=tick.isoformat(), until=dt.datetime.fromtimestamp(fleet.end(root, anchor),dt.timezone.utc).isoformat(),
            revision="github-"+now.isoformat(), jobs=jobs))


def renew_anchor(root, tick):
    import mairon_fleet as fleet
    import mairon_fleet_archive as archive
    import tempfile
    window = fleet.window(root)
    latest = root / "cloud-sat-anchor.json"
    if latest.exists() and fleet.identity(fleet.read(latest)) == window:
        return fleet.anchor(root)
    with live.locked_journal(root / "refill-live.jsonl"), fleet.sender_lock(root):
        now = int(tick.timestamp())
        start = fleet.read(root / "refill-live-window.json").get("anchor", now)
        obj = dict(window, seats=sorted(fleet.read(root / "cloud.json")["seats"]), anchor=start)
        with tempfile.NamedTemporaryFile(dir=root, mode="w") as tmp:
            json.dump(obj, tmp)
            tmp.flush()
            return archive.handoff(root, Path(tmp.name), now)


def dot_activity(tick):
    since = (tick - dt.timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    busy = set()
    for repo in REPOS:
        path = "repos/jleechanorg/" + repo
        branches = []
        page = 1
        while True:
            prs = github("api", path + f"/pulls?state=all&sort=created&direction=desc&per_page=100&page={page}")
            branches.extend(pr["head"]["ref"].lower() for pr in prs if pr["created_at"] >= since)
            if len(prs) < 100 or prs[-1]["created_at"] < since:
                break
            page += 1
        comments = [c["body"].splitlines()[0].lower() for page in github("api",
            path + "/issues/comments?since=" + since + "&per_page=100", "--paginate", "--slurp")
            for c in page if c.get("body") and c["created_at"] >= since]
        for seat in ("jlc-mini", "jlc-wa", "TestDot"):
            if any(b.startswith("cloud/"+seat.lower()+"-") for b in branches) or any(
                    re.match(r"^(?:independent |\[)?" + seat.lower() + r"\b", c) for c in comments):
                busy.add(seat)
    return busy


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
    window = _load(ORCH / "refill-live-window.json")
    if window.get("owner") and window.get("revision"):
        try:
            renew_anchor(ORCH, tick)
        except (OSError, ValueError, KeyError, TypeError):
            alerts["anchor"] = "check_handoff"
    if "anchor" in alerts:
        idle, handoff = {}, {"idle_status":"refresh","idle_work":{}}
    elif not (ORCH / "cloud-sat-anchor.json").exists():
        idle, handoff = _idle_handoff(cloud, tick)
    else:
        try:
            import mairon_fleet as fleet
            obj = fleet.anchor(ORCH)
            clock = int(tick.timestamp())
            active = obj["anchor"] <= clock < fleet.end(ORCH, obj) and not fleet.paused(ORCH,obj)
            states = {"IDLE":"idle","BUSY_BLOCKED":"blocked","QUOTA_EXHAUSTED":"quota","HELD":"held"}
            import mairon_cloud_sat as sat
            receipts = sat.read_receipts(ORCH.parent / "gemini-agent/receipts.jsonl")
            latest = sat.build_snapshot(now=tick, tailscale_ok=False, launchd={}, approved_until=None,
                receipts=receipts, seats={}, alerts=[])["seats"]
            observed = {}
            for seat in obj["seats"]:
                rec = cloud.get("seats",{}).get(seat,{})
                if seat in receipts and rec.get("s") not in ("HELD", "QUOTA_EXHAUSTED"):
                    stamp = dispatch.parse_iso_utc(receipts[seat]["time"])
                    if stamp.timestamp() >= rec.get("observed", -1):
                        rec = latest[seat]
                        if rec.get("observed") and (receipts[seat].get("active") or 0) > 0 and rec["s"] != "BUSY_BLOCKED":
                            rec["progressing"] = True
                kind = states.get(rec.get("s"), "unknown")
                if rec.get("progressing"):
                    kind = "busy"
                if kind in ("idle","busy") and not (active and fleet.slot(obj,clock) <= rec.get("observed",-1) <= clock):
                    kind = "unknown"
                observed[seat] = kind
            if "Duet" in observed:
                if _load(ORCH / "p0.json").get("duet_dispatch_hold"):
                    observed["Duet"] = "held"
                elif observed["Duet"] == "idle":
                    if (ORCH / "duet-credit.json").exists():
                        import mairon_duet_credit
                        observed["Duet"] = mairon_duet_credit.duet_seat_state(
                            _load(ORCH / "duet-credit.json"),
                            held=False,
                            now=clock,
                        )
                    else:
                        observed["Duet"] = "unknown"
            dots = {"jlc-mini","jlc-wa","TestDot"}.intersection(observed)
            if active and any(observed[s] in ("idle", "unknown") for s in dots):
                try:
                    for s in dots.intersection(dot_activity(tick)):
                        if observed[s] in ("unknown", "idle"):
                            observed[s] = "busy"
                except (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError):
                    alerts["dot"] = "check_dot_github"
                    for s in dots:
                        if observed[s] == "idle":
                            observed[s] = "unknown"
            sample = {"seats":{seat:{"s":value.upper()} for seat,value in observed.items()}}
            if active:
                try:
                    refill_empty(ORCH, sample, tick, obj)
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                    alerts["pr-list"] = "retry_github_discovery"
            with live.locked_journal(ORCH / "refill-live.jsonl"):
                attempts = {c["seat"]: n for n,c in live.replay(ORCH / "refill-live.jsonl")[0].items()}
                idle, handoff = (_idle_handoff(sample,tick,ORCH,journal_locked=True) if active
                                 else ({},{"idle_status":"inactive","idle_work":{}}))
            if active:
                activity = prev.get("activity_ticks", {})
                slot = fleet.slot(obj,clock)
                activity[str(slot)] = {s:observed.get(s,"unknown") for s in sorted(FILL)}
                handoff["activity_ticks"] = {k:v for k,v in activity.items() if k.isdigit() and slot-7200 < int(k) <= slot}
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
    unc = prev.get("uncertain_delivery") if isinstance(prev.get("uncertain_delivery"), dict) else None
    stamp = {**handoff, "at": now, "alarms": prev.get("alarms", []) if health_due else alarms,
             "last_alert": prev.get("last_alert") if health_due else now[:16], "util": cloud.get("util"),
             "comparisons": rows, "work_notified": sorted(delivered.intersection(alerts)),
             "idle_notified": sorted(idle_delivered), "idle_generation": idle_delivered}
    if unc is not None:
        stamp["uncertain_delivery"] = unc
    dispatch._write_json_atomic(STAMP, stamp)
    if unc is not None or health_due or pending or idle_pending:
        msg = f"CloudSat routine {now}: alerts={alarms} util={cloud.get('util')} seats={ {k: v.get('s') for k, v in cloud.get('seats', {}).items()} }"
        if pending:
            counts = dict(Counter(alerts[key] for key in sorted(pending)))
            msg += f" Advisory compare-work changes: {counts}. See cloud-sat-routine.json comparisons."
            if "check_handoff" in counts:
                msg += " Verify sender window and roster handoff before claims."
            if "retry_github_discovery" in counts:
                msg += " GitHub discovery incomplete. Preserve the feed and retry next tick."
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
                    "Check open reviews first. If exhausted, root-cause Gmail/Slack alerts and audit merges (48h then 7d each), then WorldAI rewrite. "
                    f"Newly observed idle cloud seats {idle_pending} require a fresh ranked backlog, immutable targets, "
                    "hold and sender checks, then a serialized live claim before any send. "
                    "Refresh ranked targets and have the sole Cloud Sat operator run the live claim after source verification.")
        if unc is not None:
            result = cmux_steer.reconcile(
                unc.get("surface") or COORD, unc.get("payload") or "",
                workspace=unc.get("workspace") or COORD_WORKSPACE, expected_role="coord",
                before_screen=unc.get("before_screen") or "", enter_sent=int(unc.get("enter_sent") or 1),
                brief_path=unc.get("brief_path"), receipt_id=unc.get("receipt_id"), cmux_bin=CMUX_BIN, runner=_cmux_runner,
            )
            orig_scope = unc.get("scope") if isinstance(unc.get("scope"), dict) else None
        else:
            result = cmux_steer.steer(
                COORD, msg, workspace=COORD_WORKSPACE, expected_role="coord",
                sender="Cloud Sat routine", brief_dir=ORCH / "cmux-steer-briefs",
                cmux_bin=CMUX_BIN, runner=_cmux_runner,
            )
            orig_scope = {
                "alarms": list(alarms) if health_due else list(stamp["alarms"]),
                "last_alert": now[:16] if health_due else stamp["last_alert"],
                "work_notified": sorted(alerts) if pending else list(stamp["work_notified"]),
                "idle_notified": sorted(idle) if idle_pending else list(stamp["idle_notified"]),
                "idle_generation": dict(idle) if idle_pending else dict(stamp["idle_generation"]),
            }
        stamp["last_delivery"] = {"status": result.status, "reason": result.reason, "at": now}
        if result.delivered:
            stamp.pop("uncertain_delivery", None)
            if orig_scope is not None:
                stamp["alarms"] = list(orig_scope.get("alarms", stamp["alarms"]))
                stamp["last_alert"] = orig_scope.get("last_alert", stamp["last_alert"])
                stamp["work_notified"] = sorted(set(stamp["work_notified"]).union(orig_scope.get("work_notified", [])))
                merged_idle_gen = dict(stamp["idle_generation"])
                merged_idle_gen.update(orig_scope.get("idle_generation") or {})
                stamp["idle_generation"] = merged_idle_gen
                stamp["idle_notified"] = sorted(merged_idle_gen)
        elif result.status == "uncertain":
            stamp["uncertain_delivery"] = {
                "workspace": result.workspace or COORD_WORKSPACE, "surface": result.surface or COORD,
                "payload": result.payload or (unc or {}).get("payload", ""),
                "before_screen": result.before_screen or (unc or {}).get("before_screen", ""),
                "enter_sent": result.enter_sent, "brief_path": result.brief_path or (unc or {}).get("brief_path"),
                "receipt_id": result.receipt_id or (unc or {}).get("receipt_id", ""),
                "reason": result.reason,
                "scope": orig_scope,
            }
            print("coord steer uncertain (no retype):", result.reason)
        else:
            stamp.pop("uncertain_delivery", None)
            print("coord steer deferred:", result.status, result.reason, msg)
        dispatch._write_json_atomic(STAMP, stamp)
    print(json.dumps({"at": now, "alarms": alarms, "changed": changed, "util": cloud.get("util"),
                      "comparisons": len(rows), "unknown": sum(r["proof"] == "unknown" for r in rows),
                      "idle_notified": stamp["idle_notified"]}))
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        import mairon_fleet
        sys.exit(mairon_fleet.cli(ORCH, sys.argv[1:], assess))
    sys.exit(main())
