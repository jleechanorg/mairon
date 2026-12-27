"""Offline unit tests for mairon/desktop/tests/run_app_history_edges.py."""
import importlib.util
import io
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import MagicMock, patch
import uuid

MODULE_PATH = (
    Path(__file__).resolve().parent.parent
    / "mairon"
    / "desktop"
    / "tests"
    / "run_app_history_edges.py"
)


class _FakeStore:
    last_written = None
    last_state = None

    def __init__(self, state):
        self.state = state
        _FakeStore.last_state = state

    def write(self, ledger):
        _FakeStore.last_written = ledger


class _FakeMessages:
    def __init__(self, sent=None):
        self.sent = [] if sent is None else list(sent)


def _load_module():
    _FakeStore.last_written = None
    _FakeStore.last_state = None

    fake_bah = types.ModuleType("browser_app_history")
    fake_bah.ROOT = Path("/fake/repo")
    fake_bah.PEER = "+15550001111"
    fake_bah.TOKEN = "tok-synthetic"
    fake_bah.FakeMessages = _FakeMessages
    fake_bah.Store = _FakeStore
    fake_bah.create_handler = MagicMock(return_value="relay-handler")
    fake_bah.local_server = types.SimpleNamespace(
        create_handler=MagicMock(return_value="proxy-handler")
    )
    fake_bah.server = MagicMock(side_effect=[41001, 41002])

    spec = importlib.util.spec_from_file_location("run_app_history_edges_test_mod", MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"browser_app_history": fake_bah}):
        spec.loader.exec_module(mod)
    return mod, fake_bah


class _FakeHTTPResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestRunAppHistoryEdges(unittest.TestCase):
    def test_seed_writes_80_entries_and_returns_retired_uuid(self):
        mod, fake_bah = _load_module()
        payload = json.dumps({"lanes": [{"id": "other", "revision": 2}, {"id": "instinct", "revision": 7}]}).encode()
        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            captured["data"] = req.data
            captured["headers"] = dict(req.header_items())
            captured["timeout"] = timeout
            return _FakeHTTPResponse(payload)

        with patch.object(mod.urllib.request, "urlopen", side_effect=fake_urlopen):
            retired = mod.seed(51234, Path("/tmp/state"))

        self.assertEqual(retired, str(uuid.UUID(int=80)))
        self.assertEqual(captured["url"], "http://127.0.0.1:51234/v1/chat")
        self.assertEqual(captured["data"], b'{"op":"lanes"}')
        self.assertEqual(captured["timeout"], 8)
        self.assertEqual(captured["headers"]["Authorization"], f"Bearer {fake_bah.TOKEN}")
        self.assertEqual(captured["headers"]["Content-type"], "application/json")

        ledger = _FakeStore.last_written
        self.assertEqual(_FakeStore.last_state, Path("/tmp/state"))
        self.assertEqual(len(ledger), 80)

        first = ledger["instinct:" + str(uuid.UUID(int=1))]
        self.assertTrue(first["app_history"])
        self.assertEqual(first["reply_revision"], 7)
        self.assertEqual(first["timeline"], {"accepted": 1})
        self.assertEqual(first["state"], "pending")
        self.assertTrue(first["text"].startswith("Synthetic page row 1 "))
        self.assertTrue(first["text"].endswith('\\"'))

        last = ledger["instinct:" + retired]
        self.assertEqual(last["timeline"], {"accepted": 80})
        self.assertTrue(last["text"].startswith("Must not appear after cancellation "))
        self.assertTrue(last["text"].endswith('\\"'))

    def test_scenario_swift_mode_runs_swift_test_with_fixture_port(self):
        mod, fake_bah = _load_module()
        with patch.object(mod, "seed", return_value="retired-80") as mock_seed, \
             patch.object(mod.subprocess, "run") as mock_run:
            mod.scenario("swift", Path("/dist"))

        mock_seed.assert_called_once()
        mock_run.assert_called_once()
        args, kwargs = mock_run.call_args
        self.assertEqual(
            args[0],
            ["swift", "test", "--filter", "testSyntheticLoopbackLargeSavedHistoryAndFinalRemoval"],
        )
        self.assertEqual(kwargs["cwd"], fake_bah.ROOT / "mairon")
        self.assertEqual(kwargs["env"]["MAIRON_APP_HISTORY_FIXTURE_PORT"], "41001")
        self.assertEqual(kwargs["timeout"], 150)
        self.assertTrue(kwargs["check"])

    def test_scenario_swift_mode_rejects_sent_messages(self):
        mod, fake_bah = _load_module()
        fake_bah.FakeMessages = lambda: _FakeMessages(sent=["unexpected"])
        mod.FakeMessages = fake_bah.FakeMessages
        with patch.object(mod, "seed", return_value="retired-80"), \
             patch.object(mod.subprocess, "run"):
            with self.assertRaises(AssertionError):
                mod.scenario("swift", Path("/dist"))

    def test_scenario_pairing_local_skips_seed_and_requires_zero_sent(self):
        mod, _ = _load_module()
        with patch.object(mod, "seed") as mock_seed, \
             patch.object(mod.subprocess, "run") as mock_run:
            mod.scenario("pairing", Path("/dist"), host=None, evidence=Path("/ev"))

        mock_seed.assert_not_called()
        args, kwargs = mock_run.call_args
        self.assertEqual(
            args[0],
            [sys.executable, "-u", str(mod.CASE), "41002", "pairing", "--evidence", "/ev"],
        )
        self.assertEqual(kwargs["timeout"], 100)
        self.assertTrue(kwargs["check"])

    def test_scenario_assembly_local_passes_retired_id(self):
        mod, _ = _load_module()
        with patch.object(mod, "seed", return_value="uuid-80") as mock_seed, \
             patch.object(mod.subprocess, "run") as mock_run:
            mod.scenario("assembly", Path("/dist"))

        mock_seed.assert_called_once()
        args, _ = mock_run.call_args
        self.assertEqual(
            args[0],
            [sys.executable, "-u", str(mod.CASE), "41002", "assembly", "--retired", "uuid-80"],
        )

    def test_scenario_receipt_requires_exactly_one_sent_message(self):
        mod, _ = _load_module()
        with patch.object(mod.subprocess, "run"):
            with self.assertRaises(AssertionError):
                mod.scenario("receipt", Path("/dist"))

        mod2, _ = _load_module()
        mod2.FakeMessages = lambda: _FakeMessages(sent=["one-dispatch"])
        with patch.object(mod2.subprocess, "run"):
            mod2.scenario("receipt", Path("/dist"))

    def test_scenario_remote_host_opens_and_terminates_ssh_tunnel(self):
        mod, _ = _load_module()
        tunnel = MagicMock()
        tunnel.poll.return_value = None
        with patch.object(mod.subprocess, "Popen", return_value=tunnel) as mock_popen, \
             patch.object(mod.subprocess, "run") as mock_run, \
             patch.object(Path, "read_bytes", return_value=b"print('ok')"):
            mod.scenario("pairing", Path("/dist"), host="linux-obs", evidence=Path("/ignored"))

        popen_args, popen_kwargs = mock_popen.call_args
        self.assertEqual(
            popen_args[0],
            [
                *mod.SSH,
                "-N",
                "-o",
                "ExitOnForwardFailure=yes",
                "-R",
                "127.0.0.1:41002:127.0.0.1:41002",
                "linux-obs",
            ],
        )
        self.assertIs(popen_kwargs["stdin"], mod.subprocess.DEVNULL)

        run_args, run_kwargs = mock_run.call_args
        self.assertEqual(
            run_args[0],
            [*mod.SSH, "linux-obs", "python3", "-u", "-", "41002", "pairing"],
        )
        self.assertEqual(run_kwargs["input"], b"print('ok')")
        self.assertEqual(run_kwargs["timeout"], 100)
        self.assertTrue(run_kwargs["check"])
        tunnel.terminate.assert_called_once()
        tunnel.wait.assert_called_once_with(timeout=8)

    def test_scenario_remote_host_skips_terminate_if_tunnel_exited(self):
        mod, _ = _load_module()
        tunnel = MagicMock()
        tunnel.poll.return_value = 0
        with patch.object(mod.subprocess, "Popen", return_value=tunnel), \
             patch.object(mod.subprocess, "run"), \
             patch.object(Path, "read_bytes", return_value=b""):
            mod.scenario("pairing", Path("/dist"), host="linux-obs")

        tunnel.terminate.assert_not_called()
        tunnel.wait.assert_called_once_with(timeout=8)

    def test_main_requires_ssh_observer_for_linux(self):
        mod, _ = _load_module()
        with patch.object(sys, "argv", ["run_app_history_edges.py", "--dist", "/d", "--mode", "pairing", "--host", "linux"]):
            with self.assertRaises(SystemExit) as ctx:
                mod.main()
        self.assertEqual(ctx.exception.code, 2)

    def test_main_dispatches_mac_and_linux_arguments(self):
        mod, _ = _load_module()
        with patch.object(mod, "scenario") as mock_scenario:
            with patch.object(
                sys,
                "argv",
                ["run_app_history_edges.py", "--dist", "/d", "--mode", "assembly", "--host", "mac", "--ssh-observer", "ignored"],
            ):
                mod.main()
            mock_scenario.assert_called_with("assembly", Path("/d"), None, None)

            with patch.object(
                sys,
                "argv",
                [
                    "run_app_history_edges.py",
                    "--dist",
                    "/d",
                    "--mode",
                    "receipt",
                    "--host",
                    "linux",
                    "--ssh-observer",
                    "ubuntu@box",
                    "--evidence",
                    "/ev",
                ],
            ):
                mod.main()
            mock_scenario.assert_called_with("receipt", Path("/d"), "ubuntu@box", Path("/ev"))


if __name__ == "__main__":
    unittest.main()
