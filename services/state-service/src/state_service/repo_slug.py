"""Repository name slugification (ADR-046).

``repositories.name`` doubles as the on-disk directory name under the
project root (``/clones/<project_id>/<name>`` and the VM task dir), so it
must be filesystem-safe: no path separators, no leading dots (hidden
directories / ``..`` traversal), never empty, capped at the column width.

Single source of truth for both the ``AddRepository`` write path and the
033 backfill migration (alembic ``env.py`` already imports app modules).
"""

from __future__ import annotations

import re

_MAX_NAME_LEN = 255
_SAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]+")
_FALLBACK_NAME = "repo"


def slugify_repo_name(raw: str, *, fallback: str = "") -> str:
    """Derive a filesystem-safe repository name from a URL or path.

    Takes the last non-empty path segment of ``raw`` (URL or filesystem
    path), strips a single trailing ``.git``, collapses unsafe characters
    to ``-`` and strips leading dots/dashes. ``local://`` URLs carry no
    meaningful segment, so they resolve straight to ``fallback``. When
    everything else yields nothing, returns ``"repo"``.
    """
    candidate = ""
    if raw and not raw.startswith("local://"):
        segments = [s for s in re.split(r"[/\\]+", raw) if s]
        if segments:
            candidate = segments[-1]
            if candidate.endswith(".git"):
                candidate = candidate[: -len(".git")]
    for attempt in (candidate, fallback, _FALLBACK_NAME):
        slug = _SAFE_CHARS.sub("-", attempt).strip(".-")
        if slug:
            return slug[:_MAX_NAME_LEN]
    return _FALLBACK_NAME


def dedupe_repo_name(name: str, existing: set[str]) -> str:
    """Return ``name`` or the first free ``name-N`` (N >= 2) variant.

    Suffixing trims the base so the result never exceeds the column width.
    """
    if name not in existing:
        return name
    n = 2
    while True:
        suffix = f"-{n}"
        deduped = name[: _MAX_NAME_LEN - len(suffix)] + suffix
        if deduped not in existing:
            return deduped
        n += 1
