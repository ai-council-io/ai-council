"""The scripted GitHub App answers what forge-service reads, the way GitHub answers it (OC-4.1).

A smoke leg that connects GitHub to the open stack drives ``fake_github.py`` as GitHub: the admin
saves an App ID and key, GitHub's install page sends the person back to the Setup URL, and a
project made from the installation's repository is cloned and analysed. That proves something
about the product only if the fake answers forge-service's questions the way GitHub does — a fake
that accepted any token, or signed nothing, would let a broken connection pass the leg. So the
fake is checked against its reader: the REAL ``fetch_github_app``, ``list_github_app_installations``,
``GitHubInstallationTokenProvider`` and ``GitHubAdapter``, and a real ``git clone``, over HTTP.

Pinned here:

* the App's page is named only to a JWT signed with the App's own key and naming the App's ID;
* the install page sends the person back to the Setup URL with the installation and the state;
* an installation token reads the repository the way forge-service turns it into a project —
  clone address, default branch, the right to push — and its branches with their heads;
* a push token narrowed to a repository outside the installation is GitHub's 422, in
  forge-service's own sentence;
* git clones with ``x-access-token`` and a token the App minted, and with nothing else;
* a PUBLIC repository of another owner (``--public-git-root``) is read by an installation token the
  way a pasted link turns it into a project (ADR-172) — its clone address, and no right to push
  claimed — while a repository neither installed nor public is GitHub's 404.

What it does not see: GitHub's install page itself, where a person picks an account and the
repositories — the fake sends the person straight back. And whether GitHub still answers this
way: the shapes follow GitHub's REST documentation and what forge-service reads. What GitHub puts
in ``permissions`` for an installation token reading a public repository outside its installation
is not measured here: the fake leaves the field out, which forge-service reads as "unknown".
"""
from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from forge_service.connection_test import (
    GitHubAppRefusedError,
    fetch_github_app,
    list_github_app_installations,
)
from forge_service.github.adapter import GitHubAdapter
from forge_service.github.client import build_github_client
from forge_service.github.provider import GitHubInstallationTokenProvider

from tests.free_port import free_port

REPO_ROOT = Path(__file__).resolve().parents[3]
FAKE = REPO_ROOT / "scripts" / "internal" / "fake-github" / "fake_github.py"
GIT_HTTP_DIR = REPO_ROOT / "scripts" / "internal" / "fake-forge"

REPO = "smoke/widgets-fixture"
PUBLIC = "upstream/library-fixture"
APP_ID = "4242"
SLUG = "smoke-council"
INSTALLATION = "77001"
SETUP_URL = "http://127.0.0.1:9/api/v1/auth/forge/github/callback"
LOCAL = frozenset({"127.0.0.1"})


@dataclass(frozen=True)
class World:
    base: str
    key: str
    other_key: str
    head: str


def _key_pair(directory: Path, name: str) -> tuple[str, Path]:
    private, public = directory / f"{name}.pem", directory / f"{name}.pub.pem"
    subprocess.run(["openssl", "genrsa", "-out", str(private), "2048"], check=True, capture_output=True)
    subprocess.run(
        ["openssl", "rsa", "-in", str(private), "-pubout", "-out", str(public)],
        check=True, capture_output=True,
    )
    return private.read_text(encoding="utf-8"), public


def _bare_repository(directory: Path, root: str = "git", repo: str = REPO) -> str:
    """A bare ``<root>/<repo>.git`` with one commit on ``main``; its head."""
    work = directory / f"work-{root}"
    git = ["git", "-c", "user.name=Smoke", "-c", "user.email=smoke@example.invalid"]
    subprocess.run([*git, "init", "-q", "-b", "main", str(work)], check=True)
    (work / "widgets.py").write_text("class SmokeWidget:\n    pass\n", encoding="utf-8")
    subprocess.run([*git, "-C", str(work), "add", "."], check=True)
    subprocess.run([*git, "-C", str(work), "commit", "-q", "-m", "widgets"], check=True)
    bare = directory / root / f"{repo}.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)
    return subprocess.run(
        ["git", "-C", str(bare), "rev-parse", "refs/heads/main"], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    """The scripted GitHub with an App, one installation and one repository, on a free port."""
    directory = tmp_path_factory.mktemp("fake-github-app")
    key, public = _key_pair(directory, "app")
    other_key, _ = _key_pair(directory, "other")
    head = _bare_repository(directory)
    _bare_repository(directory, "public", PUBLIC)
    port = free_port()
    env = {**os.environ, "PYTHONPATH": str(GIT_HTTP_DIR)}
    proc = subprocess.Popen(
        [sys.executable, str(FAKE), "--host", "127.0.0.1", "--port", str(port),
         "--repo", REPO, "--token", "github_pat_smoke_unused",
         "--app-id", APP_ID, "--app-public-key", str(public), "--app-slug", SLUG,
         "--installation-id", INSTALLATION, "--setup-url", SETUP_URL,
         "--git-root", str(directory / "git"), "--public-git-root", str(directory / "public")],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=env,
    )
    try:
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            proc.kill()
            pytest.fail(f"the scripted GitHub never listened: {proc.communicate()[1][:500]}")
        yield World(f"http://127.0.0.1:{port}", key, other_key, head)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _provider(
    world: World, http: httpx.AsyncClient, installation: str = INSTALLATION,
) -> GitHubInstallationTokenProvider:
    return GitHubInstallationTokenProvider(
        app_id=APP_ID, installation_id=installation, private_key_pem=world.key,
        base_url=world.base, http_client=http, mint_lock=asyncio.Lock(),
    )


# --- the App: who may ask, and what it is called -----------------------------------------------


async def test_the_app_names_its_page_to_a_jwt_signed_with_its_own_key(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        app = await fetch_github_app(
            app_id=APP_ID, private_key_pem=world.key, api_base_url=world.base, http=http,
            allowed_internal=LOCAL,
        )
    assert app.slug == SLUG
    assert app.html_url == f"{world.base}/apps/{SLUG}"


async def test_a_jwt_signed_with_another_key_is_refused(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        with pytest.raises(GitHubAppRefusedError):
            await fetch_github_app(
                app_id=APP_ID, private_key_pem=world.other_key, api_base_url=world.base, http=http,
                allowed_internal=LOCAL,
            )


async def test_a_jwt_naming_another_app_is_refused(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        with pytest.raises(GitHubAppRefusedError):
            await fetch_github_app(
                app_id="9999", private_key_pem=world.key, api_base_url=world.base, http=http,
                allowed_internal=LOCAL,
            )


async def test_the_app_lists_its_installation_as_forge_service_reads_it(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        listed = await list_github_app_installations(
            app_id=APP_ID, private_key_pem=world.key, api_base_url=world.base, http=http,
            allowed_internal=LOCAL,
        )
    assert listed.complete is True
    assert [(i.installation_id, i.account_login, i.repository_selection, i.suspended)
            for i in listed.installations] == [(INSTALLATION, "smoke", "selected", False)]


def test_the_install_page_sends_the_person_back_to_the_setup_url(world: World) -> None:
    class _NoFollow(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_: object, **__: object) -> None:
            return None

    opener = urllib.request.build_opener(_NoFollow)
    with pytest.raises(urllib.error.HTTPError) as answer:
        opener.open(f"{world.base}/apps/{SLUG}/installations/new?state=s-123", timeout=10)
    assert answer.value.code == 302
    location = urlparse(answer.value.headers["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == SETUP_URL
    assert parse_qs(location.query) == {
        "installation_id": [INSTALLATION], "setup_action": ["install"], "state": ["s-123"],
    }


# --- an installation: what it reads, and where it may push -------------------------------------


async def test_an_installation_token_reads_the_repository_as_a_project_is_made_from_it(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            adapter = GitHubAdapter(client, token_provider=provider)
            listed = await adapter.list_repos()
            named = await adapter.get_repo(REPO)
            branches = await adapter.get_branches(REPO)
    assert [(r.full_name, r.canonical_url, r.default_branch, r.writable) for r in listed] == [
        (REPO, f"{world.base}/{REPO}.git", "main", True),
    ]
    assert (named.full_name, named.canonical_url, named.writable) == (REPO, f"{world.base}/{REPO}.git", True)
    assert [(b.name, b.head_sha) for b in branches] == [("main", world.head)]


async def test_an_unknown_installation_mints_nothing(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        with pytest.raises(RuntimeError, match="HTTP 404"):
            await _provider(world, http, installation="1").get_installation_token()


async def test_a_push_token_outside_the_installation_is_refused_in_forge_service_s_words(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        narrowed = await provider.mint_push_token(REPO)
        with pytest.raises(RuntimeError, match="install the GitHub App on smoke"):
            await provider.mint_push_token("smoke/elsewhere")
    assert narrowed.token


# --- a public repository outside the installation: read, never claimed writable (ADR-172) ------


async def test_an_installation_token_reads_a_public_repository_outside_its_installation(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            named = await GitHubAdapter(client, token_provider=provider).get_repo(PUBLIC)
    assert (named.full_name, named.canonical_url, named.default_branch, named.private) == (
        PUBLIC, f"{world.base}/{PUBLIC}.git", "main", False,
    )
    assert named.writable is None, "no right on another owner's repository is claimed"


async def test_a_repository_neither_installed_nor_public_is_github_s_404(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            with pytest.raises(httpx.HTTPStatusError) as refused:
                await GitHubAdapter(client, token_provider=provider).get_repo("upstream/missing")
    assert refused.value.response.status_code == 404


async def test_a_public_repository_is_not_read_under_a_token_nobody_minted(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        answer = await http.get(f"{world.base}/repos/{PUBLIC}", headers={"Authorization": "token ghs_nobody"})
        anonymous = await http.get(f"{world.base}/repos/{PUBLIC}")
    assert answer.status_code == 401, answer.text
    assert anonymous.status_code == 200, "GitHub serves a public repository to anybody"


async def test_a_push_token_for_a_public_repository_outside_the_installation_is_refused(world: World) -> None:
    async with httpx.AsyncClient(timeout=10) as http:
        with pytest.raises(RuntimeError, match="HTTP 422|install the GitHub App"):
            await _provider(world, http).mint_push_token(PUBLIC)


# --- git: only the token an App minted, under GitHub's user name -------------------------------


def _clone(world: World, tmp_path: Path, user: str, token: str) -> subprocess.CompletedProcess[str]:
    origin = world.base.replace("http://", f"http://{user}:{token}@") if user else world.base
    return subprocess.run(
        ["git", "-c", "credential.helper=", "clone", "-q", f"{origin}/{REPO}.git", str(tmp_path / "clone")],
        capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )


async def _push_token(world: World) -> str:
    async with httpx.AsyncClient(timeout=10) as http:
        return (await _provider(world, http).mint_push_token(REPO)).token


async def test_git_clones_with_a_token_the_app_minted(world: World, tmp_path: Path) -> None:
    cloned = _clone(world, tmp_path, "x-access-token", await _push_token(world))
    assert cloned.returncode == 0, cloned.stderr
    head = subprocess.run(
        ["git", "-C", str(tmp_path / "clone"), "rev-parse", "HEAD"], capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert head == world.head


@pytest.mark.parametrize(("user", "token"), [
    ("x-access-token", "ghs_nobody_minted_this"),
    ("oauth2", None),
    ("", ""),
])
async def test_git_refuses_any_other_credential(world: World, tmp_path: Path, user: str, token: str | None) -> None:
    cloned = _clone(world, tmp_path, user, token if token is not None else await _push_token(world))
    assert cloned.returncode != 0
    assert not (tmp_path / "clone" / "widgets.py").exists()
