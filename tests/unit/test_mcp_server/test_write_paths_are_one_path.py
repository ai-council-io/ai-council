"""`store_knowledge` and `batch_store_knowledge` build the SAME request (AF-158).

Until this gate, the batch tool was a degraded copy of the single one: it sent no branch
anchors at all, so an agent working on a branch wrote a batch of notes about that work and
published every one of them to everybody. It also sent no `cited_files`, ran no duplicate
check, and printed no warning about an anchor that reached nothing.

The gate is derived from the OPPOSITE side of the seam: it EXECUTES both tools against a
fake gateway and compares the request dicts they actually produced. A test listing the fields
it expects would be written by the same person who forgot one — and would forget the same
one. A field added to `_prepare_entry` tomorrow is covered here without anyone remembering
this file.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from mcp_server.tools import knowledge_tool as kt


class _FakeClient:
    """Records what the tools asked the gateway to do."""

    def __init__(self, branches: list[dict[str, str]] | None = None) -> None:
        self.created: list[dict[str, Any]] = []
        self._branches = branches if branches is not None else [
            {"name": "feature/x", "repo_id": "repo-1", "status": "active"},
        ]
        #: What the working tree last reported. Mutable so a test can put the
        #: gateway into "nobody measured" without swapping the whole client out —
        #: the refusal tests assert on THIS instance's `created`.
        self.observed = "feature/x"

    async def list_branches(self, _project_id: str) -> dict[str, Any]:
        return {"branches": self._branches}

    async def get_session_branch(
        self, _project_id: str, *, session_id: str = "", tree: str = "",  # noqa: ARG002
    ) -> dict[str, Any]:
        """The tree's report — since 2026-08-26 the only source of a branch."""
        if not self.observed:
            return {"branch": "", "candidates": []}
        return {
            "branch": self.observed, "observed_at": 1, "age_seconds": 2,
            "candidates": [self.observed],
        }

    async def create_knowledge(
        self, _project_id: str, data: dict[str, Any], *, line: object,
    ) -> dict[str, Any]:
        self.created.append(data)
        return {
            "fqn": f"p::knowledge/note/{len(self.created)}",
            "linked_count": 1,
            "anchored_branches": ["feature/x"],  # NAMES — see AF-322
            "pattern_bindings": [{"pattern": "Widget", "matched": 1, "verdict": "linked"}],
        }

    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}


_ENTRY: dict[str, Any] = {
    "type": "decision",
    "title": "A title",
    "content": "A body long enough to be a body.",
    "format": "markdown",
    "tags": ["one", "two"],
    "affected_patterns": ["Widget"],
    "cited_files": ["services/foo/bar.py"],
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _FakeClient:
    fake = _FakeClient()
    monkeypatch.setattr(kt, "get_client", lambda: fake)

    async def _project(_p: str) -> str:
        return "proj"

    async def _repo(_pid: str, r: str) -> str:
        return r

    monkeypatch.setattr(kt, "resolve_project", _project)
    monkeypatch.setattr(kt, "resolve_repo", _repo)
    monkeypatch.setattr(kt, "current_task_id", lambda: "task-1")
    return fake


def _fn(tool: Any) -> Any:
    """The plain coroutine behind an MCP tool (wrapped or not, depending on the runtime)."""
    return getattr(tool, "fn", tool)


async def _single(**over: Any) -> str:
    return await _fn(kt.store_knowledge)(
        title=_ENTRY["title"], content=_ENTRY["content"], project="proj",
        type=_ENTRY["type"], format=_ENTRY["format"], tags=_ENTRY["tags"],
        affected_patterns=_ENTRY["affected_patterns"],
        cited_files=_ENTRY["cited_files"],
        **{"repo": "", **over},
    )


async def _batch(**over: Any) -> str:
    return await _fn(kt.batch_store_knowledge)(
        entries=json.dumps([_ENTRY]), project="proj",
        **{"repo": "", **over},
    )


@pytest.mark.asyncio
class TestSameRequest:
    async def test_both_tools_build_an_identical_create_request(
        self, client: _FakeClient,
    ) -> None:
        await _single()
        await _batch()

        assert len(client.created) == 2
        single, batch = client.created
        assert single == batch, (
            "the two writing tools must send the same request; a key present in one and "
            "not the other is a rule that applies only to whichever door you used"
        )

    async def test_the_batch_path_anchors_to_the_branch_it_was_told(
        self, client: _FakeClient,
    ) -> None:
        # The defect itself, named: without this the batch landed on the project defaults.
        await _batch()
        assert client.created[0]["anchors"] == [
            {"repo_id": "repo-1", "branch": "feature/x", "commit_sha": "",
             "task_id": "task-1"},
        ]

    async def test_both_paths_write_an_unmeasured_entry_identically(
        self, client: _FakeClient,
    ) -> None:
        """The parity claim, on the case that changed under it (AF-345, then HK-D25).

        This fake project HAS a branch, and nothing was measured. Until HK-D25 that was a refusal; now
        both doors write the entry as knowledge of the project, marked, never on a guessed branch.

        The parity is what matters here and it survives: whatever the rule is, the single and batch
        doors must apply it the same way. A write on one door and a refusal on the other would be
        worse than either rule alone.
        """
        client.observed = ""  # nothing measured, so nothing to anchor to
        single = await _single()
        batch = await _batch()

        assert "Branch unknown" not in single
        assert "Branch unknown" not in batch
        assert len(client.created) == 2
        first, second = client.created
        assert first == second
        assert "anchors" not in first
        assert first["line_unmeasured"]

    async def test_no_branch_named_means_no_anchors_where_none_can_be_wrong(
        self, client: _FakeClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """And where the project has no branch graph, both doors still write.

        The original control, kept on the input it is still true of: with no branches
        the defaults are the only place an entry can go, so refusing would fail work
        it cannot improve.
        """
        empty = _FakeClient(branches=[])
        empty.observed = ""
        # The `client` fixture is still needed for its `resolve_project` / `resolve_repo`
        # patches; only the gateway swaps, to one whose project has no branch graph.
        monkeypatch.setattr(kt, "get_client", lambda: empty)
        await _single()
        await _batch()

        single, batch = empty.created
        assert "anchors" not in single
        assert single == batch

    async def test_the_batch_report_is_the_single_report(
        self, client: _FakeClient,
    ) -> None:
        out = await _batch()
        assert "<batch_knowledge_stored" in out
        assert "<knowledge_stored" in out, (
            "each entry of a batch gets the same report it would get alone"
        )
        assert "<branches" in out, "including where it landed"


@pytest.mark.asyncio
class TestDeadAnchorsReachTheAuthor:
    async def test_a_dead_anchor_is_named_with_its_repair(
        self, client: _FakeClient, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _create(_pid: str, data: dict[str, Any], *, line: object) -> dict[str, Any]:
            client.created.append(data)
            return {
                "fqn": "p::knowledge/note/1",
                # Linked — so the old all-or-nothing warning stayed silent here.
                "linked_count": 12,
                "pattern_bindings": [
                    {"pattern": "Widget", "matched": 12, "verdict": "linked"},
                    {"pattern": ".*chat.*", "matched": 568, "verdict": "topic_word"},
                ],
            }

        monkeypatch.setattr(client, "create_knowledge", _create)
        out = await _batch()

        assert "<dead_anchors" in out
        assert ".*chat.*" in out
        assert "568" in out
        assert "narrow" in out.lower() or "name the module" in out.lower()
        assert "Widget" not in out.split("<dead_anchors")[1], (
            "a live anchor must not be listed as dead"
        )

    async def test_all_anchors_live_prints_nothing_about_anchors(
        self, client: _FakeClient,
    ) -> None:
        # The control case. An ordinary write must stay quiet, or the warning becomes noise
        # and stops being read.
        out = await _batch()
        assert "<dead_anchors" not in out
        assert "<pattern_warning" not in out
