#!/usr/bin/env python3
"""Shared headless cmux-steer delivery helper for Mairon automation.

Implements the canonical ``cmux-steer`` submission contract:
- Resolve and verify destination by BOTH ``workspace`` and ``surface``.
- Headless only: never focus, select, switch, or reorder workspaces/surfaces.
- No ``--force`` flag, no ``Tab`` / queued hook, no blind typing.
- Inspect the live pane before sending: reject stale/missing/ambiguous targets,
  shell prompts, dialogs/modals, unrelated drafts, and uncertain screens; defer
  busy/working targets as ``pending_retry``.
- Send a single literal line followed by explicit ``enter``. For multiline or
  >200-char payloads, write a private ``0600`` temp file and send a short
  single-line pointer, cleaning up the temp file safely afterward.
- Verify pickup after a settle wait via correlated turn/response change (never
  CLI ``OK`` or typed echo alone).
- Allow at most ONE extra targeted ``enter`` when the exact unsent owned text
  is demonstrably still in the composer. Never send Enter on an unrelated draft
  or uncertain screen; never duplicate-type on ambiguous or submitted state.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import subprocess
import tempfile
import time
from typing import Callable, Sequence

DEFAULT_CMUX_BIN = "cmux"
DEFAULT_CAPTURE_LINES = 40
DEFAULT_SETTLE_SECONDS = 5.0
DEFAULT_TIMEOUT_SECONDS = 20
MAX_INLINE_CHARS = 200

Runner = Callable[..., subprocess.CompletedProcess]
Sleeper = Callable[[float], None]

_FORBIDDEN_SUBCOMMANDS = frozenset(
    {
        "select-workspace",
        "select-pane",
        "select-surface",
        "focus-workspace",
        "focus-pane",
        "focus-surface",
        "switch-workspace",
        "reorder-workspace",
        "reorder-surface",
    }
)

_WS_REF_RE = re.compile(r"\b(workspace:[^\s,\]\)]+)")
_SF_REF_RE = re.compile(r"\b(surface:[^\s,\]\)]+)")
_TITLE_RE = re.compile(r'["\']([^"\']+)["\']')

_DIALOG_RE = re.compile(
    r"(?:Switch model\?|Yes, switch|Do you want to proceed|Allow once|Always allow|"
    r"\[[Yy]/[Nn]\]|\([Yy]/[Nn]\)|Choose an option|Press Enter to confirm|"
    r"Approve this|Trust this folder)",
    re.IGNORECASE,
)
_BUSY_RE = re.compile(
    r"(?:[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]|esc to interrupt|esc to cancel|\bWorking\b|"
    r"\bThinking\b|\bGenerating\b|queued\s+follow[- ]?up|\bRunning\b\.\.\.)",
    re.IGNORECASE,
)
_COMPOSER_RE = re.compile(r"^\s*(?:❯|›|>>>|>)\s*(.*)$")
_PLACEHOLDER_COMPOSER = frozenset(
    {
        "",
        "ask anything",
        "type a message",
        "enter a message",
        "type your message",
        "send a message",
    }
)
_SHELL_PROMPT_RE = re.compile(
    r"^(?:[\w.-]+@[\w.-]+[:\s].*[$#%]\s*|(?:bash|zsh|sh)(?:-[\d.]+)?[$#%]\s*|"
    r"~(?:/[\w./-]*)?\s*[$#%]\s*|/[\w./-]*\s*[$#%]\s*)$"
)
_RESPONSE_MARKER_RE = re.compile(
    r"(?:●|•|◆|▸|\[response\]|assistant:|reply:|done\b|updated\b|checked\b|acknowledged\b|"
    r"working\b|thinking\b|running\b|esc to interrupt)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TargetRef:
    workspace: str
    surface: str
    workspace_title: str = ""
    surface_title: str = ""


@dataclass(frozen=True)
class DeliveryResult:
    status: str  # "delivered" | "pending_retry" | "skipped" | "failed"
    reason: str
    workspace: str | None = None
    surface: str | None = None
    detail: str = ""
    enter_sent: int = 0
    payload_excerpt: str = ""
    brief_path: str | None = None
    verified: bool = False

    @property
    def delivered(self) -> bool:
        return self.status == "delivered" and self.verified


def _run_cmux(
    args: Sequence[str],
    *,
    cmux_bin: str = DEFAULT_CMUX_BIN,
    runner: Runner = subprocess.run,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess:
    if not args:
        raise ValueError("empty cmux command")
    if args[0] in _FORBIDDEN_SUBCOMMANDS:
        raise ValueError(f"forbidden focus/navigation cmux subcommand: {args[0]}")
    for token in args:
        if token == "--force":
            raise ValueError("forbidden --force flag in cmux command")
        if args[0] == "send-key" and token.lower() == "tab":
            raise ValueError("forbidden Tab key in cmux send-key command")
    cmd = [cmux_bin, *args]
    try:
        return runner(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))


def _iter_tree_targets(tree_text: str) -> list[TargetRef]:
    raw = (tree_text or "").strip()
    if not raw:
        return []
    if raw.startswith("{") or raw.startswith("["):
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        return _iter_json_targets(data)
    return _iter_text_targets(raw)


def _iter_json_targets(data: object) -> list[TargetRef]:
    found: list[TargetRef] = []
    if isinstance(data, dict):
        workspaces = data.get("workspaces")
        if isinstance(workspaces, list):
            for ws in workspaces:
                if not isinstance(ws, dict):
                    continue
                ws_ref = str(ws.get("workspace_ref") or ws.get("ref") or ws.get("id") or "").strip()
                ws_title = str(ws.get("title") or ws.get("name") or ws.get("label") or "").strip()
                if not ws_ref:
                    continue
                for sf in _collect_surfaces(ws):
                    sf_ref = str(sf.get("surface_ref") or sf.get("ref") or sf.get("id") or "").strip()
                    sf_title = str(sf.get("title") or sf.get("name") or sf.get("label") or "").strip()
                    if sf_ref:
                        found.append(TargetRef(ws_ref, sf_ref, ws_title, sf_title))
            return found
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            if "surfaces" in item or "panes" in item or "tabs" in item:
                found.extend(_iter_json_targets({"workspaces": [item]}))
            elif item.get("workspace") and item.get("surface"):
                found.append(
                    TargetRef(
                        workspace=str(item["workspace"]).strip(),
                        surface=str(item["surface"]).strip(),
                        workspace_title=str(item.get("workspace_title") or "").strip(),
                        surface_title=str(item.get("surface_title") or "").strip(),
                    )
                )
    return found


def _collect_surfaces(node: dict) -> list[dict]:
    out: list[dict] = []
    for key in ("surfaces", "tabs", "panes"):
        items = node.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            if key == "surfaces" or ("surface_ref" in item or str(item.get("ref", "")).startswith("surface:")):
                out.append(item)
            out.extend(_collect_surfaces(item))
    return out


def _iter_text_targets(tree_text: str) -> list[TargetRef]:
    found: list[TargetRef] = []
    current_ws = ""
    current_ws_title = ""
    for line in tree_text.splitlines():
        ws_match = _WS_REF_RE.search(line)
        sf_match = _SF_REF_RE.search(line)
        title_match = _TITLE_RE.search(line)
        if ws_match and not sf_match:
            current_ws = ws_match.group(1)
            current_ws_title = title_match.group(1).strip() if title_match else ""
            continue
        if sf_match:
            ws_ref = ws_match.group(1) if ws_match else current_ws
            if not ws_ref:
                continue
            sf_title = title_match.group(1).strip() if title_match else ""
            ws_title = current_ws_title if not ws_match else ""
            found.append(TargetRef(ws_ref, sf_match.group(1), ws_title, sf_title))
    return found


def resolve_target(
    surface: str,
    *,
    workspace: str | None = None,
    cmux_bin: str = DEFAULT_CMUX_BIN,
    runner: Runner = subprocess.run,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[TargetRef | None, str]:
    """Resolve and verify a unique ``(workspace, surface)`` pair from ``cmux tree --all``."""
    want_sf = (surface or "").strip()
    want_ws = (workspace or "").strip() or None
    if not want_sf:
        return None, "target_missing"

    proc = _run_cmux(["tree", "--all"], cmux_bin=cmux_bin, runner=runner, timeout=timeout)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return None, "tree_unavailable"

    targets = _iter_tree_targets(proc.stdout)
    if not targets:
        return None, "tree_unreadable"

    matches: list[TargetRef] = []
    for item in targets:
        if want_ws is not None and want_ws not in (item.workspace, item.workspace_title):
            continue
        if want_sf in (item.surface, item.surface_title):
            matches.append(item)

    if not matches:
        if want_ws is not None:
            return None, "stale_target"
        return None, "target_missing"
    if len(matches) > 1:
        return None, "target_ambiguous"
    return matches[0], "ok"


def _last_nonempty_lines(screen: str, count: int = 15) -> list[str]:
    return [line.rstrip() for line in screen.splitlines() if line.strip()][-count:]


def _extract_composer_text(lines: Sequence[str]) -> str | None:
    """Return composer text if a recognizable prompt line is near the bottom."""
    for line in reversed(lines[-5:]):
        match = _COMPOSER_RE.match(line)
        if match:
            return match.group(1).strip()
    return None


def classify_screen(screen: str) -> tuple[str, str]:
    """Classify a captured pane before sending.

    Returns ``(state, detail)`` where state is one of:
    ``idle``, ``busy``, ``draft``, ``shell``, ``dialog``, ``uncertain``.
    """
    if not isinstance(screen, str) or not screen.strip():
        return "uncertain", "empty_screen"
    lines = _last_nonempty_lines(screen, 15)
    if not lines:
        return "uncertain", "empty_screen"
    tail_text = "\n".join(lines)

    if _DIALOG_RE.search(tail_text):
        return "dialog", "dialog_detected"
    if _BUSY_RE.search(tail_text):
        return "busy", "agent_busy"

    if _SHELL_PROMPT_RE.match(lines[-1]):
        return "shell", "shell_prompt"

    composer = _extract_composer_text(lines)
    if composer is not None:
        if composer.lower() in _PLACEHOLDER_COMPOSER:
            return "idle", "empty_composer"
        return "draft", "existing_draft"

    return "uncertain", "no_idle_composer"


def _has_correlated_pickup(before: str, after: str, payload: str) -> bool:
    """Return True only when ``after`` shows correlated turn/response change."""
    if not after.strip() or after.strip() == before.strip():
        return False

    after_lines = _last_nonempty_lines(after, 20)
    composer = _extract_composer_text(after_lines)
    if composer is not None and composer.lower() not in _PLACEHOLDER_COMPOSER:
        # Either our exact unsent payload or an unrelated draft is sitting in
        # the composer; never count that as verified pickup.
        return False

    before_lines = _last_nonempty_lines(before, 20)
    # Identify newly added lines relative to the tail of before_lines.
    new_lines: list[str]
    if before_lines and after_lines[: len(before_lines)] == before_lines:
        new_lines = after_lines[len(before_lines) :]
    else:
        before_set = set(before_lines)
        new_lines = [ln for ln in after_lines if ln not in before_set]

    if not new_lines:
        return False

    payload_s = payload.strip()
    non_echo_lines: list[str] = []
    for ln in new_lines:
        stripped = ln.strip()
        if not stripped:
            continue
        if stripped == payload_s:
            continue
        match = _COMPOSER_RE.match(ln)
        if match and match.group(1).strip() == payload_s:
            continue
        if payload_s and payload_s in stripped and len(stripped) <= len(payload_s) + 8:
            continue
        # Ignore bare empty idle prompt echo lines.
        if match and match.group(1).strip().lower() in _PLACEHOLDER_COMPOSER:
            continue
        non_echo_lines.append(stripped)

    if not non_echo_lines:
        return False

    # Require at least one correlated response/activity line after the payload.
    return any(_RESPONSE_MARKER_RE.search(ln) or len(ln) >= 2 for ln in non_echo_lines)


def _exact_unsent_in_composer(screen: str, payload: str) -> bool:
    lines = _last_nonempty_lines(screen, 15)
    if not lines:
        return False
    composer = _extract_composer_text(lines)
    return composer is not None and composer == payload.strip()


def _write_private_brief(message: str) -> str:
    fd, path = tempfile.mkstemp(prefix="cmux-steer-brief-", suffix=".txt")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(message)
            fh.flush()
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _sanitize_one_line(text: str) -> str:
    return " ".join(text.replace("\r", " ").replace("\n", " ").split())


def _capture_pane(
    target: TargetRef,
    *,
    cmux_bin: str,
    runner: Runner,
    lines: int,
    timeout: int,
) -> tuple[bool, str]:
    proc = _run_cmux(
        [
            "capture-pane",
            "--workspace",
            target.workspace,
            "--surface",
            target.surface,
            "--lines",
            str(lines),
        ],
        cmux_bin=cmux_bin,
        runner=runner,
        timeout=timeout,
    )
    if proc.returncode != 0:
        return False, (proc.stderr or "").strip()
    return True, proc.stdout or ""


def steer(
    surface: str,
    message: str,
    *,
    workspace: str | None = None,
    sender: str = "",
    cmux_bin: str = DEFAULT_CMUX_BIN,
    runner: Runner = subprocess.run,
    sleeper: Sleeper | None = None,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    capture_lines: int = DEFAULT_CAPTURE_LINES,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_inline_chars: int = MAX_INLINE_CHARS,
    cleanup_brief: bool = True,
) -> DeliveryResult:
    """Safely deliver one message to a cmux target under the cmux-steer contract."""
    raw_msg = (message or "").strip()
    if not raw_msg:
        return DeliveryResult(status="skipped", reason="empty_message")

    target, resolve_reason = resolve_target(
        surface,
        workspace=workspace,
        cmux_bin=cmux_bin,
        runner=runner,
        timeout=timeout,
    )
    if target is None:
        return DeliveryResult(
            status="skipped",
            reason=resolve_reason,
            workspace=workspace,
            surface=surface,
        )

    ok_before, before_screen = _capture_pane(
        target,
        cmux_bin=cmux_bin,
        runner=runner,
        lines=capture_lines,
        timeout=timeout,
    )
    if not ok_before:
        return DeliveryResult(
            status="failed",
            reason="screen_unreadable",
            workspace=target.workspace,
            surface=target.surface,
            detail=before_screen,
        )

    state, detail = classify_screen(before_screen)
    if state == "busy":
        return DeliveryResult(
            status="pending_retry",
            reason="target_busy",
            workspace=target.workspace,
            surface=target.surface,
            detail=detail,
        )
    if state in ("draft", "shell", "dialog", "uncertain"):
        reason_map = {
            "draft": "existing_draft",
            "shell": "shell_prompt",
            "dialog": "dialog_present",
            "uncertain": "uncertain_state",
        }
        return DeliveryResult(
            status="skipped",
            reason=reason_map[state],
            workspace=target.workspace,
            surface=target.surface,
            detail=detail,
        )

    brief_path: str | None = None
    try:
        prefix = f"[{_sanitize_one_line(sender)}] " if sender else ""
        full_text = f"{prefix}{raw_msg}" if prefix else raw_msg
        if "\n" in full_text or "\r" in full_text or len(full_text) > max_inline_chars:
            brief_path = _write_private_brief(full_text)
            payload = f"{prefix}Read brief at {brief_path} and respond concisely."
            if len(payload) > max_inline_chars:
                payload = f"Read brief at {brief_path}"
        else:
            payload = full_text
        payload = _sanitize_one_line(payload)
        excerpt = payload[:80]

        send_proc = _run_cmux(
            [
                "send",
                "--workspace",
                target.workspace,
                "--surface",
                target.surface,
                "--",
                payload,
            ],
            cmux_bin=cmux_bin,
            runner=runner,
            timeout=timeout,
        )
        if send_proc.returncode != 0:
            return DeliveryResult(
                status="failed",
                reason="send_failed",
                workspace=target.workspace,
                surface=target.surface,
                detail=(send_proc.stderr or send_proc.stdout or "").strip(),
                payload_excerpt=excerpt,
                brief_path=brief_path,
            )

        enter_sent = 0
        enter_proc = _run_cmux(
            [
                "send-key",
                "--workspace",
                target.workspace,
                "--surface",
                target.surface,
                "enter",
            ],
            cmux_bin=cmux_bin,
            runner=runner,
            timeout=timeout,
        )
        enter_sent += 1
        if enter_proc.returncode != 0:
            return DeliveryResult(
                status="failed",
                reason="enter_failed",
                workspace=target.workspace,
                surface=target.surface,
                detail=(enter_proc.stderr or enter_proc.stdout or "").strip(),
                enter_sent=enter_sent,
                payload_excerpt=excerpt,
                brief_path=brief_path,
            )

        if settle_seconds > 0:
            (sleeper or time.sleep)(settle_seconds)

        ok_after, after_screen = _capture_pane(
            target,
            cmux_bin=cmux_bin,
            runner=runner,
            lines=capture_lines,
            timeout=timeout,
        )
        if not ok_after:
            return DeliveryResult(
                status="failed",
                reason="post_send_unreadable",
                workspace=target.workspace,
                surface=target.surface,
                detail=after_screen,
                enter_sent=enter_sent,
                payload_excerpt=excerpt,
                brief_path=brief_path,
            )

        if _has_correlated_pickup(before_screen, after_screen, payload):
            return DeliveryResult(
                status="delivered",
                reason="pickup_verified",
                workspace=target.workspace,
                surface=target.surface,
                enter_sent=enter_sent,
                payload_excerpt=excerpt,
                brief_path=brief_path,
                verified=True,
            )

        # Bounded recovery: at most ONE extra targeted Enter when the EXACT
        # unsent owned text is verified sitting in the composer.
        if _exact_unsent_in_composer(after_screen, payload):
            retry_enter = _run_cmux(
                [
                    "send-key",
                    "--workspace",
                    target.workspace,
                    "--surface",
                    target.surface,
                    "enter",
                ],
                cmux_bin=cmux_bin,
                runner=runner,
                timeout=timeout,
            )
            enter_sent += 1
            if retry_enter.returncode != 0:
                return DeliveryResult(
                    status="failed",
                    reason="retry_enter_failed",
                    workspace=target.workspace,
                    surface=target.surface,
                    detail=(retry_enter.stderr or retry_enter.stdout or "").strip(),
                    enter_sent=enter_sent,
                    payload_excerpt=excerpt,
                    brief_path=brief_path,
                )
            if settle_seconds > 0:
                (sleeper or time.sleep)(settle_seconds)
            ok_retry, retry_screen = _capture_pane(
                target,
                cmux_bin=cmux_bin,
                runner=runner,
                lines=capture_lines,
                timeout=timeout,
            )
            if ok_retry and _has_correlated_pickup(before_screen, retry_screen, payload):
                return DeliveryResult(
                    status="delivered",
                    reason="pickup_verified_after_retry_enter",
                    workspace=target.workspace,
                    surface=target.surface,
                    enter_sent=enter_sent,
                    payload_excerpt=excerpt,
                    brief_path=brief_path,
                    verified=True,
                )
            return DeliveryResult(
                status="failed",
                reason="unsubmitted_after_retry",
                workspace=target.workspace,
                surface=target.surface,
                enter_sent=enter_sent,
                payload_excerpt=excerpt,
                brief_path=brief_path,
            )

        return DeliveryResult(
            status="failed",
            reason="unverified_pickup",
            workspace=target.workspace,
            surface=target.surface,
            detail="no_correlated_response",
            enter_sent=enter_sent,
            payload_excerpt=excerpt,
            brief_path=brief_path,
        )
    finally:
        if cleanup_brief and brief_path is not None:
            try:
                os.unlink(brief_path)
            except OSError:
                pass


def steer_batch(
    targets: Sequence[str],
    message: str,
    *,
    workspace: str | None = None,
    sender: str = "",
    cmux_bin: str = DEFAULT_CMUX_BIN,
    runner: Runner = subprocess.run,
    sleeper: Sleeper | None = None,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    capture_lines: int = DEFAULT_CAPTURE_LINES,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_inline_chars: int = MAX_INLINE_CHARS,
    cleanup_brief: bool = True,
) -> dict[str, DeliveryResult]:
    """Deliver ``message`` independently to each target, isolating failures/retries."""
    results: dict[str, DeliveryResult] = {}
    for target in targets:
        results[target] = steer(
            target,
            message,
            workspace=workspace,
            sender=sender,
            cmux_bin=cmux_bin,
            runner=runner,
            sleeper=sleeper,
            settle_seconds=settle_seconds,
            capture_lines=capture_lines,
            timeout=timeout,
            max_inline_chars=max_inline_chars,
            cleanup_brief=cleanup_brief,
        )
    return results
