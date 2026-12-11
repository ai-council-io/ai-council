"""``overrides_default`` — the UI's answer to "why didn't my rule update?".

The seed refreshes a default convention's text ONLY while the copy in the
project still hashes to what Council seeded there.  The moment an operator
rewords it — or hand-authors a rule that happens to occupy a default's
name-derived FQN — that slot is frozen for good: it keeps the operator's
wording and every future default-set update passes it by.

That is deliberate (never clobber human work), but it is invisible: the admin
sees an old wording and no reason for it.  The seed already counts these as
``user_edited``, but a count in a container log is not an answer to "which rule,
and why". So the read path carries the same verdict per convention, computed by
the SAME rule as the seed, and the UI badges it.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.content_hash import convention_content_hash
from ai_council_shared.default_conventions import (
    DEFAULT_CONVENTION_MARKER,
    load_default_conventions,
)
from graph_service.domain.conventions import (
    _convention_fqn,
    default_convention_hashes_by_fqn,
    get_convention,
    list_conventions,
)

PID = "proj-1"


def _default() -> Any:
    return load_default_conventions()[0]


def _row(**overrides: Any) -> dict[str, Any]:
    dc = _default()
    row: dict[str, Any] = {
        "fqn": _convention_fqn(PID, dc.name),
        "name": dc.name,
        "description": dc.description,
        "severity": dc.severity,
        "category": dc.category,
        "scope": dc.scope,
        "binding_conditions": "",
        "enabled": "true",
        "author_ids": json.dumps([]),
        "bound_count": 0,
        "content_hash": default_convention_hashes_by_fqn(PID)[
            _convention_fqn(PID, dc.name)
        ],
        "seeded_content_hash": default_convention_hashes_by_fqn(PID)[
            _convention_fqn(PID, dc.name)
        ],
        "seeded_default": DEFAULT_CONVENTION_MARKER,
    }
    row.update(overrides)
    return row


def _repo(rows: list[dict[str, Any]]) -> MagicMock:
    repo = MagicMock()
    repo.query = AsyncMock(return_value=rows)
    return repo


def _edited_hash() -> str:
    dc = _default()
    return convention_content_hash(
        name=dc.name, description="The operator's own wording.",
        severity=dc.severity, category=dc.category, scope=dc.scope,
        binding_conditions=None,
    )


class TestDefaultHashIndex:
    def test_maps_every_default_fqn_to_its_shipped_body_hash(self) -> None:
        index = default_convention_hashes_by_fqn(PID)
        defaults = load_default_conventions()
        assert len(index) == len(defaults)
        for dc in defaults:
            fqn = _convention_fqn(PID, dc.name)
            assert index[fqn] == convention_content_hash(
                name=dc.name, description=dc.description, severity=dc.severity,
                category=dc.category, scope=dc.scope, binding_conditions=None,
            )


@pytest.mark.asyncio
class TestOverridesDefault:
    async def test_untouched_default_is_not_flagged(self) -> None:
        result = await list_conventions(_repo([_row()]), PID)
        entry = result["conventions"][0]
        assert entry["is_default_slot"] is True
        assert entry["overrides_default"] is False

    async def test_operator_reworded_default_is_flagged(self) -> None:
        """Body drifted away from the stamp we left → the seed will never
        refresh this rule again, and the admin needs to know that.
        """
        rows = [_row(
            description="The operator's own wording.",
            content_hash=_edited_hash(),
        )]
        entry = (await list_conventions(_repo(rows), PID))["conventions"][0]
        assert entry["overrides_default"] is True

    async def test_hand_authored_rule_on_a_default_fqn_is_flagged(self) -> None:
        """No seed stamp at all: Council never wrote this node, so its slot is
        blocked exactly the same way — this is the case the ai_council project
        actually hit (user_edited=3, all marker-less).
        """
        rows = [_row(
            description="A rule this project wrote itself.",
            content_hash=_edited_hash(),
            seeded_content_hash=None,
            seeded_default=None,
        )]
        entry = (await list_conventions(_repo(rows), PID))["conventions"][0]
        assert entry["overrides_default"] is True

    async def test_stale_but_unedited_default_is_not_flagged(self) -> None:
        """Our own un-edited copy of an OLDER wording: the next seed pass
        refreshes it, so it is not an override — badging it would cry wolf.
        """
        rows = [_row(
            content_hash="hash-of-the-previous-yaml",
            seeded_content_hash="hash-of-the-previous-yaml",
        )]
        entry = (await list_conventions(_repo(rows), PID))["conventions"][0]
        assert entry["overrides_default"] is False

    async def test_ordinary_convention_carries_no_default_fields(self) -> None:
        rows = [_row(
            fqn=f"{PID}::convention/a-rule-of-our-own",
            name="A rule of our own",
            content_hash="whatever",
            seeded_content_hash=None,
            seeded_default=None,
        )]
        entry = (await list_conventions(_repo(rows), PID))["conventions"][0]
        assert "is_default_slot" not in entry
        assert "overrides_default" not in entry

    async def test_get_convention_carries_the_same_verdict(self) -> None:
        rows = [_row(
            description="The operator's own wording.",
            content_hash=_edited_hash(),
            bound_entities=[],
        )]
        entry = await get_convention(_repo(rows), PID, rows[0]["fqn"])
        assert entry["is_default_slot"] is True
        assert entry["overrides_default"] is True

    async def test_a_disabled_default_is_not_an_override(self) -> None:
        """``enabled`` is not body: switching a rule off does not stop the seed
        from refreshing its text, so it must not read as an override.
        """
        rows = [_row(enabled="false")]
        entry = (await list_conventions(_repo(rows), PID))["conventions"][0]
        assert entry["enabled"] is False
        assert entry["overrides_default"] is False
