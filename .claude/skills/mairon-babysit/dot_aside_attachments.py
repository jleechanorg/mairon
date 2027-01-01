"""Fail-closed validation and signed-GCS fallback helpers for Dot Aside attachments."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
from urllib.parse import parse_qs, urlsplit

MAX_ATTACHMENT_BYTES = 20_000_000
MAX_SIGNED_URL_TTL_SECONDS = 3600
MIN_SIGNED_URL_REMAINING_SECONDS = 1
CLOCK_SKEW_SECONDS = 60
ATTACHMENT_SIZE_ERROR_TEXT = "Attachments must be 20 MB or smaller"

_ALLOWED_GCS_HOSTS = ("storage.googleapis.com", "storage.cloud.google.com")
_BUCKET_SUBDOMAIN_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9._-]{1,61}[a-z0-9])?\.storage\.googleapis\.com$"
)
_V4_DATE_RE = re.compile(r"^\d{8}T\d{6}Z$")
_CONTROL_OR_SPACE_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_PUBLIC_ACL_VALUES = {"public-read", "public-read-write", "allusers", "allauthenticatedusers"}
_V4_REQUIRED = (
    "x-goog-algorithm",
    "x-goog-credential",
    "x-goog-date",
    "x-goog-expires",
    "x-goog-signature",
)
_V2_REQUIRED = ("googleaccessid", "expires", "signature")


class AttachmentError(ValueError):
    """Expected fail-closed validation error carrying a DOT_ASIDE error code."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_local_attachment(path: str | Path) -> dict:
    """Validate a local attachment file for existence, type, readability, and 20 MB limit."""
    target = Path(path).expanduser()
    try:
        info = target.stat()
    except OSError as exc:
        raise AttachmentError("ATTACH_MISSING", "attachment file does not exist") from exc
    if not stat.S_ISREG(info.st_mode):
        raise AttachmentError("ATTACH_NOT_FILE", "attachment path is not a regular file")
    if info.st_size <= 0:
        raise AttachmentError("ATTACH_EMPTY", "attachment file is empty")
    if info.st_size > MAX_ATTACHMENT_BYTES:
        raise AttachmentError(
            "ATTACH_TOO_LARGE",
            f"attachment exceeds {MAX_ATTACHMENT_BYTES} bytes",
        )
    if not os.access(target, os.R_OK):
        raise AttachmentError("ATTACH_UNREADABLE", "attachment file is not readable")
    resolved = target.resolve()
    return {
        "path": str(resolved),
        "name": resolved.name,
        "size": info.st_size,
        "sha256": _sha256_file(resolved),
    }


def _single_query_map(query: str) -> dict[str, str]:
    parsed = parse_qs(query, keep_blank_values=True, strict_parsing=False)
    normalized: dict[str, str] = {}
    for key, values in parsed.items():
        low = key.lower()
        if low in normalized or len(values) != 1:
            raise AttachmentError("SIGNED_URL_AMBIGUOUS", "duplicate query parameter")
        value = values[0]
        if not value:
            raise AttachmentError("SIGNED_URL_INVALID", "empty query parameter")
        normalized[low] = value
    return normalized


def _is_allowed_gcs_host(hostname: str) -> bool:
    host = hostname.lower()
    if host in _ALLOWED_GCS_HOSTS:
        return True
    return bool(_BUCKET_SUBDOMAIN_RE.fullmatch(host))


def validate_signed_gcs_url(
    url: str,
    *,
    now: float | None = None,
    max_ttl: int = MAX_SIGNED_URL_TTL_SECONDS,
) -> dict:
    """Validate a private, short-lived HTTPS signed GCS URL and return sanitized metadata."""
    if not isinstance(url, str) or not url:
        raise AttachmentError("SIGNED_URL_INVALID", "signed URL is required")
    if _CONTROL_OR_SPACE_RE.search(url):
        raise AttachmentError("SIGNED_URL_INVALID", "signed URL contains whitespace or control chars")
    if max_ttl <= 0:
        raise AttachmentError("SIGNED_URL_TTL_INVALID", "max_ttl must be positive")

    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise AttachmentError("SIGNED_URL_SCHEME", "signed URL must use https")
    if parts.username or parts.password:
        raise AttachmentError("SIGNED_URL_INVALID", "signed URL must not include userinfo")
    if parts.fragment:
        raise AttachmentError("SIGNED_URL_INVALID", "signed URL must not include a fragment")
    hostname = parts.hostname or ""
    if not _is_allowed_gcs_host(hostname):
        raise AttachmentError("SIGNED_URL_HOST", "signed URL host is not an allowed GCS host")
    if parts.port not in (None, 443):
        raise AttachmentError("SIGNED_URL_HOST", "signed URL port must be default 443")
    if not parts.path or parts.path == "/" or parts.path.endswith("/"):
        raise AttachmentError("SIGNED_URL_PATH", "signed URL must reference an object path")
    if not parts.query:
        raise AttachmentError("SIGNED_URL_UNSIGNED", "signed URL is missing signature parameters")

    params = _single_query_map(parts.query)
    for key, val in params.items():
        low_val = val.lower()
        if key in ("acl", "predefinedacl") and low_val in _PUBLIC_ACL_VALUES:
            raise AttachmentError("SIGNED_URL_NOT_PRIVATE", "signed URL declares a public ACL")
        if key in ("public", "is_public") and low_val in ("1", "true", "yes"):
            raise AttachmentError("SIGNED_URL_NOT_PRIVATE", "signed URL declares public access")

    current = datetime.now(timezone.utc).timestamp() if now is None else float(now)

    has_v4 = all(k in params for k in _V4_REQUIRED)
    has_v2 = all(k in params for k in _V2_REQUIRED)
    if has_v4 and has_v2:
        raise AttachmentError("SIGNED_URL_AMBIGUOUS", "signed URL mixes V2 and V4 signatures")
    if has_v4:
        if params["x-goog-algorithm"] != "GOOG4-RSA-SHA256":
            raise AttachmentError("SIGNED_URL_INVALID", "unsupported V4 signing algorithm")
        raw_date = params["x-goog-date"]
        if not _V4_DATE_RE.fullmatch(raw_date):
            raise AttachmentError("SIGNED_URL_INVALID", "invalid X-Goog-Date format")
        try:
            signed_dt = datetime.strptime(raw_date, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError as exc:
            raise AttachmentError("SIGNED_URL_INVALID", "invalid X-Goog-Date value") from exc
        signed_at = signed_dt.timestamp()
        if signed_at > current + CLOCK_SKEW_SECONDS:
            raise AttachmentError("SIGNED_URL_FUTURE", "signed URL timestamp is in the future")
        raw_expires = params["x-goog-expires"]
        if not raw_expires.isdigit():
            raise AttachmentError("SIGNED_URL_TTL_INVALID", "X-Goog-Expires must be integer seconds")
        ttl_seconds = int(raw_expires)
        if ttl_seconds <= 0 or ttl_seconds > max_ttl:
            raise AttachmentError("SIGNED_URL_TTL_INVALID", "signed URL TTL exceeds allowed bound")
        expires_at = signed_at + ttl_seconds
        version = "v4"
    elif has_v2:
        raw_expires = params["expires"]
        if not raw_expires.isdigit():
            raise AttachmentError("SIGNED_URL_TTL_INVALID", "Expires must be epoch seconds")
        expires_at = float(int(raw_expires))
        ttl_seconds = int(expires_at - current)
        if ttl_seconds > max_ttl:
            raise AttachmentError("SIGNED_URL_TTL_INVALID", "signed URL TTL exceeds allowed bound")
        version = "v2"
    else:
        raise AttachmentError("SIGNED_URL_UNSIGNED", "signed URL lacks required signature parameters")

    remaining = expires_at - current
    if remaining < MIN_SIGNED_URL_REMAINING_SECONDS:
        raise AttachmentError("SIGNED_URL_EXPIRED", "signed URL has expired")

    return {
        "scheme": "https",
        "host": hostname.lower(),
        "path": parts.path,
        "version": version,
        "expires_at": int(expires_at),
        "expires_iso": datetime.fromtimestamp(int(expires_at), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "ttl_seconds": ttl_seconds,
        "remaining_seconds": int(remaining),
    }


def format_signed_link_appendix(
    attachment: dict | None,
    signed_url: str,
    metadata: dict,
) -> str:
    """Format a concise private signed-link block for Dot messages."""
    header = "Attachment (private signed GCS link"
    if metadata.get("expires_iso"):
        header += f", expires {metadata['expires_iso']}"
    header += "):"
    lines = [header]
    if attachment is not None:
        lines.append(
            f"- {attachment['name']} ({attachment['size']} bytes, sha256={attachment['sha256']})"
        )
    lines.append(signed_url)
    return "\n".join(lines)


def resolve_attachment_plan(
    attachment_path: str | Path | None = None,
    signed_url: str | None = None,
    *,
    now: float | None = None,
    max_ttl: int = MAX_SIGNED_URL_TTL_SECONDS,
) -> dict | None:
    """Validate attachment inputs and return a structured dispatch plan."""
    if not attachment_path and not signed_url:
        return None
    local = validate_local_attachment(attachment_path) if attachment_path else None
    meta = validate_signed_gcs_url(signed_url, now=now, max_ttl=max_ttl) if signed_url else None
    if local and meta and signed_url:
        return {
            "mode": "upload_with_signed_fallback",
            "path": local["path"],
            "name": local["name"],
            "size": local["size"],
            "sha256": local["sha256"],
            "signedMeta": meta,
            "fallbackText": format_signed_link_appendix(local, signed_url, meta),
        }
    if meta and signed_url:
        return {
            "mode": "signed_gcs_link",
            "path": None,
            "signedMeta": meta,
            "fallbackText": format_signed_link_appendix(None, signed_url, meta),
        }
    assert local is not None
    return {
        "mode": "upload_only",
        "path": local["path"],
        "name": local["name"],
        "size": local["size"],
        "sha256": local["sha256"],
        "signedMeta": None,
        "fallbackText": None,
    }
