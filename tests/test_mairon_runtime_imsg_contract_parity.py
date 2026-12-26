"""Pure-stdlib parity checks for mairon/runtime/src/chat_relay/imsg_contract.rs (bd-ur1u).

Verifies static source-contract alignment between the Rust `imsg_contract.rs`
helper and the Python `scripts/mairon_chat.py` relay for `imsg` CLI argv
building and tagged reply parsing. Zero external dependencies; never touches
Messages, `imsg`, or the filesystem outside the repo.
"""

from __future__ import annotations

import pathlib
import re
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
RUST_PATH = REPO_ROOT / "mairon" / "runtime" / "src" / "chat_relay" / "imsg_contract.rs"
PYTHON_PATH = REPO_ROOT / "scripts" / "mairon_chat.py"


def _extract_rust_fn_body(source: str, fn_name: str) -> str:
    match = re.search(rf"pub\(crate\)\s+fn\s+{re.escape(fn_name)}\b", source)
    if not match:
        raise AssertionError(f"Rust function {fn_name!r} not found in {RUST_PATH}")
    brace_start = source.index("{", match.start())
    depth = 0
    for idx in range(brace_start, len(source)):
        ch = source[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[brace_start : idx + 1]
    raise AssertionError(f"Unclosed braces for Rust function {fn_name!r}")


def _extract_quoted_tokens(text: str) -> list[str]:
    return re.findall(r'"([^"]*)"', text)


class TestImsgContractParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.rust = RUST_PATH.read_text(encoding="utf-8")
        cls.python = PYTHON_PATH.read_text(encoding="utf-8")

    def test_send_argv_base_flags_match_python_relay(self) -> None:
        rust_body = _extract_rust_fn_body(self.rust, "send_argv")
        rust_tokens = _extract_quoted_tokens(rust_body)
        expected_core = [
            "send",
            "--chat-id",
            "--service",
            "imessage",
            "--text",
            "--file",
        ]
        for token in expected_core:
            self.assertIn(token, rust_tokens, f"Missing {token!r} in Rust send_argv")
        # Rust explicitly requests JSON receipt output from imsg v0.5.0.
        self.assertIn("--json", rust_tokens)
        # Verify Python send() builds the same core CLI argv order.
        py_match = re.search(
            r'def send\(self, text, chat, path=None\):.*?self\.command\(\*args\)',
            self.python,
            re.DOTALL,
        )
        self.assertIsNotNone(py_match, "Python MaironChat.send() not found")
        py_tokens = _extract_quoted_tokens(py_match.group(0))
        self.assertEqual(py_tokens, expected_core)

    def test_send_argv_rejects_invalid_chat_and_payload(self) -> None:
        rust_body = _extract_rust_fn_body(self.rust, "send_argv")
        self.assertIn("if chat <= 0", rust_body)
        self.assertIn("return Err(Error::InvalidChat);", rust_body)
        self.assertIn("text.is_empty() && attachment.is_none()", rust_body)
        self.assertIn(r"text.contains('\0')", rust_body)
        self.assertIn("return Err(Error::InvalidText);", rust_body)

    def test_history_argv_matches_python_relay_exactly(self) -> None:
        rust_body = _extract_rust_fn_body(self.rust, "history_argv")
        self.assertIn("if chat <= 0", rust_body)
        self.assertIn("return Err(Error::InvalidChat);", rust_body)
        rust_tokens = _extract_quoted_tokens(rust_body)
        expected = [
            "history",
            "--chat-id",
            "--limit",
            "100",
            "--attachments",
            "--json",
        ]
        self.assertEqual(rust_tokens, expected)
        # Confirm Python replies() invokes the exact same history argv list.
        py_match = re.search(
            r'def replies\(self, identifiers, full=False\):.*?\n        found = \{\}',
            self.python,
            re.DOTALL,
        )
        self.assertIsNotNone(py_match, "Python replies() not found")
        cmd_match = re.search(r'self\.command\((.*?)\)\s*\)', py_match.group(0), re.DOTALL)
        self.assertIsNotNone(cmd_match, "Python replies() history command not found")
        self.assertEqual(_extract_quoted_tokens(cmd_match.group(1)), expected)

    def test_tagged_reply_bounds_and_prefix_contract(self) -> None:
        rust_body = _extract_rust_fn_body(self.rust, "tagged_reply")
        # 8 MiB output cap and 100-row scan cap.
        self.assertIn("output.len() > (8 << 20)", rust_body)
        self.assertIn("if offset >= 100", rust_body)
        self.assertIn("std::str::from_utf8(output)", rust_body)
        # Exact sender & direction filtering.
        self.assertIn('row["is_from_me"] != false', rust_body)
        self.assertIn('row["sender"].as_str() != Some(peer)', rust_body)
        # MAIRON <whitespace> <id> | <non-empty answer> envelope.
        self.assertIn('.strip_prefix("MAIRON")', rust_body)
        self.assertIn("payload.starts_with(char::is_whitespace)", rust_body)
        self.assertIn(".split_once('|')", rust_body)
        self.assertIn("candidate.trim().eq_ignore_ascii_case(id)", rust_body)
        self.assertIn("answer.is_empty()", rust_body)

        # Cross-check Python REPLY regex uses the same MAIRON + whitespace + | structure.
        py_reply = re.search(r'REPLY\s*=\s*re\.compile\(r"([^"]+)"', self.python)
        self.assertIsNotNone(py_reply, "Python REPLY regex not found")
        self.assertIn(r"^MAIRON\s+", py_reply.group(1))
        self.assertIn(r"\s*\|\s*", py_reply.group(1))

    def test_tagged_reply_attachment_id_requires_path_or_filename(self) -> None:
        rust_body = _extract_rust_fn_body(self.rust, "tagged_reply")
        self.assertIn('file.get("guid").or_else(|| file.get("id"))', rust_body)
        self.assertIn('file\n                    .get("path")\n                    .or_else(|| file.get("filename"))', rust_body)
        self.assertIn('row.get("attachments")', rust_body)
        # Cross-check Python _attachment_id uses the same guid-then-id precedence.
        py_att = re.search(
            r'def _attachment_id\(value\):.*?return None',
            self.python,
            re.DOTALL,
        )
        self.assertIsNotNone(py_att, "Python _attachment_id() not found")
        self.assertIn('value.get("guid", value.get("id"))', py_att.group(0))
        self.assertIn('attachment.get("path") or attachment.get("filename")', self.python)

    def test_tagged_reply_error_enum_variants(self) -> None:
        enum_match = re.search(r"pub\(crate\)\s+enum\s+Error\s*\{([^}]*)\}", self.rust)
        self.assertIsNotNone(enum_match, "Error enum not found")
        variants = re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", enum_match.group(1))
        self.assertEqual(variants, ["InvalidChat", "InvalidText", "MalformedHistory"])


if __name__ == "__main__":
    unittest.main()
