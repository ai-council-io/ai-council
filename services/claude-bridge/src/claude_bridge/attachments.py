"""Files a person attaches to an AI-chat message: staged for the model, described for history."""

from __future__ import annotations

import base64
import os
import re
import uuid
from pathlib import Path
from typing import Any

import structlog

logger = structlog.get_logger(__name__)

# Permissive extension whitelist for derived filenames.  Anything
# outside this set is replaced with ``bin`` — keeps the resulting
# path strictly under the attachment directory and prevents path
# injection (`..`, slashes, NUL) without rejecting legitimate use.
# The actual MIME the model sees is still the client-supplied one;
# this only governs the suffix appended to a UUID for storage.
_SAFE_EXT_RE = re.compile(r"^[A-Za-z0-9]{1,8}$")


def safe_extension(name: str, mime_type: str) -> str:
    r"""Pick a storage-safe extension for an attachment.

    Strategy:
      1. ``name``'s suffix after the final dot, if it matches the
         whitelist regex.  Lowercased.
      2. The right-hand side of ``mime_type`` split on ``/``, if
         the same regex accepts it.
      3. Fallback ``"bin"``.

    Both inputs are user-controlled; both go through the regex
    filter so any path-traversal payload (``..``, ``/``, ``\``,
    NUL, etc.) is rejected.  See N1 in the chat audit follow-up
    changelog.
    """
    if "." in name:
        candidate = name.rsplit(".", 1)[-1].lower()
        if _SAFE_EXT_RE.fullmatch(candidate):
            return candidate
    if "/" in mime_type:
        candidate = mime_type.rsplit("/", 1)[-1].lower()
        if _SAFE_EXT_RE.fullmatch(candidate):
            return candidate
    return "bin"


def save_attachment(attachment: dict, att_dir: str) -> tuple[str, str, str]:
    """Decode a base64-encoded attachment and stage it in *att_dir*.

    Returns (path, mime_type, name).

    ``att_dir`` is a parameter rather than a literal because the sweep in
    :meth:`SessionManager.cleanup_stale_attachments` deletes from the same
    directory: both read ``BridgeSettings.attachments_dir``, so they cannot
    drift onto two different paths. Its default is under the bridge's own
    state root, NOT the shared temp directory — a fixed name there can be
    created first by any other local account, and the ``mkdir`` below would
    follow that symlink with a person's chat uploads (``python:S5443``).

    Security: ``name`` is never used as part of the filesystem path;
    only as a label propagated back to the model.  The on-disk
    filename is ``{uuid4}.{safe-ext}``.  ``safe_extension`` rejects
    any ext containing ``/``, ``..``, NUL, or non-alphanumeric
    characters — closing the path-traversal hole that previously let
    a hostile ``name`` write outside the attachment dir (audit
    finding N1).
    """
    data = base64.b64decode(attachment["data"])
    mime_type = attachment.get("mime_type", "application/octet-stream")
    name = attachment.get("name", "attachment")
    ext = safe_extension(name, mime_type)
    # 0700: a chat upload is private to the person who sent it, and the
    # default 0755 hands every other local account a read.
    Path(att_dir).mkdir(parents=True, mode=0o700, exist_ok=True)
    path = os.path.join(att_dir, f"{uuid.uuid4()}.{ext}")
    # Defence in depth: assert the resolved path is strictly inside
    # the attachment directory even after symlinks / `..` collapse.
    # Should be tautological after the regex above; the assert catches
    # any future regression in ``safe_extension``.
    if os.path.commonpath([os.path.realpath(path), os.path.realpath(att_dir)]) != os.path.realpath(att_dir):
        raise ValueError(f"refusing to write attachment outside {att_dir}: {path}")
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    # Verify the file landed on disk
    actual_size = os.path.getsize(path)
    if actual_size != len(data):
        logger.error(
            "Attachment size mismatch after write",
            path=path, expected=len(data), actual=actual_size,
        )
    logger.debug("Saved attachment", path=path, mime_type=mime_type, name=name, size=len(data))
    return path, mime_type, name


def save_attachments(attachments: list[dict] | None, att_dir: str) -> list[tuple[str, str, str]]:
    """Stage every attachment of a message that carries its bytes."""
    if not attachments or not isinstance(attachments, list):
        return []
    return [
        save_attachment(att, att_dir)
        for att in attachments if isinstance(att, dict) and "data" in att
    ]


def attachment_descriptors(
    attachments_data: list[dict] | None,
) -> list[dict[str, Any]]:
    """Lightweight attachment descriptors for history (no base64 payload).

    The raw base64 is saved to a temp file for the model to read this turn;
    persisting it would bloat the row, so history keeps only enough to render
    a "📎 name" chip when the transcript is reloaded.
    """
    out: list[dict[str, Any]] = []
    if attachments_data and isinstance(attachments_data, list):
        for att in attachments_data:
            if isinstance(att, dict):
                out.append({
                    "name": att.get("name", "attachment"),
                    "mime_type": att.get("mime_type", ""),
                    "type": att.get("type", ""),
                    "size": att.get("size", 0),
                })
    return out
