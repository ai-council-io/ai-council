"""An entry held between two unrelated lines is placed by its agent's choice among them (HK-D25, third amendment).

What a session read pulls its new entry to two branches neither of which sees the other: a conclusion from both is
true on neither until they merge, so the entry is held and the lines are offered. The agent chooses one with
`update_knowledge(fqn, choose_line=...)`. There is no free branch name (ADR-132): the lines the write offered are
stored on the entry, and graph-service accepts only one of them — this side only resolves the chosen line's anchors
and sends the move. Not choosing leaves the entry held.

Every test drives the real tool against a gateway double that answers only what it is asked.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.knowledge_tool import update_knowledge
from mcp_server.tools.unmeasured_write import placement_fields

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_REPO = "22222222-2222-2222-2222-222222222222"
_FQN = "pid::knowledge/note/between"
_ROWS = {"branches": [
    {"name": "main", "repo_id": _REPO, "status": "active", "is_default": "true", "parent": None},
    {"name": "feat/x", "repo_id": _REPO, "status": "active", "is_default": "false", "parent": "main"},
    {"name": "feat/y", "repo_id": _REPO, "status": "active", "is_default": "false", "parent": "main"},
]}
_CHOSEN = {
    "fqn": _FQN, "title": "t", "moved": True, "unchanged": False, "anchored_before": ["main"],
    "anchored_branches": ["feat/y"], "detached_branches": ["main"], "anchor_failures": [], "hold_released": True,
}
_BETWEEN = AnchorResolution(anchors=[], branch_unknown=True, origin_lines=("feat/x", "feat/y"),
                            origin_entries=("knowledge/note/a", "knowledge/note/b"))


class TestTheWriteOffersTheLines:
    def test_a_hold_between_lines_sends_the_lines(self) -> None:
        assert placement_fields(_BETWEEN)["held_lines"] == ["feat/x", "feat/y"]

    @pytest.mark.parametrize("lines", [(), ("feat/x",)])
    def test_no_hold_between_lines_sends_none(self, lines: tuple[str, ...]) -> None:
        """The control: one line places the entry, none falls to the table — there is nothing to choose."""
        resolution = AnchorResolution(anchors=[], branch_unknown=True, coding_lines=("feat/x",), origin_lines=lines)
        assert "held_lines" not in placement_fields(resolution)


class _FakeGateway:
    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}


async def _receipt(answer: dict[str, Any]) -> str:
    return await knowledge_tool._render_stored(
        _FakeGateway(),  # type: ignore[arg-type] — structural stand-in
        "pid", {"fqn": _FQN, "linked_count": 0, **answer},
        title="t", content="c", entry_type="note", patterns=[], resolution=_BETWEEN,
    )


class TestTheReceiptOffersTheChoice:
    @pytest.mark.asyncio
    async def test_the_lines_the_server_stored_are_offered_with_the_call(self) -> None:
        fields = placement_fields(_BETWEEN)
        text = await _receipt({"held_reason": fields["held_reason"], "held_lines": ["feat/x", "feat/y"]})
        assert "choose_line=" in text
        assert 'lines="feat/x, feat/y"' in text
        assert _FQN in text

    @pytest.mark.asyncio
    async def test_a_server_that_kept_no_lines_offers_no_choice(self) -> None:
        """The receipt says what the SERVER did: an older graph-service that dropped the lines cannot take a choice."""
        fields = placement_fields(_BETWEEN)
        text = await _receipt({"held_reason": fields["held_reason"]})
        assert "<held " in text
        assert "choose_line" not in text


async def _run(client: AsyncMock, **kwargs: Any) -> str:
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        calling_as(session_id="s-1"),
    ):
        return await update_knowledge(fqn=_FQN, project="p", **kwargs)


class TestTheChoice:
    @pytest.mark.asyncio
    async def test_the_choice_sends_the_chosen_line_s_anchors_and_names_it(self) -> None:
        client = gateway_double(list_branches=_ROWS, move_knowledge=_CHOSEN)

        out = await _run(client, choose_line="feat/y")

        client.move_knowledge.assert_awaited_once_with(
            "pid", _FQN, [{"repo_id": _REPO, "branch": "feat/y", "commit_sha": ""}], "feat/y",
        )
        assert "<branch_moved" in out
        assert 'to="feat/y"' in out
        assert "<hold_released" in out

    @pytest.mark.asyncio
    async def test_a_choice_the_server_did_not_apply_says_the_hold_stays(self) -> None:
        client = gateway_double(list_branches=_ROWS, move_knowledge={**_CHOSEN, "hold_released": False})

        out = await _run(client, choose_line="feat/y")

        assert "<hold_released" not in out

    @pytest.mark.asyncio
    async def test_the_server_s_refusal_reaches_the_agent_in_its_words(self) -> None:
        words = "'feat/z' is not a line this entry offers. Choose one of: feat/x, feat/y"
        refusal = httpx.HTTPStatusError(
            "400", request=httpx.Request("POST", "http://g"),
            response=httpx.Response(400, json={"detail": {"message": words}}),
        )
        client = gateway_double(list_branches=_ROWS, move_knowledge=refusal)

        out = await _run(client, choose_line="feat/z")

        assert "<branch_not_moved" in out
        assert "Choose one of: feat/x, feat/y" in out

    @pytest.mark.asyncio
    async def test_a_choice_and_a_move_together_are_refused_before_any_call(self) -> None:
        """Two targets for one entry: the double refuses every method this test did not answer."""
        client = gateway_double()

        out = await _run(client, choose_line="feat/y", move_to_current_branch=True)

        assert "<knowledge_error>" in out
        assert "choose_line" in out

    @pytest.mark.asyncio
    async def test_a_line_council_cannot_place_is_refused_before_the_move(self) -> None:
        client = gateway_double(list_branches={"branches": []})

        out = await _run(client, choose_line="feat/y")

        assert "<knowledge_error>" in out
        assert "Nothing was changed" in out

    @pytest.mark.asyncio
    async def test_an_edit_with_a_choice_moves_first(self) -> None:
        """As with a move: an entry held on the default branches is edited from the line it is chosen onto."""
        client = gateway_double(list_branches=_ROWS, move_knowledge=_CHOSEN,
                                update_knowledge={"fqn": _FQN, "linked_count": 0})

        await _run(client, tags=["a"], choose_line="feat/y")

        client.move_knowledge.assert_awaited_once()
        assert client.update_knowledge.await_args.kwargs["line"].branch == "feat/y"
