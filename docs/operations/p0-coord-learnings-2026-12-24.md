# P0 coordinator learnings (2026-12-24)

Durable notes from the Cursor CLI P0 takeover on 2026-12-24. These belong in the repo so the next coordinator does not depend on one Mac's `cmux` surfaces, `~/.local/state`, or an old local brief.

## Role

- This session is **P0 `coord`**: drive P0 work and local work on this computer.
- **P1** goes to `------ P0` / `mairon p1`. That lane uses cloud agents first.
- **Cloud sat** is `------ P0` / `cloud sat`. It owns cloud-seat health, not P0/P1 dispatch.
- Keep **`pet`** and **`2d + autobattle`** local, including `donut-web-github`.
- Canonical rule: `mairon/SOUL.md` line 198. Owner map: `mairon/surface-owners.json`.

Resolve live surfaces by **name**, not saved numeric ids. Old briefs that still say `surface:1000500207` or `p1-orch (helium)` are stale. After a restart, recover from `docs/operations/orch-restart-recovery.md`.

## Routing that was only in chat or local state

These Jeffrey instructions were missing from the repo until this date:

1. 12:15 PT: coord drives P0 and local Mac work; P1 goes to `mairon p1` and uses cloud agents first.
2. 12:20 PT: move idle local P1 leftovers to `mairon p1` / cloud: skills `#1162`, Malfoid/IsoStoryRPG, `ez-gh-ci-proto`, `fe-misc` leftover check, swarm-net-design build, prompt-audit leftovers, wiki/rest/newsletter. Keep pet and autobattle local.
3. 12:29 PT: Duet usage is idle; P1 should give Duet more tasks at `https://claude.ai/duet`.
4. 12:32 PT: same for Muse at `https://muse.ai/`.

A `next_check_pt` timestamp is not a poller. P1 must prove a recurring check, stall detection, and refill.

## Stage 5

A title or `stage:5-final-approval` label is not Stage 5.

- `worldai_frontend#1354` at `f849aaa8`: CI green, `/cs` PASS, source and visual approved, **`/er` FAIL**. Owner remains `fe-1354-rebase`.
- `worldarchitect.ai#12995` at `80c48fab`: CI green and mergeable, but no exact-head independent stamp. Merge stays held even after "merge approved" until Stage 5 is real.

Let the named owner drive a PR that is not Stage 5. Coord does not take the writer seat.

## Cloud seats that were sitting unused

Live Aside `u0` reads, background, no focus steal:

- Duet credit about `$137.49 / $500` used, under the `$480` cap. Composer had an unsent duplicated keep-working prompt. Several tasks were on Needs input. No Working card was visible.
- Muse Connected, Free plan **7% used**, weekly reset Dec 31. Last coding in the sidebar was Dec 20 PlayAlong. Composer empty.

Old local P1 brief text that said leave Duet and Muse untouched is superseded by the 12:29 and 12:32 PT asks. Check live quota in Aside before dispatch. Do not buy credits or upgrade. Clear only routine approvals. Never auto-approve billing, Prod deploy, force-push, 2FA, secrets, or personal banking.

The Dec 23 Muse pause (`until Dec 23 5:18 PM PT`) is expired.

## Model routing

The 11:10 PT Sonnet 5.5 instruction was for **agy** only. Local Claude surfaces use Claude Sonnet 5.6 (`claude-sonnet-5-6`). Do not start new Gemini Helium/Pro lanes while Gemini weekly quota is low.

## 2D ownership

`2d-coord` closed. Art goes to `2d-graphics`. Gameplay goes to `2d-gameplay`.

## Dev Cloud Run CPU stall

`worldarchitect.ai#13037` made `/health` independent of Firestore and added disabled alert drafts. It does not prevent or recover the stall.

Live Dev facts on 2026-12-24: `cpu-throttling=true`, startup probe on `/health`, **no liveness probe**. Zero-extra-spend recovery to evaluate: add a `/health` liveness probe so a wedged instance is replaced. Do not enable always-on CPU or raise min instances.

## What not to trust

- `~/.local/state/mairon-orch/*.json` is a live scratch pad, not the source of truth.
- `cloud.json` / `seats.json` can say Muse `BLOCKED` or `UNVERIFIED` while the live page is Connected.
- Cursor `/history` helper coverage can return empty; treat that as unverified, not proof of absence.
- Beads created in the dirty Mac roadmap checkout are not published until they are on `origin/main`.
