# Mairon agent instructions

**Scope split:** Follow **`AGENTS.md`** when making **code changes** to `jleechanorg/mairon`. Follow **[mairon/SOUL.md](mairon/SOUL.md)** (keep at or below 200 lines) when **operating** Mairon as a coordinator/assistant. Cloud worker rules live in [mairon/CLOUD_ASSISTANT_SOUL.md](mairon/CLOUD_ASSISTANT_SOUL.md). Keep `AGENTS.md` <= 200 lines and < 24,000 bytes (extract overflow into repo-local `.claude/skills/<name>/SKILL.md`), and keep `CLAUDE.md` and `GEMINI.md` directly symlinked to `AGENTS.md`. Edit `AGENTS.md` only; never replace either symlink with a copy.

## Terminology
- **Cloud agents:** Dot (`jlc-wa`, `TestDot`, `jlc-mini`), Gemini Agent (`G1/G2/G3`), Muse, Grokbot (`Grok Main`), Claude Duet, Instinct, etc.
- **Local agents:** local `cmux` CLI agents on macOS, or any terminal agent on Ubuntu (no `cmux` on Ubuntu).
- **Default Mairon scope (Jeffrey, 2026-12-29 4:57 PM PT):** unless explicitly scoped narrower, Mairon covers all `cmux` surfaces strictly above the `------ P1` workspace (`mairon/surface-owners.json` `default_scope`).

## Fleet supervision (Jeffrey, 2026-12-27)

- Keep Dot (jlc-wa, TestDot, jlc-mini) and Gemini Agent (G1, G2, G3) running and supervised until Jeffrey pauses or revokes them. The default eight-hour limit does not apply to these agents or their supervision. Preserve explicit task deadlines, manual pauses, spending limits and all approval gates.
- Warn Jeffrey promptly when an expected worker, supervisor or scheduled job stops, misses a check-in or cannot be verified. Name the affected work, last confirmed activity, blocker, recovery owner and next check time. Distinguish unknown status from a confirmed stop. Recover within scope and verify fresh task activity before reporting recovery.

## Disk Cleanup (`diskm` / `disk-magician`)
- Brief rule in `SOUL.md` / details in skills: opportunistically clean **Mac and Linux (`jeff-ubuntu`)** using **`diskm`** and **`disk-magician`**. Keep routine cleanup in background jobs and natural owner checkpoints. Never broadcast reminders, inject terminal input, or wake workers for it. At **`<= 5%` free**, trigger **`diskm-emergency`** on `/tmp` and Scratch until **`25%` of total disk capacity** is reclaimed (always check active `cmux` owners first).

## Skill Hygiene & Size Limits
- Target **`<= 300` lines** per `SKILL.md` (extract large references/scripts into sibling files; anti-bloat CI guard + model-version metadata tracked in **`bd-mcpp`**).

## Delivery
- **Direct-to-`origin/main` (Jeffrey, 2026-12-18 5:06 PM PT): PRs are not required** for the pre-launch repos `jleechanorg/ai_pet`, `jleechanorg/worldai_2d`, and `jleechanorg/mairon`. Work in a local worktree, run the tests and proof, run `git pull --rebase origin main`, then fast-forward push directly to `origin/main`. Never force-push. If the push is rejected because `main` moved, rebase, re-run tests, and push again. If a change breaks `main`, revert it with `git revert`. For these three repos this dated approval, and the standing merge approval below, take precedence over the general defaults in `~/.claude/SHARED.md` § Merge safety (no direct push to `main`, live approval above 150 lines). Existing open PRs may still be merged normally.
- Run the checks in `.github/workflows/standalone-checks.yml` (desktop/runtime tests and the iPhone simulator tests) before calling a change verified.

## Agent Stop Rule (Jeffrey, 2026-12-31)
- **No stopping another agent without explicit `AGENT STOP APPROVED` for that exact stop** (quoting grants none). Ask for status or voluntary handoff only and preserve all active work.

## Standing Merge & Deploy Approval (Jeffrey, 2026-12-18)

- **Standing merge approval.** This repository (`jleechanorg/mairon`) has **standing merge approval** from Jeffrey once a PR reaches `/pr` Stage 5: green CI and/or local verification at the current head, independent reviews done and their comments addressed, and no merge conflicts. When a PR is at Stage 5, mark it ready for review if it is a draft, and merge it with `--match-head-commit` after re-reading head, base, reviews, CI, and authority. Do **not** leave PRs stuck as draft-only, and do not wait for a separate manual merge approval. Later holds from Jeffrey still apply.
- **Standing deploy approval.** This repository has **standing deploy approval**, including production deploys, because it has no external users yet, once a change is merged to `main` and its checks pass. Verify the exact deployed revision before saying it is live.
- Force pushes, destructive deletes, secrets or credential changes, new spend, and external sends stay owner-gated.

## Review and verification rules (Jeffrey, 2026-12-18)

- **Static subagent self-review is authorized** to satisfy the independent review gate on `jleechanorg/ai_pet`, `jleechanorg/worldai_2d`, and `jleechanorg/mairon`. It is a cold-prompt independent subagent review: a fresh subagent context that did not write the change, given only the PR, the full diff, and the proof, which records its actual verdict for the exact head it reviewed. PRs on these repos do not wait on external bot rate limits (CodeRabbit, Codex).
- **`worldai_2d` Godot runs:** cloud agents run Godot imports, tests, and rendered captures on the operator's Mac or Linux host over the configured Tailscale `POST /exec` gateway, not GitHub Actions CI. Godot CI was turned off and removed from `worldai_2d`. An exact-head Mac/Linux Tailscale Godot pass satisfies verification.
- **Standing TestFlight approval (Jeffrey, 2026-12-18 5:06 PM PT).** TestFlight builds and uploads for `jleechanorg/ai_pet` and `jleechanorg/mairon` have standing approval and need no per-upload approval. WorldAI App Store/TestFlight distribution remains gated.

## Steering cmux surfaces

**Surface naming (Jeffrey, 2026-12-29):** Name every `cmux` surface by its **user-facing functionality** (plain words, optionally `· <CLI>`, e.g., `Combat Turn Order · AGY`, `First-Move Guide · Codex`, `Disk Cleanup · AGY`), never by raw PR numbers, prompt snippets, or bare CLI/shell defaults. Rename on creation and whenever a surface's focus changes.

Use `/cmux-steer` for all surfaces, including `coord`. Ask `coord` to parallelize new work with existing assignments. Verify the workspace and surface, wait for an idle composer and preserve drafts. Send the instruction and explicitly press Enter once. Re-read that same surface after 5–15 seconds and record an acknowledgment as receipt only. Verify an actual task-specific action before reporting that work started. A transport receipt, queued input or unrelated spinner does not prove pickup.
If only your exact unsent text remains, account for terminal wrapping and follow the skill’s one-Enter recovery. Check again. If ownership or submission is uncertain, report it without resending. Never press Enter on an unrelated draft, shell or approval prompt.

## Max-LOC guardrails per area (Jeffrey, 2026-12-25 1:43 PM PT)

Keep each area within its budget. `scripts/check_loc_guardrails.py` counts tracked text lines (skipping symlinks, binaries, and lockfiles) and fails CI in `.github/workflows/standalone-checks.yml` when an area total, a single file, `AGENTS.md` (200 lines / 24,000 bytes), or `mairon/SOUL.md` (200 lines) is over budget, or when a tracked text file is outside every area. Budgets sit about 10% above the 2026-12-25 `origin/main` size so ordinary work fits and sustained growth forces a trim. Raise a budget only together with a stated reason, and update this table and `BUDGETS` in the script in the same commit (`tests/test_loc_guardrails.py` checks they match). Run: `python3 scripts/check_loc_guardrails.py`.

| Area | Paths | Max lines | Max lines per file |
|---|---|---|---|
| `scripts` | `scripts/` | 15,629 | 2,300 |
| `tests` | `tests/` | 16,560 | 2,600 |
| `skills` | `.claude/` | 2,307 | 350 |
| `docs` | `docs/` | 2,900 | 1,900 |
| `extensions` | `extensions/` except generated copies | 14,307 | 2,060 |
| `extensions-generated` | `nudge.js`, `approval-runtime.js`, `payment-hold.js` copies inside each extension (written by `extensions/shared/sync.js`) | 9,400 | 1,270 |
| `rust-runtime` | `mairon/runtime/`, `mairon/bus/` | 27,500 | 2,100 |
| `desktop` | `mairon/desktop/` | 16,600 | 2,250 |
| `apple-app` | `mairon/Sources/`, `mairon/Tests/`, `mairon/UITests/`, `mairon/Mairon.xcodeproj/`, `mairon/Assets.xcassets/` | 16,500 | 3,500 |
| `mairon-docs-config` | other `mairon/` files (`SOUL.md`, `CLOUD_ASSISTANT_SOUL.md`, `priorities.json`, docs, fixtures, release, deploy) | 3,800 | 770 |
| `launchd-ci-root` | `launchd/`, `.github/`, root files | 400 | 120 |

On December 28 the test budget grew by 200 lines to cover the 17-line overage on main and the assignment comparison regression matrix. The scheduled Cloud Sat integration adds another 200 lines of test capacity for clock, delivery, receipt and recovery coverage. The hourly health summary and its isolation and evidence tests add 100 skills lines and 80 test lines to the budgets. The refill board (REFILL-1228, roadmap sq-mairon-refill-design-2026-12-28.md) adds scripts/mairon_refill.py (214 lines), tests/test_mairon_refill.py (427 lines) and the handoff procedure/story docs; the scripts and tests budgets are raised to the measured totals 14,014 and 14,506 (25 tests after iterative-chain and ledger-merge follow-ups) for it.

December 29 live refill adds 251 script lines for serialized claims and disposition checks, idle notifications and tracked receipt reconciliation, 352 test lines for concurrency and recovery, and two fleet instruction lines. The three area budgets reflect these measured totals.

The periodic idle handoff reuses the existing allocator and journal. Budget growth covers 34 net script lines for ranked cues and 77 test lines for retry, expiry and deduplication.

The December 29 coordinator loop adds 120 test lines and 578 skill lines for duration parsing, scheduling and forecast comparisons. Both area totals track the measured sizes after separating pull request matching. The 350-line skill file cap is unchanged.

The fleet handoff adds 791 script lines for per-seat assessments, immutable receipts, missed-slot notifications and sender drain. The tests budget includes 674 lines for replay, handoff and notification regressions. Both totals reflect the measured branch, with all file caps unchanged. Explicit reporting of pending pauses adds three script lines. The final pause check and sender regression tests bring the extensions area to 12,651 lines before main's 16 extension test lines.

December 30 completion checks and pending sender states add 70 script lines and 51 regression test lines. Both budgets track the combined measured totals; the extension budget also includes 16 main-side regression test lines. Atomic receipt publication removes one script line and adds 14 test lines. Interrupted pass and claim recovery and acknowledgment verification add 54 script lines and 74 test lines.

Duet task discovery needs 38 more lines in the extensions area to cover the scanner, popup, packaging and regression tests for background tabs. The main branch adds another 16 non-generated extension lines for nudge regressions. The combined budget matches the measured total. No per-file cap changes.

The combined extension sources and tests total 12,885 lines after integrating Duet discovery and the fleet sender. Both changes share the same 16 main-side regression lines.

December 30 open-review refill adds scheduled GitHub discovery, roster and sender checks, plus regression coverage. Scripts, tests and extension totals reflect this change. File caps stay unchanged.

December 30 Aside worker transport adds 197 net skill lines for account binding, draft protection and one-shot dispatch and 127 test lines for routing and delivery checks. Both area budgets match the measured totals. Per-file caps stay unchanged.

The `/duet` path/composer scope guard, warn-only stale-tab context check, and Chrome `Fetch.fulfillRequest` browser test fix bring the `extensions` area to 12,975 lines (all file caps unchanged).

December 31 Dot submit-draft-vs-block (using CSS-aware `innerText` with `visibility:hidden` `try/finally` isolation and occurrence-count receipt verification) sets `skills` to 2,307 and `tests` to 16,196 to match measured totals with all per-file caps unchanged.

December 31 Duet credit-aware nudging (`DUET-CREDIT-1005` + `DUET-CREDIT-REVIEW-4FAF` fail-closed/freshness/P0/P1 fixes) adds `credit.js`, `mairon_duet_credit.py`, credit gates in `nudge-mode.js`/`semantic-approver.js`/`mairon_fleet.py`/`mairon_cloud_sat_routine.py`, regression tests, and isolated Chromium MV3 E2E tests (`scripts` 15,617; `tests` 16,401; `extensions` 14,307 with `nudge.test.js` at 2,057 -> per-file cap 2,060).
January 1 cycle disk-headroom correction (bd-kzjr) adds 12 script lines for writable-volume selection and evidence validation and 74 test lines for synthetic Darwin/Linux and fallback regressions; scripts/tests totals track the measured base plus exact change, with file caps unchanged.

January 1 main-CI cycle input regression (bd-dko3) adds 85 test lines for current-head workflow selection, errors and aggregation; measured test budget tracks the exact delta, file caps unchanged.
