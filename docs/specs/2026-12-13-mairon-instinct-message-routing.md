# Mairon Instinct message routing

## Outcome

Make an Instinct draft read like a direct agent request. Preserve the operator's
request, give replies a correlation ID, and explain the public reply format without embedding private deployment policy.

## Non-goals

- Automatically send an iMessage or claim that end-to-end messaging has been
  proven.
- Change the selected recipient, inference provider, or Supervisor task flow.
- Start host diagnostics for ordinary conversation or silently reroute when a
  requested destination is unavailable.

## Acceptance

- A free-form draft includes a generated correlation ID and the complete
  operator message.
- A job-status draft uses that job's stable ID in both the request and reply
  marker.
- The first line is `MAIRON <id>` and the reply marker is
  `MAIRON <id> | <your reply>`.
- The header contains only the `MAIRON <id>` line and the single reply-format
  line. The reply instruction works on its own without a repository link.
  The header carries no deployment grants, host diagnostics, or coordination links.
- IDs containing a line break, control character, or `|` are rejected.
- Existing recipient validation and URL encoding remain covered by the Swift
  tests.

## User story

Before, the draft required Instinct-only inference, added a fixed network
diagnostic checklist to every request, and failed to let the operator's
request govern the task. After, I can write a task in Mairon, review a
conversational draft in Messages, and get a reply correlated to my request.

## Tenets

Follow the operator's explicit request, repository instructions and the
destination's available authorized route. Keep the original request intact and
make the handoff's limits visible. This change is scoped to the message draft;
the Supervisor remains a separate interface.

## Proof plan

- Run `swift test --package-path mairon -j 1` and verify correlation, recipient,
  URL encoding, request preservation, and ID validation.
- Compare the real simulator landing screen before and after the copy change.
- Do not send a message; simulator screenshots and local unit tests do not prove
  delivery or a reply.

## Mock or exemption

The UI proof uses the isolated simulator with a synthetic draft. No Instinct
service or external recipient is contacted. No mock is used for the Swift
URL-building unit tests.

## Risk and known limits

The general-message UUID is generated when the URL is built and is not stored
as durable conversation state. Job handoffs use their saved work ID. The
header is shared by the Swift draft builder and the Python relay. The parity
test checks both lines and the separator before the operator message.
The draft does not prove delivery, peer reachability, or a reply.
