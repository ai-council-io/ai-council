"""Text made fit for a PostgreSQL column: NUL bytes removed, an over-long value cut with a visible mark."""

from __future__ import annotations

import logging
from typing import Any

from state_service.models import (
    Base,
)

logger = logging.getLogger(__name__)


def _strip_nul_text(value: str | None) -> str | None:
    """Remove the U+0000 (NUL) code point from a text value.

    PostgreSQL ``text`` columns cannot store a raw NUL byte — asyncpg raises
    ``UntranslatableCharacterError`` and the whole insert fails. NUL carries no
    display meaning in chat content, so stripping it is lossless for readers.
    """
    if value and "\x00" in value:
        return value.replace("\x00", "")
    return value


def _strip_nul_json(value: Any) -> Any:  # noqa: ANN401 — arbitrary JSON-ish tree
    """Recursively strip U+0000 from every string in a JSON-ish structure.

    PostgreSQL ``jsonb`` rejects ``\\u0000`` even as an escape sequence
    (``unsupported Unicode escape sequence``), so every string leaf — and every
    object key — bound for a JSONB column (``payload`` / ``attachments``) must
    be NUL-free. Tool results can inline binary blobs (e.g. a screenshot's PNG
    bytes) whose decode produces embedded NULs; this guarantees the storage
    invariant regardless of what an agent returns. Non-string scalars and
    ``None`` pass through unchanged.
    """
    if isinstance(value, str):
        return value.replace("\x00", "") if "\x00" in value else value
    if isinstance(value, dict):
        return {
            (k.replace("\x00", "") if isinstance(k, str) and "\x00" in k else k):
            _strip_nul_json(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_strip_nul_json(v) for v in value]
    return value


#: What a value cut to fit its column ends with, so whoever reads it sees it was cut.
CUT_MARK = "…"


def _fit_to_column(model: type[Base], name: str, value: str) -> str:
    """``value`` cut to the length of ``model``'s column ``name``, when it has one and is exceeded.

    What it does not do: keep the cut tail anywhere — the mark says only that there was one; or
    fit an identifier — a cut id names something else, so it is for free text a person reads
    (a subject, a file name, a cause) and an identifier column still refuses.

    For a row that must land whatever an agent, a tracker or a drive wrote into it: a value past
    its column would fail the whole row with the database's own error. The bound is read off the
    table, so a column resized later is covered; the cut ends with `CUT_MARK` and is logged with
    the field and both lengths, so a shortened value is never mistaken for a short one.
    """
    limit = getattr(model.__table__.c[name].type, "length", None)
    if not isinstance(limit, int) or len(value) <= limit:
        return value
    logger.warning(
        "%s.%s is %d characters, longer than its column's %d; stored cut to fit",
        model.__tablename__, name, len(value), limit,
    )
    return value[: limit - len(CUT_MARK)] + CUT_MARK


def _fit_to_columns(model: type[Base], values: dict[str, str]) -> dict[str, str]:
    """Each of ``values`` through `_fit_to_column` — a row whose every field is free text."""
    return {name: _fit_to_column(model, name, value) for name, value in values.items()}
