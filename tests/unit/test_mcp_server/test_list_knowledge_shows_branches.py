"""``list_knowledge`` must tell the reader which branch an entry lives on.

An agent decides from this listing what to read, what to trust and what to merge.
It could not see placement at all until 2026-08-04, and the omission had a cost:
in the twelfth e2e round an entry written on ``feat/rewind``, visible only there
and marked SECRET, was merged into a ``master``-anchored one and published to the
whole repository (D21). graph-service refuses that merge now — but a refusal
teaches the agent only after it has already tried, and every other conclusion it
draws from an unlabelled list is made on the same missing information.

Entries anchored to no branch stay unlabelled on purpose. That is not an unknown
value: it is the pre-branch shape, visible to everyone, and printing "none" on
most of a project's history would bury the entries that ARE private.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.tools.knowledge_tool import list_knowledge

from tests.unit.gateway_double import gateway_double


def _client(entries: list[dict[str, object]]) -> AsyncMock:
    """`{"branch": ""}` — the gateway's answer when nobody measured, which is the
    road these listing tests describe. Bare, it came back as a truthy coroutine
    that `_observed_branch` turned into a branch name, so the tests about an
    unscoped listing were running the scoped one."""
    return gateway_double(
        get_session_branch={"branch": ""},
        list_knowledge={
            "entries": entries, "total": len(entries), "has_more": False,
        },
    )


async def _render(entries: list[dict[str, object]]) -> str:
    client = _client(entries)
    with (
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch(
            "mcp_server.tools.knowledge_tool.resolve_project",
            AsyncMock(return_value="pid"),
        ),
        patch(
            "mcp_server.tools.knowledge_tool.resolve_repo",
            AsyncMock(return_value=""),
        ),
        patch(
            "mcp_server.tools.knowledge_tool.current_task_id", return_value="",
        ),
    ):
        return await list_knowledge(project="p")


class TestTheBriefingNamesTheBranchToo:
    """``brief_me_on`` is often the ONLY surface an entry reaches the agent
    through — its own comment says so. A placement visible in the listing and
    absent from the brief would label the path nobody reads."""

    def test_an_entry_on_a_feature_branch_is_labelled(self) -> None:
        from mcp_server.tools.enforcement import _fmt_brief  # noqa: PLC0415

        out = _fmt_brief({
            "target_fqn": "f", "target_type": "file",
            "knowledge": [{
                "type": "note", "title": "the rewind experiment",
                "content": "body", "branches": ["feat/rewind"],
            }],
        })

        assert 'branches="feat/rewind"' in out

    def test_an_entry_on_no_branch_is_not_labelled(self) -> None:
        from mcp_server.tools.enforcement import _fmt_brief  # noqa: PLC0415

        out = _fmt_brief({
            "target_fqn": "f", "target_type": "file",
            "knowledge": [{
                "type": "note", "title": "everyone sees this",
                "content": "body", "branches": [],
            }],
        })

        assert "branches=" not in out
        assert "everyone sees this" in out

    def test_an_older_payload_without_the_field_still_renders(self) -> None:
        """rag-service is a separate deployable and may be older than this."""
        from mcp_server.tools.enforcement import _fmt_brief  # noqa: PLC0415

        out = _fmt_brief({
            "target_fqn": "f", "target_type": "file",
            "knowledge": [{"type": "note", "title": "old", "content": "body"}],
        })

        assert "branches=" not in out
        assert 'title="old"' in out


@pytest.mark.asyncio
class TestPlacementIsVisible:
    async def test_an_entry_private_to_a_branch_says_so(self) -> None:
        out = await _render([{
            "fqn": "p::knowledge/note/1", "title": "Rewind notes",
            "type": "note", "format": "markdown", "linked_count": 2,
            "branches": ["feat/rewind"],
        }])

        assert "<branches>feat/rewind</branches>" in out

    async def test_several_branches_are_all_named(self) -> None:
        """An entry that reached the default by merge lives on both, and which
        ones decide who can see it."""
        out = await _render([{
            "fqn": "p::knowledge/note/1", "title": "Shipped",
            "type": "note", "format": "markdown", "linked_count": 0,
            "branches": ["master", "feat/rewind"],
        }])

        assert "<branches>master, feat/rewind</branches>" in out

    async def test_an_entry_on_no_branch_is_not_labelled(self) -> None:
        out = await _render([{
            "fqn": "p::knowledge/note/1", "title": "Everyone sees this",
            "type": "note", "format": "markdown", "linked_count": 0,
            "branches": [],
        }])

        assert "<branches>" not in out
        assert "Everyone sees this" in out

    async def test_a_payload_without_the_field_does_not_break_the_listing(
        self,
    ) -> None:
        """The gateway is a separate deployable; a listing must survive it being
        older than this tool, and stay readable rather than raise."""
        out = await _render([{
            "fqn": "p::knowledge/note/1", "title": "Old shape",
            "type": "note", "format": "markdown", "linked_count": 0,
        }])

        assert "<branches>" not in out
        assert "Old shape" in out

    async def test_blank_entries_in_the_list_are_dropped(self) -> None:
        out = await _render([{
            "fqn": "p::knowledge/note/1", "title": "Padded",
            "type": "note", "format": "markdown", "linked_count": 0,
            "branches": ["", "master", ""],
        }])

        assert "<branches>master</branches>" in out


@pytest.mark.asyncio
class TestTheWriteReportsBoth:
    """A successful anchor and a caveat about it are not alternatives.

    A branch Council has not seen is anchored from the author's word: the entry
    lands where they meant it to, AND the placement rests on something Council
    cannot check yet. Reporting only the first is how the second went silent the
    day unseen branches started anchoring.
    """

    async def test_an_unseen_branch_reports_the_placement_and_the_caveat(
        self,
    ) -> None:
        from mcp_server.tools import knowledge_tool  # noqa: PLC0415
        from mcp_server.tools.branch_anchors import AnchorResolution  # noqa: PLC0415

        client = gateway_double(create_knowledge={
            "fqn": "p::knowledge/note/1", "linked_count": 0,
            # The SERVER's answer, which is what the placement line is built
            # from since AF-125. Before that it echoed the request, so this
            # fixture could stay silent about anchoring and the test still
            # passed — the case below is the one that exposed it.
            "anchor_count": 1,
            "anchored_branches": ["hypo/x"],  # NAMES — see AF-322
            "anchor_failures": [],
        }, list_knowledge={"entries": [], "total": 0, "has_more": False},
        # The write road looks for near-duplicates too; these tests are about
        # placement, so it finds none — the gateway's own empty shape.
        find_similar_knowledge={"results": []})
        resolved = AnchorResolution(
            anchors=[{"repo_id": "r1", "branch": "hypo/x", "commit_sha": ""}],
            warning="Council has not seen a branch 'hypo/x' yet",
        )

        with (
            patch.object(knowledge_tool, "get_client", return_value=client),
            patch.object(
                knowledge_tool, "resolve_project", AsyncMock(return_value="pid"),
            ),
            patch.object(
                knowledge_tool, "resolve_repo", AsyncMock(return_value="r1"),
            ),
            patch(
                "mcp_server.tools.origin_line.resolve_anchors",
                AsyncMock(return_value=resolved),
            ),
        ):
            out = await knowledge_tool.store_knowledge(
                title="t", content="c", project="p", repo="r1",
            )

        assert "<branches" in out
        assert "<branch_warning>" in out


@pytest.mark.asyncio
class TestThePlacementLineComesFromTheServer:
    """The answer describes the graph, not the request (AF-125).

    `store_knowledge` used to print `len(resolution.anchors)` — the anchors this
    side had just SENT. An agent therefore read `<branches count="1">feat/x` even
    when graph-service wrote no edge at all, which is precisely the case it had
    to know about: the entry exists, and the next branch-scoped read will not
    find it.

    Both cases below are needed. The first is what the defect looked like; the
    second is the control that keeps the fix from degrading into "never print a
    placement", which would lose the information the line exists for.
    """

    @staticmethod
    def _client(create_response: dict[str, object]) -> AsyncMock:
        return gateway_double(
            create_knowledge=create_response,
            list_knowledge={"entries": [], "total": 0, "has_more": False},
            find_similar_knowledge={"results": []},
        )

    @staticmethod
    async def _store(client: AsyncMock, branch: str = "feat/x") -> str:
        from mcp_server.tools import knowledge_tool  # noqa: PLC0415
        from mcp_server.tools.branch_anchors import AnchorResolution  # noqa: PLC0415

        resolved = AnchorResolution(
            anchors=[{"repo_id": "r1", "branch": branch, "commit_sha": ""}],
        )
        with (
            patch.object(knowledge_tool, "get_client", return_value=client),
            patch.object(
                knowledge_tool, "resolve_project", AsyncMock(return_value="pid"),
            ),
            patch.object(
                knowledge_tool, "resolve_repo", AsyncMock(return_value="r1"),
            ),
            patch(
                "mcp_server.tools.origin_line.resolve_anchors",
                AsyncMock(return_value=resolved),
            ),
        ):
            return await knowledge_tool.store_knowledge(
                title="t", content="c", project="p", repo="r1",
            )

    async def test_a_refused_anchor_is_not_reported_as_a_placement(self) -> None:
        out = await self._store(self._client({
            "fqn": "p::knowledge/note/1", "linked_count": 0,
            "anchor_count": 0,
            "anchored_branches": [],
            "anchor_failures": [
                {"branch": "r1/feat/x", "reason": "edge_write_refused"},
            ],
        }))

        assert "<branches" not in out, (
            "the request named a branch and the graph wrote nothing — printing a "
            "placement here is the AF-125 lie, restated at the hop the agent reads"
        )
        assert "<branch_not_anchored" in out
        assert "edge_write_refused" in out
        assert "feat/x" in out

    async def test_an_entry_on_the_defaults_says_where_it_landed(self) -> None:
        """No branch named, so the old code printed nothing at all."""
        client = self._client({
            "fqn": "p::knowledge/note/1", "linked_count": 0,
            "anchor_count": 1,
            "anchored_branches": ["stable"],  # NAMES — see AF-322
            "anchor_failures": [],
        })
        from mcp_server.tools import knowledge_tool  # noqa: PLC0415
        from mcp_server.tools.branch_anchors import AnchorResolution  # noqa: PLC0415

        with (
            patch.object(knowledge_tool, "get_client", return_value=client),
            patch.object(
                knowledge_tool, "resolve_project", AsyncMock(return_value="pid"),
            ),
            patch.object(
                knowledge_tool, "resolve_repo", AsyncMock(return_value=""),
            ),
            patch(
                "mcp_server.tools.origin_line.resolve_anchors",
                AsyncMock(return_value=AnchorResolution(anchors=[])),
            ),
        ):
            out = await knowledge_tool.store_knowledge(
                title="t", content="c", project="p",
            )

        assert '<branches count="1">stable</branches>' in out
        assert "<branch_not_anchored" not in out
