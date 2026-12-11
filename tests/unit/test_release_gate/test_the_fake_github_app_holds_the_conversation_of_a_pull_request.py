"""The scripted GitHub App holds the conversation of a pull request, as GitHub does (OC-4.2).

A smoke leg that publishes review findings into a pull request on GitHub drives ``fake_github.py``
as GitHub. That proves something about the product only if the fake answers the way GitHub does
where the product's own request decides the answer — a fake that took a note for a pull request
nobody opened, or listed every pull request's notes under each, would let a broken publication
pass the leg. So the fake is checked against the code that talks to it: the REAL ``GitHubAdapter``
posts the note and reads the conversation back, and review-service's REAL journal
(``published_in`` over forge-service's ``_note_to_proto``) recognises the findings a note holds by
the marker ``marker(…, "github")`` writes.

Pinned here:

* a note posted on a pull request reads back as GitHub's comment — its id, the App's bot as the
  author, the body as sent, when it was made;
* the journal finds the findings the note's marker names, and only on that pull request;
* ``since`` is GitHub's: a moment after the note lists nothing, one before it lists the note;
* a pull request nobody opened is 404 to the reader and to the writer;
* an empty body is GitHub's 422, and without an installation token nothing is posted.

What it does not see: comments on a LINE (``pulls/{n}/comments`` is always empty here — the fake
does not take one), editing or deleting a comment, reactions, and more than one page.
The shapes follow GitHub's REST documentation and what ``GitHubAdapter._parse_comment`` reads.
"""
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from forge_service.github.adapter import GitHubAdapter
from forge_service.github.client import build_github_client
from forge_service.servicer import _note_to_proto
from review_service.publication import marker, published_in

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
    _narrowed_token,
    _provider,
    _pushed,
)
from tests.waiting import file_text, wait_until_blocking

SLUG = "smoke-council"
FINDINGS = ("a1" * 32, "b2" * 32)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Iterator[World]:
    """The scripted GitHub with an App, one installation and one repository, on a free port."""
    directory = tmp_path_factory.mktemp("fake-github-notes")
    key, public = _key_pair(directory, "app")
    _bare_repository(directory)
    port = free_port()
    log = directory / "fake.log"
    with log.open("w") as sink:
        proc = subprocess.Popen(
            [sys.executable, str(FAKE), "--host", "127.0.0.1", "--port", str(port),
             "--repo", REPO, "--token", "github_pat_smoke_unused",
             "--app-id", APP_ID, "--app-public-key", str(public), "--app-slug", SLUG,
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


async def _opened(world: World, branch: str) -> str:
    """A pull request of ``branch`` into ``main``, opened the way forge-service opens one."""
    await _pushed(world, branch)
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            opened = await GitHubAdapter(client, token_provider=provider).create_mr(
                REPO, branch, "main", f"Task: {branch}", "",
            )
    return opened.provider_mr_id


async def _note(world: World, number: str, body: str):  # noqa: ANN202 — the adapter's own type
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            return await GitHubAdapter(client, token_provider=provider).create_mr_note(REPO, number, body)


async def _notes(world: World, number: str, since: datetime | None = None):  # noqa: ANN202
    async with httpx.AsyncClient(timeout=10) as http:
        provider = _provider(world, http)
        async with build_github_client(world.base, provider) as client:
            return await GitHubAdapter(client, token_provider=provider).list_mr_notes(REPO, number, since)


async def _raw(world: World, method: str, path: str, *, authorization: str | None = None,
               **kwargs: object) -> httpx.Response:
    token = authorization if authorization is not None else f"token {await _narrowed_token(world)}"
    async with httpx.AsyncClient(timeout=10) as http:
        return await http.request(
            method, f"{world.base}/repos/{REPO}{path}",
            headers={"Authorization": token} if token else {}, **kwargs,  # pyright: ignore[reportArgumentType]
        )


# --- a note and the journal -------------------------------------------------------------------


async def test_a_note_reads_back_as_github_s_comment(world: World) -> None:
    number = await _opened(world, "task-note")
    posted = await _note(world, number, "Two findings.\n")
    listed = await _notes(world, number)
    assert posted.provider_note_id.isdigit()
    assert posted.provider_note_id != number
    assert posted.author_username == f"{SLUG}[bot]"
    assert posted.body == "Two findings.\n"
    assert abs(posted.created_at - datetime.now(UTC)) < timedelta(minutes=1)
    assert [(n.provider_note_id, n.author_username, n.body) for n in listed] == [
        (posted.provider_note_id, posted.author_username, posted.body),
    ]


async def test_the_journal_finds_what_the_marker_names_on_its_own_pull_request_only(world: World) -> None:
    number, other = await _opened(world, "task-journal"), await _opened(world, "task-journal-other")
    posted = await _note(world, number, f"Findings.\n\n{marker(FINDINGS, 'github')}\n")
    held = published_in([_note_to_proto(note) for note in await _notes(world, number)])
    assert {(p.fingerprint, p.provider_note_id) for p in held} == {
        (fingerprint, posted.provider_note_id) for fingerprint in FINDINGS
    }
    assert await _notes(world, other) == []


async def test_since_is_read_the_way_github_reads_it(world: World) -> None:
    number = await _opened(world, "task-since")
    posted = await _note(world, number, "Once.\n")
    before = (posted.created_at - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    after = (posted.created_at + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    earlier = await _raw(world, "GET", f"/issues/{number}/comments", params={"since": before})
    later = await _raw(world, "GET", f"/issues/{number}/comments", params={"since": after})
    assert earlier.status_code == later.status_code == 200
    assert [c["id"] for c in earlier.json()] == [int(posted.provider_note_id)]
    assert later.json() == []


async def test_a_pull_request_holds_no_line_comment_here(world: World) -> None:
    number = await _opened(world, "task-lines")
    answer = await _raw(world, "GET", f"/pulls/{number}/comments")
    assert (answer.status_code, answer.json()) == (200, [])


# --- what GitHub refuses ----------------------------------------------------------------------


async def test_a_pull_request_nobody_opened_is_404_to_the_reader_and_the_writer(world: World) -> None:
    with pytest.raises(httpx.HTTPStatusError) as read:
        await _notes(world, "9999")
    with pytest.raises(httpx.HTTPStatusError) as wrote:
        await _note(world, "9999", "Nowhere.\n")
    assert read.value.response.status_code == wrote.value.response.status_code == 404
    lines = await _raw(world, "GET", "/pulls/9999/comments")
    assert lines.status_code == 404


async def test_an_empty_note_is_422(world: World) -> None:
    number = await _opened(world, "task-empty-note")
    answer = await _raw(world, "POST", f"/issues/{number}/comments", json={"body": ""})
    assert answer.status_code == 422
    assert "Validation Failed" in answer.text
    assert await _notes(world, number) == []


@pytest.mark.parametrize("authorization", ["", "token ghs_nobody_minted_this"])
async def test_nothing_is_posted_without_an_installation_token(world: World, authorization: str) -> None:
    number = await _opened(world, f"task-note-unauth-{len(authorization)}")
    answer = await _raw(world, "POST", f"/issues/{number}/comments", authorization=authorization,
                        json={"body": "Not mine to post.\n"})
    assert answer.status_code in (401, 404)
    assert await _notes(world, number) == []


async def test_a_note_on_another_repository_is_404(world: World) -> None:
    number = await _opened(world, "task-note-elsewhere")
    async with httpx.AsyncClient(timeout=10) as http:
        answer = await http.post(
            f"{world.base}/repos/smoke/elsewhere/issues/{number}/comments",
            headers={"Authorization": f"token {await _narrowed_token(world)}"}, json={"body": "x"},
        )
    assert answer.status_code == 404
