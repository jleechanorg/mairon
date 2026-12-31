"""Dedicated Claude Duet credit parser, identity check, and boundary evaluator.

Mirrors extensions/duet-auto-approve/credit.js and design §Pinned examples.
Stdlib only; never retains raw page text, cookies, or account identifiers.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any

USAGE_URL = "https://claude.ai/settings/usage"
USAGE_LANDING_URL = "https://claude.ai/new#settings/usage"
DEFAULT_CAP_CENTS = 49500
MAX_AGE_SECONDS = 60

_HEADING_RE = re.compile(r"^claude duet credit$", re.IGNORECASE)
_PLAN_FALLBACK_RE = re.compile(r"claude duet is using your plan", re.IGNORECASE)
_MONEY_LINE_RE = re.compile(
    r"^\$(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*/\s*\$(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s+used$",
    re.IGNORECASE,
)
_CONTINUATION_RE = re.compile(r"used up|resets", re.IGNORECASE)
_INVISIBLE_RE = re.compile(r"[\u200b-\u200d\u2060\ufeff]")


def _is_non_neg_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _is_valid_age(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value) and 0 <= value < MAX_AGE_SECONDS


def _parse_observed_at(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) and value >= 0 else None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
            parsed = dt.datetime.fromisoformat(iso)
            if parsed.tzinfo is None:
                return None
            return parsed.timestamp()
        except ValueError:
            return None
    return None


def _parse_dollars_to_cents(raw: str) -> int | None:
    if not isinstance(raw, str):
        return None
    clean = raw.replace(",", "").strip()
    m = re.fullmatch(r"(\d+)(?:\.(\d{1,2}))?", clean)
    if not m:
        return None
    dollars = int(m.group(1))
    cents = int(m.group(2).ljust(2, "0")) if m.group(2) else 0
    return dollars * 100 + cents


def parse_usage_section(raw_text: str) -> dict[str, Any]:
    """Parse only the dedicated 'Claude Duet credit' section."""
    empty = {"found": False, "spentCents": None, "grantCents": None, "planFallback": False}
    if not isinstance(raw_text, str) or not raw_text.strip():
        return empty
    lines = [
        re.sub(r"\s+", " ", _INVISIBLE_RE.sub("", line)).strip()
        for line in raw_text.splitlines()
    ]
    lines = [line for line in lines if line]
    start = next((i for i, line in enumerate(lines) if _HEADING_RE.match(line)), -1)
    if start < 0:
        return empty
    money_matches: list[tuple[int, int]] = []
    plan_fallback = False
    for line in lines[start + 1 :]:
        if _PLAN_FALLBACK_RE.search(line):
            plan_fallback = True
            continue
        m = _MONEY_LINE_RE.match(line)
        if m:
            spent = _parse_dollars_to_cents(m.group(1))
            grant = _parse_dollars_to_cents(m.group(2))
            if spent is None or grant is None:
                return empty
            money_matches.append((spent, grant))
            continue
        if _CONTINUATION_RE.search(line):
            continue
        # Stop at the next heading/unrelated line even if no money line was found yet.
        if money_matches or line.endswith("...") is False:
            break
    if len(money_matches) != 1:
        return empty
    spent_cents, grant_cents = money_matches[0]
    return {
        "found": True,
        "spentCents": spent_cents,
        "grantCents": grant_cents,
        "planFallback": plan_fallback,
    }


def same_identity(a: Any, b: Any) -> bool:
    """Require non-empty strict equality on both account and workspace."""
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    for key in ("account", "workspace"):
        va, vb = a.get(key), b.get(key)
        if not isinstance(va, str) or not va.strip():
            return False
        if not isinstance(vb, str) or not vb.strip():
            return False
        if va.strip() != vb.strip():
            return False
    return True


def evaluate_credit(payload: dict[str, Any] | None, *, now: float | None = None) -> dict[str, Any]:
    """Precedence: hold > automatic pause > validity > exhaustion > available.

    When ``now`` is supplied, age is computed strictly from ``observedAt`` against
    ``now`` and static ``ageSeconds`` is never trusted.
    """
    if not isinstance(payload, dict):
        return {"allow": False, "reason": "unknown"}
    if payload.get("held") is True:
        return {"allow": False, "reason": "held"}
    automatic = payload.get("automatic") is not False
    if automatic and payload.get("enabled") is False:
        return {"allow": False, "reason": "paused"}
    if payload.get("sameAccount") is not True:
        return {"allow": False, "reason": "unknown"}
    if now is not None:
        observed_ts = _parse_observed_at(payload.get("observedAt"))
        if observed_ts is None or isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            return {"allow": False, "reason": "unknown"}
        age_seconds = float(now) - observed_ts
    else:
        age_seconds = payload.get("ageSeconds")
    if not _is_valid_age(age_seconds):
        return {"allow": False, "reason": "unknown"}
    grant = payload.get("grantCents")
    spent = payload.get("spentCents")
    if not _is_non_neg_int(grant) or grant <= 0:
        return {"allow": False, "reason": "unknown"}
    if not _is_non_neg_int(spent) or spent > grant:
        return {"allow": False, "reason": "unknown"}
    plan_fallback = payload.get("planFallback")
    if not isinstance(plan_fallback, bool):
        return {"allow": False, "reason": "unknown"}
    cap = DEFAULT_CAP_CENTS
    if "capCents" in payload and payload["capCents"] is not None:
        if not _is_non_neg_int(payload["capCents"]):
            return {"allow": False, "reason": "unknown"}
        cap = payload["capCents"]
    elif "capCents" in payload and payload["capCents"] is None:
        return {"allow": False, "reason": "unknown"}
    effective_cap = min(grant, cap, DEFAULT_CAP_CENTS)
    if plan_fallback or spent >= effective_cap:
        return {"allow": False, "reason": "exhausted"}
    return {"allow": True, "reason": "available"}


def duet_seat_state(probe: dict[str, Any] | None, *, held: bool = False, now: float | None = None) -> str:
    """Map a live Duet credit probe to a Mairon seat state without rewriting human hold."""
    if held:
        return "held"
    if not isinstance(probe, dict):
        return "unknown"
    effective_held = bool(held or probe.get("held") is True)
    decision = evaluate_credit({**probe, "held": effective_held, "automatic": True}, now=now)
    if decision["allow"]:
        return "idle"
    if decision["reason"] in ("held", "exhausted", "paused"):
        return "held"
    return "unknown"
