"""Window-scoped coordination for idle discovery. Manual until explicit cutover."""
from __future__ import annotations

import hashlib
import datetime as dt
import json
import os
import time
from contextlib import ExitStack
from pathlib import Path

import mairon_fleet as fleet
import mairon_idle_policy as policy
import mairon_idle_sources as sources
import mairon_refill as board
import mairon_refill_live as live
from mairon_dispatch_receipt import _write_json_atomic

SETTINGS = "idle-settings.last-good.json"
FEED = "refill-idle.json"
JOURNAL = "refill-live.jsonl"


def save(path, obj):
    _write_json_atomic(path, obj)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def settings(root):
    path = root / SETTINGS
    if not os.path.lexists(path):
        return dict(producer="manual", generation=0, policy=policy.DEFAULT, held=False,
                    applied=0, requests={})
    return fleet.read(path)


def admission(root):
    return live.locked_journal(root / "admission")


def change(root, operation, request_id):
    """Record intent before waiting for the sender. Replay in publication order."""
    if operation not in ("automatic", "manual", "hold", "release", "reload"):
        raise ValueError("unknown control")
    live.text(request_id)
    with admission(root):
        state = settings(root)
        history = state["requests"]
        if request_id in history:
            seq, op = history[request_id]
            if op != operation:
                raise ValueError("reused control id")
            if seq <= state["applied"]:
                return state
        else:
            history[request_id] = [len(history) + 1, operation]
            save(root / SETTINGS, state)
    with live.locked_journal(root / JOURNAL), fleet.sender_lock(root), admission(root):
        state = settings(root)
        for seq, op in sorted(state["requests"].values()):
            if seq <= state["applied"]:
                continue
            if op in ("manual", "automatic"):
                state["producer"] = op
            elif op in ("hold", "release"):
                state["held"] = op == "hold"
            state["generation"] += 1
            state["applied"] = seq
        save(root / SETTINGS, state)
        return state


def refresh_policy(root):
    path = root / "refill-policy.json"
    try:
        config = policy.validate(fleet.read(path)) if os.path.lexists(path) else policy.DEFAULT
    except (ValueError, KeyError, OSError, TypeError):
        return "invalid override, retaining last valid policy"
    if settings(root)["policy"] != config:
        with fleet.sender_lock(root), admission(root):
            state = settings(root)
            state.update(policy=config, generation=state["generation"] + 1)
            save(root / SETTINGS, state)
    return None


def _context(root, now):
    state = settings(root)
    if state["producer"] != "automatic" or state["held"] or state["applied"] != len(state["requests"]):
        raise ValueError("manual, held or pending transition")
    anchor = fleet.anchor(root)
    if now >= fleet.end(root, anchor) or fleet.paused(root, anchor):
        raise ValueError("inactive window")
    slot = fleet.slot(anchor, now)
    if sorted(fleet.read(root / "cloud.json")["seats"]) != anchor["seats"]:
        raise ValueError("refresh roster handoff")
    return state, anchor, slot


def request(root, now):
    if settings(root)["producer"] == "manual":
        return None
    error = refresh_policy(root)
    state, anchor, slot = _context(root, now)
    path = root / FEED
    result = dict(window=fleet.identity(anchor), slot=slot, generation=state["generation"],
                  roster=anchor["seats"], policy=state["policy"],
                  previous=hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None)
    if error:
        result["warning"] = error
    return result


def _keys(root):
    path = root / "idle-job-keys.json"
    return fleet.read(path) if path.exists() else {}


def _selected(root, jobs, state, anchor, now):
    retries = {}
    active, busy, targets, reserved, _ = live.replay(root / JOURNAL, retries=retries)
    chosen, excluded = policy.select(state["policy"], now, jobs, anchor["seats"],
                                     active, reserved, retries, targets)
    keys = _keys(root)
    occupied = {keys.get(j, targets.get(j)) for j in reserved}
    return [j for j in chosen if j["key"] not in occupied], excluded, busy


def publish(root, req, pages, now=None):
    """Coord publishes normalized pages. No remote reads or sends under either lock."""
    with live.locked_journal(root / JOURNAL), fleet.sender_lock(root), admission(root):
        realtime = now is None
        now = int(time.time()) if realtime else now
        state, anchor, slot = _context(root, now)
        path = root / FEED
        prior = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        if (req["window"] != fleet.identity(anchor) or req["slot"] != slot
                or req["generation"] != state["generation"] or req["policy"] != state["policy"]
                or req["roster"] != anchor["seats"] or req["previous"] != prior):
            raise ValueError("stale discovery request")
        failures = []
        for index, page in enumerate(pages):
            try:
                result = sources.ingest(root, page, state["policy"], now)
                if result["status"] != "complete" and not result["next"]:
                    failures.append(index)
            except (KeyError, ValueError, TypeError):
                failures.append(index)
        jobs, coverage = sources.collect(root, state["policy"], now)
        selected, excluded, _ = _selected(root, jobs, state, anchor, now)
        end = min(fleet.end(root, anchor), now + 600)
        iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
        feed = dict(version=1, scope="P0", producer="automatic", generation=state["generation"],
                    slot=slot, generated_at=iso(now), until=iso(end), complete=True,
                    provisional=bool(failures) or any(s != "complete" for s in coverage.values()),
                    incomplete_pages=failures,
                    coverage=coverage, excluded=excluded, jobs=selected)
        feed["revision"] = policy.revision(fleet.identity(anchor), slot, state["policy"], feed)
        keys = _keys(root)
        for job in selected:
            if keys.setdefault(job["id"], job["key"]) != job["key"]:
                raise ValueError("changed work identity")
        save(root / "idle-job-keys.json", keys)
        if fleet.slot(anchor, int(time.time()) if realtime else now) != slot:
            raise ValueError("slot advanced during publish")
        save(path, feed)
        return feed


def _read_feed(root, now):
    state, anchor, slot = _context(root, now)
    feed = fleet.read(root / FEED)
    generated = fleet.dispatch.parse_iso_utc(feed["generated_at"])
    end = fleet.dispatch.parse_iso_utc(feed["until"])
    if (not generated or not end or not generated.timestamp() <= now < end.timestamp()
            or feed.get("producer") != "automatic" or feed.get("generation") != state["generation"]
            or feed["slot"] != slot or feed["slot"] != fleet.slot(anchor, int(generated.timestamp()))
            or feed["revision"] != policy.revision(fleet.identity(anchor), feed["slot"], state["policy"], feed)):
        raise ValueError("expired or changed publication")
    return state, anchor, slot, feed


def observations(root, now):
    from mairon_cloud_sat import overlay_observations

    return overlay_observations(root, fleet.read(root / "cloud.json"), dt.datetime.fromtimestamp(now, dt.timezone.utc))


def free(rec, slot, now):
    observed = rec.get("observed")
    return (rec.get("s") == "IDLE" and not rec.get("progressing")
            and type(observed) is int and slot <= observed <= now)


def _offers(root, now):
    state, anchor, slot, feed = _read_feed(root, now)
    jobs, _, busy = _selected(root, feed["jobs"], state, anchor, now)
    cloud = observations(root, now)
    seats = {}
    for seat in anchor["seats"]:
        rec = cloud["seats"][seat]
        verified = free(rec, slot, now)
        seats[seat] = "free" if verified and seat not in busy else "pending"
    matches, _ = board.allocate(seats, jobs)
    by_id = {j["id"]:j for j in jobs}
    work = {s:by_id[m[1]] for s,m in matches.items() if m[0] == "propose"}
    return dict(idle_status="ready", idle_work=work, idle_revision=feed["revision"],
                coverage=feed["coverage"], provisional=feed["provisional"])


def offers(root, now):
    with live.locked_journal(root / JOURNAL), fleet.sender_lock(root), admission(root):
        return _offers(root, now)


def deliver(root, revision, seat, transport):
    """Only the invocation that appends the claim owns the one-shot submit right."""
    from mairon_fleet_archive import _bytes, _exclusive

    journal = root / JOURNAL
    with ExitStack() as sender:
        with live.locked_journal(journal):
            lock = sender.enter_context(fleet.sender_lock(root))
            with admission(root):
                now = int(time.time())
                result = _offers(root, now)
                job = result["idle_work"].get(seat)
                if revision != result["idle_revision"] or job is None:
                    raise ValueError("stale selection or seat unavailable")
                state = live.replay(journal)
                row = dict(attempt=state[4]+1, seat=seat, owner="coord", job=job["id"],
                           target=job["target"], **{"pass":now//60})
                live.append_claim(journal, row, state, now)
                path = root / "idle-receipts" / f"{row['attempt']}.json"
                receipt = dict(row, status="submitting", revision=revision, at=now)
                if not _exclusive(path, _bytes(receipt)):
                    raise ValueError("attempt already submitted")

        admitted = False

        def gate():
            nonlocal admitted
            with admission(root):
                if admitted:
                    return False
                try:
                    _, anchor, slot, feed = _read_feed(root, int(time.time()))
                    if os.path.lexists(root.parent / "gemini-agent/paused") and seat in ("G1","G2","G3"):
                        return False
                    if feed["revision"] != revision or fleet.read(path) != receipt:
                        return False
                    clock = int(time.time())
                    if not free(observations(root, clock)["seats"][seat], slot, clock):
                        return False
                except (ValueError, TypeError, OSError, KeyError):
                    return False
                admitted = True
                return True

        gate.sender_fd = lock.fileno()
        try:
            outcome = transport(job, row, gate)
        except (OSError, ValueError, RuntimeError, TimeoutError):
            outcome = "unresolved"
        status = "accepted" if admitted and outcome == "accepted" else "unresolved"
        if not admitted and outcome == "unsent":
            status = "unsent"
        receipt.update(status=status, recorded=int(time.time()))
        save(path, receipt)
        return receipt


def tick(root, now, previous, alerts):
    """Offer this slot's verified work and independently request refreshed inventory."""
    req = request(root, now)
    prior = previous.get("discovery") or {}
    skipped = (max(0, (req["slot"] - prior["slot"]) // 600 - 1)
               if prior.get("window") == req["window"] else 0)
    signature = hashlib.sha256(json.dumps(req, sort_keys=True).encode()).hexdigest()
    if prior.get("window") == req["window"] and prior.get("slot") == req["slot"]:
        signature = prior["signature"] if prior.get("generation") == req["generation"] else signature
    save(root / "idle-request.json", req)
    alerts[signature] = "discover"
    try:
        result = offers(root, now)
    except (ValueError, OSError, KeyError, TypeError):
        result = {"idle_status":"waiting", "idle_work":{}}
    result["discovery"] = dict(window=req["window"], slot=req["slot"], generation=req["generation"],
                               skipped=skipped, signature=signature)
    if "warning" in req:
        result["policy_warning"] = req["warning"]
    idle = {seat:result["idle_revision"] + ":" + job["id"] for seat,job in result["idle_work"].items()}
    with live.locked_journal(root / JOURNAL):
        active = live.replay(root / JOURNAL)[0]
    result["fleet_actions"] = {}
    for n, row in active.items():
        seat = row["seat"]
        result["fleet_actions"][seat] = dict(action="reconcile", ref=n)
        idle[seat] = f"reconcile-{n}"
        result["idle_work"].pop(seat, None)
    return idle, result


def adapter(root, executable=None):
    """Launch the seat-specific sender with a one-use local admission callback."""
    import secrets
    import subprocess
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    def submit(job, row, gate):
        seat = row["seat"]
        state, anchor, _, feed = _read_feed(root, int(time.time()))
        expiry = int(fleet.dispatch.parse_iso_utc(feed["until"]).timestamp())
        instructions = (f"[REFILL-LIVE attempt={row['attempt']} job={job['id']} target={job['target']} "
                        f"expiry={expiry} owner=coord] {job['task']} First action: {job['first_action']} "
                        f"Return attempt-bound evidence: {job['evidence']}.")
        token = "/" + secrets.token_urlsafe(32)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != token or self.headers.get("Origin"):
                    self.send_error(403)
                    return
                self.send_response(204 if gate() else 409)
                self.end_headers()

            def log_message(self, *args):
                pass

        command = [executable] if executable else [
            "bash", Path(__file__).resolve().parents[1] / "extensions/gemini-agent-auto-approve/aside-activity/check.sh",
            "--idle-claim", "--only=" + seat, "--fill"]
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                env = dict(os.environ, MAIRON_SENDER_FD=str(gate.sender_fd),
                           MAIRON_ACTIVITY_SCRIPT=str(Path(__file__).resolve().parents[1] / "extensions/gemini-agent-auto-approve/aside-activity/activity.js"),
                           MAIRON_IDLE_GATE=f"http://127.0.0.1:{server.server_port}{token}",
                           MAIRON_IDLE_INSTRUCTIONS=instructions, MAIRON_IDLE_SEAT=seat,
                           MAIRON_IDLE_WINDOW=anchor["revision"], MAIRON_IDLE_GENERATION=str(state["generation"]))
                result = subprocess.run(command, pass_fds=(gate.sender_fd,), env=env, capture_output=True,
                                        timeout=120, text=True)
            except subprocess.TimeoutExpired:
                return "unresolved"
            finally:
                server.shutdown()
                thread.join()
        records = [live.load(line.removeprefix("IDLE_CLAIM_RESULT ")) for line in result.stdout.splitlines()
                   if line.startswith("IDLE_CLAIM_RESULT ")]
        if result.returncode or len(records) != 1:
            return "unresolved"
        record = records[0]
        expected = dict(agent=seat, attempt=row["attempt"], job=row["job"], target=row["target"],
                        windowRevision=anchor["revision"], generation=state["generation"])
        if not isinstance(record, dict) or any(record.get(k) != v for k, v in expected.items()):
            return "unresolved"
        if record.get("action") == "sent" and record.get("markerVerified") is True:
            return "accepted"
        return "unsent" if record.get("action") in ("unsent", "paused", "expired", "busy") else "unresolved"
    return submit


def notify_sender(root, feed):
    from mairon_cloud_sat_routine import _cmux

    route = root / "idle-sender.json"
    if not route.exists():
        return "route missing"
    binding = fleet.read(route)
    if binding["window"] != fleet.window(root):
        return "route changed"
    result = _cmux("agent", "message", live.text(binding["surface"]), "--from", "Coord idle discovery",
                   f"Feed {feed['revision']} published. Reconcile active work first, refresh Activity, "
                   "run mairon_idle_work.py offers and deliver each verified idle offer per docs/operations/idle-refill.md.")
    return "notified" if result.returncode == 0 else "notification failed"


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home()/".local/state/mairon-orch")
    commands = parser.add_subparsers(dest="command", required=True)
    control = commands.add_parser("control")
    control.add_argument("operation")
    control.add_argument("request_id")
    commands.add_parser("request")
    commands.add_parser("offers")
    commands.add_parser("publish").add_argument("packet", type=Path)
    send = commands.add_parser("deliver")
    send.add_argument("revision")
    send.add_argument("seat")
    send.add_argument("--adapter", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        if args.command == "control":
            result = change(root, args.operation, args.request_id)
        elif args.command == "request":
            result = request(root, int(time.time()))
        elif args.command == "publish":
            packet = fleet.read(args.packet)
            feed = publish(root, packet["request"], packet["pages"])
            result = dict(feed=feed, notification=notify_sender(root, feed))
        elif args.command == "offers":
            result = offers(root, int(time.time()))
        else:
            if not args.adapter and (args.seat not in ("G1","G2","G3") or root != parser.get_default("root").resolve()):
                parser.error("provide the provider adapter for this seat and state root")
            result = deliver(root, args.revision, args.seat, adapter(root, args.adapter))
        print(json.dumps(result, sort_keys=True))
        return int(args.command == "deliver" and result["status"] != "accepted")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
