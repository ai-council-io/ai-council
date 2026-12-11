"""``CopyAttachment`` op handler (T6.10.h, ADR-025).

Council pushes an attachment file to the agent so the runner can cite
it in the next ``RunPromptRequest.attachments``. Bytes arrive verbatim
in :class:`CopyAttachmentRequest.content`; the handler:

  1. Validates ``task_id`` (regex-whitelisted, see other handlers).
  2. Validates the size envelope (defensive cap; api-gateway enforces
     the canonical limit at the trust boundary — see ``T6.10.h`` design
     note in ``council_agent.proto``).
  3. Sanitises ``original_filename`` — strips path components, rejects
     empty or all-control-character names, truncates over 200 chars.
  4. Resolves and creates ``<work_dir>/task-<task_id>/.attachments/``
     with mode 0o700 (no group/world access — attachments may carry
     PII and the directory is per-VM, per-task).
  5. Generates a unique on-disk name ``<uuid8>-<sanitised>`` so two
     uploads of ``screenshot.png`` don't collide.
  6. Writes bytes via ``Path.write_bytes`` (atomic enough for a single
     blob — no partial-state recovery to manage).

The returned :class:`CopyAttachmentResponse.path` is absolute so the
runner can hand it to the vendor CLI without resolving relative paths
against an unknown cwd.

Path-traversal guards: same two-layer pattern as ``delete_task`` /
``get_diff`` (regex on ``task_id`` + post-resolve containment check
against ``work_dir``).
"""
from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    CopyAttachmentRequest,
    CopyAttachmentResponse,
)

from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)


# Defensive size cap. api-gateway is authoritative (25 MB at the upload
# edge); this is half that so a misbehaving caller is rejected loudly
# rather than silently writing oversized files into task dirs.
_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB

# Truncation cap for sanitised filenames. Long enough to keep most
# real-world names readable, short enough that the resulting on-disk
# name (uuid prefix + dash + filename) stays well within typical
# filesystem limits (255 bytes on ext4).
_MAX_FILENAME_LEN = 200

# Filenames are restricted to the printable ASCII subset that POSIX
# tooling handles without quoting surprises. Spaces are allowed — the
# UI surfaces them faithfully — but separators and shell metas are
# replaced with `_`.
_FILENAME_REPLACE_RE = re.compile(r"[^A-Za-z0-9._\- ]")


@dataclass
class CopyAttachmentOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: CopyAttachmentResponse
    error: str = ""


def _sanitise_filename(raw: str) -> str:
    """Strip path components, normalise to NFC, replace hostile chars.

    Empty / all-stripped result returns ``""`` — caller treats that as
    a validation failure.
    """
    if not raw:
        return ""
    # Strip both POSIX and Windows path components — uploads from a
    # browser may carry either separator depending on OS.
    last = max(raw.rfind("/"), raw.rfind("\\"))
    if last >= 0:
        raw = raw[last + 1 :]
    raw = unicodedata.normalize("NFC", raw)
    # Replace anything outside the conservative whitelist with `_`.
    sanitised = _FILENAME_REPLACE_RE.sub("_", raw)
    # Trim leading dots so the file isn't a hidden file inside the
    # `.attachments` dir; `..` collapses to empty after replacement
    # but the leading-dot strip is still defensive.
    sanitised = sanitised.lstrip(".")
    if len(sanitised) > _MAX_FILENAME_LEN:
        # Preserve the extension when truncating — the runner / model
        # uses extension hints separately from mime_type and a
        # truncated `.png` would surface as `application/octet-stream`
        # to mime sniffers.
        dot = sanitised.rfind(".")
        if dot > 0 and len(sanitised) - dot < 16:
            head = sanitised[:dot]
            ext = sanitised[dot:]
            sanitised = head[: _MAX_FILENAME_LEN - len(ext)] + ext
        else:
            sanitised = sanitised[:_MAX_FILENAME_LEN]
    return sanitised.strip()


async def copy_attachment(
    request: CopyAttachmentRequest,
    *,
    work_dir: Path,
) -> CopyAttachmentOutcome:
    """Write the attachment bytes inside the task's stand directory."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(), error=task_id_err,
        )

    sanitised = _sanitise_filename(request.original_filename)
    if not sanitised:
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(),
            error="original_filename is required (empty after sanitisation)",
        )

    if not request.content:
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(), error="content is required (empty payload)",
        )
    size = len(request.content)
    if size > _MAX_BYTES:
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(),
            error=(
                f"attachment size {size} bytes exceeds agent-side cap of "
                f"{_MAX_BYTES} bytes"
            ),
        )

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(),
            error=(
                f"refusing to write attachment: target {target_dir} resolved "
                f"outside work_dir {work_dir_resolved}"
            ),
        )
    if not target_dir.exists():
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(),
            error=f"task directory does not exist: {target_dir}",
        )

    attachments_dir = target_dir / ".attachments"
    try:
        attachments_dir.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(),
            error=f"failed to create .attachments dir: {exc}",
        )

    # Re-check containment after .mkdir — defence-in-depth in case the
    # task directory was a symlink that pointed outside work_dir at
    # mkdir time. Resolve again on the leaf.
    on_disk_name = f"{uuid.uuid4().hex[:8]}-{sanitised}"
    target_path = (attachments_dir / on_disk_name).resolve()
    try:
        target_path.relative_to(work_dir_resolved)
    except ValueError:
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(),
            error=(
                f"refusing to write attachment: leaf {target_path} resolved "
                f"outside work_dir {work_dir_resolved}"
            ),
        )

    try:
        target_path.write_bytes(request.content)
    except OSError as exc:
        return CopyAttachmentOutcome(
            CopyAttachmentResponse(),
            error=f"failed to write attachment: {exc}",
        )

    logger.info(
        "CopyAttachment: stored",
        task_id=request.task_id,
        on_disk_name=on_disk_name,
        size_bytes=size,
        mime_type=request.mime_type or "(unset)",
    )

    return CopyAttachmentOutcome(
        CopyAttachmentResponse(
            path=str(target_path),
            stored_filename=on_disk_name,
            size_bytes=size,
        ),
    )


__all__ = [
    "CopyAttachmentOutcome",
    "copy_attachment",
]
