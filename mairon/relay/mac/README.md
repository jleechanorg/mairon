# Mairon Messages Relay on macOS

The desktop client and the iPhone still use the same scoped chat relay. This
package places the canonical `scripts/mairon_chat.py` implementation inside the
signed Mairon Mac app. It does not change pairing or the private Serve origin.

## Build a signed candidate, without installing it

Use a native Release build of `mairon/Mairon.xcodeproj` for macOS, not
`mairon/desktop/mac` (the older desktop wrapper). The build host needs a
Python 3 environment with PyInstaller 6.16.0 and a real Apple signing identity
from the Mairon signing team. The package script refuses ad hoc signing and
checks the TeamIdentifier on the finished outer app and the nested helper.
Run from a checked-out revision, with private output storage:

```sh
MAIRON_RELAY_BUILD_PYTHON=/path/to/build-venv/bin/python \
  bash mairon/relay/mac/package.sh /path/to/unsigned/Mairon.app \
  /path/to/output/Mairon.app "$signing_identity" "$signing_team"
```

Verify the outer app and the nested helper with `codesign --verify --deep
--strict`. Record the source SHA, helper SHA, TeamIdentifier and designated
requirement (`codesign -d -r-`). The agent plist, `local.mairon.prototype.instinct-relay`,
uses an app-relative, sealed helper. The frozen interpreter runs **in** the helper;
it does not launch an external Python interpreter or extract a temporary payload
on startup. The existing `imsg` at the fixed Homebrew binary path for the host
architecture remains an operational dependency for message delivery. This
package neither installs nor replaces it. Do not substitute an executable from
`PATH`, the state directory or a temporary folder.

## Cutover and owner-only consent

These are release instructions, not steps performed by the PR or its tests.
Do not cut over until the signed artifact passes review and an owner-approved,
reversible migration is planned. The Mac outage report found drift between the
installed relay and repo main. That copy's provenance is unknown; compare its
wire behavior, state and guard semantics with the candidate offline before
switching. A read-only preflight should check the private state path and its
permissions, the existing loopback port/Serve mapping, and signing requirements.
Never copy the live ledger into CI or attach it to a PR.

1. At a separately approved cutover, stop the old listener and watcher before
   starting the new one. Preserve `~/.local/share/mairon/chat` and all its
   request IDs, pending and sent rows, timestamps, pairing values and decision
   locks. Do not replay the earlier one-time ledger repair. Do not change
   credentials, Serve, or the app's iPhone pairing for this migration. Existing Dot lanes still use the configured, installed Dot CLI;
   the frozen app dispatches only a named lane in the local registry and does
   not use the CLI to start and supervise the relay. If the
   existing listener still owns TCP 18796 the new watcher will not start.
2. With the final signed bundle in its permanent location, the owner opens
   **Instinct Relay > Enable at Login…** in Mairon's Mac menu bar. If the app
   reports approval required: **System Settings > General > Login Items &
   Extensions**, allow Mairon under background activity. Registration is
   opt-in, per GUI user. No root daemon, Terminal pane or UI automation is needed.
3. Registration does not grant Full Disk Access. The intended TCC read subject
   is **Mairon Messages Relay.app**, bundle ID
   `local.mairon.prototype.instinct-relay`, signed by the Mairon team. After
   validating the signed candidate, the owner opens **System Settings > Privacy
   & Security > Full Disk Access**, clicks **+**, selects the nested app at
   `Mairon.app/Contents/Library/Helpers/Mairon Messages Relay.app` (use Go to
   Folder in the chooser if needed), authenticates if macOS asks and enables
   it. Do not grant Terminal or Homebrew Python access on the new relay's behalf.
   Verify the actual responsible identity in `com.apple.TCC` logs from the
   installed, launchd-started candidate before treating this subject as proven.
   If macOS attributes it elsewhere, stop the cutover instead of granting a
   broader subject. Sending through `imsg` can separately require macOS
   Automation consent for Messages; a healthy read check does not prove send.

The singleton lock is a new owner-only inode separate from existing ledger and
decision locks. The TCP listener is loopback-only. The Aqua LaunchAgent runs at
GUI login and launchd enforces a 30-second minimum respawn interval after crashes.
A Messages permission denial leaves the listener up and pauses the watcher. The
watcher does not send, replay or reset a ledger. With a healthy read probe,
it checks bounded history for the exact configured peer and pending turn ID
(including attachments), then uses the existing indexed and authoritative
outgoing-error paths. Legacy row keys are projected in memory
without a startup rewrite; normal admitted relay writes still use the existing
atomic commit path.

## Readiness and acceptance

Use the existing authorized bearer from its private file to call
`GET /v1/readiness` on the loopback listener or its configured private HTTPS
route. Do not place the bearer on the command line. The handler does not read or
reconcile the relay ledger and exposes no peer, records or paths.

- No connection: listener not ready. After an approved positive test of cold GUI
  login and process restart, verify exactly one listening PID and watcher.
- `200 {"listener":"ready","messages":"ready"}`: the signed reader can open
  the Messages store read-only and find the configured one-to-one destination.
- `503` with `listener: ready`: `messages_access_denied`,
  `messages_store_missing`, `messages_unavailable`,
  `destination_not_configured`, or `destination_unavailable`. Permission denial
  is based on the protected store/WAL/SHM open returning EPERM or EACCES, not a
  generic SQLite error. A matching TCC log proves privacy policy attribution.
- `401`: the bearer was not accepted. Not a Messages or listener failure.

Verify the same authenticated result on loopback and private HTTPS. In a
separately authorized disposable environment, check denied and granted reads,
cold login and reboot, respawn delay, duplicate start and unchanged ledger
before a real history test. No test sends are needed for those checks. Rollback
is also owner-approved: disable the agent using Login Items first, verify it
no longer owns the port, then restore the prior, independently qualified
listener on the preserved state. Never run both watchers at once.
