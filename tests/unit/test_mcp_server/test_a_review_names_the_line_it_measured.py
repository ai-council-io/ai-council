"""A review is a WRITE, so it may not take the silent fallback a read takes.

`measured_branch` collapses "nobody measured" and "two trees disagree" into `""`
on purpose: a read that cannot place itself is served the base layer, which is
narrower than the truth and never wrong. A review run is the opposite shape — it
stores verdicts into a branch overlay and those verdicts are then REUSED, so a
line it could not name is a line whose results would be filed against the wrong
one, permanently, and would read as "already reviewed" from every surface.

**The discriminating test is `test_a_read_and_a_review_answer_the_same_input
_differently`.** Every other assertion here passes on an implementation that just
delegates to `measured_branch` and reports no refusal, because on the happy path
the two agree — and that delegation is exactly the plausible wrong version.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_server.tools.branch_anchors import measured_branch, review_branch

from tests.unit.mcp_caller import calling_as


class _Client:
    """A gateway client answering the branch memo, or failing."""

    def __init__(self, payload: dict[str, Any] | None = None,
                 raises: Exception | None = None) -> None:
        self._payload = payload
        self._raises = raises
        self.calls: list[tuple[str, str]] = []

    async def get_session_branch(
        self, project_id: str, *, session_id: str = "", tree: str = "",  # noqa: ARG002
    ) -> dict[str, Any] | None:
        self.calls.append((project_id, session_id))
        if self._raises is not None:
            raise self._raises
        return self._payload


@pytest.mark.asyncio
async def test_a_measured_branch_is_the_line_under_review() -> None:
    client = _Client({"branch": "feat/x", "age_seconds": 4})

    with calling_as(session_id="sess"):
        line = await review_branch(client, "pid")

    assert line.branch == "feat/x"
    assert line.refusal_reason == ""
    assert line.usable is True
    assert client.calls == [("pid", "sess")]


@pytest.mark.asyncio
async def test_a_read_and_a_review_answer_the_same_input_differently() -> None:
    """The one input that separates this helper from the read-side one.

    A review that delegated to `measured_branch` would return an empty branch and
    NO reason, and the caller would send `""` to review-service — which answers
    "the graph knows no branch ''". The developer is then told about a branch they
    never named, by a service they cannot fix, instead of being told that nothing
    measured their tree.
    """
    payload = {"branch": "", "candidates": []}

    with calling_as(session_id="sess"):
        assert await measured_branch(_Client(payload), "pid") == ""
        line = await review_branch(_Client(payload), "pid")
    assert line.branch == ""
    assert line.usable is False
    assert line.refusal_reason, "the review took the read's silence"


@pytest.mark.asyncio
async def test_two_trees_disagreeing_names_both_and_not_one() -> None:
    """A refusal naming ONE candidate reads as "we found this branch and declined".

    Both are needed because the remedy is the caller's: they know which tree is
    theirs, and nothing here does.
    """
    client = _Client({"branch": "", "candidates": ["feat/a", "feat/b"]})

    with calling_as(session_id="sess"):
        line = await review_branch(client, "pid")

    assert line.usable is False
    assert "feat/a" in line.refusal_reason
    assert "feat/b" in line.refusal_reason


@pytest.mark.asyncio
async def test_the_two_refusals_do_not_share_a_sentence() -> None:
    """"Nobody measured" sends the developer to their hooks; "trees disagree"
    sends them to close the other checkout. One wording for both sends half of
    them to the wrong remedy."""
    with calling_as(session_id="s"):
        nobody = await review_branch(_Client({"branch": ""}), "pid")
        disagree = await review_branch(_Client({"branch": "", "candidates": ["a", "b"]}), "pid")

    assert nobody.refusal_reason != disagree.refusal_reason


@pytest.mark.asyncio
async def test_a_gateway_that_cannot_answer_is_a_refusal_not_a_branch() -> None:
    with calling_as(session_id="sess"):
        line = await review_branch(_Client(raises=RuntimeError("gateway down")), "pid")

    assert line.usable is False
    assert line.refusal_reason


class _ClientReportingElsewhere(_Client):
    """A gateway whose memo holds NOTHING for this project and something for another.

    The shape of the first live call on 2026-09-22: the agent asked for the forge project
    whose URL its checkout carries, while its hooks report that checkout under a local
    project analysing the same tree.
    """

    def __init__(self, elsewhere: list[str], *, listing_fails: bool = False) -> None:
        super().__init__({"branch": "", "candidates": []})
        self._elsewhere = elsewhere
        self._listing_fails = listing_fails

    async def get_session_projects(
        self, *, session_id: str = "", tree: str = "",  # noqa: ARG002
    ) -> dict[str, Any]:
        if self._listing_fails:
            msg = "gateway down"
            raise RuntimeError(msg)
        return {"projects": list(self._elsewhere), "source": "session"}

    async def list_projects(self, *, all_companies: bool = False) -> dict[str, Any]:  # noqa: ARG002
        return {"projects": [
            {"id": "pid", "name": "dwh/northwind/airflow"},
            {"id": "other", "name": "northwind-dwh"},
        ]}


@pytest.mark.asyncio
async def test_a_checkout_reporting_to_another_project_is_told_which() -> None:
    """"Install the AI Council hooks" is advice for a checkout nothing measured. This
    one WAS measured — under another project — so that advice sends the reader to fix
    something that works, while the answer they need was one gateway call away."""
    with calling_as(session_id="sess"):
        line = await review_branch(_ClientReportingElsewhere(["other"]), "pid")

    assert line.usable is False
    assert "northwind-dwh" in line.refusal_reason, line.refusal_reason
    assert "install the AI Council hooks" not in line.refusal_reason
    # Both repairs: on the live input the project the tree reports to could not host a
    # review at all, so naming only "review it there" would have moved the refusal.
    assert "start the session in the checkout's own directory" in line.refusal_reason


@pytest.mark.asyncio
async def test_a_checkout_nothing_measured_keeps_the_hooks_advice() -> None:
    """The control: with no report anywhere, the hooks are the likeliest cause."""
    with calling_as(session_id="sess"):
        quiet = await review_branch(_ClientReportingElsewhere([]), "pid")
        this_one_only = await review_branch(_ClientReportingElsewhere(["pid"]), "pid")
        unknown = await review_branch(
            _ClientReportingElsewhere(["other"], listing_fails=True), "pid",
        )

    for line in (quiet, this_one_only, unknown):
        assert line.usable is False
        assert "install the AI Council hooks" in line.refusal_reason, line.refusal_reason
