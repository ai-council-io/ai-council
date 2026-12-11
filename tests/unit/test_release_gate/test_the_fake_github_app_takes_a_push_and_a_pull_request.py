"""The scripted GitHub App takes a task's push and opens its pull request, as GitHub does (OC-4.2).

A smoke leg that pushes a workspace task to GitHub and opens a pull request for it drives
``fake_github.py`` as GitHub. That proves something about the product only if the fake answers
the way GitHub does where the product's own request decides the answer — a fake that took a push
from anybody, or opened a pull request for a branch that is not there, would let a broken road
pass the leg. So the fake is checked against the code that talks to it: the REAL
``GitHubInstallationTokenProvider`` mints the push token (narrowed to the repository, ADR-024 §4),
a real ``git push`` carries it the way the agent's push handler does (``credential_helper_args``),
and the REAL ``GitHubAdapter`` reads the branch's protection and opens and reads the pull request.

Pinned here:

* git pushes a branch with ``x-access-token`` and a token the App minted, and the branch is then
  on the repository on disk; the fake's log says whether that token was narrowed to the
  repository or held the whole installation — the leg judges least privilege by that line;
* any other credential pushes nothing;
* a branch without protection is GitHub's 404, which forge-service reads as unprotected;
* a pull request opens as forge-service reads it — its number and address, both branches, the
  head commit that was pushed, not a fork — and reads back the same by its number;
* a second pull request for the same branch, a branch GitHub does not have, and a branch with no
  commits over its base are GitHub's 422; without an installation token nothing is opened.

What it does not see: GitHub's own checks on a push (protected branches, rulesets, the App's
``contents`` permission — every token here may write), reviews, merges and the open listing.
The shapes follow GitHub's REST documentation and what ``GitHubAdapter._parse_pr`` reads.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from council_agent.git_http import credential_helper_args
from forge_service.adapter import MergeRequestState
from forge_service.github.adapter import GitHubAdapter
from forge_service.github.client import build_github_client
from forge_service.github.provider import GitHubInstallationTokenProvider

from tests.free_port import free_port
from tests.unit.test_release_gate.test_the_fake_github_app_answers_what_the_forge_reads import (
    _bare_repository,
    _key_pair,
)
from tests.waiting import file_text, wait_until_blocking

REPO_ROOT = Path(__file__).resolve().parents[3]
FAKE = REPO_ROOT / "scripts" / "internal" / "fake-github" / "fake_github.py"
GIT_HTTP_DIR = REPO_ROOT / "scripts" / "internal" / "fake-forge"

REPO = "smoke/widgets-fixture"
APP_ID = "4242"
INSTALLATION = "77001"
SETUP_URL = "http://127.0.0.1:9/api/v1/auth/forge/github/callback"
GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
IDENTITY = ["-c", "user.name=Smoke", "-c", "user.email=smoke@example.invalid"]


@dataclass(frozen=True)
class World:
    base: str
    key: str
    bare: Path
    log: Path
    work: Path


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    """The scripted GitHub with an App, one installation and one repository, on a free port."""
    directory = tmp_path_factory.mktemp("fake-github-push")
    key, public = _key_pair(directory, "app")
    _bare_repository(directory)
    port = free_port()
    log = directory / "fake.log"
    with log.open("w") as sink:
        proc = subprocess.Popen(
            [sys.executable, str(FAKE), "--host", "127.0.0.1", "--port", str(port),
             "--repo", REPO, "--token", "github_pat_smoke_unused",
             "--app-id", APP_ID, "--app-public-key", str(public),
             "--installation-id", INSTALLATION, "--setup-url", SETUP_URL,
             "--git-root", str(directory / "git")],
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


def _provider(world: World, http: httpx.AsyncClient) -> GitHubInstallationTokenProvider:
    return GitHubInstallationTokenProvider(
        app_id=APP_ID, installation_id=INSTALLATION, private_key_pem=world.key,
        base_url=world.base, http_client=http, mint_lock=asyncio.Lock(),
    )


async def _narrowed_token(world: World) -> str:
    async with httpx.AsyncClient(timeout=10) as http:
        return (await _provider(world, http).mint_push_token(REPO)).token


async def _installation_token(world: World) -> str:
    async with httpx.AsyncClient(timeout=10) as http:
        return (await _provider(world, http).get_installation_token()).token


def _git(*args: str, cwd: Path | None = None, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *IDENTITY, *args], cwd=cwd, capture_output=True, text=True, timeout=60, check=False,
        env={**GIT_ENV, **(env or {})},
    )


def _on_disk(world: World, branch: str) -> str:
    """The branch's head on the repository the fake serves; ``""`` when it is not there."""
    return _git("--git-dir", str(world.bare), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}").stdout.strip()


def _stand(world: World, branch: str, *, commit: bool = True) -> tuple[Path, str]:
    """A clone of the repository from disk on ``branch``, ``origin`` at the fake — what a task stand is."""
    stand = world.work / f"stand-{branch}"
    assert _git("clone", "-q", str(world.bare), str(stand)).returncode == 0
    assert _git("checkout", "-q", "-b", branch, cwd=stand).returncode == 0
    if commit:
        (stand / f"{branch}.py").write_text(f"class Task_{branch.replace('-', '_')}:\n    pass\n", encoding="utf-8")
        assert _git("add", ".", cwd=stand).returncode == 0
        assert _git("commit", "-q", "-m", f"work on {branch}", cwd=stand).returncode == 0
    assert _git("remote", "set-url", "origin", f"{world.base}/{REPO}.git", cwd=stand).returncode == 0
    return stand, _git("rev-parse", "HEAD", cwd=stand).stdout.strip()


def _push(stand: Path, branch: str, user: str, token: str) -> subprocess.CompletedProcess[str]:
    """``git push origin <branch>`` the way the agent's push handler hands git its credential:
    the helper ``credential_helper_args`` names, reading the two variables the handler sets."""
    return _git(*credential_helper_args(user, token), "push", "origin", branch, cwd=stand,
                env={"AI_COUNCIL_GIT_USERNAME": user, "AI_COUNCIL_GIT_TOKEN": token})


async def _pushed(world: World, branch: str, *, commit: bool = True) -> str:
    stand, head = _stand(world, branch, commit=commit)
    pushed = _push(stand, branch, "x-access-token", await _narrowed_token(world))
    assert pushed.returncode == 0, pushed.stderr
    return head


# --- the push ----------------------------------------------------------------------------------


async def test_git_pushes_a_branch_with_a_token_narrowed_to_the_repository(world: World) -> None:
    stand, head = _stand(world, "task-narrowed")
    pushed = _push(stand, "task-narrowed", "x-access-token", await _narrowed_token(world))
    assert pushed.returncode == 0, pushed.stderr
    assert _on_disk(world, "task-narrowed") == head
    log = world.log.read_text()
    assert f"push to {REPO} with a token narrowed to {REPO}" in log
    assert f"git receive-pack /{REPO}.git/git-receive-pack → 200 by x-access-token" in log


async def test_a_push_under_a_token_of_the_whole_installation_says_so(world: World) -> None:
    stand, head = _stand(world, "task-wide")
    pushed = _push(stand, "task-wide", "x-access-token", await _installation_token(world))
    assert pushed.returncode == 0, pushed.stderr
    assert _on_disk(world, "task-wide") == head
    assert f"push to {REPO} with a token of the whole installation" in world.log.read_text()


@pytest.mark.parametrize(("user", "token"), [
    ("x-access-token", "ghs_nobody_minted_this"),
    ("oauth2", None),
    ("", ""),
])
async def test_any_other_credential_pushes_nothing(world: World, user: str, token: str | None) -> None:
    branch = f"task-refused-{user or 'anonymous'}"
    stand, _ = _stand(world, branch)
    pushed = _push(stand, branch, user, token if token is not None else await _narrowed_token(world))
    assert pushed.returncode != 0
    assert _on_disk(world, branch) == ""


# --- what forge-service reads around it --------------------------------------------------------


async def test_a_branch_without_protection_reads_as_unprotected(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            protection = await GitHubAdapter(client, token_provider=provider).get_branch_protection(REPO, "main")
    assert protection.protected is False


async def test_a_pull_request_opens_as_forge_service_reads_it(world: World) -> None:
    head = await _pushed(world, "task-pr")
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            adapter = GitHubAdapter(client, token_provider=provider)
            opened = await adapter.create_mr(REPO, "task-pr", "main", "Task: widgets", "What the task did.")
            read = await adapter.get_mr_state(REPO, opened.provider_mr_id)
    assert opened.number >= 1
    assert (opened.source_branch, opened.target_branch, opened.state) == ("task-pr", "main", MergeRequestState.OPEN)
    assert (opened.title, opened.description) == ("Task: widgets", "What the task did.")
    assert opened.web_url == f"{world.base}/{REPO}/pull/{opened.number}"
    assert opened.head_sha == head
    assert (opened.source_repository, opened.source_is_fork) == (REPO, False)
    assert (read.number, read.source_branch, read.head_sha, read.state) == (
        opened.number, "task-pr", head, MergeRequestState.OPEN,
    )


async def _open(world: World, head: str, base: str = "main") -> httpx.Response:
    async with httpx.AsyncClient(timeout=10) as http:
        return await http.post(
            f"{world.base}/repos/{REPO}/pulls",
            headers={"Authorization": f"token {await _narrowed_token(world)}"},
            json={"title": "t", "body": "", "head": head, "base": base},
        )


async def test_a_second_pull_request_for_the_same_branch_is_refused(world: World) -> None:
    await _pushed(world, "task-twice")
    first, second = await _open(world, "task-twice"), await _open(world, "task-twice")
    assert first.status_code == 201, first.text
    assert second.status_code == 422
    assert "A pull request already exists for smoke:task-twice" in second.text


@pytest.mark.parametrize(("head", "base", "words"), [
    ("task-nowhere", "main", '"field": "head"'),
    ("task-pr-base", "nowhere", '"field": "base"'),
    ("task-empty", "main", "No commits between main and task-empty"),
])
async def test_a_pull_request_github_cannot_open_is_422(world: World, head: str, base: str, words: str) -> None:
    if head != "task-nowhere":
        await _pushed(world, head, commit=head != "task-empty")
    answer = await _open(world, head, base)
    assert answer.status_code == 422
    assert words in answer.text


@pytest.mark.parametrize("authorization", ["", "token ghs_nobody_minted_this"])
async def test_no_pull_request_opens_without_an_installation_token(world: World, authorization: str) -> None:
    await _pushed(world, f"task-unauth-{len(authorization)}")
    async with httpx.AsyncClient(timeout=10) as http:
        answer = await http.post(
            f"{world.base}/repos/{REPO}/pulls",
            headers={"Authorization": authorization} if authorization else {},
            json={"title": "t", "head": f"task-unauth-{len(authorization)}", "base": "main"},
        )
    assert answer.status_code in (401, 404)


async def test_an_unknown_pull_request_is_404(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        answer = await http.get(
            f"{world.base}/repos/{REPO}/pulls/9999",
            headers={"Authorization": f"token {await _narrowed_token(world)}"},
        )
    assert answer.status_code == 404
