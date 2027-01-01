#!/usr/bin/env python3
"""Headless cmux-steer delivery helper for Mairon automation.

Canonical contract:
- Verify destination by BOTH workspace and surface (plus optional role) via
  ``cmux tree --all``; reject missing, stale, ambiguous, or mismatched routes.
- Headless only: no focus/select/switch/reorder, no ``--force``, no ``Tab``.
- Inspect pane before sending (``capture-pane --scrollback --lines 1500``);
  reject drafts, shell prompts, dialogs, and uncertain screens; defer busy
  targets as ``pending_retry`` (``unsent_busy``).
- Re-verify target + readiness immediately before typing (TOCTOU guard).
- Write multiline or >200-char briefs to a durable private directory (``0700``
  dir, ``0600`` file); retain on ``uncertain``/``pending_retry`` and clean up
  only after confirmed pickup.
- Verify correlated response/turn pickup after settle wait; reject echo-only,
  queued-input, clock/tick/heartbeat, and status-only lines.
- Separate ``pending_retry`` (unsent) from ``uncertain`` (submitted/inconclusive)
  so callers reconcile instead of duplicate-typing; allow at most ONE extra
  targeted Enter when the exact unsent owned text sits in the composer.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Callable, Sequence
import uuid

DEFAULT_CMUX_BIN = "cmux"
DEFAULT_CAPTURE_LINES = 1500
DEFAULT_SETTLE_SECONDS = 5.0
DEFAULT_TIMEOUT_SECONDS = 20
MAX_INLINE_CHARS = 200
DEFAULT_BRIEF_DIR = Path.home() / ".local" / "state" / "mairon" / "cmux-steer-briefs"

Runner = Callable[..., subprocess.CompletedProcess]
Sleeper = Callable[[float], None]

_FORBIDDEN_SUBS = frozenset({
    "select-workspace", "select-pane", "select-surface",
    "focus-workspace", "focus-pane", "focus-surface",
    "switch-workspace", "reorder-workspace", "reorder-surface", "agent",
})
_WS_RE = re.compile(r"\b(workspace:[^\s,\]\)]+)")
_SF_RE = re.compile(r"\b(surface:[^\s,\]\)]+)")
_TITLE_RE = re.compile(r'["\']([^"\']+)["\']')
_KIND_RE = re.compile(r"\[([a-zA-Z0-9_-]+)\]")
_DIALOG_RE = re.compile(
    r"(?:Switch model\?|Yes, switch|Do you want to proceed|Allow once|Always allow|"
    r"\[[Yy]/[Nn]\]|\([Yy]/[Nn]\)|Choose an option|Press Enter to confirm|"
    r"Approve this|Trust this folder)", re.I,
)
_QUEUED_RE = re.compile(r"(?:queued\s+follow[- ]?up|follow[- ]?up\s+inputs?|added\s+to\s+queue|\bqueued\b)", re.I)
_BUSY_RE = re.compile(
    r"(?:[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]|esc to interrupt|esc to cancel|\bWorking\b|"
    r"\bThinking\b|\bGenerating\b|queued\s+follow[- ]?up|\bRunning\b\.\.\.)", re.I,
)
_COMPOSER_RE = re.compile(r"^\s*(?:❯|›|>>>|>)\s*(.*)$")
_PLACEHOLDERS = frozenset({
    "", "ask anything", "ask codex to do anything", "type a message",
    "enter a message", "type your message", "send a message",
})
_SHELL_RE = re.compile(
    r"^(?:[\w.-]+@[\w.-]+[:\s].*[$#%]\s*|(?:bash|zsh|sh)(?:-[\d.]+)?[$#%]\s*|"
    r"(?:~|/[\w./-]*)\s*[$#%]\s*)$"
)
_RESPONSE_MARKER_RE = re.compile(r"(?:^\s*[●•◆▸]|\b(?:assistant|reply)\s*:|^\[response\])", re.I)
_NOISE_LINE_RE = re.compile(
    r"(?:^\s*queued\b|follow[- ]?up\s+inputs?|added\s+to\s+queue|"
    r"esc to interrupt|esc to cancel|\bworking\b|\bthinking\b|\bgenerating\b|\brunning\b\.\.\.|"
    r"^\s*clock\s+tick\b|^\s*tick\s+\d{1,2}:\d{2}|^\s*heartbeat\b|"
    r"^\s*\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]m|utc|pt|pst|pdt|z)?\s*$|"
    r"^\s*(?:status|idle|ready|waiting|listening|connected|ok)\s*\.?\s*$|"
    r"^\s*[⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏]+\s*$)", re.I,
)
_RECEIPT_RE = re.compile(r"\[steer-id:([0-9a-f]{8,16})\]")
_FOOTER_RE = re.compile(
    r"(?:←\s*for\s+agents|\?\s*for\s+shortcuts|\s+·\s+(?:~|/)|\bGPT-[\w.-]+\b.*·)", re.I
)


def make_receipt_id() -> str:
    return uuid.uuid4().hex[:10]


def extract_receipt_id(text: str) -> str | None:
    m = _RECEIPT_RE.search(text or "")
    return m.group(1) if m else None


@dataclass(frozen=True)
class TargetRef:
    workspace: str
    surface: str
    workspace_title: str = ""
    surface_title: str = ""
    surface_kind: str = "terminal"


@dataclass(frozen=True)
class DeliveryResult:
    status: str  # "delivered" | "pending_retry" | "uncertain" | "skipped" | "failed"
    reason: str
    workspace: str | None = None
    surface: str | None = None
    detail: str = ""
    enter_sent: int = 0
    payload: str = ""
    brief_path: str | None = None
    before_screen: str = ""
    receipt_id: str = ""
    verified: bool = False

    @property
    def delivered(self) -> bool:
        return self.status == "delivered" and self.verified


def _run_cmux(args: Sequence[str], *, cmux_bin: str = DEFAULT_CMUX_BIN,
              runner: Runner = subprocess.run, timeout: int = DEFAULT_TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    if not args:
        raise ValueError("empty cmux command")
    if args[0] in _FORBIDDEN_SUBS:
        raise ValueError(f"forbidden cmux subcommand: {args[0]}")
    if "--force" in args:
        raise ValueError("forbidden --force flag in cmux command")
    if args[0] == "send-key" and any(t.lower() == "tab" for t in args[1:]):
        raise ValueError("forbidden Tab key in cmux send-key command")
    cmd = [cmux_bin, *args]
    try:
        return runner(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))


def _collect_surfaces(node: dict) -> list[dict]:
    out: list[dict] = []
    for key in ("surfaces", "tabs", "panes"):
        for item in node.get(key) or []:
            if not isinstance(item, dict):
                continue
            if key == "surfaces" or "surface_ref" in item or str(item.get("ref", "")).startswith("surface:"):
                out.append(item)
            out.extend(_collect_surfaces(item))
    return out


def _iter_tree_targets(tree_text: str) -> list[TargetRef]:
    raw = (tree_text or "").strip()
    if not raw:
        return []
    if raw[0] in "{[":
        try:
            data = json.loads(raw)
        except ValueError:
            return []
        workspaces = data.get("workspaces", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        found: list[TargetRef] = []
        for ws in workspaces:
            if not isinstance(ws, dict):
                continue
            if ws.get("workspace") and ws.get("surface"):
                kind = str(ws.get("kind") or ws.get("type") or ws.get("surface_kind") or "terminal").strip().lower()
                found.append(TargetRef(str(ws["workspace"]).strip(), str(ws["surface"]).strip(),
                                       str(ws.get("workspace_title") or "").strip(),
                                       str(ws.get("surface_title") or "").strip(), kind))
                continue
            ws_ref = str(ws.get("workspace_ref") or ws.get("ref") or ws.get("id") or "").strip()
            ws_title = str(ws.get("title") or ws.get("name") or ws.get("label") or "").strip()
            if not ws_ref:
                continue
            for sf in _collect_surfaces(ws):
                sf_ref = str(sf.get("surface_ref") or sf.get("ref") or sf.get("id") or "").strip()
                if sf_ref:
                    kind = str(sf.get("kind") or sf.get("type") or sf.get("surface_type") or "terminal").strip().lower()
                    found.append(TargetRef(ws_ref, sf_ref, ws_title,
                                           str(sf.get("title") or sf.get("name") or sf.get("label") or "").strip(), kind))
        return found
    found, cur_ws, cur_ws_t = [], "", ""
    for line in raw.splitlines():
        wm, sm, tm = _WS_RE.search(line), _SF_RE.search(line), _TITLE_RE.search(line)
        if wm and not sm:
            cur_ws, cur_ws_t = wm.group(1), (tm.group(1).strip() if tm else "")
        elif sm and (wm or cur_ws):
            km = _KIND_RE.search(line[sm.end():])
            kind = km.group(1).lower() if km else "terminal"
            found.append(TargetRef(wm.group(1) if wm else cur_ws, sm.group(1),
                                   "" if wm else cur_ws_t, tm.group(1).strip() if tm else "", kind))
    return found


def resolve_target(
    surface: str,
    *,
    workspace: str | None = None,
    expected_role: str | None = None,
    cmux_bin: str = DEFAULT_CMUX_BIN,
    runner: Runner = subprocess.run,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> tuple[TargetRef | None, str]:
    """Resolve and verify a unique ``(workspace, surface)`` (and optional role)."""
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
    # Filter to [terminal] surfaces BEFORE uniqueness/ambiguity checks so
    # same-named [browser]/non-terminal tabs do not mask or collide.
    terminal_targets = [t for t in targets if t.surface_kind == "terminal"]
    matches = [
        t for t in terminal_targets
        if (want_ws is None or want_ws in (t.workspace, t.workspace_title))
        and want_sf in (t.surface, t.surface_title)
    ]
    if not matches:
        return None, "stale_target" if want_ws is not None else "target_missing"
    if len(matches) > 1:
        return None, "target_ambiguous"
    target = matches[0]
    if expected_role:
        norm_role = " ".join(expected_role.lower().split())
        norm_title = " ".join(target.surface_title.lower().split())
        if norm_title != norm_role:
            return None, "role_mismatch"
    return target, "ok"


def _tail(screen: str, n: int = 15) -> list[str]:
    return [ln.rstrip() for ln in screen.splitlines() if ln.strip()][-n:]


def _composer_text(lines: Sequence[str]) -> str | None:
    for ln in reversed(lines[-5:]):
        m = _COMPOSER_RE.match(ln)
        if m:
            return m.group(1).strip()
    return None


def classify_screen(screen: str) -> tuple[str, str]:
    if not isinstance(screen, str) or not screen.strip():
        return "uncertain", "empty_screen"
    lines = _tail(screen, 15)
    text = "\n".join(lines)
    if _DIALOG_RE.search(text):
        return "dialog", "dialog_detected"
    if _BUSY_RE.search(text):
        return "busy", "agent_busy"
    if _SHELL_RE.match(lines[-1]):
        return "shell", "shell_prompt"
    composer = _composer_text(lines)
    if composer is not None:
        return ("idle", "empty_composer") if composer.lower() in _PLACEHOLDERS else ("draft", "existing_draft")
    return "uncertain", "no_idle_composer"


def _find_echo_end(lines: Sequence[str], payload_s: str, token: str | None) -> int:
    """Return index of the last line of the (possibly wrapped) payload echo, or -1."""
    if not payload_s:
        return -1
    norm_payload = " ".join(payload_s.split())
    contents = [(m.group(1).strip() if (m := _COMPOSER_RE.match(ln)) else ln.strip()) for ln in lines]
    for i, content in enumerate(contents):
        if content == payload_s or (token and token in content and len(content) <= len(payload_s) + 8):
            return i
        if content and not _RESPONSE_MARKER_RE.search(lines[i]):
            acc = content
            for j in range(i + 1, min(i + 4, len(contents))):
                nxt = contents[j]
                if not nxt or _RESPONSE_MARKER_RE.search(lines[j]):
                    break
                acc = " ".join((acc + " " + nxt).split())
                if acc == norm_payload:
                    return j
                if len(acc) > len(norm_payload):
                    break
    return -1


def _has_correlated_pickup(
    before: str, after: str, expected_text: str, receipt_id: str | None = None
) -> bool:
    """True only when a post-echo response line contains the exact ``receipt_id``."""
    if not after.strip() or after.strip() == before.strip():
        return False
    after_lines = _tail(after, 25)
    composer = _composer_text(after_lines)
    if composer is not None and composer.lower() not in _PLACEHOLDERS:
        return False
    before_lines = _tail(before, 25)
    if before_lines and after_lines[: len(before_lines)] == before_lines:
        new_lines = after_lines[len(before_lines):]
    else:
        bset = set(before_lines)
        new_lines = [ln for ln in after_lines if ln not in bset]
    if not new_lines:
        return False

    rid = (receipt_id or "").strip() or extract_receipt_id(expected_text)
    if not rid:
        # Fail closed: never fall back to arbitrary keyword or sender-tag overlap.
        return False

    token = f"[steer-id:{rid}]"
    rid_re = re.compile(rf"(?<![0-9A-Za-z_-]){re.escape(rid)}(?![0-9A-Za-z_-])")
    payload_s = expected_text.strip()
    echo_idx = _find_echo_end(new_lines, payload_s, token)
    candidate_lines = new_lines[echo_idx + 1:] if echo_idx >= 0 else new_lines

    for ln in candidate_lines:
        stripped = ln.strip()
        if not stripped or _COMPOSER_RE.match(ln):
            continue
        if stripped == payload_s or _FOOTER_RE.search(stripped) or _NOISE_LINE_RE.search(stripped):
            continue
        if rid_re.search(stripped):
            return True
    return False


def _exact_unsent_in_composer(screen: str, payload: str) -> bool:
    composer = _composer_text(_tail(screen, 15))
    return composer is not None and composer == payload.strip()


def _write_private_brief(message: str, brief_dir: Path | str | None = None) -> str:
    root = Path(brief_dir) if brief_dir is not None else DEFAULT_BRIEF_DIR
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    path = root / f"brief-{uuid.uuid4().hex[:12]}.txt"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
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
    return str(path)


def cleanup_brief_file(path: str | None) -> None:
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def _one_line(text: str) -> str:
    return " ".join(text.replace("\r", " ").replace("\n", " ").split())


def _capture(target: TargetRef, *, cmux_bin: str, runner: Runner, lines: int, timeout: int) -> tuple[bool, str]:
    proc = _run_cmux(
        ["capture-pane", "--workspace", target.workspace, "--surface", target.surface, "--scrollback", "--lines", str(lines)],
        cmux_bin=cmux_bin, runner=runner, timeout=timeout,
    )
    return (proc.returncode == 0, proc.stdout or "" if proc.returncode == 0 else (proc.stderr or "").strip())


def _retry_enter_blocker(screen: str, payload: str) -> str | None:
    lines = _tail(screen, 15)
    if not lines:
        return "empty_screen"
    tail_text = "\n".join(lines)
    if _DIALOG_RE.search(tail_text):
        return "dialog_present"
    if _QUEUED_RE.search(tail_text):
        return "target_queued"
    if _BUSY_RE.search(tail_text):
        return "target_busy"
    if _SHELL_RE.match(lines[-1]):
        return "shell_prompt"
    if not _exact_unsent_in_composer(screen, payload):
        return "composer_mismatch"
    return None


def _maybe_retry_enter(
    target: TargetRef, payload: str, before_screen: str, observed_screen: str,
    *, enter_sent: int, brief_path: str | None, expected_role: str | None = None,
    receipt_id: str | None = None, cmux_bin: str, runner: Runner, sleeper: Sleeper | None,
    settle_seconds: float, capture_lines: int, timeout: int, cleanup_on_delivery: bool,
) -> DeliveryResult:
    rid = (receipt_id or "").strip() or extract_receipt_id(payload) or ""
    if enter_sent >= 2:
        return DeliveryResult("uncertain", "submitted_uncertain", target.workspace, target.surface,
                              "retry_budget_exhausted", enter_sent, payload, brief_path, before_screen, rid)
    blocker = _retry_enter_blocker(observed_screen, payload)
    if blocker is not None:
        return DeliveryResult("uncertain", f"retry_blocked_{blocker}", target.workspace, target.surface,
                              blocker, enter_sent, payload, brief_path, before_screen, rid)
    target_now, why_now = resolve_target(target.surface, workspace=target.workspace, expected_role=expected_role,
                                         cmux_bin=cmux_bin, runner=runner, timeout=timeout)
    if target_now is None or target_now.workspace != target.workspace or target_now.surface != target.surface:
        return DeliveryResult("uncertain", why_now if target_now is None else "stale_target",
                              target.workspace, target.surface, "", enter_sent, payload, brief_path, before_screen, rid)
    ok_now, fresh_screen = _capture(target_now, cmux_bin=cmux_bin, runner=runner, lines=capture_lines, timeout=timeout)
    if not ok_now:
        return DeliveryResult("uncertain", "post_send_unreadable", target_now.workspace, target_now.surface,
                              fresh_screen, enter_sent, payload, brief_path, before_screen, rid)
    if _has_correlated_pickup(before_screen, fresh_screen, payload, receipt_id=rid):
        if cleanup_on_delivery:
            cleanup_brief_file(brief_path)
        return DeliveryResult("delivered", "pickup_verified_reconciled", target_now.workspace, target_now.surface,
                              "", enter_sent, payload, brief_path, before_screen, rid, verified=True)
    blocker_now = _retry_enter_blocker(fresh_screen, payload)
    if blocker_now is not None:
        return DeliveryResult("uncertain", f"retry_blocked_{blocker_now}", target_now.workspace, target_now.surface,
                              blocker_now, enter_sent, payload, brief_path, before_screen, rid)
    retry = _run_cmux(
        ["send-key", "--workspace", target_now.workspace, "--surface", target_now.surface, "enter"],
        cmux_bin=cmux_bin, runner=runner, timeout=timeout,
    )
    enter_sent += 1
    if retry.returncode != 0:
        return DeliveryResult("uncertain", "retry_enter_failed", target_now.workspace, target_now.surface,
                              (retry.stderr or retry.stdout or "").strip(), enter_sent, payload, brief_path, before_screen, rid)
    if settle_seconds > 0:
        (sleeper or time.sleep)(settle_seconds)
    ok_r, r_screen = _capture(target_now, cmux_bin=cmux_bin, runner=runner, lines=capture_lines, timeout=timeout)
    if ok_r and _has_correlated_pickup(before_screen, r_screen, payload, receipt_id=rid):
        if cleanup_on_delivery:
            cleanup_brief_file(brief_path)
        return DeliveryResult("delivered", "pickup_verified_after_retry_enter", target_now.workspace, target_now.surface,
                              "", enter_sent, payload, brief_path, before_screen, rid, verified=True)
    return DeliveryResult("uncertain", "unsubmitted_after_retry", target_now.workspace, target_now.surface,
                          "", enter_sent, payload, brief_path, before_screen, rid)


def reconcile(
    surface: str,
    payload: str,
    *,
    workspace: str | None = None,
    expected_role: str | None = None,
    before_screen: str = "",
    enter_sent: int = 1,
    brief_path: str | None = None,
    receipt_id: str | None = None,
    cmux_bin: str = DEFAULT_CMUX_BIN,
    runner: Runner = subprocess.run,
    sleeper: Sleeper | None = None,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    capture_lines: int = DEFAULT_CAPTURE_LINES,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    cleanup_on_delivery: bool = True,
) -> DeliveryResult:
    """Reconcile a previously submitted ``uncertain`` delivery without retyping."""
    rid = (receipt_id or "").strip() or extract_receipt_id(payload) or ""
    target, why = resolve_target(surface, workspace=workspace, expected_role=expected_role,
                                 cmux_bin=cmux_bin, runner=runner, timeout=timeout)
    if target is None:
        return DeliveryResult("uncertain", why, workspace, surface, "", enter_sent, payload, brief_path, before_screen, rid)
    ok, screen = _capture(target, cmux_bin=cmux_bin, runner=runner, lines=capture_lines, timeout=timeout)
    if not ok:
        return DeliveryResult("uncertain", "post_send_unreadable", target.workspace, target.surface,
                              screen, enter_sent, payload, brief_path, before_screen, rid)
    if _has_correlated_pickup(before_screen, screen, payload, receipt_id=rid):
        if cleanup_on_delivery:
            cleanup_brief_file(brief_path)
        return DeliveryResult("delivered", "pickup_verified_reconciled", target.workspace, target.surface,
                              "", enter_sent, payload, brief_path, before_screen, rid, verified=True)
    return _maybe_retry_enter(
        target, payload, before_screen, screen, enter_sent=enter_sent, brief_path=brief_path,
        expected_role=expected_role, receipt_id=rid, cmux_bin=cmux_bin, runner=runner, sleeper=sleeper,
        settle_seconds=settle_seconds, capture_lines=capture_lines, timeout=timeout,
        cleanup_on_delivery=cleanup_on_delivery,
    )


def steer(
    surface: str,
    message: str,
    *,
    workspace: str | None = None,
    expected_role: str | None = None,
    sender: str = "",
    receipt_id: str | None = None,
    brief_dir: Path | str | None = None,
    cleanup_on_delivery: bool = True,
    cmux_bin: str = DEFAULT_CMUX_BIN,
    runner: Runner = subprocess.run,
    sleeper: Sleeper | None = None,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    capture_lines: int = DEFAULT_CAPTURE_LINES,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_inline_chars: int = MAX_INLINE_CHARS,
) -> DeliveryResult:
    """Safely deliver one message under the canonical cmux-steer contract."""
    raw_msg = (message or "").strip()
    if not raw_msg:
        return DeliveryResult("skipped", "empty_message")

    target, why = resolve_target(surface, workspace=workspace, expected_role=expected_role,
                                 cmux_bin=cmux_bin, runner=runner, timeout=timeout)
    if target is None:
        return DeliveryResult("skipped", why, workspace, surface)
    ok_before, before_screen = _capture(target, cmux_bin=cmux_bin, runner=runner, lines=capture_lines, timeout=timeout)
    if not ok_before:
        return DeliveryResult("failed", "screen_unreadable", target.workspace, target.surface, before_screen)
    state, detail = classify_screen(before_screen)
    if state == "busy":
        return DeliveryResult("pending_retry", "unsent_busy", target.workspace, target.surface, detail)
    if state != "idle":
        reasons = {"draft": "existing_draft", "shell": "shell_prompt", "dialog": "dialog_present"}
        return DeliveryResult("skipped", reasons.get(state, "uncertain_state"), target.workspace, target.surface, detail)

    rid = (receipt_id or "").strip() or make_receipt_id()
    token = f"[steer-id:{rid}]"
    prefix = f"[{_one_line(sender)}] " if sender else ""
    full_text = f"{prefix}{raw_msg}" if prefix else raw_msg
    brief_path: str | None = None
    inline_candidate = _one_line(f"{token} {full_text}")
    if "\n" in full_text or "\r" in full_text or len(inline_candidate) > max_inline_chars:
        brief_path = _write_private_brief(f"{token}\n{full_text}", brief_dir=brief_dir)
        payload = _one_line(f"{token} {prefix}Read brief at {brief_path} and reply with {token}.")
        if len(payload) > max_inline_chars:
            payload = _one_line(f"{token} Read brief at {brief_path}")
    else:
        payload = inline_candidate

    # TOCTOU guard: re-verify destination/role and readiness immediately before typing.
    target2, why2 = resolve_target(target.surface, workspace=target.workspace, expected_role=expected_role,
                                   cmux_bin=cmux_bin, runner=runner, timeout=timeout)
    if target2 is None or target2.workspace != target.workspace or target2.surface != target.surface:
        return DeliveryResult("skipped", why2 if target2 is None else "stale_target",
                              target.workspace, target.surface, brief_path=brief_path)
    ok_recheck, recheck_screen = _capture(target2, cmux_bin=cmux_bin, runner=runner, lines=capture_lines, timeout=timeout)
    if not ok_recheck:
        return DeliveryResult("failed", "screen_unreadable", target2.workspace, target2.surface,
                              recheck_screen, brief_path=brief_path)
    state2, detail2 = classify_screen(recheck_screen)
    if state2 == "busy":
        return DeliveryResult("pending_retry", "unsent_busy", target2.workspace, target2.surface,
                              detail2, brief_path=brief_path)
    if state2 != "idle":
        reasons = {"draft": "existing_draft", "shell": "shell_prompt", "dialog": "dialog_present"}
        return DeliveryResult("skipped", reasons.get(state2, "uncertain_state"),
                              target2.workspace, target2.surface, detail2, brief_path=brief_path)
    before_screen = recheck_screen

    send_proc = _run_cmux(
        ["send", "--workspace", target2.workspace, "--surface", target2.surface, "--", payload],
        cmux_bin=cmux_bin, runner=runner, timeout=timeout,
    )
    if send_proc.returncode != 0:
        return DeliveryResult("uncertain", "send_uncertain", target2.workspace, target2.surface,
                              (send_proc.stderr or send_proc.stdout or "").strip(), 0, payload, brief_path, before_screen, rid)
    enter_proc = _run_cmux(
        ["send-key", "--workspace", target2.workspace, "--surface", target2.surface, "enter"],
        cmux_bin=cmux_bin, runner=runner, timeout=timeout,
    )
    enter_sent = 1
    if enter_proc.returncode != 0:
        return DeliveryResult("uncertain", "enter_uncertain", target2.workspace, target2.surface,
                              (enter_proc.stderr or enter_proc.stdout or "").strip(), enter_sent, payload, brief_path, before_screen, rid)
    if settle_seconds > 0:
        (sleeper or time.sleep)(settle_seconds)
    ok_after, after_screen = _capture(target2, cmux_bin=cmux_bin, runner=runner, lines=capture_lines, timeout=timeout)
    if not ok_after:
        return DeliveryResult("uncertain", "post_send_unreadable", target2.workspace, target2.surface,
                              after_screen, enter_sent, payload, brief_path, before_screen, rid)
    if _has_correlated_pickup(before_screen, after_screen, payload, receipt_id=rid):
        if cleanup_on_delivery:
            cleanup_brief_file(brief_path)
        return DeliveryResult("delivered", "pickup_verified", target2.workspace, target2.surface,
                              "", enter_sent, payload, brief_path, before_screen, rid, verified=True)
    return _maybe_retry_enter(
        target2, payload, before_screen, after_screen, enter_sent=enter_sent, brief_path=brief_path,
        expected_role=expected_role, receipt_id=rid, cmux_bin=cmux_bin, runner=runner, sleeper=sleeper,
        settle_seconds=settle_seconds, capture_lines=capture_lines, timeout=timeout,
        cleanup_on_delivery=cleanup_on_delivery,
    )


def steer_batch(targets: Sequence[str], message: str, **kwargs) -> dict[str, DeliveryResult]:
    """Deliver ``message`` independently to each target, isolating outcomes."""
    return {target: steer(target, message, **kwargs) for target in targets}
