"""Offline edge-case unit tests for scripts/mairon_pair.py."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.mairon_pair import (
    ConnectionUnconfirmed,
    PairingError,
    StalePairingReceipt,
    _clear_staged_pair,
    _get_remote_pair,
    _load_contact,
    _run,
    _ssh_remote,
    device_is_ready,
    endpoint_from_serve_key,
    find_supervisor_endpoint,
    main,
    make_pairing_payload,
    pair,
    parse_phone_receipt,
)


def _ready_devices_json(device_id: str = "phone-id") -> str:
    return json.dumps(
        {
            "result": {
                "devices": [
                    {
                        "identifier": device_id,
                        "properties": {
                            "hardware": {
                                "reality": "physical",
                                "deviceType": "iPhone",
                            },
                            "connection": {"pairingState": "paired"},
                        },
                    }
                ]
            }
        }
    )


def _unlocked_json() -> str:
    return json.dumps(
        {"result": {"passcodeRequired": False, "unlockedSinceBoot": True}}
    )


class EndpointFromServeKeyEdgeTests(unittest.TestCase):
    def test_accepts_bare_host_port_and_trailing_slash(self):
        self.assertEqual(
            endpoint_from_serve_key("  queue.example.ts.net:8443/  "),
            "https://queue.example.ts.net:8443",
        )
        self.assertEqual(
            endpoint_from_serve_key("https://queue.example.ts.net:443"),
            "https://queue.example.ts.net:443",
        )

    def test_rejects_invalid_keys(self):
        for bad in (
            "",
            "queue.example.ts.net",
            "queue.example.ts.net:99999",
            "queue.example.ts.net:abc",
            "http://queue.example.ts.net:8443",
            "https://queue.example.ts.net:8443/sub",
            "https://queue.example.ts.net:8443?x=1",
            "https://queue.example.ts.net:8443#frag",
            "https://user@queue.example.ts.net:8443",
            "https://:pass@queue.example.ts.net:8443",
            "https://:8443",
        ):
            with self.subTest(bad=bad), self.assertRaises(PairingError):
                endpoint_from_serve_key(bad)


class FindSupervisorEndpointEdgeTests(unittest.TestCase):
    def test_rejects_non_dict_handlers_and_empty_dns(self):
        with self.assertRaises(PairingError):
            find_supervisor_endpoint(
                {"Web": {"h.ts.net:8443": {"Handlers": []}}}, "h.ts.net"
            )
        serve = {
            "Web": {
                "h.ts.net:8443": {
                    "Handlers": {"/": {"Proxy": "http://127.0.0.1:18794"}}
                }
            }
        }
        with self.assertRaises(PairingError):
            find_supervisor_endpoint(serve, "   ")
        with self.assertRaises(PairingError):
            find_supervisor_endpoint(serve, ".")


class MakePairingPayloadEdgeTests(unittest.TestCase):
    def test_rejects_non_canonical_endpoint_and_invalid_bearers(self):
        with self.assertRaises(PairingError):
            make_pairing_payload(
                contact="peer@example.org",
                endpoint="https://ubuntu.example.ts.net:8443/",
                bearer="b" * 32,
                now=100,
            )
        with self.assertRaises(PairingError):
            make_pairing_payload(
                contact="peer@example.org",
                endpoint="ubuntu.example.ts.net:8443",
                bearer="b" * 32,
                now=100,
            )
        for bad_bearer in (
            None,
            12345,
            "b" * 31,
            "  " + "b" * 31 + "  ",
            ("b" * 16) + " " + ("b" * 16),
            ("b" * 16) + "\n" + ("b" * 16),
            "é" * 32,
            "b" * 32 + "\x7f",
        ):
            with self.subTest(bad_bearer=bad_bearer), self.assertRaises(PairingError):
                make_pairing_payload(
                    contact="peer@example.org",
                    endpoint="https://ubuntu.example.ts.net:8443",
                    bearer=bad_bearer,
                    now=100,
                )

    def test_strips_bearer_and_normalizes_uuid(self):
        payload = make_pairing_payload(
            contact="peer@example.org",
            endpoint="https://ubuntu.example.ts.net:8443",
            bearer="  " + ("A" * 32) + "\n",
            now=50.9,
            nonce="12345678-1234-4234-8234-123456789ABC",
        )
        self.assertEqual(payload["bearer"], "A" * 32)
        self.assertEqual(payload["nonce"], "12345678-1234-4234-8234-123456789abc")
        self.assertEqual(payload["expires"], 350)


class ParsePhoneReceiptEdgeTests(unittest.TestCase):
    def test_receipt_boundary_and_subclass_errors(self):
        nonce = "12345678-1234-4234-8234-123456789abc"
        self.assertEqual(
            parse_phone_receipt(
                json.dumps({"nonce": nonce, "status": "connected", "jobs": 0}), nonce
            ),
            0,
        )
        with self.assertRaises(StalePairingReceipt):
            parse_phone_receipt(
                json.dumps({"nonce": "stale", "status": "connected", "jobs": 0}), nonce
            )
        for status in ("offline", "invalid"):
            with self.subTest(status=status), self.assertRaises(ConnectionUnconfirmed):
                parse_phone_receipt(
                    json.dumps({"nonce": nonce, "status": status, "jobs": 2}), nonce
                )
        for bad_raw in (
            None,
            "{bad-json",
            "[]",
            json.dumps({"nonce": nonce, "status": "connected", "jobs": True}),
            json.dumps({"nonce": nonce, "status": "connected", "jobs": False}),
            json.dumps({"nonce": nonce, "status": "unknown", "jobs": 1}),
        ):
            with self.subTest(bad_raw=bad_raw), self.assertRaises(PairingError):
                parse_phone_receipt(bad_raw, nonce)


class DeviceReadinessEdgeTests(unittest.TestCase):
    def test_rejects_simulator_ipad_unpaired_and_empty_listing(self):
        self.assertFalse(device_is_ready("id", {}))
        variants = [
            {"reality": "simulated", "deviceType": "iPhone", "pairing": "paired"},
            {"reality": "physical", "deviceType": "iPad", "pairing": "paired"},
            {"reality": "physical", "deviceType": "iPhone", "pairing": "unpaired"},
        ]
        for variant in variants:
            listing = {
                "result": {
                    "devices": [
                        {
                            "identifier": "id",
                            "properties": {
                                "hardware": {
                                    "reality": variant["reality"],
                                    "deviceType": variant["deviceType"],
                                },
                                "connection": {"pairingState": variant["pairing"]},
                            },
                        }
                    ]
                }
            }
            with self.subTest(variant=variant):
                self.assertFalse(device_is_ready("id", listing))


class HelperEdgeTests(unittest.TestCase):
    def test_load_contact_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            with self.assertRaises(PairingError):
                _load_contact(missing)
            for content in (
                "{bad",
                "[]",
                json.dumps({"imsg_contact": 123}),
                json.dumps({"imsg_contact": "not-a-contact"}),
            ):
                p = Path(tmp) / "cfg.json"
                p.write_text(content)
                with self.subTest(content=content), self.assertRaises(PairingError):
                    _load_contact(p)

    def test_ssh_remote_rejects_unsafe_host_aliases(self):
        for bad_host in ("", "-oProxyCommand=x", ".hidden", "host name", "a;b", "a" * 254):
            with self.subTest(bad_host=bad_host), self.assertRaises(PairingError):
                _ssh_remote(bad_host, "true")

    def test_ssh_remote_passes_batch_flags_and_separator(self):
        with patch("scripts.mairon_pair._run", return_value="ok") as run_mock:
            out = _ssh_remote("queue.example", "echo hi", input_text="in")
        self.assertEqual(out, "ok")
        argv = run_mock.call_args.args[0]
        self.assertEqual(argv[-3:], ["--", "queue.example", "echo hi"])
        self.assertEqual(run_mock.call_args.kwargs["input_text"], "in")

    def test_run_wraps_failures_and_timeouts(self):
        failed = subprocess.CompletedProcess(["cmd"], 1, stdout="secret", stderr="err")
        with patch("scripts.mairon_pair.subprocess.run", return_value=failed):
            with self.assertRaises(PairingError) as ctx:
                _run(["cmd"])
        self.assertNotIn("secret", str(ctx.exception))
        with patch(
            "scripts.mairon_pair.subprocess.run",
            side_effect=subprocess.TimeoutExpired(["cmd"], 1),
        ):
            with self.assertRaises(PairingError):
                _run(["cmd"])
        with patch("scripts.mairon_pair.subprocess.run", side_effect=OSError("boom")):
            with self.assertRaises(PairingError):
                _run(["cmd"])

    def test_get_remote_pair_validation_paths(self):
        serve_ok = json.dumps(
            {
                "Web": {
                    "q.example.ts.net:8443": {
                        "Handlers": {"/": {"Proxy": "http://127.0.0.1:18794"}}
                    }
                }
            }
        )
        status_ok = json.dumps({"Self": {"DNSName": "q.example.ts.net."}})
        with patch(
            "scripts.mairon_pair._ssh_remote",
            side_effect=[serve_ok, status_ok, json.dumps({"bearer": "b" * 32, "jobs": 4})],
        ):
            self.assertEqual(
                _get_remote_pair("queue"),
                ("https://q.example.ts.net:8443", "b" * 32, 4),
            )

        with patch(
            "scripts.mairon_pair._ssh_remote",
            side_effect=[serve_ok, json.dumps({"Self": {"DNSName": 99}})],
        ):
            with self.assertRaises(PairingError):
                _get_remote_pair("queue")

        for bad_probe in (
            json.dumps({"bearer": 123, "jobs": 1}),
            json.dumps({"bearer": "b" * 32, "jobs": True}),
            json.dumps({"bearer": "b" * 32, "jobs": -1}),
            "{bad-json",
        ):
            with (
                self.subTest(bad_probe=bad_probe),
                patch(
                    "scripts.mairon_pair._ssh_remote",
                    side_effect=[serve_ok, status_ok, bad_probe],
                ),
                self.assertRaises(PairingError),
            ):
                _get_remote_pair("queue")


class PairFlowEdgeTests(unittest.TestCase):
    def _write_contact(self, tmp: str) -> Path:
        path = Path(tmp) / "instinct.json"
        path.write_text(json.dumps({"imsg_contact": "+12025550103"}))
        return path

    def _runner(self, argv, **_kwargs):
        return _ready_devices_json() if "list" in argv else _unlocked_json()

    def test_timeout_clears_staged_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            contact_file = self._write_contact(tmp)
            copied = []
            ticks = iter([0.0, 10.0, 71.0])
            with (
                patch("scripts.mairon_pair.time.monotonic", side_effect=lambda: next(ticks)),
                self.assertRaises(PairingError),
            ):
                pair(
                    "phone-id",
                    "linux",
                    contact_file,
                    runner=self._runner,
                    get_remote_pair=lambda _h: ("https://u.ts.net:8443", "s" * 40, 0),
                    copy_to=lambda _d, src, _r: copied.append(json.loads(src.read_text())),
                    launch=lambda _d, _r: None,
                    read_result=lambda _d, _dst, _r: None,
                    clock=lambda: 100,
                    sleeper=lambda _s: None,
                )
            self.assertEqual(copied[-1], {})

    def test_connection_unconfirmed_propagates_without_clearing(self):
        with tempfile.TemporaryDirectory() as tmp:
            contact_file = self._write_contact(tmp)
            copied = []

            def read_result(_d, dst, _r):
                dst.write_text(
                    json.dumps(
                        {"nonce": copied[0]["nonce"], "status": "offline", "jobs": 0}
                    )
                )
                return "ok"

            with self.assertRaises(ConnectionUnconfirmed):
                pair(
                    "phone-id",
                    "linux",
                    contact_file,
                    runner=self._runner,
                    get_remote_pair=lambda _h: ("https://u.ts.net:8443", "s" * 40, 0),
                    copy_to=lambda _d, src, _r: copied.append(json.loads(src.read_text())),
                    launch=lambda _d, _r: None,
                    read_result=read_result,
                    clock=lambda: 100,
                    sleeper=lambda _s: None,
                )
            self.assertEqual(len(copied), 1)

    def test_invalid_receipt_clears_staged_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            contact_file = self._write_contact(tmp)
            copied = []

            def read_result(_d, dst, _r):
                dst.write_text("{corrupt")
                return "ok"

            with self.assertRaises(PairingError):
                pair(
                    "phone-id",
                    "linux",
                    contact_file,
                    runner=self._runner,
                    get_remote_pair=lambda _h: ("https://u.ts.net:8443", "s" * 40, 0),
                    copy_to=lambda _d, src, _r: copied.append(json.loads(src.read_text())),
                    launch=lambda _d, _r: None,
                    read_result=read_result,
                    clock=lambda: 100,
                    sleeper=lambda _s: None,
                )
            self.assertEqual(copied[-1], {})

    def test_clear_staged_pair_failure_mentions_rotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            def failing_copy(_d, _src, _r):
                raise PairingError("usb unplugged")

            with self.assertRaises(PairingError) as ctx:
                _clear_staged_pair("phone-id", tmp, failing_copy, self._runner)
        self.assertIn("Rotate the gateway credential", str(ctx.exception))

    def test_device_not_ready_and_locked_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            contact_file = self._write_contact(tmp)
            with self.assertRaises(PairingError):
                pair("other", "linux", contact_file, runner=self._runner)
            with self.assertRaises(PairingError):
                pair(
                    "phone-id",
                    "linux",
                    contact_file,
                    runner=lambda argv: (
                        _ready_devices_json()
                        if "list" in argv
                        else json.dumps(
                            {
                                "result": {
                                    "passcodeRequired": True,
                                    "unlockedSinceBoot": True,
                                }
                            }
                        )
                    ),
                )

    def test_main_handles_pairing_and_os_errors(self):
        argv = ["--device", "phone", "--host", "queue", "--contact-file", "local.json"]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("pathlib.Path.home", return_value=Path(tmp)),
            patch("scripts.mairon_pair.pair", side_effect=PairingError("bad phone")),
        ):
            self.assertEqual(main(argv), 1)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("pathlib.Path.home", return_value=Path(tmp)),
            patch("scripts.mairon_pair.pair", side_effect=OSError("disk error")),
        ):
            self.assertEqual(main(argv), 1)


if __name__ == "__main__":
    unittest.main()
