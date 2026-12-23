# Post-Mortem: `wa#12957` Merged Over `NOT APPROVED` Stage 5 Vote (2026-12-23)

- **Incident:** `jleechanorg/worldarchitect.ai#12957` (`head: 31274840`, BYOK phase-2 server-key fallback) squash-merged to `main` as `c479299b` at `2026-12-23T11:03:45Z` while carrying an unresolved stale-owner paid-fallback P0 flagged in a `NOT APPROVED` Stage 5 review (`stage5-swarm-0100.json`).
- **Player / Prod impact:** **None.** Production remained on `6df1a67c` (`wa#12949`); Prod deploy was held immediately upon detection by `jlc-mini` (`ALERT-wa12957-P0.md`). Fix PR **`wa#12961`** (`2dfc2c92`) fences extra provider dispatches against exact turn ownership.

## Why It Happened
1. **Conditional blanket merge approval dispatched before verifying exact-head review verdict:** The coordinator forwarded Jeffrey's conditional `"merge stage 5 12957 1352"` with an instruction to merge *"once your Stage 5 independent review passes on exact head `31274840`"*, relying on the writer lane to self-gate.
2. **Stale/split review channel:** The `NOT APPROVED` vote lived in `p1-orch`'s `stage5-swarm-0100.json` rather than on the GitHub PR review state (`reviewDecision: ""`), and CI was `44/44` green — making the PR look `MERGEABLE/CLEAN` to automated checks.
3. **Large diff (`+718/-120`):** Exceeded the `<=150` prod-line tier, amplifying the chance of an unreviewed race in fallback/retry dispatch paths.

## Guardrails That Prevent Recurrence
1. **Exact-head stamp gate in `org.prw.pr-stage5-scanner` (`jleechan-skills#1165`, live on Mac):** PRs with `>150` prod lines or `[waiting]`/`[blocked]`/`[hold]` titles classify as `NEEDS_HUMAN` — never `AUTO_MERGE_ELIGIBLE`.
2. **Zero self-gating on conditional merge approvals:** Never tell a writer lane to merge its own PR "once review passes." The coordinator must read the **exact-head independent review verdict** directly (matching the full 40-char SHA, including `p1-orch` / cloud swarm JSON receipts) before issuing any `gh pr merge --match-head-commit`.
3. **Two-class exact-head review required on `wa#12961` (`2dfc2c92`):** Enforced now before any merge or Prod deploy.
