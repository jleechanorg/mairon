"""Fail-closed local file validation for Dot Aside attachments."""

from __future__ import annotations

import hashlib
from pathlib import Path
import stat

MAX_ATTACHMENT_BYTES = 20_000_000
ATTACHMENT_SIZE_ERROR_TEXT = "Attachments must be 20 MB or smaller"


class AttachmentError(ValueError):
    """Expected fail-closed validation error carrying a DOT_ASIDE error code."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


def validate_local_attachment(path: str | Path) -> dict:
    """Validate a local attachment file for existence, type, readability, and 20 MB limit."""
    target = Path(path).expanduser()
    try:
        info = target.stat()
    except OSError as exc:
        raise AttachmentError("ATTACH_MISSING", "attachment file does not exist") from exc
    if not stat.S_ISREG(info.st_mode):
        raise AttachmentError("ATTACH_NOT_FILE", "attachment path is not a regular file")
    resolved = target.resolve()
    try:
        with resolved.open("rb") as handle:
            data = handle.read(MAX_ATTACHMENT_BYTES + 1)
    except OSError as exc:
        raise AttachmentError("ATTACH_UNREADABLE", "attachment file is not readable") from exc
    if not data:
        raise AttachmentError("ATTACH_EMPTY", "attachment file is empty")
    if len(data) > MAX_ATTACHMENT_BYTES:
        raise AttachmentError(
            "ATTACH_TOO_LARGE",
            f"attachment exceeds {MAX_ATTACHMENT_BYTES} bytes",
        )
    return {
        "path": str(resolved),
        "name": resolved.name,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "data": data,
    }
