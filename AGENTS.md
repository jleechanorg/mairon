# Mairon agent instructions

Keep `AGENTS.md` <= 200 lines and < 24,000 bytes (extract overflow detail into repo-local `.claude/skills/<name>/SKILL.md`), and keep `CLAUDE.md` and `GEMINI.md` directly symlinked to `AGENTS.md`. Edit `AGENTS.md` only; never replace either symlink with a copy.

Mairon's behavior rules live in [mairon/SOUL.md](mairon/SOUL.md) (keep at or below 200 lines). Cloud worker rules (Dots, Gemini Agents, Duet, Muse) live in [mairon/CLOUD_ASSISTANT_SOUL.md](mairon/CLOUD_ASSISTANT_SOUL.md).

## Terminology
- **Cloud agents:** Dot (`jlc-wa`, `TestDot`, `jlc-mini`), Gemini Agent (`G1/G2/G3`), Muse, Grokbot (`Grok Main`), Claude Duet, Instinct, etc.
- **Local agents:** local `cmux` CLI agents on macOS, or any terminal agent on Ubuntu (no `cmux` on Ubuntu).

## Disk Cleanup (`diskm` / `disk-magician`)
- Clean up space on **Mac and Linux (`jeff-ubuntu`)** opportunistically using **`diskm`** and **`disk-magician`** repo skills/scripts/strategies.
- Whenever any volume drops to **`<= 5%` free space**, trigger the **`diskm-emergency`** skill to clean eligible `/tmp` and Scratch targets until **`25%` of the full volume capacity** is reclaimed (measured against `100%` of total disk capacity; always check active `cmux` owners first).

## Delivery
- **Direct-to-`origin/main` (Jeffrey, 2026-12-18 5:06 PM PT): PRs are not required** for the pre-launch repos `jleechanorg/ai_pet`, `jleechanorg/worldai_2d`, and `jleechanorg/mairon`. Work in a local worktree, run the tests and proof, run `git pull --rebase origin main`, then fast-forward push directly to `origin/main`. Never force-push. If the push is rejected because `main` moved, rebase, re-run tests, and push again. If a change breaks `main`, revert it with `git revert`. For these three repos this dated approval, and the standing merge approval below, take precedence over the general defaults in `~/.claude/SHARED.md` § Merge safety (no direct push to `main`, live approval above 150 lines). Existing open PRs may still be merged normally.
- Run the checks in `.github/workflows/standalone-checks.yml` (desktop/runtime tests and the iPhone simulator tests) before calling a change verified.

## Standing Merge & Deploy Approval (Jeffrey, 2026-12-18)

- **Standing merge approval.** This repository (`jleechanorg/mairon`) has **standing merge approval** from Jeffrey once a PR reaches `/pr` Stage 5: green CI and/or local verification at the current head, independent reviews done and their comments addressed, and no merge conflicts. When a PR is at Stage 5, mark it ready for review if it is a draft, and merge it with `--match-head-commit` after re-reading head, base, reviews, CI, and authority. Do **not** leave PRs stuck as draft-only, and do not wait for a separate manual merge approval. Later holds from Jeffrey still apply.
- **Standing deploy approval.** This repository has **standing deploy approval**, including production deploys, because it has no external users yet, once a change is merged to `main` and its checks pass. Verify the exact deployed revision before saying it is live.
- Force pushes, destructive deletes, secrets or credential changes, new spend, and external sends stay owner-gated.

## Review and verification rules (Jeffrey, 2026-12-18)

- **Static subagent self-review is authorized** to satisfy the independent review gate on `jleechanorg/ai_pet`, `jleechanorg/worldai_2d`, and `jleechanorg/mairon`. It is a cold-prompt independent subagent review: a fresh subagent context that did not write the change, given only the PR, the full diff, and the proof, which records its actual verdict for the exact head it reviewed. PRs on these repos do not wait on external bot rate limits (CodeRabbit, Codex).
- **`worldai_2d` Godot runs:** cloud agents run Godot imports, tests, and rendered captures on the operator's Mac or Linux host over the configured Tailscale `POST /exec` gateway, not GitHub Actions CI. Godot CI was turned off and removed from `worldai_2d`. An exact-head Mac/Linux Tailscale Godot pass satisfies verification.
- **Standing TestFlight approval (Jeffrey, 2026-12-18 5:06 PM PT).** TestFlight builds and uploads for `jleechanorg/ai_pet` and `jleechanorg/mairon` have standing approval and need no per-upload approval. WorldAI App Store/TestFlight distribution remains gated.
