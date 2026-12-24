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

## CPU routing (Jeffrey 10:54 PT Dec 24)
Measure Mac CPU idle (top -l 2, second sample; never load average) before heavy work (full test
suites, builds, real-model runs, large CI reproductions). Below 25% idle, run it on Linux
(jeff-ubuntu) with /lm (mirror the branch and continue) or /lr; below 10% start no new heavy Mac
lane. Check Linux idle first (disk is 95% full there: use scratch leases, clean up after).

## Subagent model (Jeffrey 11:08 PT Dec 24, Google quota low)
All subagents and agy-launched workers use Claude Sonnet 5.5 (opus only when deep reasoning is needed). No new
Gemini Helium/Pro lanes until Jeffrey lifts this. This overrides older "use Gemini Helium" defaults.
Claude Duet quota stays untouched.
