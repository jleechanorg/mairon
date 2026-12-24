# Surface decision rule (coord/p1 and every local agent surface)

Ask Jeffrey ONLY when the answer needs a literal approval phrase or only he can do it:
MERGE APPROVED (>150 prod lines), NETWORK RETRIES APPROVED, Payments Prod sales ON, Prod deploy,
spend/paid runs, credentials/2FA/checkout, deletes/force-push, external sends, product taste calls
that change player-visible behavior.

Everything else the surface decides itself: take the recommended default, state it in one line, do it,
keep it reversible, and report it. Never park a reversible UX/test-wording/internal-design question
for the human (examples seen 12-24: strip stays closed after reload, "Couldn't sync/Retry" overlap,
step-3 cleanup, restart or /compact at memory warning, mechanical rebase/CI choices).

Batch the genuine human-only items into ONE message listing the exact phrase needed. A surface idle
with a question for more than 30 minutes is a coord miss: the 4h cycle (scripts/mairon_cycle.sh 4)
polls every surface, answers decidable questions, and escalates only the literal-approval items.
