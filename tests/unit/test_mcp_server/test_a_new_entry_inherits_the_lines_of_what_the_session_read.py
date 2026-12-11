"""A new entry whose writer's line was not measured inherits the lines of the knowledge its session read (HK-D25).

HK-D25, second amendment: "the entry inherits the lines of what it was made from". What a session received through
Council, Council knows exactly, per MCP session — it is a measurement, not a guess. The order of evidence:

    the session's own measured line            -> that line (this module never asks)
    else what the session read through Council -> no branch / the default branch: base, fall through to the table
                                                  one branch X (its ancestors fold into it): X
                                                  unrelated X and Y: the entry is HELD, and the lines are named
    else the table of part 4b

What it cannot see: knowledge that reached the session by any road other than `get_knowledge` (a brief's excerpt, a
listing, a hook's delivery), a session that reconnected (the memory lives on the connection), a client with no MCP
session at all.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
from typing import Any
from unittest.mock import patch

import pytest
from mcp_server.knowledge_origin import KnowledgeOrigin
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.origin_line import lines_of
from mcp_server.tools.unmeasured_write import placement_fields

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_PROJECT = "pid"
_REPO = "22222222-2222-2222-2222-222222222222"
_ROWS = [
    {"name": "main", "repo_id": _REPO, "status": "active", "is_default": "true", "parent": None},
    {"name": "feat/x", "repo_id": _REPO, "status": "active", "is_default": "false", "parent": "main"},
    {"name": "feat/x-sub", "repo_id": _REPO, "status": "active", "is_default": "false", "parent": "feat/x"},
    {"name": "feat/y", "repo_id": _REPO, "status": "active", "is_default": "false", "parent": "main"},
]
_NOTHING = {"branch": "", "observed_at": None, "age_seconds": None, "source": "", "candidates": [],
            "lookup": {"session": "miss", "tree": "not_sent", "project": "none", "readings": []}}
_ON_FEATURE = {"branch": "feat/y", "observed_at": 1, "age_seconds": 3, "source": "session", "candidates": ["feat/y"]}


class TestWhichLinesTheReadsGive:
    def test_nothing_read_gives_nothing(self) -> None:
        assert lines_of({}, _ROWS).lines == ()

    @pytest.mark.parametrize("branches", [(), ("main",), ("main", "feat/x")],
                             ids=["no-branch", "default", "default-and-feature"])
    def test_knowledge_of_the_project_or_its_base_gives_nothing(self, branches: tuple[str, ...]) -> None:
        """An entry the default branch holds is true on every line cut from it: no line to inherit."""
        assert lines_of({"knowledge/note/a": branches}, _ROWS).lines == ()

    def test_one_feature_entry_gives_its_branch(self) -> None:
        origin = lines_of({"knowledge/note/a": ("feat/x",), "knowledge/note/b": ()}, _ROWS)
        assert origin.lines == ("feat/x",)
        assert origin.evidence == ("knowledge/note/a",)

    def test_an_ancestor_folds_into_its_descendant(self) -> None:
        """`feat/x-sub` sees `feat/x`: not a conflict, the entry goes to the descendant (third amendment)."""
        origin = lines_of({"knowledge/note/a": ("feat/x",), "knowledge/note/b": ("feat/x-sub",)}, _ROWS)
        assert origin.lines == ("feat/x-sub",)

    def test_unrelated_branches_stay_both(self) -> None:
        origin = lines_of({"knowledge/note/a": ("feat/x",), "knowledge/note/b": ("feat/y",)}, _ROWS)
        assert origin.lines == ("feat/x", "feat/y")

    def test_a_default_spelled_as_a_boolean_is_still_the_default(self) -> None:
        """The flag crosses a text carrier: decoded by comparison, any stored spelling."""
        rows = [{**_ROWS[0], "is_default": True}, *_ROWS[1:]]
        assert lines_of({"knowledge/note/a": ("main",)}, rows).lines == ()

    def test_a_cycle_of_parents_does_not_hang(self) -> None:
        rows = [{"name": "a", "repo_id": _REPO, "is_default": "false", "parent": "b"},
                {"name": "b", "repo_id": _REPO, "is_default": "false", "parent": "a"}]
        assert set(lines_of({"k/1": ("a",), "k/2": ("b",)}, rows).lines) <= {"a", "b"}


class _Connection:
    """Stands in for the SDK connection a session's memory is keyed by."""


def _remember(origin: KnowledgeOrigin, connection: object, fqn: str, branches: list[str]) -> None:
    with patch("mcp_server.knowledge_origin.incoming_connection", return_value=connection):
        origin.remember(_PROJECT, fqn, branches)


class TestTheMemoryIsTheSessions:
    def test_one_session_s_read_is_not_another_s(self) -> None:
        origin, a, b = KnowledgeOrigin(), _Connection(), _Connection()
        _remember(origin, a, f"{_PROJECT}::knowledge/note/a", ["feat/x"])
        with patch("mcp_server.knowledge_origin.incoming_connection", return_value=b):
            assert origin.received(_PROJECT) == {}
        with patch("mcp_server.knowledge_origin.incoming_connection", return_value=a):
            assert origin.received(_PROJECT) == {"knowledge/note/a": ("feat/x",)}

    def test_no_session_remembers_nothing(self) -> None:
        origin = KnowledgeOrigin()
        _remember(origin, None, "knowledge/note/a", ["feat/x"])
        with patch("mcp_server.knowledge_origin.incoming_connection", return_value=None):
            assert origin.received(_PROJECT) == {}

    def test_another_project_s_read_is_not_this_one_s(self) -> None:
        origin, a = KnowledgeOrigin(), _Connection()
        _remember(origin, a, "knowledge/note/a", ["feat/x"])
        with patch("mcp_server.knowledge_origin.incoming_connection", return_value=a):
            assert origin.received("other") == {}


class _StopAfterTheWriteError(Exception):
    """Ends the call once the create request is sent — what was sent is the subject."""


async def _sent(read: dict[str, tuple[str, ...]], answer: dict[str, Any] | None = None) -> dict[str, Any]:
    """The create request a write sends after its session read ``read``."""
    client = gateway_double(get_session_branch=answer or _NOTHING, list_branches={"branches": _ROWS},
                            create_knowledge=_StopAfterTheWriteError())
    with (
        patch("mcp_server.tools.origin_line.KNOWLEDGE_ORIGIN.received", return_value=read),
        calling_as(session_id=""),
        pytest.raises(_StopAfterTheWriteError),
    ):
        prepared = await knowledge_tool._prepare_entry(
            client, _PROJECT, type="note", title="t", content="c", format="markdown",
            tags=None, affected_patterns=None, cited_files=None, repo_id="",
        )
        await knowledge_tool._store_prepared(client, _PROJECT, prepared, entry_type="note")
    call = client.create_knowledge.await_args
    return {"data": call.args[1], "line": call.kwargs["line"]}


class TestTheWriteGoesOut:
    @pytest.mark.asyncio
    async def test_a_read_of_one_branch_places_the_entry_there(self) -> None:
        sent = await _sent({"knowledge/note/a": ("feat/x",)})
        assert [a["branch"] for a in sent["data"]["anchors"]] == ["feat/x"]
        assert "held_reason" not in sent["data"]
        assert sent["line"].branch == "feat/x", "a rewrite by title is judged from the line the entry goes to"

    @pytest.mark.asyncio
    async def test_reads_of_two_unrelated_branches_hold_the_entry_whatever_it_binds(self) -> None:
        sent = await _sent({"knowledge/note/a": ("feat/x",), "knowledge/note/b": ("feat/y",)})
        data = sent["data"]
        assert "anchors" not in data
        assert "feat/x" in data["held_reason"]
        assert "feat/y" in data["held_reason"]
        assert not data.get("hold_only_if_bound"), "a guess between two lines is held even when it binds no code"
        assert data["line_unmeasured"]

    @pytest.mark.asyncio
    async def test_reads_of_the_base_change_nothing(self) -> None:
        """The control: the table of part 4b, exactly as before."""
        sent = await _sent({"knowledge/note/a": ("main",)})
        assert "anchors" not in sent["data"]
        assert "held_reason" not in sent["data"]
        assert sent["data"]["line_unmeasured"]

    @pytest.mark.asyncio
    async def test_a_measured_line_is_never_overruled(self) -> None:
        sent = await _sent({"knowledge/note/a": ("feat/x",)}, answer=_ON_FEATURE)
        assert [a["branch"] for a in sent["data"]["anchors"]] == ["feat/y"]


class _FakeGateway:
    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}


async def _receipt(resolution: AnchorResolution, answer: dict[str, Any]) -> str:
    return await knowledge_tool._render_stored(
        _FakeGateway(),  # type: ignore[arg-type] — structural stand-in
        _PROJECT, {"fqn": "pid::knowledge/note/h1", "linked_count": 0, **answer},
        title="t", content="c", entry_type="note", patterns=[], resolution=resolution,
    )


class TestTheReceipt:
    @pytest.mark.asyncio
    async def test_a_placement_by_origin_names_its_evidence_not_git(self) -> None:
        resolution = AnchorResolution(
            anchors=[{"repo_id": _REPO, "branch": "feat/x", "commit_sha": ""}], derived_branch="feat/x",
            derived_source="origin", origin_lines=("feat/x",), origin_entries=("knowledge/note/a",),
        )
        text = await _receipt(resolution, {"anchored_branches": ["feat/x"]})
        assert 'found_by="origin"' in text
        assert "knowledge/note/a" in text
        assert "git in your working tree" not in text, "nothing was measured in a tree"

    @pytest.mark.asyncio
    async def test_a_measured_placement_still_names_git(self) -> None:
        """The control: the receipt of a measured line is the one it always was."""
        resolution = AnchorResolution(anchors=[{"repo_id": _REPO, "branch": "feat/x", "commit_sha": ""}],
                                      derived_branch="feat/x", derived_source="session")
        text = await _receipt(resolution, {"anchored_branches": ["feat/x"]})
        assert "git in your working tree" in text

    @pytest.mark.asyncio
    async def test_a_hold_between_lines_names_the_lines(self) -> None:
        resolution = AnchorResolution(anchors=[], branch_unknown=True, origin_lines=("feat/x", "feat/y"),
                                      origin_entries=("knowledge/note/a", "knowledge/note/b"))
        fields = placement_fields(resolution)
        text = await _receipt(resolution, {"held_reason": fields["held_reason"],
                                           "line_unmeasured": fields["line_unmeasured"]})
        assert "<held " in text
        assert "feat/x" in text
        assert "feat/y" in text


_PROBE = """
import asyncio, json
import mcp_server.server as s
import mcp_server.tools.knowledge_tool as kt
from mcp.client import Client

s._init_mode_manager()
ROWS = %(rows)s


class Store:
    def __init__(self):
        self.created = []

    async def get_knowledge(self, project_id, fqn, **_):
        return {"fqn": "p-id::knowledge/note/feature", "type": "note", "title": "On feat/x", "content": "Body.\\n",
                "format": "markdown", "tags": [], "affected_patterns": [], "branches": ["feat/x"],
                "content_hash": "h1"}

    async def get_session_branch(self, *_a, **_k):
        return %(nothing)s

    async def list_branches(self, *_a, **_k):
        return {"branches": ROWS}

    async def create_knowledge(self, project_id, data, **_):
        self.created.append([a["branch"] for a in data.get("anchors", [])])
        return {"fqn": "p-id::knowledge/note/new%%d" %% len(self.created), "linked_count": 0,
                "anchored_branches": self.created[-1]}

    def __getattr__(self, name):
        async def _empty(*_a, **_k):
            return {}
        return _empty


store = Store()


async def _project(*_a, **_k):
    return "p-id"


kt.get_client = lambda: store
kt.resolve_project = _project


async def write(client, title):
    got = await client.call_tool("store_knowledge", {"title": title, "content": "c", "project": "p"})
    return {"is_error": bool(got.is_error), "anchors": store.created[-1] if store.created else None,
            "text": got.content[0].text if got.content else ""}


async def main():
    out = {}
    async with Client(s.mcp, mode="legacy") as a, Client(s.mcp, mode="legacy") as b:
        await a.call_tool("get_knowledge", {"fqn": "knowledge/note/feature", "project": "p"})
        out["a"] = await write(a, "A wrote")
        out["b"] = await write(b, "B wrote")
    async with Client(s.mcp, mode="2026-07-28") as modern:
        await modern.call_tool("get_knowledge", {"fqn": "knowledge/note/feature", "project": "p"})
        out["sessionless"] = await write(modern, "No session wrote")
    print(json.dumps(out))


asyncio.run(main())
"""


@functools.lru_cache(maxsize=1)
def _run() -> dict[str, Any]:
    env = {
        **os.environ,
        "AI_COUNCIL_MCP_TOOL_PROFILE": "dev",
        "AI_COUNCIL_MCP_CONTEXT": "standalone",
        "AI_COUNCIL_API_TOKEN": "",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
    }
    probe = _PROBE % {"rows": repr(_ROWS), "nothing": repr(_NOTHING)}
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env, check=False,
                          timeout=180)
    if done.returncode != 0:
        msg = f"the two-session probe did not run:\n{done.stderr[-3000:]}"
        raise AssertionError(msg)
    answer: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return answer


class TestTwoSessionsOnOneServer:
    def test_the_session_that_read_a_feature_entry_writes_on_its_branch(self) -> None:
        step = _run()["a"]
        assert not step["is_error"], step["text"]
        assert step["anchors"] == ["feat/x"], step["text"]

    def test_the_session_that_read_nothing_is_not_placed_by_the_other_s_read(self) -> None:
        step = _run()["b"]
        assert not step["is_error"], step["text"]
        assert step["anchors"] == [], step["text"]

    def test_a_client_with_no_session_has_no_origin(self) -> None:
        step = _run()["sessionless"]
        assert not step["is_error"], step["text"]
        assert step["anchors"] == [], step["text"]


class _BranchesDownError(Exception):
    """The gateway could not list the project's branches."""


class TestALookupThatFailedSaysSo:
    @pytest.mark.asyncio
    async def test_the_reads_not_used_are_named_not_swallowed(self) -> None:
        from mcp_server.tools.origin_line import place_by_origin

        client = gateway_double(list_branches=_BranchesDownError())
        unplaced = AnchorResolution(anchors=[], branch_unknown=True)
        with patch("mcp_server.tools.origin_line.KNOWLEDGE_ORIGIN.received",
                   return_value={"knowledge/note/a": ("feat/x",)}):
            placed = await place_by_origin(client, _PROJECT, "", unplaced)
        assert placed.anchors == []
        assert "was not used" in placed.warning
