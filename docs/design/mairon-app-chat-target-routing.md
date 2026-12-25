# Mairon app chat: choose the recipient, not the terminal

**Design only.** Keep existing Instinct chat and the read-only cmux activity feed. No change to #1337, signed-device proof gates, runtime permissions, or deployment. A future selected-surface chat is a separate owner decision, not part of this proposal's implementation.

## What exists

Source anchors (Mairon `fdddc9529771ae535f27f1f458f3080864f20592`; PlayAlong `5dbecae6b1d7ca790fe0ad822b7b6baa9fb0c02f`):

- Mairon iOS already opens Chat and uses a recipient header and lane picker (`mairon/Sources/Mairon/MaironApp.swift:136–137,208–211`; `LaneThreads.swift:813,1442–1472`). Lane switching stores the prior draft (`LaneThreads.swift:2223–2232`); verified scope controls the composer (:641–642,1946). Retain native SwiftUI.
- Mac already has lane-specific turns, drafts, quotes and uploads in the React Native Web view (`mairon/desktop/src/Chat.tsx:337,406–410,506–508,1681–1689`); saved Instinct app history is a separate view (`AppConversation.tsx:43,147–158`). Retain the existing delivery/history contract.
- PlayAlong's `app/App.tsx:74–107,165–183,330,390–438` uses assistant-ui's thread/composer primitives, gates its mounted runtime on verified scope, and gives the caregiver a clear Stop/Send interaction. It pins `@assistant-ui/react-native` 0.1.53 (`app/package.json:15`). Borrow its simple presentation and scope isolation, not its transport, Stop semantics, or provider calls.
- Mairon's `mairon/stories/MAI-004.md:19–25` allows only cmux workspace activity metadata; direct chat is explicitly excluded. Treat `docs/superpowers/specs/2026-12-22-mairon-conversation-ux-design.md:29–50` as the earlier proposal, not an active send grant.

## One simple UI

Keep Chat first. The header shows **Instinct** or an explicitly selected recipient with a source badge; tap the header for a short chooser. Instinct remains the fresh-launch default. Keep cmux observations in Queue by default: a row can show approved workspace identity and activity state, never terminal text. A distinctly labeled observation-only destination opens an activity view, not a writable chat: show “Read-only workspace activity” and no composer. Do not offer a generic shell, terminal command field, or automatically select the active window.

If the owner separately approves a future chat capability, distinguish **Instinct · paired chat** from **Selected workspace · approved chat** in both chooser and persistent composer boundary. Show host/workspace/surface labels and verified provenance, not an ambiguous display name. Only display the capability if the selected destination is authenticated and expressly authorized for that operation. Permission missing, revoked, expired, disconnected, duplicate or ambiguous: show the reason, preserve the previous draft, disable sending. Never substitute Instinct, another workspace or another surface. Unverified caches are labeled stale and cannot authorize sending. Switching destinations changes the view only; drafts, replies, receipts and history stay with their original scope. Existing user-initiated Instinct chat stays unchanged.

## Choose the small route

| Option | Tradeoff |
| --- | --- |
| Reuse native recipient header + existing desktop chooser; observe-only cmux in Queue (recommended now) | No transport migration or new trust boundary; straightforward UI parity. Does not give cmux direct chat. |
| Rewrite both apps around assistant-ui | Shared feeling, but introduces runtime, scroll, accessibility, history and ownership risks before any user benefit is proven. |
| Automatically route to an active terminal | Ambiguous and unsafe; reject. |

Do the first option. No new dependency. If future direct chat is desired, obtain explicit MAI-004 policy amendment and owner-authorized, narrowly scoped authenticated recipient capability before any implementation. Keep permission evaluation and actual operation outside presentation code; a label, selected tab or observation authorization is not permission. Fail closed when destination identity or authority cannot be established. No terminal dispatch mechanism is proposed here.

## Acceptance before any implementation claim

Use isolated fixtures first; no live terminal, provider or production calls.

1. New launch defaults to Instinct on iOS and Mac; picker labels existing recipients consistently. Existing Instinct history, draft and delivery receipt remain unchanged.
2. Observation-only cmux row is clearly read-only: no composer, send affordance, terminal text, or operation initiated. Offline/stale data is labeled.
3. Two identical display labels, unavailable destination, permission loss, or selection switch do not expose another draft/history or cause any operation/fallback. Existing pending messages retain original target and status; unknown delivery is not a success or automatic resend.
4. Any separately approved candidate needs independent negative controls showing ambiguous/stale/wrong-scope/denied cases cannot act; mounted signed native and actual Mac WKWebView proof are separate gates, as are owner authorization and implementation review. No #1337 change.

**Next step:** Review this design and decide whether the observation-only UX is sufficient. If direct chat is requested later, keep it disabled until policy and proof gates are independently accepted. No device, transport, or deployment proof claimed by this document.
