# Machine-restart rebuild checklist

Use this after a Mac reboot or fresh login when `~/Library/LaunchAgents`, `~/.local/state`, and `~/.claude/skills` may be missing or stale. The repo is the source of truth; everything below can be recreated from a `jleechanorg/mairon` `origin/main` checkout.

## Prerequisites (not in this repo's public tree)

These exist only on the operator's Mac and are never committed. Recreate or restore them from the operator's private backup before relying on the jobs below.

- `~/.local/orch-venv` (Python 3.13) — needed by `org.mairon.watchdog`, `org.mairon.audit`, `org.mairon.cycle-*`
- `~/.local/share/mairon-main` — main-tracking checkout cloned from `https://github.com/jleechanorg/mairon.git`; the watchdog and cycle jobs fetch/reset it to `origin/main`
- `~/.local/share/dot-door/dot_door.py` (+ `~/.config/dot-door/token`, `~/.local/state/dot-door/`) — loopback `/exec` adapter; not tracked here
- `~/.local/share/mairon/chat/` state: `bearer`, `peer`, `destinations.json`, `chat-ledger.json`
- `~/.local/state/mairon-babysit/{identities,routes}.json` and `~/.config/instinct/config.json` — private seat bindings
- `~/.config/gemini-agent/` or `~/.local/state/gemini-agent/config.json` — Gemini seats (live `approved_until` window only via human renewal)
- `~/.local/bin/mairon_cycle.sh` — copied from `scripts/mairon_cycle.sh` (see below)
- Skills only present in `~/.claude/skills` at time of writing: `mairon-audit`, `gemini-agent`, `dot`, `instinct`, `cli-quota-audit`, `mairon-babysit`, `mairon-hourly-loop`, `mairon-timeline`, `stage5-review-slot`. Repo-tracked skills under `.claude/skills/` are the first eight of those except `mairon-audit`/`gemini-agent`/`dot`/`instinct`.

## 1. Main-tracking checkout

```bash
git clone https://github.com/jleechanorg/mairon.git ~/.local/share/mairon-main
```

The `org.mairon.watchdog` and `org.mairon.cycle-*` jobs fast-forward this checkout to `origin/main` on every run.

## 2. Repo-tracked launchd templates

Render `@HOME@` and install each template (all templates live in this repo; never hand-edit `~/Library/LaunchAgents/*.plist`):

```bash
render() { sed "s#@HOME@#$HOME#g" "$1" > "$HOME/Library/LaunchAgents/$2"; plutil -lint "$HOME/Library/LaunchAgents/$2"; }
render launchd/org.mairon.watchdog.plist org.mairon.watchdog.plist
render launchd/org.mairon.cloud-sat.plist org.mairon.cloud-sat.plist
render launchd/org.mairon.cloud-sat-routine.plist org.mairon.cloud-sat-routine.plist
render launchd/org.mairon.cycle-4h.plist org.mairon.cycle-4h.plist
render launchd/org.mairon.cycle-12h.plist org.mairon.cycle-12h.plist
render .claude/skills/mairon-babysit/org.mairon.babysit.plist org.mairon.babysit.plist
cp scripts/mairon_cycle.sh "$HOME/.local/bin/mairon_cycle.sh" && chmod +x "$HOME/.local/bin/mairon_cycle.sh"
```

Load them in the user GUI domain (`launchctl bootstrap gui/$(id -u) <plist>`; bootout first if reloading).

Tracked-but-installed-elsewhere: `extensions/gemini-agent-auto-approve/aside-activity/` has its own `install.sh` which links `activity.js`/`check.sh` into `~/.claude/skills/gemini-agent/scripts/` and renders `org.jleechan.gemini-activity.plist` (leaves the load step to you).

## 3. Not tracked here (restore separately)

- `org.mairon.audit` (`~/.claude/skills/mairon-audit/scripts/mairon_audit.py`)
- `org.mairon.chat-relay` (`~/.local/share/mairon/chat/mairon_chat.py`, port 18796)
- `com.jleechanorg.dot-door` (`~/.local/share/dot-door/dot_door.py`, port 8794)
- `org.prw.pr-stage5-scanner` (lives in a separate `jleechan-skills` checkout)
- `org.mairon.sat-watchdog` (`~/.local/bin/mairon-sat-watchdog`, source at `~/.local/src/mairon-sat-watchdog/main.rs` — not currently bootstrapped)

## 4. Verify

```bash
python3 scripts/mairon_orch_recover.py      # coord + mairon p1 alive; headless org.mairon.cloud-sat loaded
~/.local/orch-venv/bin/python3 ~/.local/share/mairon-main/scripts/mairon_watchdog.py --dry-run
tailscale status
launchctl list | grep -E 'org\.mairon|gemini-activity|dot-door|pr-stage5'
```

See [orch-restart-recovery.md](orch-restart-recovery.md) for the three coordinator roles after the machine is back.
