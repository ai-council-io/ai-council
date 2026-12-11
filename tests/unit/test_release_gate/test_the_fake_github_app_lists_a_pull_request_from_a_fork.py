"""The scripted GitHub App lists the open pull requests and keeps a fork's head where GitHub does (OC-4.2).

A smoke leg that reviews a pull request opened from a fork on its own line (ADR-181) drives
``fake_github.py`` as GitHub. That proves something about the product only if the fake answers the
way GitHub does where the product's own request decides the answer: a fake that called a fork's
pull request the repository's own, kept its head on a branch, or listed it whatever the query
asked would let a broken mirror pass the leg. So the fake is checked against the code that talks
to it, the whole road short of Temporal and gRPC: the REAL ``GitHubAdapter.list_open_mrs`` reads
the listing, forge-service's REAL ``_mr_to_proto`` carries it, the branch pass's REAL
``_fetchable_fork`` / ``_fork_head`` pick the heads to mirror, and the orchestrator's REAL
``populate_merge_request_heads`` fetches them with real git, under an installation token, from a
clone of the fake.

Pinned here:

* a pull request opened with ``head: "<fork owner>:<branch>"`` comes from a fork — another
  repository in ``head.repo``, its head on no branch of the target, only on
  ``refs/pull/<n>/head`` — and the mirror brings exactly that commit onto the line ``pull/<n>``;
* a pull request of the repository's own branch is not a fork, its line is the branch, and the
  mirror does not take it (the control);
* a fork that does not exist, a branch it does not have, and a second pull request of the same
  head are GitHub's 422;
* the listing is GitHub's: ``state``, ``sort``, ``direction``, ``per_page`` and ``page`` decide what
  comes back, and without an installation token nothing does.

What it does not see: a DELETED fork (``head.repo: null`` — unit tests of the adapter hold it), a
push to the fork after the pull request was opened (the fake does not move ``refs/pull/<n>/head``
then; GitHub does), closed or merged pull requests (the fake holds none). The shapes follow
GitHub's REST documentation and what ``GitHubAdapter._parse_pr`` reads.
"""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from ai_council_shared.merge_request_lines import local_ref_of
from council_agent.git_http import credential_helper_args
from forge_service.adapter import MergeRequest
from forge_service.github.adapter import GitHubAdapter
from forge_service.github.client import build_github_client
from forge_service.servicer import _mr_to_proto
from orchestrator_service.activities.clone_repo import populate_merge_request_heads
from orchestrator_service.activities.sync_branches import _fetchable_fork, _fork_head

from tests.free_port import free_port
from tests.unit.test_release_gate.test_the_fake_github_app_answers_what_the_forge_reads import (
    _bare_repository,
    _key_pair,
)
from tests.unit.test_release_gate.test_the_fake_github_app_takes_a_push_and_a_pull_request import (
    APP_ID,
    FAKE,
    GIT_HTTP_DIR,
    INSTALLATION,
    REPO,
    SETUP_URL,
    World,
    _git,
    _narrowed_token,
    _provider,
    _pushed,
)
from tests.waiting import file_text, wait_until_blocking

#: The fork, named as GitHub names one: its owner, and the target's repository name.
CONTRIBUTOR = "contributor"
FORK = f"{CONTRIBUTOR}/{REPO.split('/')[1]}"


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    """The scripted GitHub with an App on ``REPO`` and the public fork ``FORK`` beside it."""
    directory = tmp_path_factory.mktemp("fake-github-fork")
    key, public = _key_pair(directory, "app")
    _bare_repository(directory)
    fork = directory / "public" / f"{FORK}.git"
    fork.parent.mkdir(parents=True)
    assert _git("clone", "-q", "--bare", str(directory / "git" / f"{REPO}.git"), str(fork)).returncode == 0
    port = free_port()
    log = directory / "fake.log"
    with log.open("w") as sink:
        proc = subprocess.Popen(
            [sys.executable, str(FAKE), "--host", "127.0.0.1", "--port", str(port),
             "--repo", REPO, "--token", "github_pat_smoke_unused",
             "--app-id", APP_ID, "--app-public-key", str(public),
             "--installation-id", INSTALLATION, "--setup-url", SETUP_URL,
             "--git-root", str(directory / "git"), "--public-git-root", str(directory / "public")],
            stdout=subprocess.DEVNULL, stderr=sink, text=True,
            env={**os.environ, "PYTHONPATH": str(GIT_HTTP_DIR)},
        )
    try:
        wait_until_blocking(
            lambda: "listening on" in file_text(log) or proc.poll() is not None,
            "the scripted GitHub to listen", evidence=lambda: file_text(log),
        )
        if proc.poll() is not None:
            pytest.fail(f"the scripted GitHub exited before it listened: {file_text(log)[:500]}")
        yield World(f"http://127.0.0.1:{port}", key, directory / "git" / f"{REPO}.git", log, directory)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _fork_bare(world: World) -> Path:
    return world.work / "public" / f"{FORK}.git"


def _commit_onto(bare: Path, branch: str, name: str, work: Path) -> str:
    """One commit adding ``<name>.py`` on top of ``branch`` of ``bare``, pushed back; its id."""
    assert _git("clone", "-q", "--branch", branch, str(bare), str(work)).returncode == 0
    (work / f"{name}.py").write_text(f"class {name.title().replace('-', '')}:\n    pass\n", encoding="utf-8")
    assert _git("add", ".", cwd=work).returncode == 0
    assert _git("commit", "-q", "-m", name, cwd=work).returncode == 0
    assert _git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=work).returncode == 0
    return _git("rev-parse", "HEAD", cwd=work).stdout.strip()


async def _raw(world: World, method: str, path: str, *, authorization: str | None = None,
               **kwargs: object) -> httpx.Response:
    token = authorization if authorization is not None else f"token {await _narrowed_token(world)}"
    async with httpx.AsyncClient(timeout=10) as http:
        return await http.request(
            method, f"{world.base}/repos/{REPO}{path}",
            headers={"Authorization": token} if token else {}, **kwargs,  # pyright: ignore[reportArgumentType]
        )


async def _open_raw(world: World, head: str, title: str) -> httpx.Response:
    return await _raw(world, "POST", "/pulls", json={"title": title, "head": head, "base": "main", "body": ""})


@pytest.fixture(scope="module")
async def fork_pr(world: World) -> tuple[int, str]:
    """A pull request from ``FORK``'s ``main`` into ``main``, opened after ``main`` moved on.

    The fork is cut at the target's first commit and carries one more; the target's ``main`` then
    gets a commit of its own, as keycloak's does every hour — so the fork's head is on no branch of
    the target, and the target's ``main`` is not where the fork left it.
    """
    fork_head = _commit_onto(_fork_bare(world), "main", "fork-change", world.work / "fork-work")
    _commit_onto(world.bare, "main", "main-moved", world.work / "main-work")
    opened = await _open_raw(world, f"{CONTRIBUTOR}:main", "A change from a fork")
    assert opened.status_code == 201, opened.text
    return int(opened.json()["number"]), fork_head


@pytest.fixture(scope="module")
async def own_pr(world: World, fork_pr: tuple[int, str]) -> tuple[int, str]:
    """A pull request of the repository's own branch, opened after the fork's (the control)."""
    head = await _pushed(world, "task-own")
    opened = await _open_raw(world, "task-own", "An own branch")
    assert opened.status_code == 201, opened.text
    return int(opened.json()["number"]), head


async def _listed(world: World) -> list[MergeRequest]:
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            return await GitHubAdapter(client, token_provider=provider).list_open_mrs(REPO)


def _clone(world: World, token: str) -> Path:
    """Council's clone of the target: from the fake, under the installation token."""
    target = world.work / f"clone-{len(list(world.work.glob('clone-*')))}"
    cloned = _git(*credential_helper_args("x-access-token", token), "clone", "-q",
                  f"{world.base}/{REPO}.git", str(target),
                  env={"AI_COUNCIL_GIT_USERNAME": "x-access-token", "AI_COUNCIL_GIT_TOKEN": token})
    assert cloned.returncode == 0, cloned.stderr
    return target


def _branches_holding(bare: Path, sha: str) -> str:
    return _git("--git-dir", str(bare), "branch", "--contains", sha).stdout.strip()


# --- a pull request from a fork ----------------------------------------------------------------


async def test_a_fork_s_pull_request_is_listed_as_from_the_fork(
    world: World, fork_pr: tuple[int, str], own_pr: tuple[int, str],
) -> None:
    (fork_number, fork_head), (own_number, own_head) = fork_pr, own_pr
    listed = {mr.number: mr for mr in await _listed(world)}
    fork, own = listed[fork_number], listed[own_number]
    assert (fork.source_is_fork, fork.source_repository, fork.source_branch) == (True, FORK, "main")
    assert (fork.head_ref, fork.line) == (f"refs/pull/{fork_number}/head", f"pull/{fork_number}")
    assert fork.head_sha == fork_head
    assert (own.source_is_fork, own.line, own.head_sha) == (False, "task-own", own_head)


async def test_the_fork_s_head_is_on_no_branch_of_the_target_only_on_its_pull_ref(
    world: World, fork_pr: tuple[int, str],
) -> None:
    number, fork_head = fork_pr
    assert _branches_holding(world.bare, fork_head) == ""
    pull_ref = _git("--git-dir", str(world.bare), "rev-parse", "--verify", "--quiet", f"refs/pull/{number}/head")
    assert pull_ref.stdout.strip() == fork_head


async def test_an_own_pull_request_has_its_pull_ref_too(world: World, own_pr: tuple[int, str]) -> None:
    number, head = own_pr
    pull_ref = _git("--git-dir", str(world.bare), "rev-parse", "--verify", "--quiet", f"refs/pull/{number}/head")
    assert pull_ref.stdout.strip() == head


async def test_the_branch_pass_mirrors_the_fork_s_head_onto_its_line_and_leaves_the_own_branch(
    world: World, fork_pr: tuple[int, str], own_pr: tuple[int, str],
) -> None:
    (fork_number, fork_head), (own_number, _) = fork_pr, own_pr
    carried = {mr.number: _mr_to_proto(mr) for mr in await _listed(world)}
    assert _fetchable_fork(carried[fork_number])
    assert not _fetchable_fork(carried[own_number])
    token = await _narrowed_token(world)
    clone = _clone(world, token)
    outcome = await populate_merge_request_heads(
        clone, [_fork_head(carried[fork_number])], complete=True,
        git_username="x-access-token", git_token=token,
    )
    assert (outcome.failures, outcome.unserved) == ([], 0), outcome.summary()
    mirrored = _git("-C", str(clone), "rev-parse", "--verify", "--quiet", local_ref_of(f"pull/{fork_number}"))
    assert mirrored.stdout.strip() == fork_head, (outcome, mirrored.stderr)


# --- what GitHub refuses -----------------------------------------------------------------------


@pytest.mark.parametrize(("head", "why"), [
    ("nobody:main", "a fork that does not exist"),
    (f"{CONTRIBUTOR}:no-such-branch", "a branch the fork does not have"),
])
async def test_a_head_nobody_has_is_github_s_422(world: World, fork_pr: tuple[int, str], head: str, why: str) -> None:
    answer = await _open_raw(world, head, f"From {why}")
    assert answer.status_code == 422, why
    assert answer.json()["errors"] == [{"resource": "PullRequest", "field": "head", "code": "invalid"}]


async def test_a_second_pull_request_of_the_fork_s_head_is_github_s_422(world: World, fork_pr: tuple[int, str]) -> None:
    answer = await _open_raw(world, f"{CONTRIBUTOR}:main", "Again")
    assert answer.status_code == 422
    assert answer.json()["errors"][0]["message"] == f"A pull request already exists for {CONTRIBUTOR}:main."


# --- the listing -------------------------------------------------------------------------------


async def test_the_listing_reads_state_sort_direction_and_pages(
    world: World, fork_pr: tuple[int, str], own_pr: tuple[int, str],
) -> None:
    fork_number, own_number = fork_pr[0], own_pr[0]

    async def numbers(**query: str) -> list[int]:
        answer = await _raw(world, "GET", "/pulls", params=query)
        assert answer.status_code == 200, answer.text
        return [pr["number"] for pr in answer.json()]

    assert await numbers(state="open", sort="created", direction="asc") == [fork_number, own_number]
    assert await numbers(state="open", sort="created", direction="desc") == [own_number, fork_number]
    assert await numbers() == [own_number, fork_number]
    assert await numbers(state="all", sort="created", direction="asc") == [fork_number, own_number]
    assert await numbers(state="closed") == []
    assert await numbers(sort="created", direction="asc", per_page="1", page="1") == [fork_number]
    assert await numbers(sort="created", direction="asc", per_page="1", page="2") == [own_number]
    assert await numbers(sort="created", direction="asc", per_page="1", page="3") == []


async def test_the_listing_needs_an_installation_token(world: World, fork_pr: tuple[int, str]) -> None:
    for authorization in ("", "token ghs_nobody_minted_this"):
        answer = await _raw(world, "GET", "/pulls", authorization=authorization)
        assert answer.status_code != 200, authorization
