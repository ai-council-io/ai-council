"""A new knowledge entry whose writer's line was not measured is written, never refused (HK-D25).

Before HK-D25 such a write was refused "Branch unknown" — and a manager without hooks, an app, an agent over HTTP
could not save a plan at all (`knowledge/note/c5893f0a5db747be9bbf7ac81af29f77`). Or, worse, it was placed on the
branch of ANOTHER session of the same person: the per-person bucket of readings (the gateway's `project` rung).

HK-D25 replaces both with one table, applied only where the project has branches:

    line measured (this session's own reading)  -> its line
    not measured, no tree declared (a job)      -> the project, marked
    not measured, the person codes nowhere      -> the project, marked
    not measured, the person codes elsewhere    -> marked, and held IF the entry turns out tied to code

"Tied to code" is the graph's answer and only the write has it, so the request asks for a conditional hold and the
receipt prints what the server did. The bucket stays what it is for reads and for edits of existing entries (rule 5):
`move_to_current_branch` still takes it.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution, BranchLookup, resolve_anchors
from mcp_server.tools.unmeasured_write import placement_fields

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_PROJECT = "pid"
_REPO = "22222222-2222-2222-2222-222222222222"
_BRANCHES = {"branches": [{"name": "feat/x", "repo_id": _REPO, "status": "active"}]}
_NO_BRANCHES: dict[str, Any] = {"branches": []}

_NOTHING = {"branch": "", "observed_at": None, "age_seconds": None, "source": "", "candidates": [],
            "lookup": {"session": "miss", "tree": "not_sent", "project": "none", "readings": []}}
#: The gateway's per-person bucket answering with the one reading it holds — another checkout of this person.
_BUCKET = {"branch": "feat/x", "observed_at": 1, "age_seconds": 30, "source": "project", "candidates": ["feat/x"],
           "lookup": {"session": "miss", "tree": "not_sent", "project": "one", "readings": []}}
_TWO = {**_NOTHING, "candidates": ["feat/x", "feat/y"],
        "lookup": {"session": "miss", "tree": "not_sent", "project": "several",
                   "readings": [{"branch": "feat/x", "age_seconds": 3}, {"branch": "feat/y", "age_seconds": 9}]}}
_OWN_TREE_SILENT = {**_NOTHING, "lookup": {"session": "miss", "tree": "miss", "project": "not_asked",
                                           "readings": [{"branch": "feat/y", "age_seconds": 9}]}}
_ON_FEATURE = {"branch": "feat/x", "observed_at": 1, "age_seconds": 3, "source": "session", "candidates": ["feat/x"]}
_TREELESS = {**_NOTHING, "treeless": True}


async def _resolve(answer: dict[str, Any], branches: dict[str, Any], *, new_entry: bool) -> AnchorResolution:
    client = gateway_double(get_session_branch=answer, list_branches=branches)
    with calling_as(session_id=""):
        return await resolve_anchors(client, _PROJECT, new_entry=new_entry)


class TestTheBucketIsNotThisSessionsLine:
    @pytest.mark.asyncio
    async def test_a_new_entry_does_not_take_the_bucket_s_branch(self) -> None:
        resolution = await _resolve(_BUCKET, _BRANCHES, new_entry=True)
        assert resolution.anchors == []
        assert resolution.derived_branch == ""
        assert resolution.branch_unknown is True
        assert resolution.coding_traces is True, "the bucket's reading is a trace of this person coding"

    @pytest.mark.asyncio
    async def test_a_move_still_takes_it(self) -> None:
        """HK-D25 rule 5: an edit of an existing entry stays as it was — a move included."""
        resolution = await _resolve(_BUCKET, _BRANCHES, new_entry=False)
        assert resolution.derived_branch == "feat/x"
        assert resolution.anchors

    @pytest.mark.asyncio
    async def test_this_session_s_own_reading_still_places_the_entry(self) -> None:
        """The control: a measured session keeps its line — it gets no freedom (HK-D25's table)."""
        client = gateway_double(get_session_branch=_ON_FEATURE, list_branches=_BRANCHES)
        with calling_as(session_id="s-1"):
            resolution = await resolve_anchors(client, _PROJECT, new_entry=True)
        assert resolution.derived_branch == "feat/x"
        assert resolution.anchors
        assert placement_fields(resolution) == {}


class TestCodingTraces:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(("answer", "traces"), [
        (_NOTHING, False), (_TWO, True), (_OWN_TREE_SILENT, True), (_BUCKET, True),
    ], ids=["none-anywhere", "two-readings", "other-checkout-read", "one-in-the-bucket"])
    async def test_traces_are_this_person_s_readings_of_the_project(self, answer: dict[str, Any], traces: bool) -> None:
        assert (await _resolve(answer, _BRANCHES, new_entry=True)).coding_traces is traces


class TestTheTable:
    def test_measured_sends_nothing(self) -> None:
        assert placement_fields(AnchorResolution(anchors=[{"repo_id": _REPO, "branch": "feat/x"}],
                                                 derived_branch="feat/x")) == {}

    def test_a_project_without_branches_sends_nothing(self) -> None:
        """Reads are not filtered there; a mark would say nothing a reader can act on."""
        assert placement_fields(AnchorResolution(anchors=[], branch_unknown=False)) == {}

    def test_a_job_without_a_tree_is_marked_and_never_held(self) -> None:
        fields = placement_fields(AnchorResolution(anchors=[], treeless=True))
        assert fields["line_unmeasured"]
        assert "held_reason" not in fields

    def test_nothing_measured_and_no_traces_is_marked_only(self) -> None:
        fields = placement_fields(AnchorResolution(anchors=[], branch_unknown=True))
        assert fields["line_unmeasured"]
        assert "held_reason" not in fields

    def test_nothing_measured_with_traces_asks_for_a_conditional_hold(self) -> None:
        fields = placement_fields(AnchorResolution(anchors=[], branch_unknown=True, coding_lines=("feat/x",)))
        assert fields["line_unmeasured"]
        assert fields["held_reason"]
        assert fields["hold_only_if_bound"] is True

    @pytest.mark.parametrize(("resolution", "said"), [
        (AnchorResolution(anchors=[], treeless=True), "no working tree"),
        (AnchorResolution(anchors=[], branch_unknown=True, session_unattributed=True), "names no session"),
        (AnchorResolution(anchors=[], branch_unknown=True, lookup=BranchLookup(tree="miss")), "checkout"),
        (AnchorResolution(anchors=[], branch_unknown=True), "reported"),
    ], ids=["treeless", "no-session", "own-tree-silent", "nothing-reported"])
    def test_the_mark_says_why(self, resolution: AnchorResolution, said: str) -> None:
        assert said in str(placement_fields(resolution)["line_unmeasured"])


class _StopAfterTheWriteError(Exception):
    """Ends the call once the create request is sent — what was sent is the subject."""


async def _store(answer: dict[str, Any]) -> AsyncMock:
    client = gateway_double(get_session_branch=answer, list_branches=_BRANCHES,
                            create_knowledge=_StopAfterTheWriteError())

    async def _write() -> object:
        prepared = await knowledge_tool._prepare_entry(
            client, _PROJECT, type="note", title="t", content="c", format="markdown",
            tags=None, affected_patterns=None, cited_files=None, repo_id="",
        )
        return await knowledge_tool._store_prepared(client, _PROJECT, prepared, entry_type="note")

    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project", new=AsyncMock(return_value=_PROJECT)),
        calling_as(session_id=""),
        pytest.raises(_StopAfterTheWriteError),
    ):
        await _write()
    return client


class TestTheWriteGoesOut:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [_NOTHING, _TWO, _BUCKET, _OWN_TREE_SILENT],
                             ids=["nothing", "two-readings", "bucket", "own-tree-silent"])
    async def test_an_unmeasured_write_is_sent_not_refused(self, answer: dict[str, Any]) -> None:
        client = await _store(answer)
        data = client.create_knowledge.await_args.args[1]
        assert "anchors" not in data, "no branch of another session, and no guess"
        assert data["line_unmeasured"]

    @pytest.mark.asyncio
    async def test_the_bucket_s_branch_is_not_the_writer_s_line_either(self) -> None:
        client = await _store(_BUCKET)
        assert client.create_knowledge.await_args.kwargs["line"].branch == ""


class _FakeGateway:
    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}


async def _receipt(answer: dict[str, Any], resolution: AnchorResolution) -> str:
    return await knowledge_tool._render_stored(
        _FakeGateway(),  # type: ignore[arg-type] — structural stand-in
        _PROJECT, {"fqn": "pid::knowledge/note/h1", "linked_count": 0, **answer},
        title="t", content="c", entry_type="note", patterns=[], resolution=resolution,
    )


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
    )
    with patch.object(entries, "_link_new_entry", _link):
        return await entries.create_knowledge(repo, _PROJECT, "note", "t", "c", layer=layer)


_UNMEASURED_CODER = AnchorResolution(
    anchors=[], branch_unknown=True, coding_lines=("feat/x",), session_unattributed=True,
)
_UNMEASURED = AnchorResolution(anchors=[], branch_unknown=True, session_unattributed=True)


class TestTheReceiptSaysWhatTheServerDid:
    @pytest.mark.asyncio
    async def test_an_entry_the_server_held(self) -> None:
        answer = await _produced(placement_fields(_UNMEASURED_CODER), linked=2)
        text = await _receipt(answer, _UNMEASURED_CODER)
        assert "<held " in text
        assert "hooks do not deliver it" in text

    @pytest.mark.asyncio
    async def test_an_entry_the_server_released(self) -> None:
        """Asked for a conditional hold, tied to nothing: the server released it, and the receipt says the project."""
        answer = await _produced(placement_fields(_UNMEASURED_CODER), linked=0)
        text = await _receipt(answer, _UNMEASURED_CODER)
        assert "<held " not in text
        assert "<branch_not_measured " in text
        assert "names no session" in text

    @pytest.mark.asyncio
    async def test_a_writer_who_codes_nowhere(self) -> None:
        answer = await _produced(placement_fields(_UNMEASURED), linked=2)
        text = await _receipt(answer, _UNMEASURED)
        assert "<held " not in text
        assert "<branch_not_measured " in text

    @pytest.mark.asyncio
    async def test_a_job_without_a_tree_still_says_so(self) -> None:
        treeless = AnchorResolution(anchors=[], treeless=True)
        answer = await _produced(placement_fields(treeless), linked=0)
        text = await _receipt(answer, treeless)
        assert "<no_working_tree " in text

    @pytest.mark.asyncio
    async def test_a_measured_write_says_neither(self) -> None:
        """The control: a notice on every receipt is a notice nobody reads."""
        measured = AnchorResolution(anchors=[{"repo_id": _REPO, "branch": "feat/x", "commit_sha": ""}],
                                    derived_branch="feat/x")
        answer = await _produced(placement_fields(measured), linked=1)
        text = await _receipt(answer, measured)
        assert "<branch_not_measured " not in text
        assert "<held " not in text
        assert "branch_not_narrowed" not in text
