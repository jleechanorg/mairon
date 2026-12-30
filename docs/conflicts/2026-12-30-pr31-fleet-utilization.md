# Merge resolution: feat/fleet-utilization-1229 (PR #31) — 2026-12-30

Merged main 6f4f9ecb7f6c044d2f30e4a7ae4fcce8fe17f513 into 28633798b2c181f53255e47f7750939985016cb3.

## `AGENTS.md`
- Hunk group 1 (area budgets): **Combined** — sum independent deltas (scripts +794/+70, tests +674/+51, extensions +51/+16); retain all per-file limits.
- Hunk group 2 (budget history): **Kept both** — both rationales and combined totals documented.
- Hunk group 3 (surface naming): **Restored main** — exact December 29 “Surface naming” instruction at `6f4f9ecb` reinstated after independent review identified its omission; all other main/feature lines are retained except the combined budget rows and history above.

## `scripts/check_loc_guardrails.py`
- Hunk group 1 (BUDGETS): **Combined** — same combined totals as AGENTS.md, no per-file relaxation.

## `scripts/mairon_cloud_sat.py`
- Hunk group 1 (seat observation and state): **Kept both** — pending/uncertain classification and utilization masking remain; fresh observed/progressing fields retained for fleet disposition.

## `scripts/mairon_cloud_sat_routine.py`
- Hunk group 1 (imports and receipt comparison): **Kept both** — imports, shared assignment snapshot and review lookup preserved.
- Hunk group 2 (idle handoff): **Combined** — retain root-aware deadline parsing and journal lock ownership; use root for lease refresh check.
- Hunk group 3 (main): **Combined** — review receipt lookup before fleet assessment, then add review results/refresh alerts to common handoff before publishing; retain fleet-anchor pause and reconcile semantics.
- Hunk group 4 (notification): **Kept both** — preserve sender/feed/review reminders and reserved-seat verification.

## Tests
- Before: prior exact-head hosted checks and local runs are documented in the PR; not independently rerun here.
- After: checked all four overlapping paths, all main-only blob identities and paired budget values in the GitHub tree. Local executor is read-only; no full checkout or local test rerun. Exact-head CI required.
