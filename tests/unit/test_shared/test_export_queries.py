"""The export client: what it asks for, and what it makes of the answer (AF-124).

``fetch_export_subgraph`` used to run Cypher through the generic ``Query`` RPC;
it now calls ``ExportSubgraph`` and decodes the domain's JSON into the ``Raw*``
views the envelope builder consumes. Three callers share it — the backup, the
user export and the cross-project copy — so two things must hold whatever the
caller is:

* the request carries WHO is asking (a draft belongs to its author) and whether
  this is the backup's all-drafts contract;
* a malformed or old-shaped payload degrades to "nothing there" rather than
  raising, because an entry whose edge data cannot be read is still an entry.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_shared.export import fetch_export_subgraph
from ai_council_shared.export.fields import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    carried_properties,
)


def _stub(payload: dict[str, Any]) -> AsyncMock:
    stub = AsyncMock()
    stub.export_subgraph = AsyncMock(
        return_value=MagicMock(json_payload=json.dumps(payload)),
    )
    return stub


def _row(fields: tuple[Any, ...], **extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {f.prop: f"v-{f.prop}" for f in carried_properties(fields)}
    row.update(extra)
    return row


@pytest.mark.asyncio
class TestTheRequest:
    async def test_the_caller_and_the_override_travel(self) -> None:
        stub = _stub({})
        await fetch_export_subgraph("p1", stub, "user-42", all_drafts=True)

        req = stub.export_subgraph.await_args.args[0]
        assert (req.project_id, req.caller_user_id, req.all_drafts) == (
            "p1", "user-42", True,
        )

    async def test_the_override_is_off_unless_asked_for(self) -> None:
        """The control case: a caller that says nothing must not get the
        backup's contract by accident."""
        stub = _stub({})
        await fetch_export_subgraph("p1", stub)

        req = stub.export_subgraph.await_args.args[0]
        assert req.all_drafts is False
        assert req.caller_user_id == ""


@pytest.mark.asyncio
class TestTheDecode:
    async def test_every_carried_property_arrives_on_the_view(self) -> None:
        stub = _stub({
            "conventions": [_row(CONVENTION_FIELDS, bindings=["b", "a"])],
            "knowledge_entries": [
                _row(KNOWLEDGE_FIELDS, documents=[], branches=[
                    {"name": "main", "repo_id": "r1", "incarnation": "2"},
                ]),
            ],
            "withheld": {"draft_of_another_user": 4},
        })

        result = await fetch_export_subgraph("p1", stub, "u")

        conv = result.conventions[0]
        for f in carried_properties(CONVENTION_FIELDS):
            assert getattr(conv, f.prop) == f"v-{f.prop}", (
                f"{f.prop} is declared CARRIED and did not survive the decode"
            )
        assert conv.bindings == ["a", "b"]
        assert result.knowledge_entries[0].branches[0].incarnation == "2"
        assert result.withheld == {"draft_of_another_user": 4}

    async def test_an_absent_property_falls_back_to_its_declared_default(
        self,
    ) -> None:
        """An older graph-service, or a property added after that deployment.
        The bundle is built either way; the field simply reads as unset."""
        stub = _stub({"conventions": [{"fqn": "p1::convention/a"}]})

        conv = (await fetch_export_subgraph("p1", stub, "u")).conventions[0]

        assert conv.fqn == "p1::convention/a"
        assert conv.name == ""

    @pytest.mark.parametrize("branches", ["not-a-list", 7, [None, "x"]])
    async def test_unreadable_branch_data_degrades_to_no_anchors(
        self, branches: Any,
    ) -> None:
        stub = _stub({
            "knowledge_entries": [_row(KNOWLEDGE_FIELDS, branches=branches)],
        })

        entry = (await fetch_export_subgraph("p1", stub, "u")).knowledge_entries[0]

        assert entry.branches == []

    async def test_an_empty_payload_is_an_empty_snapshot(self) -> None:
        stub = AsyncMock()
        stub.export_subgraph = AsyncMock(return_value=MagicMock(json_payload=""))

        result = await fetch_export_subgraph("p1", stub, "u")

        assert result.conventions == []
        assert result.knowledge_entries == []
        assert result.withheld == {}
