"""The pre-commit review finds its repository from what the caller HAS, and says why not.

Measured 2026-09-22 08:47 UTC, the first two calls an agent made to `review_local_changes`
on a real project: the tool demanded `repo_id` — a Council-internal UUID no agent is ever
shown — and the agent passed the repository's NAME. The id reached the orchestrator, the
identity read found no such repository, the base check fetched the agent's own remote
anonymously, and the answer the agent got was "could not read Username … this is our side
rather than your diff". The finding that mattered was computed one hop earlier and dropped.

So the repository is SELECTED rather than demanded, from facts the caller holds:

    repo named (id or name)         that one, or a refusal listing the project's repositories
    the project has one repository  that one
    the caller's remote             the forge repository it spells, in any form git prints
    otherwise                       a refusal listing every repository, before anything runs

The gateway client is the one true boundary here and is doubled; the selection, the
dispatch and the rendering are production code.

**The discriminating input is a project with TWO repositories.** With one, every
implementation — including the one that ignores `repo` and `remote` entirely — passes.
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp_server.tools import local_review
from mcp_server.tools.branch_anchors import LineUnderReview

_PATCH = (
    "diff --git a/app/one.py b/app/one.py\n"
    "--- a/app/one.py\n"
    "+++ b/app/one.py\n"
    "@@ -1,2 +1,3 @@\n"
    " keep\n"
    "+added\n"
    "-removed\n"
)
_NUMSTAT = "1\t1\tapp/one.py\n"

_API = {
    "id": "22222222-2222-2222-2222-222222222222", "name": "api",
    "provider": "gitlab", "canonical_url": "https://gl.example.test/team/api.git",
}
_WEB = {
    "id": "44444444-4444-4444-4444-444444444444", "name": "web",
    "provider": "gitlab", "canonical_url": "https://gl.example.test/team/web.git",
}
_LOCAL = {
    "id": "55555555-5555-5555-5555-555555555555", "name": "northwind-dwh",
    "provider": "local", "canonical_url": "local://55555555", "local_path": "northwind-dwh",
}


class _Client:
    """The gateway: one project, the base check, the dispatch and the read."""

    def __init__(
        self,
        repositories: list[dict[str, Any]],
        bases: dict[str, Any] | None = None,
    ) -> None:
        self._repositories = repositories
        self._bases = bases or {"resolvable": ["base-sha"]}
        self.bases_asked: list[str] = []
        self.dispatched: list[str] = []
        self.dispatched_bases: list[str] = []

    async def get_project(self, project_id: str) -> dict[str, Any]:
        return {"id": project_id, "repositories": self._repositories}

    async def resolve_review_bases(
        self, project_id: str, repo_id: str, *, wanted: list[str],
    ) -> dict[str, Any]:
        self.bases_asked.append(repo_id)
        answer = {"resolvable": [], "unresolved_reason": "", "unreadable_reason": "",
                  "unaddressable_reason": ""}
        answer.update(self._bases)
        return answer

    async def run_review(
        self, project_id: str, repo_id: str, branch: str, *,
        base_sha: str, files: list[dict[str, Any]],
        hunks: list[dict[str, Any]], truncated: str = "",
    ) -> dict[str, Any]:
        self.dispatched.append(repo_id)
        self.dispatched_bases.append(base_sha)
        return {"run_id": "r1", "state": "RUNNING", "unavailable_reason": ""}

    async def get_review_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        return {
            "state": "COMPLETED", "run_id": run_id,
            "result": {
                # Every key `CoverageSchema` carries, so the renderer reads what the
                # gateway sends rather than what this fake happened to include.
                "coverage": {
                    "selected": 1, "reused": 0, "checked": 1, "failed": 0,
                    "waived": 0, "verdict": "covered", "reasons": {}, "rate": 1.0,
                    "unmeasurable_reason": "",
                },
                "findings": [], "stored": True, "degraded": "",
                "second_pass": {"outcome": "performed", "dropped_by_model": 0,
                                "dropped_mechanically": 0},
            },
        }


def _wire(monkeypatch: pytest.MonkeyPatch, client: _Client) -> None:
    monkeypatch.setattr(local_review, "get_client", lambda: client)

    async def _project(_name: str) -> str:
        return "pid"

    async def _line(*_args: object, **_kwargs: object) -> LineUnderReview:
        return LineUnderReview(branch="feat/x")

    monkeypatch.setattr(local_review, "resolve_project", _project)
    monkeypatch.setattr(local_review, "review_branch", _line)
    monkeypatch.setattr(
        local_review, "review_poll_ceiling_seconds", lambda _n, **_kwargs: 0.05,
    )


async def _review(**kwargs: str) -> str:
    return await asyncio.wait_for(
        local_review.review_local_changes(
            project="proj", base_sha="base-sha", patch=_PATCH, numstat=_NUMSTAT,
            **kwargs,
        ),
        timeout=5,
    )


@pytest.mark.asyncio
async def test_the_only_repository_needs_no_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """The live failure's shape: a single local repository, a forge remote on the checkout."""
    client = _Client([_LOCAL])
    _wire(monkeypatch, client)

    out = await _review(remote="https://gl.example/dwh/northwind/airflow.git")

    assert client.bases_asked == [_LOCAL["id"]]
    assert client.dispatched == [_LOCAL["id"]]
    assert client.dispatched_bases == ["base-sha"], (
        "the run was not told the commit the diff applies to, so the reviewer has "
        "nowhere to stand"
    )
    assert "1 checked" in out, out


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "remote",
    [
        "git@gl.example.test:team/web.git",
        "ssh://git@gl.example.test/team/web",
        "https://GL.example.test/Team/Web/",
    ],
)
async def test_the_callers_remote_picks_the_repository_it_spells(
    monkeypatch: pytest.MonkeyPatch, remote: str,
) -> None:
    client = _Client([_API, _WEB])
    _wire(monkeypatch, client)

    await _review(remote=remote)

    assert client.bases_asked == [_WEB["id"]], (
        f"{remote!r} is web's address in another spelling, and a different repository "
        f"was reviewed: {client.bases_asked}"
    )
    assert client.dispatched == [_WEB["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("repo", ["web", _WEB["id"]])
async def test_a_named_repository_wins_over_the_remote(
    monkeypatch: pytest.MonkeyPatch, repo: str,
) -> None:
    """A name or an id — the caller sees names in `list_projects`, never ids."""
    client = _Client([_API, _WEB])
    _wire(monkeypatch, client)

    await _review(repo=repo, remote="git@gl.example.test:team/api.git")

    assert client.dispatched == [_WEB["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"remote": "https://elsewhere.test/someone/fork.git"}, "none of them"),
        ({}, "none of them"),
        ({"repo": "northwind-dwh"}, "not found"),
    ],
)
async def test_an_unselectable_repository_is_refused_with_the_ones_that_exist(
    monkeypatch: pytest.MonkeyPatch, kwargs: dict[str, str], why: str,
) -> None:
    """Refused BEFORE anything is spent, and the refusal names what the caller can pass."""
    client = _Client([_API, _WEB])
    _wire(monkeypatch, client)

    out = await _review(**kwargs)

    assert client.bases_asked == [] and client.dispatched == [], (
        "a review that could not name its repository still asked the orchestrator"
    )
    assert "which repository" in out
    for repo in (_API, _WEB):
        assert repo["name"] in out and repo["id"] in out, out
    assert why in out.lower(), out


@pytest.mark.asyncio
async def test_an_address_the_project_lacks_is_the_projects_to_fix_not_ours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fourth answer of the base check, rendered with its own owner.

    "This is our side rather than your diff" is right when git could not be asked and
    wrong here: the repository has no address Council can fetch, and the repair is in
    the project's configuration.
    """
    client = _Client(
        [_LOCAL],
        bases={"unaddressable_reason": "repository northwind-dwh is local and its path "
               "on this installation is not recorded"},
    )
    _wire(monkeypatch, client)

    out = await _review()

    assert client.dispatched == [], "a review was dispatched against no address"
    assert "is not recorded" in out
    assert "configuration" in out
    assert "our side" not in out, out


@pytest.mark.asyncio
async def test_a_clone_that_could_not_be_asked_is_still_ours(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the owner split: the old answer survives on the input it was
    written for."""
    client = _Client(
        [_LOCAL], bases={"unreadable_reason": "the review clone could not be asked: boom"},
    )
    _wire(monkeypatch, client)

    out = await _review()

    assert client.dispatched == []
    assert "boom" in out
    assert "Council's side" in out, out


@pytest.mark.asyncio
async def test_the_poll_is_told_what_the_base_check_already_spent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The proxy counts the whole call, and the base check comes first.

    It may wait minutes (`gateway_review.BASES_READ_TIMEOUT_SECONDS`), so a poll sized
    as if the call had just begun would outlive the proxy on a large review and hand the
    agent a cut connection instead of "STILL RUNNING — call again".
    """
    class _SlowBases(_Client):
        async def resolve_review_bases(
            self, project_id: str, repo_id: str, *, wanted: list[str],
        ) -> dict[str, Any]:
            await asyncio.sleep(0.05)
            return await super().resolve_review_bases(project_id, repo_id, wanted=wanted)

    client = _SlowBases([_LOCAL])
    _wire(monkeypatch, client)
    asked: list[dict[str, Any]] = []

    def _ceiling(groups: int, **kwargs: Any) -> float:  # noqa: ANN401
        asked.append({"groups": groups, **kwargs})
        return 0.05

    monkeypatch.setattr(local_review, "review_poll_ceiling_seconds", _ceiling)

    await _review()

    assert asked, "the poll was never sized"
    assert asked[0].get("spent_seconds", 0.0) >= 0.05, (
        f"the poll was sized as if the call had just begun: {asked}"
    )


class _NothingJudged(_Client):
    """A run that COMPLETED having judged nothing — the live answer of 2026-09-22."""

    _REASON = (
        "this review asked for a checkout without resolving both ends of the "
        "comparison. Nothing was reviewed. Next step: resolve the base and the head "
        "before the run starts"
    )

    async def get_review_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        return {
            "state": "COMPLETED", "run_id": run_id,
            "result": {
                "coverage": {
                    "selected": 1, "reused": 0, "checked": 0, "failed": 1,
                    "waived": 0, "verdict": "partial", "reasons": {self._REASON: 1},
                    "rate": 0.0, "unmeasurable_reason": "",
                },
                "findings": [], "stored": True, "degraded": "",
                "second_pass": {"outcome": "performed", "dropped_by_model": 0,
                                "dropped_mechanically": 0},
            },
        }


@pytest.mark.asyncio
async def test_a_run_that_judged_nothing_never_reads_as_clean(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measured live 2026-09-22: "Reviewed 1 unit(s) — partial … Nothing was raised."

    Every selected unit had failed, the reason sat in `coverage.reasons`, and the tool
    printed neither — only the number SELECTED under the word "Reviewed" and the one
    sentence this surface reserves for a review that judged the material. An agent
    deciding whether to commit reads that as a clean bill.
    """
    client = _NothingJudged([_LOCAL])
    _wire(monkeypatch, client)

    out = await _review()

    assert "Nothing was raised" not in out, out
    assert "Reviewed 1 unit" not in out, out
    assert "0 checked" in out and "1 failed" in out, out
    assert "without resolving both ends" in out, (
        f"the reason every unit failed never reached the caller: {out}"
    )
