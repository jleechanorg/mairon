# Mairon agent instructions

`CLAUDE.md` and `GEMINI.md` are symlinks to this file. Edit `AGENTS.md`; never replace the symlinks with copies.

Mairon's behavior rules live in [mairon/SOUL.md](mairon/SOUL.md). Keep that file at or below 200 lines.

## Delivery
- Use pull requests for `jleechanorg/mairon`. Do not push directly to `main`.
- Run the checks in `.github/workflows/standalone-checks.yml` (desktop/runtime tests and the iPhone simulator tests) before calling a change verified.

## Standing Merge & Deploy Approval (Jeffrey, 2026-12-18)

- **Standing merge approval.** This repository (`jleechanorg/mairon`) has **standing merge approval** from Jeffrey once a PR reaches `/pr` Stage 5: green CI and/or local verification at the current head, independent reviews done and their comments addressed, and no merge conflicts. When a PR is at Stage 5, mark it ready for review if it is a draft, and merge it with `--match-head-commit` after re-reading head, base, reviews, CI, and authority. Do **not** leave PRs stuck as draft-only, and do not wait for a separate manual merge approval. Later holds from Jeffrey still apply.
- **Standing deploy approval.** This repository has **standing deploy approval**, including production deploys, because it has no external users yet, once a change is merged to `main` and its checks pass. Verify the exact deployed revision before saying it is live.
- Force pushes, destructive deletes, secrets or credential changes, new spend, and external sends stay owner-gated.
