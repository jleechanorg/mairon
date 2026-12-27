"""Offline stdlib unit tests for mairon/desktop/tests/browser_app_history.py."""

import asyncio
import base64
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
import urllib.request
from contextlib import ExitStack, redirect_stdout
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "mairon/desktop/tests/browser_app_history.py"


def _load_module():
    """Load browser_app_history with a stubbed playwright.async_api dependency."""
    playwright_pkg = types.ModuleType("playwright")
    playwright_async = types.ModuleType("playwright.async_api")
    playwright_async.async_playwright = mock.MagicMock(name="async_playwright")
    playwright_pkg.async_api = playwright_async

    spec = importlib.util.spec_from_file_location("browser_app_history_sut", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(
        sys.modules,
        {
            "playwright": playwright_pkg,
            "playwright.async_api": playwright_async,
        },
    ):
        spec.loader.exec_module(module)
    return module


mod = _load_module()


class _FakeProc:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.received_input = None

    async def communicate(self, input_data=None):
        self.received_input = input_data
        return self._stdout, self._stderr


class BrowserAppHistoryTests(unittest.TestCase):
    def test_module_exports_loaded_cleanly(self):
        self.assertEqual(mod.ROOT, ROOT)
        self.assertTrue(hasattr(mod, "PEER"))
        self.assertTrue(hasattr(mod, "TOKEN"))
        self.assertTrue(callable(mod.local_server.create_handler))

    def test_server_starts_serves_loopback_and_closes_on_exit(self):
        class OkHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = b"ok-loopback"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                return

        with ExitStack() as stack:
            port = mod.server(stack, OkHandler)
            self.assertIsInstance(port, int)
            self.assertGreater(port, 0)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.read(), b"ok-loopback")

        with self.assertRaises(OSError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1)

    def test_observe_other_host_success_without_evidence(self):
        payload = json.dumps({"mode": "before", "image": None}).encode()
        proc = _FakeProc(returncode=0, stdout=payload, stderr=b"")
        exec_mock = mock.AsyncMock(return_value=proc)
        buf = io.StringIO()

        with mock.patch.object(mod.asyncio, "create_subprocess_exec", exec_mock), redirect_stdout(buf):
            asyncio.run(mod.observe_other_host("observer.local", 4321, "before", None))

        exec_args, exec_kwargs = exec_mock.call_args
        self.assertEqual(
            exec_args,
            (
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=8",
                "-o",
                "StrictHostKeyChecking=yes",
                "observer.local",
                "python3",
                "-u",
                "-",
                "4321",
                "before",
            ),
        )
        self.assertEqual(exec_kwargs["stdin"], asyncio.subprocess.PIPE)
        self.assertEqual(exec_kwargs["stdout"], asyncio.subprocess.PIPE)
        self.assertEqual(exec_kwargs["stderr"], asyncio.subprocess.PIPE)
        expected_script = MODULE_PATH.with_name("browser_app_observer.py").read_bytes()
        self.assertEqual(proc.received_input, expected_script)
        self.assertIn("Linux fresh Chromium passed mode=before", buf.getvalue())

    def test_observe_other_host_writes_decoded_png_when_evidence_and_image_present(self):
        raw_png = b"\x89PNG\r\n\x1a\nfake-bytes"
        encoded = base64.b64encode(raw_png).decode()
        payload = json.dumps({"mode": "after", "image": encoded}).encode()
        proc = _FakeProc(returncode=0, stdout=payload)

        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)
            with mock.patch.object(mod.asyncio, "create_subprocess_exec", mock.AsyncMock(return_value=proc)):
                with redirect_stdout(io.StringIO()):
                    asyncio.run(mod.observe_other_host("host2", 9000, "after", evidence))
            out_file = evidence / "linux-after.png"
            self.assertTrue(out_file.exists())
            self.assertEqual(out_file.read_bytes(), raw_png)

    def test_observe_other_host_skips_file_when_image_empty(self):
        payload = json.dumps({"mode": "large", "image": ""}).encode()
        proc = _FakeProc(returncode=0, stdout=payload)

        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp)
            with mock.patch.object(mod.asyncio, "create_subprocess_exec", mock.AsyncMock(return_value=proc)):
                with redirect_stdout(io.StringIO()):
                    asyncio.run(mod.observe_other_host("host2", 9000, "large", evidence))
            self.assertEqual(list(evidence.iterdir()), [])

    def test_observe_other_host_raises_on_nonzero_returncode(self):
        stderr = b"X" * 2000 + b"boom-tail"
        proc = _FakeProc(returncode=1, stdout=b"", stderr=stderr)

        with mock.patch.object(mod.asyncio, "create_subprocess_exec", mock.AsyncMock(return_value=proc)):
            with self.assertRaises(AssertionError) as ctx:
                asyncio.run(mod.observe_other_host("host2", 9000, "before", None))

        msg = str(ctx.exception)
        self.assertIn("Observer before failed:", msg)
        self.assertIn("boom-tail", msg)
        self.assertLessEqual(len(msg.split("failed: ", 1)[1]), 1800)

    def test_observe_other_host_raises_on_mode_mismatch(self):
        payload = json.dumps({"mode": "other", "image": None}).encode()
        proc = _FakeProc(returncode=0, stdout=payload)

        with mock.patch.object(mod.asyncio, "create_subprocess_exec", mock.AsyncMock(return_value=proc)):
            with self.assertRaises(AssertionError):
                asyncio.run(mod.observe_other_host("host2", 9000, "after", None))

    def test_main_without_ssh_observer_creates_fixture_db_and_runs_exercise(self):
        captured = {}

        async def fake_exercise(url, state, runner, evidence, db, host, port):
            rows = db.db.execute("SELECT guid FROM message ORDER BY guid").fetchall()
            captured["url"] = url
            captured["state"] = state
            captured["evidence"] = evidence
            captured["host"] = host
            captured["port"] = port
            captured["guids"] = [r[0] for r in rows]
            return "coro-result"

        real_run = asyncio.run

        def fake_asyncio_run(coro):
            captured["coro_result"] = real_run(coro)

        with (
            mock.patch.object(sys, "argv", ["browser_app_history.py"]),
            mock.patch.object(mod, "server", side_effect=[11111, 22222]) as server_mock,
            mock.patch.object(mod, "create_handler", return_value="relay-handler") as relay_handler_mock,
            mock.patch.object(mod.local_server, "create_handler", return_value="proxy-handler") as proxy_handler_mock,
            mock.patch.object(mod, "exercise", side_effect=fake_exercise),
            mock.patch.object(mod.asyncio, "run", side_effect=fake_asyncio_run),
            mock.patch.object(mod.subprocess, "Popen") as popen_mock,
            mock.patch.dict(mod.os.environ, {}, clear=False),
        ):
            mod.os.environ.pop("MAIRON_APP_HISTORY_DIST", None)
            mod.main()

        popen_mock.assert_not_called()
        self.assertEqual(server_mock.call_count, 2)
        relay_handler_mock.assert_called_once()
        proxy_handler_mock.assert_called_once_with(
            ROOT / "mairon/desktop/dist",
            mod.TOKEN,
            "https://example.invalid",
            "unused",
            chat_port=11111,
        )
        self.assertEqual(captured["url"], "http://127.0.0.1:22222/")
        self.assertIsNone(captured["evidence"])
        self.assertIsNone(captured["host"])
        self.assertEqual(captured["port"], 22222)
        self.assertEqual(captured["guids"], ["native-control-child", "native-control-parent"])
        self.assertEqual(captured["coro_result"], "coro-result")

    def test_main_with_evidence_and_ssh_observer_respects_dist_override_and_stops_tunnel(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "nested" / "ev"
            custom_dist = Path(tmp) / "custom_dist"
            tunnel = mock.MagicMock()
            tunnel.poll.return_value = None

            with (
                mock.patch.object(
                    sys,
                    "argv",
                    ["browser_app_history.py", "--evidence", str(evidence), "--ssh-observer", "peer.host"],
                ),
                mock.patch.object(mod, "server", side_effect=[31111, 32222]),
                mock.patch.object(mod, "create_handler", return_value="relay-handler"),
                mock.patch.object(mod.local_server, "create_handler", return_value="proxy-handler") as proxy_mock,
                mock.patch.object(mod, "exercise", new=mock.MagicMock(return_value="coro")),
                mock.patch.object(mod.asyncio, "run"),
                mock.patch.object(mod.subprocess, "Popen", return_value=tunnel) as popen_mock,
                mock.patch.dict(mod.os.environ, {"MAIRON_APP_HISTORY_DIST": str(custom_dist)}),
            ):
                mod.main()

            self.assertTrue(evidence.is_dir())
            proxy_mock.assert_called_once_with(
                custom_dist,
                mod.TOKEN,
                "https://example.invalid",
                "unused",
                chat_port=31111,
            )
            popen_mock.assert_called_once_with(
                [
                    "ssh",
                    "-N",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=8",
                    "-o",
                    "StrictHostKeyChecking=yes",
                    "-o",
                    "ExitOnForwardFailure=yes",
                    "-R",
                    "127.0.0.1:32222:127.0.0.1:32222",
                    "peer.host",
                ],
                stdin=mod.subprocess.DEVNULL,
            )
            tunnel.terminate.assert_called_once()
            tunnel.wait.assert_called_once_with(timeout=10)

    def test_main_tunnel_stop_skips_terminate_when_already_exited(self):
        tunnel = mock.MagicMock()
        tunnel.poll.return_value = 0

        with (
            mock.patch.object(sys, "argv", ["browser_app_history.py", "--ssh-observer", "peer.host"]),
            mock.patch.object(mod, "server", side_effect=[41111, 42222]),
            mock.patch.object(mod, "create_handler", return_value="relay-handler"),
            mock.patch.object(mod.local_server, "create_handler", return_value="proxy-handler"),
            mock.patch.object(mod, "exercise", new=mock.MagicMock(return_value="coro")),
            mock.patch.object(mod.asyncio, "run"),
            mock.patch.object(mod.subprocess, "Popen", return_value=tunnel),
        ):
            mod.main()

        tunnel.terminate.assert_not_called()
        tunnel.wait.assert_called_once_with(timeout=10)


if __name__ == "__main__":
    unittest.main()
