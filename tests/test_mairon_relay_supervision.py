import errno
import json
import os
import plistlib
import socket
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.mairon_chat import DotLane, Imessage, Store, create_handler, serve
from scripts.mairon_relay_supervision import (
    RelayAlreadyOwned, messages_readiness, own_relay, read_relay_private,
)

ROOT = Path(__file__).resolve().parents[1]
BEARER = "fixture-bearer-with-at-least-thirty-two-characters"
PEER = "+12025550103"


class RelaySupervisionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.state = Path(scratch.name)
        self.db = self.state / "chat.db"

    def test_one_owner_and_release_without_touching_ledger_or_decision_locks(self):
        ledger = self.state / "chat-ledger.json"
        ledger.write_bytes(b'{}\n')
        decision = self.state / "decision.lock"
        decision.write_bytes(b"keep")
        with own_relay(self.state):
            with self.assertRaises(RelayAlreadyOwned), own_relay(self.state):
                self.fail("duplicate owns state")
        lock_inode = (self.state / ".relay-owner.lock").stat().st_ino
        with own_relay(self.state):
            self.assertEqual((self.state / ".relay-owner.lock").stat().st_ino, lock_inode)
        self.assertEqual(ledger.read_bytes(), b'{}\n')
        self.assertEqual(decision.read_bytes(), b"keep")

    def test_contended_old_listener_does_not_start_watcher(self):
        (self.state / "bearer").write_text(BEARER)
        (self.state / "bearer").chmod(0o600)
        handler = Mock()
        with closing(socket.socket()) as incumbent:
            incumbent.bind(("127.0.0.1", 0))
            incumbent.listen()
            port = incumbent.getsockname()[1]
            with patch("scripts.mairon_chat.create_handler", return_value=handler):
                with self.assertRaises(OSError) as exc:
                    serve(self.state, port, "/unused", supervised=True)
            self.assertEqual(exc.exception.errno, errno.EADDRINUSE)
        handler.watch_replies.assert_not_called()
        with own_relay(self.state):
            pass

    def test_messages_permission_and_database_errors_are_distinct(self):
        self.assertEqual(messages_readiness(self.db, ""), "destination_not_configured")
        self.assertEqual(messages_readiness(self.db, PEER), "messages_store_missing")
        for code in (errno.EPERM, errno.EACCES):
            with patch("scripts.mairon_relay_supervision.os.open", side_effect=OSError(code, "fixture")):
                self.assertEqual(messages_readiness(self.db, PEER), "messages_access_denied")
        self.db.write_bytes(b"not a database")
        self.assertEqual(messages_readiness(self.db, PEER), "messages_unavailable")
        self.db.unlink()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE chat (chat_identifier, service_name, style)")
            db.execute("INSERT INTO chat VALUES (?, 'iMessage', 43)", (PEER,))
            db.commit()
            self.assertEqual(messages_readiness(self.db, PEER), "destination_unavailable")
            db.execute("INSERT INTO chat VALUES (?, 'iMessage', 45)", (PEER,))
            db.commit()
            self.assertEqual(messages_readiness(self.db, PEER), "ready")
            db.execute("INSERT INTO chat VALUES (?, 'iMessage', 45)", (PEER,))
            db.commit()
            self.assertEqual(messages_readiness(self.db, PEER), "destination_unavailable")

    def test_readiness_is_authenticated_and_cannot_read_or_write_ledger(self):
        probe = Mock(return_value="messages_access_denied")
        handler = create_handler(self.state, BEARER, PEER, readiness_probe=probe, supervised=True)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            url = f"http://127.0.0.1:{server.server_port}/v1/readiness"
            try:
                with patch.object(Store, "read", side_effect=AssertionError("readiness touched ledger")):
                    with self.assertRaises(urllib.error.HTTPError) as exc:
                        urllib.request.urlopen(url, timeout=2)
                    self.assertEqual(exc.exception.code, 401)
                    exc.exception.close()
                    probe.assert_not_called()
                    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + BEARER})
                    with self.assertRaises(urllib.error.HTTPError) as exc:
                        urllib.request.urlopen(req, timeout=2)
                    with exc.exception as response:
                        self.assertEqual(response.code, 503)
                        self.assertEqual(json.load(response), {"listener": "ready", "messages": "messages_access_denied"})
                    probe.return_value = "ready"
                    with urllib.request.urlopen(req, timeout=2) as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.load(response), {"listener": "ready", "messages": "ready"})
            finally:
                server.shutdown()
                worker.join(timeout=3)
        self.assertFalse((self.state / "chat-ledger.json").exists())

    def test_denied_watcher_cannot_reconcile_or_migrate_pending_rows(self):
        ledger = self.state / "chat-ledger.json"
        initial = b'{"f0a1640d-9c12-41ba-884c-2b3d591b0241":{"state":"pending"}}\n'
        ledger.write_bytes(initial)
        schedule = Mock()
        schedule.wait.side_effect = [True, False]
        with patch("scripts.mairon_chat.reconcile_replies") as replies, patch("scripts.mairon_chat.reconcile_failures") as failures:
            handler = create_handler(self.state, BEARER, PEER, supervised=True,
                                     readiness_probe=lambda: "messages_access_denied", schedule=schedule)
            handler.watch_replies()
        replies.assert_not_called()
        failures.assert_not_called()
        self.assertEqual(ledger.read_bytes(), initial)
        self.assertIn("instinct:f0a1640d-9c12-41ba-884c-2b3d591b0241", Store(self.state, migrate_on_read=False).read())
        self.assertEqual(ledger.read_bytes(), initial)

    def test_healthy_restart_settles_exact_peer_pending_attachment_and_preserves_media(self):
        ident = "f0a1640d-9c12-41ba-884c-2b3d591b0241"
        key = "instinct:" + ident
        pending = {"id": ident, "lane": "instinct", "text": "fixture prompt",
                   "state": "pending", "timeline": {"dispatch": 10}, "media": [],
                   "lane_config": {"kind": "imessage", "endpoint": None}}
        (self.state / "chat-ledger.json").write_text(json.dumps({key: pending}))
        attachment_root = self.state / "Attachments"
        attachment_root.mkdir()
        image = attachment_root / "fixture.png"
        image.write_bytes(b"synthetic png")
        calls = []

        def messages_command(*argv):
            calls.append(argv[0])
            self.assertEqual(argv[:3], ("history", "--chat-id", "7"))
            self.assertIn("--attachments", argv)
            rows = [{"sender": "+12025550104", "is_from_me": False,
                     "text": f"MAIRON {ident} | wrong peer"},
                    {"sender": PEER, "is_from_me": False, "text": f"MAIRON {ident} | exact peer",
                     "attachments": [{"id": "proof-photo", "path": str(image), "mime_type": "image/png"}]}]
            return "\n".join(map(json.dumps, rows))

        schedule = Mock()
        schedule.wait.side_effect = [True, False]
        schedule.next_delay.return_value = 5
        for mocker in (patch("scripts.mairon_chat.Imessage.chat_id", return_value="7"),
                       patch("scripts.mairon_chat.Imessage.command", side_effect=messages_command)):
            mocker.start()
            self.addCleanup(mocker.stop)
        # Use the production subprocess.run identity, not the fixture branch that
        # can mask a regression in indexed-only watcher behavior.
        handler = create_handler(self.state, BEARER, PEER, supervised=True,
                                 readiness_probe=lambda: "ready", database=self.db,
                                 attachment_root=attachment_root, schedule=schedule)
        handler.watch_replies()
        settled = Store(self.state).read()[key]
        self.assertEqual((settled["state"], settled.get("reply"), settled["timeline"]["dispatch"]),
                         ("replied", "exact peer", 10))
        self.assertEqual(settled["media"], [{"id": "proof-photo", "kind": "image", "label": None}])
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/v1/chat",
                    data=json.dumps({"op": "media", "lane": "instinct", "id": ident,
                                     "attachment": "proof-photo"}).encode(),
                    headers={"Authorization": "Bearer " + BEARER},
                )
                with urllib.request.urlopen(request, timeout=2) as response:
                    self.assertEqual((response.headers["Content-Type"], response.read()),
                                     ("image/png", b"synthetic png"))
            finally:
                server.shutdown()
                worker.join(timeout=3)
        self.assertEqual(calls, ["history", "history"])

    def test_attachment_edge_still_counts_toward_guid_ambiguity(self):
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE chat (chat_identifier);
                CREATE TABLE handle (id);
                CREATE TABLE chat_message_join (chat_id, message_id);
                CREATE TABLE message (text, attributedBody, handle_id, is_from_me, service,
                    thread_originator_guid, date_retracted, associated_message_type, date, cache_has_attachments);
            """)
            db.execute("INSERT INTO chat VALUES (?)", (PEER,))
            db.execute("INSERT INTO handle VALUES (?)", (PEER,))
            db.execute("INSERT INTO message VALUES ('plain', NULL, 1, 0, 'iMessage', 'dispatch', 0, 0, 1, 0)")
            db.execute("INSERT INTO chat_message_join VALUES (1, 1)")
            db.commit()
            imsg = Imessage(PEER)
            match = {"dispatch": "turn"}
            self.assertEqual(imsg.indexed_thread_replies(self.db, match, exclude_attachments=True),
                             {"turn": {"reply": "plain", "media": []}})
            db.execute("INSERT INTO message VALUES ('with file', NULL, 1, 0, 'iMessage', 'dispatch', 0, 0, 2, 1)")
            db.execute("INSERT INTO chat_message_join VALUES (1, 2)")
            db.commit()
            self.assertEqual(imsg.indexed_thread_replies(self.db, match, exclude_attachments=True), {})
            db.execute("DELETE FROM message WHERE rowid = 1")
            db.commit()
            self.assertEqual(imsg.indexed_thread_replies(self.db, match, exclude_attachments=True), {})

    def test_private_configuration_cannot_be_group_readable_or_symlinked(self):
        file = self.state / "bearer"
        file.write_text(BEARER + "\n")
        file.chmod(0o600)
        self.assertEqual(read_relay_private(file), BEARER)
        file.chmod(0o640)
        with self.assertRaises(PermissionError):
            read_relay_private(file)
        link = self.state / "peer"
        os.symlink(file, link)
        with self.assertRaises(OSError):
            read_relay_private(link)

    def test_signed_binary_dispatches_only_named_dot_lane_not_a_script_path(self):
        lane = {"account": "fixture", "id": "dot-fixture"}
        with patch("scripts.mairon_chat.sys.frozen", True, create=True), patch("scripts.mairon_chat.sys.executable", "/fixture/signed-helper"):
            command = DotLane(self.state, lane).command
        self.assertEqual(command, ["/fixture/signed-helper", "--dot-lane", "dot-fixture"])

    def test_launch_agent_is_gui_only_and_restarts_with_throttle(self):
        label = "local.mairon.prototype.instinct-relay"
        with (ROOT / f"mairon/relay/mac/{label}.plist").open("rb") as f:
            job = plistlib.load(f)
        self.assertEqual(job["Label"], label)
        self.assertEqual(job["LimitLoadToSessionType"], "Aqua")
        self.assertTrue(job["RunAtLoad"])
        self.assertTrue(job["KeepAlive"])
        self.assertGreaterEqual(job["ThrottleInterval"], 30)
        self.assertEqual(job["BundleProgram"], "Contents/Library/Helpers/Mairon Messages Relay.app/Contents/MacOS/Mairon Messages Relay")
        self.assertNotIn("ProgramArguments", job)
        self.assertNotIn("EnvironmentVariables", job)


if __name__ == "__main__":
    unittest.main()
