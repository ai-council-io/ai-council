"""An unmeasured write held by HK-D25's table carries the lines its author's working trees reported on.

The trace that the person codes (`coding_traces`) used to be one bit: the gateway's answer names the branches —
the bucket's reading, the candidates of an ambiguity, the readings a known tree did not use — and mcp-server kept
only "there were some". HK-D25 resolves such a hold on «one of the person's measured lines» after the default line,
and the review runs long after the gateway's memo forgot them. So the names travel with the conditional hold
(`held_author_lines`), and the writer and a reader are told them — by the SERVER's answer, not by what was asked.

The answers below are the gateway's `session-branch` shapes the 4b tests are built on
(`test_an_unmeasured_new_entry_is_written_not_refused.py`).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution, resolve_anchors
from mcp_server.tools.line_marks import fmt_held
from mcp_server.tools.unmeasured_write import placement_fields

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_PROJECT = "pid"
_REPO = "22222222-2222-2222-2222-222222222222"
_BRANCHES = {"branches": [{"name": "feat/x", "repo_id": _REPO, "status": "active"}]}

_NOTHING = {"branch": "", "observed_at": None, "age_seconds": None, "source": "", "candidates": [],
            "lookup": {"session": "miss", "tree": "not_sent", "project": "none", "readings": []}}
_BUCKET = {"branch": "feat/x", "observed_at": 1, "age_seconds": 30, "source": "project", "candidates": ["feat/x"],
           "lookup": {"session": "miss", "tree": "not_sent", "project": "one", "readings": []}}
_TWO = {**_NOTHING, "candidates": ["feat/x", "feat/y"],
        "lookup": {"session": "miss", "tree": "not_sent", "project": "several",
                   "readings": [{"branch": "feat/x", "age_seconds": 3}, {"branch": "feat/y", "age_seconds": 9}]}}
_OWN_TREE_SILENT = {**_NOTHING, "lookup": {"session": "miss", "tree": "miss", "project": "not_asked",
                                           "readings": [{"branch": "feat/y", "age_seconds": 9}]}}


async def _resolve(answer: dict[str, Any]) -> AnchorResolution:
    client = gateway_double(get_session_branch=answer, list_branches=_BRANCHES)
    with calling_as(session_id=""):
        return await resolve_anchors(client, _PROJECT, new_entry=True)


class TestTheLinesAreTheReadingsNames:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("answer", "lines"), [
        (_NOTHING, ()), (_BUCKET, ("feat/x",)), (_TWO, ("feat/x", "feat/y")), (_OWN_TREE_SILENT, ("feat/y",)),
    ], ids=["none-anywhere", "one-in-the-bucket", "two-readings", "other-checkout-read"])
    async def test_each_reported_branch_once(self, answer: dict[str, Any], lines: tuple[str, ...]) -> None:
        resolution = await _resolve(answer)
        assert resolution.coding_lines == lines
        assert resolution.coding_traces is bool(lines), "the trace and its names are one fact"


class TestTheRequest:
    def test_a_conditional_hold_carries_them(self) -> None:
        fields = placement_fields(AnchorResolution(anchors=[], branch_unknown=True, coding_lines=("feat/x", "feat/y")))
        assert fields["hold_only_if_bound"] is True
        assert fields["held_author_lines"] == ["feat/x", "feat/y"]

    def test_a_writer_who_codes_nowhere_sends_none(self) -> None:
        assert "held_author_lines" not in placement_fields(AnchorResolution(anchors=[], branch_unknown=True))

    def test_a_hold_between_lines_offers_only_what_was_read(self) -> None:
        """The agent's choice (HK-D25, third amendment) is among the lines of what the session read — the author's
        trees are the system's question, not the agent's options."""
        fields = placement_fields(AnchorResolution(
            anchors=[], branch_unknown=True, coding_lines=("feat/z",), origin_lines=("feat/x", "feat/y"),
        ))
        assert fields["held_lines"] == ["feat/x", "feat/y"]
        assert "held_author_lines" not in fields

    def test_a_job_without_a_tree_sends_none(self) -> None:
        assert "held_author_lines" not in placement_fields(AnchorResolution(anchors=[], treeless=True))


async def _produced(fields: dict[str, Any], *, linked: int) -> dict[str, Any]:
    """The server's answer, produced by graph-service's own write over a stand-in store."""
    from graph_service.domain.held import EntryLayer
    from graph_service.domain.knowledge import entries
    from graph_service.domain.pattern_bindings import LinkOutcome

    async def _link(*_args: object) -> tuple[LinkOutcome, list[object], list[str]]:
        return LinkOutcome(linked), [], []

    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[])
    layer = EntryLayer(
        held_reason=str(fields.get("held_reason", "")),
        hold_only_if_bound=bool(fields.get("hold_only_if_bound", False)),
        line_unmeasured=str(fields.get("line_unmeasured", "")),
        held_author_lines=tuple(fields.get("held_author_lines") or ()),
    )
    with patch.object(entries, "_link_new_entry", _link):
        return await entries.create_knowledge(repo, _PROJECT, "note", "t", "c", layer=layer)


class _FakeGateway:
    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}


_CODER = AnchorResolution(anchors=[], branch_unknown=True, coding_lines=("feat/x", "feat/y"), session_unattributed=True)


async def _receipt(answer: dict[str, Any]) -> str:
    return await knowledge_tool._render_stored(
        _FakeGateway(),  # type: ignore[arg-type] — structural stand-in
        _PROJECT, {"fqn": "pid::knowledge/note/h1", "linked_count": 0, **answer},
        title="t", content="c", entry_type="note", patterns=[], resolution=_CODER,
    )


class TestTheWriterIsToldByTheServer:
    @pytest.mark.asyncio
    async def test_a_held_entry_names_the_lines_it_will_be_checked_on(self) -> None:
        text = await _receipt(await _produced(placement_fields(_CODER), linked=2))
        assert 'author_lines="feat/x, feat/y"' in text
        # HK-D25, part 4d-2b-2: the review checks them after the default branch, and places the entry where it holds.
        assert "the review checks it on the branches your working trees reported on" in text
        assert "places it on the one where it holds" in text

    @pytest.mark.asyncio
    async def test_a_released_one_names_none(self) -> None:
        """Tied to nothing, the server released the hold and kept no list: the receipt has none to print."""
        text = await _receipt(await _produced(placement_fields(_CODER), linked=0))
        assert "author_lines" not in text

    @pytest.mark.asyncio
    async def test_lines_the_server_did_not_store_are_not_printed(self) -> None:
        """The receipt reads the answer: a server that kept no list (an older one) prints none, whatever was asked."""
        answer = await _produced({**placement_fields(_CODER), "held_author_lines": []}, linked=2)
        assert "author_lines" not in await _receipt(answer)


class TestAReaderIsTold:
    def test_get_knowledge_names_them(self) -> None:
        entry = {"held_reason": "r", "held_author_lines": ["feat/x", "feat/y"]}
        text = "".join(fmt_held(entry, "pid::knowledge/note/h1"))
        assert 'author_lines="feat/x, feat/y"' in text
        assert "choose_line" not in text, "these lines are the review's to check, not the agent's to choose"
        assert "checks it on the branches its writer's working trees reported on" in text
        assert "places it on the one where it holds" in text

    def test_a_hold_without_them_names_none(self) -> None:
        assert "author_lines" not in "".join(fmt_held({"held_reason": "r"}, "pid::knowledge/note/h1"))
