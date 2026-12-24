# Model & Fleet Strategy Learnings (2026-12-23)

Empirical findings from a full 10-hour autonomous P0/P1 session across `worldarchitect.ai`, `worldai_frontend`, `mairon`, `play-along`, `ai_pet`, and `worldai_2d`.

## What Proved Best

1. **Unlimited cloud pool (`jlc-wa` write + `jlc-mini` / `G1`–`G2` RO) for bulk PRs, reviews, and bug hunts.**
   - Highest throughput and zero marginal quota burn: shipped `play-along` (5+ consecutive green commits), `mairon` (`0e05650a`), `18/18` `bd-3or9` WA drafts approved, and caught real `main` defects (`40/246` CI miss, `UnicodeDecodeError`, `GOD_MODE_SET`, `worldai_2d` P1).
2. **Claude Duet (`$500`/wk free credit, `$480` cap) for deep-sweep audits and full-matrix verification.**
   - Caught the 3 highest-severity secret-in-logs bugs (`oobCode`, malformed login tokens, OpenRouter custom token) and ran `39,940+` pytest verification passes.
   - **Operating rule:** poll every 30 min via Aside (`u0`) so `Needs input` prompts never sit idle.
3. **Local Claude Opus (`cmux`) for hard RCA, live visual/device debugging, and tight iteration loops.**
   - Best for iOS device smokes, video/sprite critique, and complex multi-file fixes.
4. **Gemini Helium for fast coordination (`coord`), telemetry triage, and cold-prompt Vote #2.**
   - Keeps coordination responsive and merges `<=150` prod LOC PRs quickly once CI turns green.

## What Wasted Time (Avoid Repeating)

1. **Bundling unrelated refactors onto a `main` CI breaker.** `wa#12987` bundled `ci_test_impact_analysis.py` with a 1-line `arc_schedule` test fix, causing `2/2` withheld votes and stalling 18 approved drafts. Always split `main` breakers into 1-line PRs.
2. **Letting discovery outrun landing (`20:1` open-to-merge ratio).** Freeze new bug-hunt draft creation whenever `>10` approved drafts sit unmerged.
3. **Refusing relayed owner approvals across tabs.** Cost `30m–2h` per silent pause on `world`, `fe-1242-1243`, and `p1-orch`. Per `mairon/SOUL.md:100`, relay the owner's literal approval directly via `cmux send` + `Enter` and verify pickup.
4. **Running giant single-job test suites past timeout.** `Directory tests (core-tests)` repeatedly hit its 25-min cap (`wa#12962`, `wa#12987`, `wa#13003`). Shard deterministically rather than blind-rerunning.
5. **Requiring human attention on 1-tick transient blips.** Use 3-miss hysteresis for `G1`–`G3` and volume-based alert thresholds (`net_offline>=10/hr` instead of paging on lone offline phones).
