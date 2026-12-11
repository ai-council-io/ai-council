"""Every field a sweep reports for a branch reaches the domain write — derived from the message.

The servicer turns ``BranchSpec`` messages into ``branches.BranchSpec`` by hand (``_branch_spec``), and
a field it does not copy is dropped with no error: the sweep sends it, the graph never stores it. The
witness of a branch's own work (``own_work_sha``, ADR-061 amendment 2026-10-28) is such a field, and a
lost witness makes every later fast-forward read as descent. So the population is the message's own
field list, not a list written here.
"""

from __future__ import annotations

import dataclasses
import typing
from typing import Any

from ai_council_proto.ai_council.graph.v1 import BranchSpec as BranchSpecMessage
from graph_service.branch_sync_rpcs import _branch_spec
from graph_service.domain import branches


def _distinct_value(name: str, kind: object, position: int) -> object:
    """A value that cannot be the field's proto default, so a dropped field reads differently."""
    if kind is bool:
        return True
    if kind is int:
        return position + 1
    return f"value-{name}"


def test_every_message_field_is_a_domain_field() -> None:
    message = {f.name for f in dataclasses.fields(BranchSpecMessage)}
    domain = {f.name for f in dataclasses.fields(branches.BranchSpec)}

    assert message <= domain, f"the domain spec cannot hold {sorted(message - domain)}"


def test_every_message_field_is_carried() -> None:
    hints = typing.get_type_hints(BranchSpecMessage)
    names = [f.name for f in dataclasses.fields(BranchSpecMessage)]
    sent: dict[str, Any] = {name: _distinct_value(name, hints[name], i) for i, name in enumerate(names)}

    spec = _branch_spec(BranchSpecMessage(**sent))

    dropped = sorted(name for name, value in sent.items() if getattr(spec, name) != value)
    assert not dropped, f"the servicer drops {dropped} on the way to the domain write"
