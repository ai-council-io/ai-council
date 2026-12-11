"""How many bytes a value occupies in a Temporal message, weighed the way Temporal encodes it.

Every client and worker in this installation uses Temporal's DEFAULT data converter — nobody
passes a ``data_converter`` — and its JSON half writes a dataclass as the JSON of its fields:
sorted keys, no spaces, every non-ASCII character a six-byte ``\\uXXXX`` escape. So a Cyrillic
character costs three times its UTF-8 bytes on the wire, and a size measured with ``len(text)``
or ``len(text.encode())`` under-reads exactly the payloads that reached Temporal's walls
(ADR-169: 1 420 rules half in Cyrillic, 12.9 MB in one start).

One implementation for every sender that bounds a message by construction — a review call, a
reviewer's answer, a page of hunks — mirroring ``temporalio.converter.JSONPlainPayloadConverter``
and pinned against ``DataConverter.default`` itself
(`tests/unit/test_shared/test_a_rule_travels_by_name_and_an_answer_by_size.py`), so a converter
change fails there rather than as a wall in production.

**What this does NOT do.** It weighs the PAYLOAD, not the gRPC request around it (a few hundred
bytes of ids and headers), and it knows nothing of a payload codec — a deployment that adds
compression or encryption moves the real wall and not this number. Held, as far as enumeration can
hold it, by ``tests/unit/test_shared/test_the_encoding_the_byte_gate_measures_is_the_one_on_the_wire.py``.
"""

from __future__ import annotations

import dataclasses
import json


def wire_bytes(value: object) -> int:
    """How many bytes *value* occupies as one Temporal payload (``DataConverter.default``)."""
    return len(json.dumps(
        _plain(value), separators=(",", ":"), sort_keys=True,
    ).encode("utf-8"))


def _plain(value: object) -> object:
    """*value* as the converter's JSON sees it: dataclasses as dicts, nothing copied needlessly.

    Not ``dataclasses.asdict``, which the converter uses: the JSON is the same, and asdict
    deep-copies every list — a review call names up to a rulebook of rules and every call of a run
    is weighed, so at ten times big-crm the copies alone cost more than the rest of the planning
    together (measured 2026-09-26, 1 350 calls x 1 420 names). A list is converted when its FIRST
    item is a dataclass: every list in these contracts holds one kind of item, and a list mixing
    kinds would fail `json.dumps` loudly rather than weigh wrong in silence.
    """
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, list | tuple) and value and dataclasses.is_dataclass(value[0]):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


__all__ = ["wire_bytes"]
