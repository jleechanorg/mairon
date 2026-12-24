# Orchestrator restart recovery

Use this after a machine restart, cmux restart, or lost coordinator tabs. The source of truth is this repository, not `~/.local/state` and not old numeric surface ids.

If `~/Library/LaunchAgents` or `~/.local/state` may be gone (Mac reboot / fresh login), first run [restart-rebuild.md](restart-rebuild.md) to restore the tracked launchd jobs and the main-tracking checkout.

## Three roles

| Role | Live surface name | Workspace | Brief |
|---|---|---|---|
| P0 / `coord` | `coord` | `------ P0` | [p0-coord-brief.md](p0-coord-brief.md) |
| P1 | `mairon p1` | `------ P0` | [p1-orch-brief.md](p1-orch-brief.md) |
| Cloud health | `cloud sat` | `------ P0` | [cloud-sat-orch-brief.md](cloud-sat-orch-brief.md) |

Owner map: `mairon/surface-owners.json`. Lookup: `python3 scripts/mairon_owner.py p0-coord`.

## Recover

From a checkout of `jleechanorg/mairon` `origin/main`:

```bash
git fetch origin main
git checkout origin/main -- docs/operations mairon/SOUL.md mairon/priorities.json mairon/surface-owners.json
python3 scripts/mairon_orch_recover.py
```

The script prints the three roles, brief paths, and whether each named surface is alive. It does not create tabs, start CLIs, or write local state.

## After the script

1. Resolve each surface by **name** in workspace `------ P0`. Ignore saved ids such as `surface:1000500207`.
2. If a named surface is missing, ask before creating a replacement tab.
3. Give that surface only its repo brief. Do not paste `~/.local/state/mairon-orch/*brief.md` unless the repo brief is missing.
4. Treat `p0.json`, `p1.json`, and `cloud.json` as optional scratch. If they are missing or stale, rebuild them from live PRs, `priorities.json`, and a fresh cloud-seat check.
5. Keep `pet` and `2d + autobattle` local. P1 uses cloud agents first, including idle Duet and Muse refill.

## What does not survive a restart

- Numeric cmux surface ids
- Unsubmitted composer text
- Local scratch briefs under `~/.local/state/mairon-orch/`
- In-memory poll loops

Those must be reconstructed from this repo plus live GitHub/cloud checks.
