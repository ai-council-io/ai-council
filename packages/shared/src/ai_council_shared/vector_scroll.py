"""One page of a vector collection on the wire: the points of a `ScrollPoints` answer as ONE JSON document.

**What this does NOT do.** It carries what a reader needs to hold a stored point against its
source — the point's id and three payload keys, `fqn`, `project_id` and `label` — and nothing else:
no vector, no content, no score. It decides nothing about what a point means; the vector index
reconcile does (ADR-191). And it does not bound a page: vector-service clamps the page size, so a
document is as large as the page the server chose to send.

## Why a document and not `repeated ScrolledPoint` (ADR-191)

The measurement of ADR-190, met again one RPC later. betterproto parses a response in pure Python
on the reader's event loop: a page of 1 000 four-string point messages (200 KiB) took 84.8 ms to
parse, measured 2026-09-30 on the development host (Python 3.12.8, betterproto 2.0.0b7,
`ScrollPointsResponse().parse(data)`, 20 repetitions) — 4 756 such slices of the orchestrator
worker's loop per pass at ten times the largest collection, every other activity of the worker
waiting behind each. The same points as one document: 1.2 ms to encode and 1.1 ms to decode on
the idle host, 1.8 and 1.9 ms while an analysis ran (re-measured 2026-09-30 20:59Z).

The decoder is strict: a document of the wrong shape, a key it does not know, a value that is not a
string are each refused, and the refusal names the point. An empty FIELD is refused too — proto3
sends none for b"", which is a server that wrote no document at all; read as an empty page it would
end a collection's pass in silence. An empty page is `[]`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any, NamedTuple

__all__ = ["PointRow", "ScrollPayloadError", "decode_point_rows", "encode_point_rows"]


class ScrollPayloadError(ValueError):
    """A scroll page that does not say what a reader needs; the message names what is wrong."""


class PointRow(NamedTuple):
    """One stored point, as far as holding it against its source goes. A tuple: a pass builds
    one per stored point, and a frozen dataclass costs several times as much to construct."""

    id: str
    #: "" when the point carries none — it names no source and cannot be judged by one.
    fqn: str
    project_id: str
    label: str


_KEYS = ("id", "fqn", "project_id", "label")
_KEY_SET = frozenset(_KEYS)


def encode_point_rows(rows: Iterable[PointRow]) -> bytes:
    """The page's document; `[]` for a page with no points."""
    return json.dumps(
        [{"id": r.id, "fqn": r.fqn, "project_id": r.project_id, "label": r.label} for r in rows],
        ensure_ascii=False, separators=(",", ":"),
    ).encode()


def decode_point_rows(data: bytes) -> list[PointRow]:
    """The points of one page, or `ScrollPayloadError` naming the first thing that is wrong."""
    if not data:
        raise ScrollPayloadError(
            "the page carries no document — the server wrote no rows at all, which is not an "
            "empty page (that is `[]`)",
        )
    try:
        document = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ScrollPayloadError(f"the page is not a JSON document ({exc})") from exc
    if not isinstance(document, list):
        raise ScrollPayloadError(
            f"the page is a JSON array of points, not a {type(document).__name__}",
        )
    rows: list[PointRow] = []
    for index, item in enumerate(document):
        # The common case checked in a few operations; the sentence is built only when it fails.
        if type(item) is not dict or len(item) != len(_KEYS):
            raise ScrollPayloadError(_what_is_wrong(index, item))
        point_id, fqn = item.get("id"), item.get("fqn")
        project_id, label = item.get("project_id"), item.get("label")
        if not (isinstance(point_id, str) and isinstance(fqn, str)
                and isinstance(project_id, str) and isinstance(label, str)):
            raise ScrollPayloadError(_what_is_wrong(index, item))
        rows.append(PointRow(point_id, fqn, project_id, label))
    return rows


def _what_is_wrong(index: int, item: Any) -> str:  # noqa: ANN401 — whatever the document held
    if not isinstance(item, dict):
        return f"point {index} is a {type(item).__name__}, not an object"
    if item.keys() != _KEY_SET:
        missing, unknown = sorted(_KEY_SET - item.keys()), sorted(item.keys() - _KEY_SET)
        return (
            f"point {index}: missing {missing}, unknown {unknown} — a point carries exactly "
            f"{', '.join(_KEYS)}"
        )
    key = next(key for key in _KEYS if not isinstance(item[key], str))
    return f"point {index}: {key} is {type(item[key]).__name__}, not a string"
