# Merge resolution: feat/duet-task-discovery (PR #32) — 2026-12-30
Merged origin/main (6f4f9ecb7f6c044d2f30e4a7ae4fcce8fe17f513) into feature head 0f7e9ca832219160447b060d3b8cb2633fb21f0b. The feature and main trees overlapped on five files; the merge is assembled from the exact GitHub objects without rewriting branch history.

## `AGENTS.md`
- **Combined** — retain main scripts/tests budget increases and completion-check note, and retain the Duet discovery explanation. Existing measured feature extension LOC 12,638 plus main's 16 non-generated line additions = 12,654; no per-file cap change.
## `scripts/check_loc_guardrails.py`
- **Combined** — retain main scripts/tests budgets and match the combined extension budget in AGENTS.md.
## `extensions/README.md`
- **Kept both** — retain the v1.2.0 discovery release row and main's updated shared nudge documentation.
## `extensions/duet-auto-approve/README.md`
- **Kept both** — discovery documentation and packaging version preserved; retain main's updated standing-authority nudge description.
## `extensions/duet-auto-approve/popup.html`
- **Kept both** — retain the task-discovery fieldset and main's updated nudge explanation.

## Tests
- Before: historical hosted standalone checks https://github.com/jleechanorg/mairon/actions/runs/52694080931 passed on 0f7e9ca832219160447b060d3b8cb2633fb21f0b; unable to rerun locally because the cloud workspace is read-only.
- After: independent exact GitHub blob line-count check of all 70 pre-merge non-generated extension files measured 12,638; main diff adds 16, yielding 12,654. Targeted source/tree comparison verifies all unaffected paths from main/feature and both sides on five overlapping text paths. Full standalone checks deferred to exact merge-head CI; local clone/checker blocked by read-only filesystem.
