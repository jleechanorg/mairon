"""Offline stdlib unit tests for mairon/desktop/tests/run_app_history_edges.py."""

import importlib.util
import io
import json
import sys
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "mairon" / "desktop" / "tests" / "run_app_history_edges.py"


class _FakeStore:
    records = {}

    def __init__(self, state):
        self.state = state

    def write(self, ledger):
        _FakeStore.records[self.state] = ledger


class _FakeMessages:
    def __init__(self):
        self.sent = []


class _FakeLocalServer:
    @staticmethod
    def create_handler(dist, token, url, secret, chat_port=None):
        return ("local_handler", dist, token, url, secret, chat_port)


def _load_module():
    stub = types.ModuleType("browser_app_history")
    stub.ROOT = ROOT
    stub.PEER = "peer@example.invalid"
    stub.TOKEN = "tok-test-0154"
    stub.FakeMessages = _FakeMessages
    stub.Store = _FakeStore
    stub.create_handler = lambda state, token, peer, runner: ("relay_handler", state, token, peer, runner)
    stub.local_server = _FakeLocalServer
    stub.server = lambda stack, handler: 43210 if handler[0] == "relay_handler" else 43211

    spec = importlib.util.spec_from_file_location("run_app_history_edges_under_test", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"browser_app_history": stub}):
        spec.loader.exec_module(mod)
    return mod


class _FakeHTTPResponse:
    def __init__(self, payload):
        self._buf = io.BytesIO(json.dumps(payload).encode())

    def read(self, *args, **kwargs):
        return self._buf.read(*args, **kwargs)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestRunAppHistoryEdges(unittest.TestCase):
    def setUp(self):
        _FakeStore.records.clear()
        self.mod = _load_module()

    def test_seed_posts_lanes_request_and_writes_80_entries(self):
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["data"] = req.data
            captured["auth"] = req.get_header("Authorization")
            captured["ctype"] = req.get_header("Content-type")
            captured["timeout"] = timeout
            return _FakeHTTPResponse({
                "lanes": [
                    {"id": "other", "revision": "rev-0"},
                    {"id": "instinct", "revision": "rev-42"},
                ]
            })

        with mock.patch.object(self.mod.urllib.request, "urlopen", side_effect=fake_urlopen):
            retired = self.mod.seed(19876, Path("/tmp/fake-state"))

        self.assertEqual(captured["url"], "http://127.0.0.1:19876/v1/chat")
        self.assertEqual(captured["data"], b'{"op":"lanes"}')
        self.assertEqual(captured["auth"], "Bearer tok-test-0154")
        self.assertEqual(captured["ctype"], "application/json")
        self.assertEqual(captured["timeout"], 8)

        expected_retired = str(uuid.UUID(int=80))
        self.assertEqual(retired, expected_retired)

        ledger = _FakeStore.records[Path("/tmp/fake-state")]
        self.assertEqual(len(ledger), 80)

        first = ledger["instinct:" + str(uuid.UUID(int=1))]
        self.assertEqual(first["lane"], "instinct")
        self.assertTrue(first["app_history"])
        self.assertEqual(first["reply_revision"], "rev-42")
        self.assertEqual(first["timeline"], {"accepted": 1})
        self.assertEqual(first["state"], "pending")
        self.assertTrue(first["text"].startswith("Synthetic page row 1 "))
        self.assertTrue(first["text"].endswith('\\"'))
        self.assertIn("🦋" * 10900, first["text"])

        last = ledger["instinct:" + expected_retired]
        self.assertEqual(last["timeline"], {"accepted": 80})
        self.assertTrue(last["text"].startswith("Must not appear after cancellation "))

    def test_scenario_swift_mode(self):
        with mock.patch.object(self.mod, "seed", return_value="u80") as seed_mock, \
             mock.patch.object(self.mod.subprocess, "run") as run_mock:
            self.mod.scenario("swift", Path("/tmp/dist"))

        seed_mock.assert_called_once()
        self.assertEqual(seed_mock.call_args.args[0], 43210)
        run_mock.assert_called_once()
        cmd = run_mock.call_args.args[0]
        self.assertEqual(
            cmd,
            ["swift", "test", "--filter", "testSyntheticLoopbackLargeSavedHistoryAndFinalRemoval"],
        )
        self.assertEqual(run_mock.call_args.kwargs["cwd"], ROOT / "mairon")
        self.assertEqual(run_mock.call_args.kwargs["env"]["MAIRON_APP_HISTORY_FIXTURE_PORT"], "43210")
        self.assertTrue(run_mock.call_args.kwargs["check"])

    def test_scenario_mac_pairing_mode(self):
        with mock.patch.object(self.mod.subprocess, "run") as run_mock:
            self.mod.scenario("pairing", Path("/tmp/dist"))

        run_mock.assert_called_once()
        cmd = run_mock.call_args.args[0]
        self.assertEqual(cmd, [sys.executable, "-u", str(self.mod.CASE), "43211", "pairing"])
        self.assertEqual(run_mock.call_args.kwargs["timeout"], 100)
        self.assertTrue(run_mock.call_args.kwargs["check"])

    def test_scenario_mac_assembly_includes_retired_and_evidence(self):
        ev = Path("/tmp/ev.png")
        with mock.patch.object(self.mod, "seed", return_value="retired-80") as seed_mock, \
             mock.patch.object(self.mod.subprocess, "run") as run_mock:
            self.mod.scenario("assembly", Path("/tmp/dist"), evidence=ev)

        seed_mock.assert_called_once()
        cmd = run_mock.call_args.args[0]
        self.assertEqual(
            cmd,
            [sys.executable, "-u", str(self.mod.CASE), "43211", "assembly", "--retired", "retired-80", "--evidence", str(ev)],
        )

    def test_scenario_receipt_requires_single_sent_message(self):
        class _OneSentMessages:
            def __init__(self):
                self.sent = ["msg-1"]

        with mock.patch.object(self.mod, "FakeMessages", _OneSentMessages), \
             mock.patch.object(self.mod.subprocess, "run"):
            self.mod.scenario("receipt", Path("/tmp/dist"))

        with mock.patch.object(self.mod.subprocess, "run"):
            with self.assertRaises(AssertionError):
                self.mod.scenario("receipt", Path("/tmp/dist"))

    def test_scenario_linux_ssh_starts_and_terminates_tunnel(self):
        proc = mock.MagicMock()
        proc.poll.return_value = None
        case_bytes = b"print('ok')\n"

        with mock.patch.object(self.mod.subprocess, "Popen", return_value=proc) as popen_mock, \
             mock.patch.object(self.mod.subprocess, "run") as run_mock, \
             mock.patch.object(Path, "read_bytes", return_value=case_bytes):
            self.mod.scenario("pairing", Path("/tmp/dist"), host="spark@obs", evidence=Path("/tmp/ignored.png"))

        popen_cmd = popen_mock.call_args.args[0]
        self.assertEqual(
            popen_cmd,
            [*self.mod.SSH, "-N", "-o", "ExitOnForwardFailure=yes", "-R", "127.0.0.1:43211:127.0.0.1:43211", "spark@obs"],
        )
        run_cmd = run_mock.call_args.args[0]
        self.assertEqual(run_cmd, [*self.mod.SSH, "spark@obs", "python3", "-u", "-", "43211", "pairing"])
        self.assertEqual(run_mock.call_args.kwargs["input"], case_bytes)
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once_with(timeout=8)

    def test_scenario_linux_ssh_skips_terminate_if_already_exited(self):
        proc = mock.MagicMock()
        proc.poll.return_value = 0

        with mock.patch.object(self.mod.subprocess, "Popen", return_value=proc), \
             mock.patch.object(self.mod.subprocess, "run"), \
             mock.patch.object(Path, "read_bytes", return_value=b""):
            self.mod.scenario("pairing", Path("/tmp/dist"), host="spark@obs")

        proc.terminate.assert_not_called()
        proc.wait.assert_called_once_with(timeout=8)

    def test_main_linux_without_ssh_observer_errors(self):
        with mock.patch.object(sys, "argv", ["run_app_history_edges.py", "--dist", "/tmp/d", "--mode", "pairing", "--host", "linux"]), \
             mock.patch.object(sys, "stderr", io.StringIO()) as stderr:
            with self.assertRaises(SystemExit) as ctx:
                self.mod.main()
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("Missing explicit authorized host", stderr.getvalue())

    def test_main_dispatches_mac_and_linux_arguments(self):
        with mock.patch.object(self.mod, "scenario") as scenario_mock, \
             mock.patch.object(sys, "argv", ["run_app_history_edges.py", "--dist", "/tmp/d", "--mode", "pairing"]):
            self.mod.main()
        scenario_mock.assert_called_once_with("pairing", Path("/tmp/d"), None, None)

        with mock.patch.object(self.mod, "scenario") as scenario_mock, \
             mock.patch.object(
                 sys,
                 "argv",
                 [
                     "run_app_history_edges.py",
                     "--dist", "/tmp/d",
                     "--mode", "assembly",
                     "--host", "linux",
                     "--ssh-observer", "u@h",
                     "--evidence", "/tmp/e",
                 ],
             ):
            self.mod.main()
        scenario_mock.assert_called_once_with("assembly", Path("/tmp/d"), "u@h", Path("/tmp/e"))


if __name__ == "__main__":
    unittest.main()
