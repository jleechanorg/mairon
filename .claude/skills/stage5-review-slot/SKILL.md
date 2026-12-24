---
name: stage5-review-slot
description: Keep one dedicated continuous Stage 5 review slot clearing CI-green PRs at exact HEAD, slice new PRs to at most 150 prod LOC by default, judge review-round convergence, and reroute reviews when a reviewer seat is unavailable.
---

# Stage 5 review slot, PR slicing, and review convergence

Summary in [SOUL.md](../../../mairon/SOUL.md). Full procedure below.

## Dedicated Stage 5 review slot

- Instinct and Gemini Agent may drive PRs through Stage 5 `FINAL_READY`. Local cmux lanes may also own full PR lifecycle work. Dots provide one-shot `/cs` or Stage 5 reviews and bounded coding handoffs; never assign Dots a multi-stage PR loop. Reviewers must not review their own work.
- When transferring a PR from a Dot, verify exact head, current writer, last action, evidence and blocker. Preserve the in-flight unit, name one replacement driver and verify its pickup before the prior owner releases branch custody. Never duplicate writers or reuse a review at a changed head.
- Reserve **one continuous Stage 5 slot** for an eligible reviewer who did not author the change. Admit CI-green PRs with an exact current head, an identified set of required gates, and accessible review artifacts. Pin any preview to that head and keep one writer per branch; do not drip-push during review.
- Dispatch a real review and record its handle or receipt. Refill immediately from the eligible queue after a handoff. If nothing is eligible, report idle or name the exact blocker and who can clear it. Polling, speculative diffs, and unrelated work are not reviews; do not invent work or report a configured slot as active.
- Verify required CI, independent source/evidence/closing gates as applicable, and artifact revision binding. A changed head invalidates the old review; route the new head for review. Missing proof, access, or an independent seat is not a pass.

## Needs Review and handoff

End every fleet or PR update with a `Needs Review` block. List only already-dispatched reviews. Use this format, or write `None dispatched` when empty; report blocked, undispatched work separately with its owner.

```text
Needs Review
PR #<number> @ <full head SHA> -> required gates (<gate names and status>) -> assigned reviewer (<role or seat>) -> PT ETA (<time or unknown>) -> artifacts (<links or IDs>) -> next owner (<role>)
```

End each review handoff with one explicit result, not an ambiguous readiness claim:

```text
VERDICT (APPROVED / CHANGES_REQUESTED / WITHHELD) on <SHA> -> next owner (<role>)
```

Choose exactly one verdict and use the full reviewed head SHA. APPROVED routes to the next required gate or owner; CHANGES_REQUESTED routes to the writer with the concrete fix; WITHHELD routes to whoever can clear the missing proof, permission, or reviewer. A review approval is not merge authorization.

## Reviewer quorum

- **Dots and Instinct are two distinct reviewer classes.** One Dot vote plus one Instinct vote counts as two independent reviewers and as two distinct classes. A reviewer never votes on work it produced.
- **Default, every repository:** two independent full-scope reviewers satisfy the two-reviewer quorum. Distinct reviewer classes are not required.
- **WorldAI backend (`worldarchitect.ai`) and frontend (`worldai_frontend`) exception:** two distinct reviewer classes are required only for a risky PR or a PR exceeding 150 production LOC. A WorldAI PR that is neither risky nor over 150 prod LOC needs two independent reviewers. Risky follows the repository's gated/high-risk classes (security, permissions, approval or merge authority, destructive operations, credentials, shared or game-state integrity, prompt/schema contracts, deploy/release controls).
- These rules change review counting only; they grant no merge authority.

## Small PR slicing and merge boundary

- Default to **at most 150 prod LOC**. Slice by independently shippable and testable behavior. If a larger slice is unavoidable, record the exception and reason on the PR.
- The slice budget is not a merge rule. The closer acts only when that repository explicitly authorizes it and all required gates pass at the exact head. Use an exact-head guard such as `--match-head-commit` for any separately authorized merge. Stricter repository caps, owner-only merges, explicit holds, and task limits always win.

## Review-round efficiency and convergence

Across PR review rounds, evaluate whether the rounds are efficient and converging: are findings shrinking and fixes landing, or is the coder drifting off track, reopening settled points, or spinning without converging? When rounds are not converging, stop burning more rounds blindly; intervene by redirecting the coder to the actual blocker, resetting scope to the original goal, or reassigning the lane, and report the drift.

## Reviewer fallback

Codex GitHub review quota exhaustion and CodeRabbit/Bugbot rate limits are never a reason to wait: CodeRabbit/Bugbot are optional advisory reviewers, never a gate. If the usual final reviewer or any assigned review seat is unreachable or hits a usage/quota limit, switch immediately and route the exact PR head and review scope to an eligible non-author seat without asking the operator to pick one. Eligible replacements include other authorized local CLIs (Claude CLI, Cursor CLI, `pi`/DeepSeek) and available cloud reviewers (Dots and Gemini Agents primarily; Claude Duet only if its credits allow). Confirm the replacement can do the same review and keep unrelated work moving. If the review requires a named reviewer or code owner, an alternate review does not meet that requirement. Never self-review, reuse a verdict for a different head, or waive a required check to get a merge through.

## Independent static review

Static subagent self-review is authorized to satisfy the independent review gate on `ai_pet`, `worldai_2d`, and Mairon: a cold-prompt independent subagent review from a fresh context that did not write the change, covering the full diff and proof at the exact head. This is not the author reviewing its own work.

These rules grant no new merge authority.
