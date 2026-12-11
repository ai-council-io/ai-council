"""Smoke leg 17i must go red when a GitHub App does not connect GitHub as it should (OC-4.1).

The REAL leg (``scripts/internal/github-app-leg.sh``) is ``source``-d under the smoke's
``set -euo pipefail`` against two stubs that stand in for the TRANSPORT and the containers only:

* a stub API whose answers are the product's own code over the REAL scripted GitHub
  (``fake-github/fake_github.py`` with an App): the Test button's ``probe_github`` over the outbound
  guard and the allowlist forge-service holds right now, the install flow
  (``GitHubAppInstallFlow`` with the App's page from ``fetch_github_app`` and forge-service's own
  ``_build_repos_fetcher``), the installation's listing through ``GitHubInstallationTokenProvider``
  and ``GitHubAdapter`` (``_repo_to_proto`` / ``_repo_dto``), and a real ``git clone`` under the
  credential the adapter mints. ``system_config`` is a file the stub API writes and the stub docker
  reads, as state-service is one store both sides read;
* a pasted link (``repos/resolve``) is answered by forge-service's own road for GitHub (ADR-172):
  ``parse_repo_link`` with the open forge table's grammar, ``FactoryAdapterResolver``'s host check and
  installation pick (``_assert_github_host``, ``_resolve_github`` over this stub's store),
  ``GitHubAdapter.get_repo`` against the scripted GitHub's public half, ``_get_named_repo``'s sentence,
  ``_repo_to_proto`` / ``_repo_dto`` / ``_translate_grpc_error``; the "analysis" asks the adapter for a
  push credential and, refused one as the orchestrator is, clones without it;
* a stub ``docker`` that keeps forge-service's two values, its configuration hash and its container
  id in a file — so recreating it is what changes them, and the stub API's guard and address read
  what the leg opened — and answers the read of ``system_config`` inside forge-service;
* the push of a workspace task and its pull request (``github-push-lib.sh``): the agent is the REAL
  ``fake-agent/fake_agent.py`` — its arguments, its ``insteadOf`` mine and its stand cloned from the
  scripted GitHub's repository — behind HTTP instead of the ControlChannel, running the REAL
  ``council_agent.handlers.push``; the credential it asks Council for is answered by forge-service's
  own road (``_resolve_github`` with ``access="write"``, ``GitHubAdapter.get_push_credential``) and the
  pull request by ``GitHubAdapter.create_mr`` against the real scripted GitHub;
* the findings published into that pull request (``github-push-lib.sh``, ``github-publish[…]``): the
  gateway's own route functions (``publish_review_comment``, ``list_published_review_findings``) over
  review-service's ``ReviewServicer.publish_findings`` / ``list_published_findings`` and the REAL
  ``Publisher``, whose forge is forge-service's road for GitHub (``_resolve_github``,
  ``GitHubAdapter.create_mr_note`` / ``list_mr_notes``, ``_note_to_proto``) against the real scripted
  GitHub — so the journal is the pull request's own comments, read back by the marker.

The ``right`` world is the road as the product walks it; each other world breaks it in ONE place:

    key-not-saved       the private key the admin saved never reaches the store -> configured
    state-lost          the install's state is not kept for the callback        -> installed
    push-right-lost     the listing drops the right to push                     -> installed
    wrong-git-user      git is handed another user than x-access-token          -> analysed
    stale-commit        the analysis takes the commit before the head           -> analysed
    restore-refused     the store refuses the stand's App on the way back       -> restored
    restore-not-stored  ... accepts it and keeps the leg's key                  -> restored
    restore-fails      forge-service is not recreated back                     -> closed-again
    restore-not-taken   ... recreated, still holding the leg's values           -> closed-again
    link-constant           a read outside the installation answers the installation's repository -> resolved
    link-writable-promised  the answer claims a push outside the installation  -> read-only
    link-writable-lost      a hop drops the right to push GitHub named         -> writable
    link-not-found-500      a missing repository is a server fault             -> unknown-is-404
    link-anonymous-refused  no clone without a credential                      -> analysed
    link-stale-commit       the linked project is analysed a commit early      -> analysed
    push-unpinned           the agent's push is not pinned against insteadOf  -> landed
    push-not-run            the push answers 200 and nothing reached the agent -> landed
    push-whole-installation the push token holds the whole installation        -> narrowed
    pr-not-opened           the pull request answers 200 and GitHub saw none    -> pull-request
    pr-not-recorded         the task does not keep the pull request's address  -> pull-request
    pr-address-elsewhere    a hop hands back the API's address, not the page's -> pull-request
    publish-not-posted      the publish answers 200 and GitHub got no comment    -> posted
    publish-not-recorded    a hop drops which findings the note records         -> posted
    publish-journal-blind   the journal reads the pull request as holding nothing -> journal
    publish-twice           the publish does not read the journal before posting -> not-twice
    publish-refused-otherwise  the second publish is refused for another reason -> not-twice
    publish-retried         a hop resends the second publish after a lost reply  -> not-twice

and the road of leg 17e on GitHub (``github-fork-lib.sh`` over ``fork-mr-road.sh``): its listing is the
gateway's own ``list_open_merge_requests`` over ``GitHubAdapter.list_open_mrs`` and ``_mr_to_proto``; its
branch pass mirrors the forks' heads with the orchestrator's own ``_fetchable_fork``, ``_fork_head`` and
``populate_merge_request_heads`` under an installation token, off the scripted GitHub's
``refs/pull/<n>/head``; Review, the review state with a person's request, the review run and the MR
sweep's tick are ``fork_road_product.py``, built by the gateway's schemas over real git:

    fork-unflagged          the listing calls a fork's pull request the project's own -> listed-on-its-line
    fork-base-lost          a pass that ends well and leaves no main                   -> mirrored-on-its-line
    fork-line-unknown       Review cannot find the line the pass wrote                 -> review-knows-the-line
    fork-unread-unavailable a line no pass has read is "unavailable", not unreviewed   -> unread-is-not-reviewed
    fork-request-not-kept   a refused press keeps no request                           -> request-outlives-the-page
    fork-no-pending-order   Review on a line the graph lacks orders nothing            -> opened-since-built-in-one-pass
    fork-sweep-does-not-serve  the MR sweep's tick serves no request          -> requested-review-starts-by-itself
    fork-heads-only         the review clone fetches branch heads only                 -> reviewed-on-the-fork-head
    fork-tip-base           the review is measured from main's tip, not the fork point -> reviewed-on-the-fork-head
"""

from __future__ import annotations

import inspect
import json
import os
import re
import socket
import stat
import subprocess
import sys
import textwrap
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
INTERNAL = REPO / "scripts" / "internal"
LEG = INTERNAL / "github-app-leg.sh"
#: The product's road for a pull request from a fork, which the stub API loads beside itself.
FORK_ROAD = Path(__file__).with_name("fork_road_product.py")
VARS = ("AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL", "AI_COUNCIL_GITHUB_API_BASE_URL")
KEYS = ("forge.github.app_id", "forge.github.app_private_key_pem")
OPERATOR = "operator-token"
STAND_APP_ID = "4711"

_STUB_API = r'''
import asyncio, dataclasses, json, os, re, socket, subprocess, sys, urllib.request, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse

import grpclib
import httpx
from ai_council_proto.ai_council.forge.v1 import CreateMrNoteResponse, ListMrNotesResponse, ListOpenMRsResponse
from ai_council_shared.git_http import is_permanent_remote_error
from ai_council_shared.merge_request_lines import local_ref_of
from ai_council_shared.repo_link import parse_repo_link
from api_gateway.routes.forge_oauth import _repo_dto, _translate_grpc_error, list_open_merge_requests
from api_gateway.routes.review import PublishFindingBody, list_published_review_findings, publish_review_comment
from fastapi import HTTPException
from forge_service.bootstrap import _build_repos_fetcher
from forge_service.connection_test import fetch_github_app, probe_github
from forge_service.github.adapter import GitHubAdapter
from forge_service.github.client import build_github_client
from forge_service.github.provider import GitHubInstallationTokenProvider
from forge_service.oauth import GitHubAppInstallFlow
from forge_service.provider_table import OPEN_TABLE
from forge_service.resolver import FactoryAdapterResolver
from forge_service.servicer import _get_named_repo, _mr_to_proto, _note_to_proto, _repo_to_proto
from orchestrator_service.activities.clone_repo import populate_merge_request_heads
from orchestrator_service.activities.sync_branches import _fetchable_fork, _fork_head
from rag_service.servicer import _PUSH_REMOTE_TRANSPORT_GLOSS
from review_service.publication import Publisher
from review_service.servicer import ReviewServicer

import fork_road_product

MODE =os.environ["STUB_MODE"]
CALLS = os.environ["STUB_CALLS"]
DOCKER_STATE = os.environ["STUB_DOCKER_STATE"]
CONFIG = os.environ["STUB_CONFIG"]
CLONES = Path(os.environ["STUB_CLONES"])
VARS = ("AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL", "AI_COUNCIL_GITHUB_API_BASE_URL")
UI = "http://council.example.test/settings/forges"
GIT_ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
STATE = {"states": {}, "installations": {}, "projects": {}, "jobs": {}, "clones": {}, "puts": 0, "tasks": {},
         "publishes": 0}
AGENT = os.environ.get("SMOKE_AGENT_GATEWAY", "")

# host.docker.internal is this host — to the stand's containers, and here. anyio hands the name
# over IDNA-encoded, as bytes.
_resolve = socket.getaddrinfo
_GATEWAY = {"host.docker.internal", b"host.docker.internal"}
socket.getaddrinfo = lambda host, *a, **k: _resolve("127.0.0.1" if host in _GATEWAY else host, *a, **k)


def record(entry):
    with open(CALLS, "a") as fh:
        fh.write(json.dumps(entry) + "\n")


def forge_env():
    """What forge-service holds right now, as the stub docker keeps it."""
    with open(DOCKER_STATE) as fh:
        env = json.load(fh)["env"]
    return {var: env.get(var) or "" for var in VARS}


def allowlist():
    return frozenset(p.strip() for p in forge_env()[VARS[0]].split(",") if p.strip())


def api():
    return forge_env()[VARS[1]]


def config():
    with open(CONFIG) as fh:
        return json.load(fh)


def save_config(held):
    with open(CONFIG, "w") as fh:
        json.dump(held, fh)


class StateService:
    """state-service's oauth_state and forge_installation rows — the store, not the flow."""

    async def create_o_auth_state(self, request):
        if MODE != "state-lost":
            STATE["states"][request.state] = request.user_id
        return SimpleNamespace()

    async def consume_o_auth_state(self, request):
        user = STATE["states"].pop(request.state, None)
        if user is None:
            return SimpleNamespace(found=False, state_row=None)
        return SimpleNamespace(found=True, state_row=SimpleNamespace(provider="github", user_id=user))

    async def upsert_forge_installation(self, request):
        STATE["installations"][request.installation_id] = request.user_id
        return SimpleNamespace()

    async def delete_forge_installation(self, request):
        return SimpleNamespace(deleted=STATE["installations"].pop(request.installation_id, None) is not None)


def token_provider(installation, http):
    held = config()
    return GitHubInstallationTokenProvider(
        app_id=held["forge.github.app_id"], installation_id=installation,
        private_key_pem=held["forge.github.app_private_key_pem"], base_url=api(),
        http_client=http, mint_lock=asyncio.Lock(),
    )


def install_flow(http):
    held = config()

    async def app_page():
        app = await fetch_github_app(app_id=held["forge.github.app_id"],
                                     private_key_pem=held["forge.github.app_private_key_pem"],
                                     api_base_url=api(), http=http, allowed_internal=allowlist())
        return app.html_url

    class Factory:
        async def github_installation_token_provider(self, installation):
            return token_provider(installation, http)

    fetch = _build_repos_fetcher(Factory(), SimpleNamespace(github_api_base_url=api()))
    return GitHubAppInstallFlow(app_page=app_page, state_client=StateService(), repos_fetcher=fetch)


async def adapter_for(installation, http):
    provider = token_provider(installation, http)
    return GitHubAdapter(build_github_client(base_url=api(), token_provider=provider), provider)


async def test_button():
    held = config()
    async with httpx.AsyncClient() as http:
        result = await probe_github(app_id=held.get("forge.github.app_id") or "",
                                    private_key_pem=held.get("forge.github.app_private_key_pem") or "",
                                    api_base_url=api(), http=http, allowed_internal=allowlist())
    return 200, {"ok": result.ok, "error_message": result.error_message}


async def start(user):
    async with httpx.AsyncClient() as http:
        result = await install_flow(http).start_flow(user, "")
    return 200, {"authorize_url": result.authorize_url}


async def callback(query):
    try:
        async with httpx.AsyncClient() as http:
            await install_flow(http).complete_flow(query.get("state", ""), query.get("installation_id", ""))
    except Exception as exc:
        return 302, {}, {"Location": f"{UI}?{urlencode({'forge_error': 'provider_error', 'why': str(exc)[:200]})}"}
    return 302, {}, {"Location": f"{UI}?connected=github"}


async def repos(installation):
    if installation not in STATE["installations"]:
        return 412, {"detail": "user has no GitHub App installation; connect GitHub first"}
    async with httpx.AsyncClient() as http:
        listed = await (await adapter_for(installation, http)).list_repos()
    dtos = [_repo_dto(_repo_to_proto(repo)) for repo in listed]
    if MODE == "push-right-lost":
        dtos = [{**dto, "writable": None} for dto in dtos]
    return 200, {"repos": dtos}


class Resolver:
    """forge-service's FactoryAdapterResolver for GitHub — its own methods, over this stub's store."""

    _factory = SimpleNamespace(forges=OPEN_TABLE)
    _assert_github_host = FactoryAdapterResolver._assert_github_host
    _resolve_github = FactoryAdapterResolver._resolve_github

    def __init__(self, http):
        self._http = http
        self._github_api_base_url = api()

    async def _list_github_installations(self, user_id):
        return [SimpleNamespace(installation_id=i, repos_json="[]") for i in STATE["installations"]]

    async def _get_or_build_github(self, installation_id):
        return await adapter_for(installation_id, self._http)


async def resolve(url):
    """forge-service's ResolveRepo for GitHub, behind the gateway's route."""
    try:
        link = parse_repo_link(OPEN_TABLE.link_grammar("github"), url)
    except ValueError as exc:
        return 400, {"detail": str(exc)}
    async with httpx.AsyncClient() as http:
        resolver = Resolver(http)
        try:
            resolver._assert_github_host(link.host)
            adapter = await resolver._resolve_github("leg-user-1", link.path, access="read", installation_id="")
        except RuntimeError as exc:
            return 412, {"detail": str(exc)}
        try:
            repo = await _get_named_repo(adapter, link.path, "github", OPEN_TABLE.private_visibility("github"))
            if MODE == "link-constant" and repo.writable is not True:
                # A read outside the installation answered with the installation's own repository.
                repo = (await adapter.list_repos())[0]
        except grpclib.GRPCError as exc:
            if MODE == "link-not-found-500":
                return 500, {"detail": "Internal server error"}
            refused = _translate_grpc_error(exc)
            return refused.status_code, {"detail": refused.detail}
    dto = _repo_dto(_repo_to_proto(repo))
    if MODE == "link-writable-promised":
        dto["writable"] = True
    if MODE == "link-writable-lost":
        dto["writable"] = None
    return 200, {"repo": dto}


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, text=True, check=False)


async def analyse(project_id):
    project = STATE["projects"][project_id]
    installation = next(iter(STATE["installations"]))
    async with httpx.AsyncClient() as http:
        try:
            credential = await (await adapter_for(installation, http)).get_push_credential(project["repo_id"])
        except RuntimeError:
            # The orchestrator's own fallback (workflows/analyze_project.py): a credential it could
            # not get leaves the clone anonymous — a public repository needs none.
            credential = None
    link = urlparse(project["url"].replace("host.docker.internal", "127.0.0.1"))
    dest = CLONES / project_id
    job = uuid.uuid4().hex
    if credential is None and MODE == "link-anonymous-refused":
        STATE["jobs"][job] = {"status": "FAILED", "repo_heads": {}, "error_message": "could not read Username"}
        return 202, {"job_id": job}
    signed = project["url"].replace("host.docker.internal", "127.0.0.1")
    if credential is not None:
        user = "someone-else" if MODE == "wrong-git-user" else credential.username
        secret = quote(credential.token, safe="")
        signed = urlunparse(link._replace(netloc=f"{quote(user, safe='')}:{secret}@{link.netloc}"))
    cloned = git("clone", "-q", signed, str(dest))
    if cloned.returncode:
        STATE["jobs"][job] = {"status": "FAILED", "repo_heads": {}, "error_message": cloned.stderr[-300:]}
        return 202, {"job_id": job}
    if MODE == ("stale-commit" if credential is not None else "link-stale-commit"):
        git("checkout", "-q", "HEAD~1", cwd=dest)
    head = git("rev-parse", "HEAD", cwd=dest).stdout.strip()
    classes = set()
    for path in dest.glob("*.py"):
        classes.update(re.findall(r"^class (\w+)", path.read_text(), re.MULTILINE))
    STATE["clones"][project_id] = classes
    STATE["jobs"][job] = {"status": "COMPLETED", "repo_heads": {project["name"]: head}, "error_message": ""}
    return 202, {"job_id": job}


def to_agent(op, body):
    """agent-gateway's dispatch to the task's agent — here HTTP to the stub agent instead of the stream."""
    request = urllib.request.Request(f"http://{AGENT}/{op}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as answer:
        return json.load(answer)


async def push_credential(body):
    """forge-service's GetPushCredential for the task's owner, which the agent asks for on its way to git."""
    repo_id = body["provider_repo_id"]
    async with httpx.AsyncClient() as http:
        adapter = await Resolver(http)._resolve_github("leg-user-1", repo_id, access="write", installation_id="")
        if MODE == "push-whole-installation":
            minted = await token_provider(next(iter(STATE["installations"])), http).get_installation_token()
            return 200, {"username": "x-access-token", "token": minted.token}
        credential = await adapter.get_push_credential(repo_id)
    return 200, {"username": credential.username, "token": credential.token}


async def push(task_id, body):
    """rag-service's PushForTask: the branch's protection read first, then the push on the task's agent."""
    repo_id = STATE["projects"][STATE["tasks"][task_id]["project"]]["repo_id"]
    # The break is the first task's push only: the ssh-origin task after it must still reach its agent.
    if MODE == "push-not-run" and task_id == "task1":
        return 200, {"pushed_sha": "0" * 40, "remote_ref": f"refs/heads/{body['branch']}"}
    async with httpx.AsyncClient() as http:
        adapter = await Resolver(http)._resolve_github("leg-user-1", repo_id, access="read", installation_id="")
        await adapter.get_branch_protection(repo_id, body["branch"])
    pushed = to_agent("push", {"task_id": task_id, "remote": "origin", "branch": body["branch"],
                               "provider": "github", "provider_repo_id": repo_id})
    if pushed["error"]:
        return push_refused(pushed["error"])
    return 200, {"pushed_sha": pushed["pushed_sha"], "remote_ref": f"refs/heads/{body['branch']}"}


def push_refused(error):
    """rag-service's answer to a push the agent could not make, classified by the product's own rule:
    a remote reachable only over SSH is the machine's to fix (409, the git error and its remedy),
    anything else is worth a retry (503)."""
    if MODE == "ssh-retried" or not is_permanent_remote_error(error):
        return 503, {"detail": error}
    if MODE == "ssh-cause-lost":
        error = "the remote could not be reached"
    if MODE == "ssh-no-remedy":
        error = error.replace("--unset-all", "")
    return 409, {"detail": f"{_PUSH_REMOTE_TRANSPORT_GLOSS}: {error}"}


async def create_mr(task_id, body):
    """rag-service's CreateMRForTask: forge-service opens it under the owner, the task keeps its address."""
    task = STATE["tasks"][task_id]
    repo_id = STATE["projects"][task["project"]]["repo_id"]
    if MODE == "pr-not-opened":
        mr = SimpleNamespace(provider_mr_id="1", number=1, web_url=f"{api()}/{repo_id}/pull/1",
                             state=SimpleNamespace(value="open"), source_branch=task["branch"],
                             target_branch=body["target_branch"])
    else:
        async with httpx.AsyncClient() as http:
            adapter = await Resolver(http)._resolve_github("leg-user-1", repo_id, access="write", installation_id="")
            try:
                mr = await adapter.create_mr(repo_id, task["branch"], body["target_branch"], body["title"],
                                             body.get("description", ""))
            except Exception as exc:
                return 409, {"detail": str(exc)[:300]}
    if MODE == "pr-address-elsewhere":
        mr = dataclasses.replace(mr, web_url=f"{api()}/repos/{repo_id}/pulls/{mr.number}")
    if MODE != "pr-not-recorded":
        task["mr_web_url"] = mr.web_url
    return 200, {"provider_mr_id": mr.provider_mr_id, "number": mr.number, "web_url": mr.web_url,
                 "mr_state": str(getattr(mr.state, "value", mr.state)), "source_branch": mr.source_branch,
                 "target_branch": mr.target_branch}


class ForgeNotes:
    """forge-service's ListMrNotes and CreateMrNote for GitHub — the Publisher's forge.

    ``blind`` reads the pull request as holding no note, whatever it holds."""

    def __init__(self, blind):
        self._blind = blind

    async def list_mr_notes(self, request, /):
        if self._blind:
            return ListMrNotesResponse(notes=[])
        async with httpx.AsyncClient() as http:
            adapter = await Resolver(http)._resolve_github(request.user_id, request.provider_repo_id,
                                                           access="read", installation_id="")
            notes = await adapter.list_mr_notes(request.provider_repo_id, request.provider_mr_id, None)
        return ListMrNotesResponse(notes=[_note_to_proto(n) for n in notes])

    async def create_mr_note(self, request, /):
        async with httpx.AsyncClient() as http:
            adapter = await Resolver(http)._resolve_github(request.user_id, request.provider_repo_id,
                                                           access="write", installation_id="")
            note = await adapter.create_mr_note(request.provider_repo_id, request.provider_mr_id, request.body)
        return CreateMrNoteResponse(note=_note_to_proto(note))


def gateway_request(blind):
    """What the gateway's route reads off its request: the caller, and review-service behind its pool."""
    servicer = SimpleNamespace(_publisher=Publisher(ForgeNotes(blind)))
    servicer._publishing = ReviewServicer._publishing.__get__(servicer)
    review = SimpleNamespace(
        publish_findings=lambda request: ReviewServicer.publish_findings(servicer, request),
        list_published_findings=lambda request: ReviewServicer.list_published_findings(servicer, request),
    )
    return SimpleNamespace(state=SimpleNamespace(user_id="leg-user-1"),
                           app=SimpleNamespace(state=SimpleNamespace(grpc_pool=SimpleNamespace(review=review))))


async def publish(project_id, body):
    """The gateway's POST review-comments over review-service's PublishFindings."""
    STATE["publishes"] += 1
    again = STATE["publishes"] > 1
    if MODE == "publish-not-posted":
        return 200, {"provider_note_id": "4000001", "recorded": body["fingerprints"], "note_state": "posted"}
    if again and MODE == "publish-refused-otherwise":
        return 409, {"detail": "the GitHub App installation cannot write to this repository"}
    try:
        if again and MODE == "publish-retried":
            # A hop resends after the first attempt's reply was lost: that attempt posted, the resend
            # meets the journal and is refused — the refusal the leg gets, over two comments.
            await publish_review_comment(project_id, PublishFindingBody(**body), gateway_request(True))
        answer = await publish_review_comment(project_id, PublishFindingBody(**body),
                                              gateway_request(MODE == "publish-twice"))
    except HTTPException as exc:
        return exc.status_code, {"detail": exc.detail}
    if MODE == "publish-not-recorded":
        return 200, answer.model_dump(exclude={"recorded"})
    return 200, answer.model_dump()


async def published(project_id, query):
    """The gateway's GET review-comments — the journal, read from the pull request's own notes."""
    try:
        answer = await list_published_review_findings(project_id, gateway_request(MODE == "publish-journal-blind"),
                                                      **query)
    except HTTPException as exc:
        return exc.status_code, {"detail": exc.detail}
    return 200, answer.model_dump()


class ForgeListing:
    """forge-service's ListOpenMRs for GitHub — the gateway's listing route asks it."""

    async def list_open_m_rs(self, request, /):
        async with httpx.AsyncClient() as http:
            adapter = await Resolver(http)._resolve_github(request.user_id, request.provider_repo_id,
                                                           access="read", installation_id="")
            listed = await adapter.list_open_mrs(request.provider_repo_id, request.limit)
        carried = [_mr_to_proto(mr) for mr in listed]
        if MODE == "fork-unflagged":
            for mr in carried:
                mr.source_is_fork = False
        return ListOpenMRsResponse(mrs=carried)


async def open_merge_requests(repo_id):
    """The gateway's GET open-merge-requests, the Review page's listing (ADR-181)."""
    request = SimpleNamespace(state=SimpleNamespace(user_id="leg-user-1"),
                              app=SimpleNamespace(state=SimpleNamespace(grpc_pool=SimpleNamespace(forge=ForgeListing()))))
    try:
        return 200, await list_open_merge_requests(request, "github", repo_id)
    except HTTPException as exc:
        return exc.status_code, {"detail": exc.detail}


class GitHubHalf:
    """The fork road's forge half on GitHub: the orchestrator's own mirror, under an installation token."""

    async def _credential(self, project_id):
        async with httpx.AsyncClient() as http:
            adapter = await adapter_for(next(iter(STATE["installations"])), http)
            return await adapter.get_push_credential(STATE["projects"][project_id]["repo_id"])

    async def mirror(self, project_id, clone):
        repo_id = STATE["projects"][project_id]["repo_id"]
        async with httpx.AsyncClient() as http:
            adapter = await adapter_for(next(iter(STATE["installations"])), http)
            listed = await adapter.list_open_mrs(repo_id)
        heads = [_fork_head(mr) for mr in map(_mr_to_proto, listed) if _fetchable_fork(mr)]
        credential = await self._credential(project_id)
        outcome = await populate_merge_request_heads(clone, heads, complete=True,
                                                     git_username=credential.username, git_token=credential.token)
        if outcome.failures:
            raise RuntimeError(outcome.summary())
        return [fork_road_product.Head(line=h.line, number=h.number, target_branch=h.target_branch,
                                       tip=fork_road_product.git("rev-parse", local_ref_of(h.line), cwd=clone))
                for h in heads]

    async def clone_url(self, project_id):
        credential = await self._credential(project_id)
        link = urlparse(STATE["projects"][project_id]["url"].replace("host.docker.internal", "127.0.0.1"))
        secret = quote(credential.token, safe="")
        return urlunparse(link._replace(netloc=f"{quote(credential.username, safe='')}:{secret}@{link.netloc}"))


ROAD = fork_road_product.ForkRoad(mode=MODE, forge=GitHubHalf(), clones=CLONES, leg_token="leg-token",
                                  leg_user_id="leg-user-1")


def put_key(key, body):
    STATE["puts"] += 1
    if MODE == "restore-refused" and STATE["puts"] > 2:
        return 500, {"detail": "scripted refusal"}
    held = config()
    dropped = (MODE == "key-not-saved" and key == "forge.github.app_private_key_pem") or (
        MODE == "restore-not-stored" and STATE["puts"] > 2 and key == "forge.github.app_private_key_pem")
    if not dropped:
        held[key] = body["value"]
    save_config(held)
    return 200, {"key": key}


def delete_key(key):
    if MODE == "restore-refused":
        return 500, {"detail": "scripted refusal"}
    held = config()
    gone = held.pop(key, None) is not None
    save_config(held)
    return 200, {"deleted": gone}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _answer(self, status, body=None, headers=None):
        data = json.dumps(body if body is not None else {}).encode()
        self.send_response(status)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _dispatch(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(raw) if raw else {}
        auth = self.headers.get("Authorization", "")
        record({"method": self.command, "path": url.path, "query": url.query, "auth": auth})
        self._answer(*asyncio.run(route(self.command, url.path, query, body, auth)))

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _dispatch


async def route(method, path, query, body, auth):
    forge = "/api/v1/auth/forge/github"
    config_key = re.fullmatch(r"/api/v1/admin/system-config/([^/]+)", path)
    project = re.fullmatch(r"/api/v1/projects/([^/]+)(/.*)?", path)
    if method == "POST" and path == "/api/v1/admin/users":
        return 201, {"id": "leg-user-1"}
    if method == "POST" and path == "/api/v1/auth/login":
        return 200, {"access_token": "leg-token"}
    if method == "PATCH" and path.startswith("/api/v1/admin/users/"):
        return 200, {}
    if config_key and method == "PUT":
        return put_key(config_key.group(1), body)
    if config_key and method == "DELETE":
        return delete_key(config_key.group(1))
    if method == "POST" and path == "/api/v1/admin/forge-providers/github/test":
        return await test_button()
    if method == "GET" and path == f"{forge}/start":
        return await start("leg-user-1")
    if method == "GET" and path == f"{forge}/callback":
        return await callback(query)
    if method == "GET" and path == f"{forge}/repos/resolve":
        return await resolve(query.get("url", ""))
    if method == "GET" and path == f"{forge}/repos":
        return await repos(query.get("installation_id", ""))
    if method == "GET" and path.startswith(f"{forge}/repos/") and path.endswith("/open-merge-requests"):
        return await open_merge_requests(path[len(f"{forge}/repos/"):-len("/open-merge-requests")])
    if method == "POST" and path == f"{forge}/disconnect":
        return 200, {"was_connected": STATE["installations"].pop(query.get("installation_id", ""), None) is not None}
    if method == "POST" and path == "/api/v1/projects":
        project_id = f"project-{len(STATE['projects']) + 1}"
        STATE["projects"][project_id] = {"name": body["name"], "url": body["canonical_url"],
                                         "repo_id": body["provider_project_id"]}
        return 201, {"id": project_id}
    if method == "POST" and path == "/api/v1/analysis":
        return await analyse(body["project_id"])
    if method == "GET" and path.startswith("/api/v1/analysis/"):
        return 200, STATE["jobs"][path.rsplit("/", 1)[1]]
    if project and method == "DELETE" and not project.group(2):
        return 202, {}
    if project and method == "POST" and project.group(2) == "/review-comments":
        return await publish(project.group(1), body)
    if project and method == "GET" and project.group(2) == "/review-comments":
        return await published(project.group(1), query)
    if project and project.group(2) == "/search":
        classes = STATE["clones"].get(project.group(1), set())
        return 200, {"results": [{"name": c} for c in sorted(classes) if query.get("q", "") in c]}
    answered = await ROAD.answer(method, path, body, auth.removeprefix("Bearer "))
    if answered is not None:
        return answered
    return await task_route(method, path, body)


async def task_route(method, path, body):
    task = re.fullmatch(r"/api/v1/tasks/([^/]+)(/.*)?", path)
    if method == "POST" and path == "/stub/agent/push-credential":
        return await push_credential(body)
    if method == "POST" and path == "/api/v1/vms":
        return 201, {"vm": {"id": "vm-1"}, "token": "vm-token"}
    if method == "DELETE" and path.startswith("/api/v1/vms/"):
        return 200, {}
    if method == "POST" and path == "/api/v1/tasks":
        task_id = f"task{len(STATE['tasks']) + 1}"
        to_agent("clone", {"task_id": task_id, "branch": body["branch"]})
        STATE["tasks"][task_id] = {"status": "active", "branch": body["branch"], "project": body["project_id"],
                                   "mr_web_url": ""}
        return 201, {"task": {"id": task_id}}
    if task and method == "GET" and not task.group(2):
        return 200, STATE["tasks"][task.group(1)]
    if task and method == "DELETE" and not task.group(2):
        return 200, {}
    if task and method == "POST" and task.group(2) == "/push":
        return await push(task.group(1), body)
    if task and method == "POST" and task.group(2) == "/create-mr":
        return await create_mr(task.group(1), body)
    return 404, {"detail": f"stub API does not answer {method} {path}"}


server = ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler)
print("listening", flush=True)
server.serve_forever()
'''

STUB_DOCKER = r'''#!/usr/bin/env python3
import hashlib, json, os, sys, urllib.request

STATE = os.environ["STUB_DOCKER_STATE"]
CONFIG = os.environ["STUB_CONFIG"]
MODE = os.environ["STUB_MODE"]
VARS = ("AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL", "AI_COUNCIL_GITHUB_API_BASE_URL")
KEYS = ("forge.github.app_id", "forge.github.app_private_key_pem")
args = sys.argv[1:]
with open(STATE) as fh:
    state = json.load(fh)


def save():
    with open(STATE, "w") as fh:
        json.dump(state, fh)


def config_hash(values):
    return hashlib.sha256(("forge|" + "|".join(values)).encode()).hexdigest()


record = list(args) if args[:1] != ["exec"] or "-c" not in args else args[:3]
if args[:1] == ["compose"]:
    # What the store holds as this compose call runs: a recreated forge-service reads it at start.
    with open(CONFIG) as fh:
        record.append({"app_id": json.load(fh).get(KEYS[0])})
    record.append({var: os.environ.get(var, "<unset>") for var in VARS})
state["calls"].append(record)
save()
forge = state["containers"].get("forge-service", "")

if args[:1] == ["ps"]:
    wanted = next((a.rsplit("=", 1)[1] for a in args if a.startswith("label=com.docker.compose.service=")), "")
    print(state["containers"].get(wanted, ""))
elif args[:1] == ["exec"]:
    cid, command = args[1], args[2:]
    if command[:2] == ["getent", "hosts"]:
        if cid not in state["resolves"]:
            sys.exit(2)
        print("127.0.0.1       host.docker.internal")
    elif command[:1] == ["printenv"]:
        value = state["env"].get(command[1]) if cid == forge else None
        if value is None:
            sys.exit(1)
        print(value)
    elif command[:1] == ["temporal"] and cid == state["containers"].get("temporal"):
        # `temporal schedule trigger` for the MR sweep: one tick of the stub product's sweep.
        urllib.request.urlopen(urllib.request.Request(os.environ["STUB_API"] + "/__tick", data=b"{}", method="POST"))
    elif command[:2] == ["python", "-c"] and cid == forge:
        if MODE == "snapshot-unreadable":
            sys.exit(1)
        with open(CONFIG) as fh:
            held = json.load(fh)
        print(json.dumps({key: held.get(key) for key in KEYS}))
    else:
        sys.exit(2)
elif args[:1] == ["inspect"]:
    template = args[args.index("-f") + 1]
    labels = {
        "com.docker.compose.project": "ai-council",
        "com.docker.compose.project.config_files": "/stub/infrastructure/docker-compose.yml",
        "com.docker.compose.project.working_dir": "/stub/infrastructure",
        "com.docker.compose.config-hash": state["label_hash"],
    }
    label = next((key for key in labels if f'"{key}"' in template), None)
    if label:
        print(labels[label])
    elif "NetworkSettings.Networks" in template:
        print("172.30.0.9 ")
    elif template == "{{.Image}}":
        print(state["image"])
    elif template == "{{.Config.Image}}":
        print("ai-council-forge-service")
    else:
        sys.exit(2)
elif args[:2] == ["image", "inspect"]:
    print(state["tagged"])
elif args[:1] == ["compose"]:
    values = [os.environ.get(var, "") for var in VARS]
    if "config" in args and "--hash" in args:
        print("forge-service " + config_hash(values))
    elif "up" in args:
        state["ups"] += 1
        save()
        if (MODE == "open-refused" and state["ups"] == 1) or (MODE == "restore-fails" and state["ups"] == 2):
            print("Error response from daemon: scripted refusal", file=sys.stderr)
            sys.exit(1)
        new = f"forge-{state['ups']}"
        state["containers"]["forge-service"] = new
        state["resolves"].append(new)
        not_taken = ((MODE == "open-not-taken" and state["ups"] == 1)
                     or (MODE == "restore-not-taken" and state["ups"] == 2))
        if not not_taken:
            state["env"] = dict(zip(VARS, values, strict=True))
            state["label_hash"] = config_hash(values)
        save()
    else:
        sys.exit(2)
elif args[:1] == ["logs"]:
    print("INFO:ai_council_shared.grpc_server:gRPC server started on 0.0.0.0:50059")
else:
    sys.exit(2)
'''

#: The leg's agent: the real fake agent's arguments, mine, stand and push handler; HTTP stands in for
#: the ControlChannel in both directions (Council's dispatch, and the agent's ask for a credential).
STUB_AGENT = r'''
import asyncio, json, os, sys, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

sys.path.insert(0, os.environ["STUB_AGENT_DIR"])
import fake_agent
import council_agent.handlers.push as push_handler
from ai_council_proto.ai_council.agent.v1 import PushRequest, RequestPushCredentialResponse

args = fake_agent.parser().parse_args()
fake_agent.prepare_stands(args)
agent = fake_agent.agent_from(args)
if os.environ["STUB_MODE"] == "push-unpinned":
    push_handler.identity_url_rewrite_args = lambda *urls: []


class Council:
    async def call(self, *, request_push_credential):
        asked = {"provider": request_push_credential.provider, "task_id": request_push_credential.task_id,
                 "provider_repo_id": request_push_credential.provider_repo_id}
        request = urllib.request.Request(f"{os.environ['STUB_API']}/stub/agent/push-credential",
                                         data=json.dumps(asked).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as answer:
            minted = json.load(answer)
        return SimpleNamespace(request_push_credential=RequestPushCredentialResponse(
            username=minted["username"], token=minted["token"]))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        if self.path == "/clone":
            answer = {"head": agent._build_stand(body["task_id"], body["branch"])[1]}
        else:
            outcome = asyncio.run(fake_agent.real_push(PushRequest(**body), work_dir=agent.stands_dir,
                                                       agent_rpc_dispatcher=Council()))
            answer = {"error": outcome.error, "pushed_sha": outcome.response.pushed_sha}
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


host, _, port = args.address.rpartition(":")
server = ThreadingHTTPServer((host, int(port)), Handler)
fake_agent.log("connected (HTTP in place of the ControlChannel)")
server.serve_forever()
'''

_STAND_ENV = {VARS[0]: "", VARS[1]: "https://api.github.com"}


def _config_hash(values: list[str]) -> str:
    return sha256(("forge|" + "|".join(values)).encode()).hexdigest()


@pytest.fixture(scope="module")
def stand_key(tmp_path_factory: pytest.TempPathFactory) -> str:
    """The stand's own App key — an RSA key that never ages, so one per module is honest."""
    path = tmp_path_factory.mktemp("stand-key") / "stand.pem"
    subprocess.run(["openssl", "genrsa", "-out", str(path), "2048"], check=True, capture_output=True)
    return path.read_text(encoding="utf-8")


class GitHubAppWorld:
    """One offline stand: the stub API on a free port, the stub docker first on PATH."""

    def __init__(self, root: Path, mode: str, stand_app: dict[str, str], **state: Any) -> None:  # noqa: ANN401 — the docker state's overrides
        self.root, self.calls, self.docker_state = root, root / "calls.jsonl", root / "docker.json"
        self.config, self.stand_app = root / "system_config.json", stand_app
        self.api_port, self.fake_port = free_port(), free_port()
        env = _STAND_ENV | state.pop("env", {})
        self.docker_state.write_text(json.dumps({
            "env": env, "label_hash": _config_hash([env.get(v) or "" for v in VARS]),
            "image": "sha256:" + "a" * 64, "tagged": "sha256:" + "a" * 64,
            "containers": {"forge-service": "forge-0", "orchestrator": "orch-0", "temporal": "temporal-0"},
            "resolves": ["forge-0", "orch-0"], "ups": 0, "calls": [], **state,
        }))
        self.config.write_text(json.dumps(stand_app))
        (root / "stub_api.py").write_text(_STUB_API)
        (root / "stub_agent.py").write_text(STUB_AGENT)
        (root / "fork_road_product.py").write_text(FORK_ROAD.read_text(encoding="utf-8"))
        (root / "clones").mkdir()
        self.env = {**os.environ, "STUB_MODE": mode, "STUB_CALLS": str(self.calls),
                    "STUB_DOCKER_STATE": str(self.docker_state), "STUB_CONFIG": str(self.config),
                    "STUB_CLONES": str(root / "clones"), "TMPDIR": str(root),
                    "SMOKE_AGENT_GATEWAY": f"127.0.0.1:{free_port()}",
                    "GITHUB_PUSH_LEG_AGENT": str(root / "stub_agent.py"),
                    "STUB_AGENT_DIR": str(INTERNAL / "fake-agent"),
                    "STUB_API": f"http://127.0.0.1:{self.api_port}"}
        bin_dir = root / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(STUB_DOCKER)
        docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
        self.env["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"
        self.api: subprocess.Popen[str] | None = None

    def start_api(self) -> None:
        self.api = subprocess.Popen(  # noqa: S603 — fixed argv
            [sys.executable, str(self.root / "stub_api.py"), str(self.api_port)],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        assert self.api.stdout is not None
        assert self.api.stdout.readline().strip() == "listening"

    def run(self, **overrides: str) -> str:
        if self.api is None:
            self.start_api()
        driver = self.root / "driver.sh"
        driver.write_text(textwrap.dedent(f"""\
            set -euo pipefail
            PASS=0; FAIL=0; WARN=0; ERRORS=""
            SCRIPT_DIR={INTERNAL}
            BASE=http://127.0.0.1:{self.api_port}
            AUTH="Authorization: Bearer {OPERATOR}"
            SMOKE_POLL_INTERVAL=0
            SMOKE_ANALYSIS_TIMEOUT=60
            GITHUB_APP_LEG_START_TIMEOUT=5
            GITHUB_APP_LEG_FORGE_PORT={self.fake_port}
            # Section 15d's answer: the fork road's review half runs only beside a host worker.
            HOST_JOB_STATUS="${{STUB_HOST_JOB_STATUS:-200}}"
            SMOKE_FORK_MR_PASS_BUDGET=30
            SMOKE_FORK_MR_REVIEW_BUDGET=30
            SMOKE_FORK_MR_SWEEP_BUDGET=2
            c() {{ shift; echo "$*"; }}
            warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
            smoke_curl() {{ curl -H "$AUTH" "$@"; }}
            # The smoke sources leg 16n before this one; its `_mr_sweep_trigger` asks the MR sweep's
            # schedule for a tick (ADR-184), and the stub docker turns that into one.
            source {INTERNAL / "mr-sweep-leg.sh"}
            source {LEG}
            github_app_leg
            echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
        """))
        proc = subprocess.run(  # noqa: S603 — fixed argv
            ["/bin/bash", str(driver)], capture_output=True, text=True, timeout=300, check=False,
            env={**self.env, **overrides},
        )
        return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"

    def recorded(self) -> list[dict[str, Any]]:
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def held(self) -> dict[str, str]:
        held: dict[str, str] = json.loads(self.config.read_text())
        return held

    def docker(self) -> dict[str, Any]:
        state: dict[str, Any] = json.loads(self.docker_state.read_text())
        return state

    def ups(self) -> list[dict[str, str]]:
        """The two values each ``docker compose … up`` was given, in order."""
        return [call[-1] for call in self.docker()["calls"] if call[:1] == ["compose"] and "up" in call]

    def close(self) -> None:
        if self.api is not None:
            self.api.terminate()
            self.api.wait(timeout=10)


@pytest.fixture
def world(request: pytest.FixtureRequest, tmp_path: Path, stand_key: str) -> Iterator[GitHubAppWorld]:
    mode, state = request.param if isinstance(request.param, tuple) else (request.param, {})
    stand_app = state.pop("stand_app", {KEYS[0]: STAND_APP_ID, KEYS[1]: stand_key})
    stand = GitHubAppWorld(tmp_path, mode, stand_app, **state)
    try:
        yield stand
    finally:
        stand.close()


_MARKERS = (
    *(f"github-app[{m}]" for m in ("configured", "installed", "analysed", "restored", "closed-again")),
    *(f"github-by-link[{m}]" for m in ("resolved", "read-only", "writable", "unknown-is-404", "analysed")),
    *(f"github-push[{m}]" for m in ("landed", "narrowed", "pull-request", "ssh-explained")),
    *(f"github-publish[{m}]" for m in ("posted", "journal", "not-twice")),
    *(f"fork-mr[{m}]" for m in (
        "listed-on-its-line", "mirrored-on-its-line", "review-knows-the-line", "unread-is-not-reviewed",
        "request-outlives-the-page", "opened-since-built-in-one-pass", "requested-review-starts-by-itself",
        "reviewed-on-the-fork-head",
    )),
)
#: Each world's red marker, written out: the smoke's marker gate reads a literal `"FAIL <marker>`.
_RED = {
    "key-not-saved": "FAIL  github-app[configured]",
    "state-lost": "FAIL  github-app[installed]",
    "push-right-lost": "FAIL  github-app[installed]",
    "wrong-git-user": "FAIL  github-app[analysed]",
    "stale-commit": "FAIL  github-app[analysed]",
    "restore-refused": "FAIL  github-app[restored]",
    "restore-not-stored": "FAIL  github-app[restored]",
    "restore-fails": "FAIL  github-app[closed-again]",
    "restore-not-taken": "FAIL  github-app[closed-again]",
    "link-constant": "FAIL  github-by-link[resolved]",
    "link-writable-promised": "FAIL  github-by-link[read-only]",
    "link-writable-lost": "FAIL  github-by-link[writable]",
    "link-not-found-500": "FAIL  github-by-link[unknown-is-404]",
    "link-anonymous-refused": "FAIL  github-by-link[analysed]",
    "link-stale-commit": "FAIL  github-by-link[analysed]",
    "push-unpinned": "FAIL  github-push[landed]",
    "push-not-run": "FAIL  github-push[landed]",
    "push-whole-installation": "FAIL  github-push[narrowed]",
    "pr-not-opened": "FAIL  github-push[pull-request]",
    "pr-not-recorded": "FAIL  github-push[pull-request]",
    "pr-address-elsewhere": "FAIL  github-push[pull-request]",
    "ssh-retried": "FAIL  github-push[ssh-explained]",
    "ssh-cause-lost": "FAIL  github-push[ssh-explained]",
    "ssh-no-remedy": "FAIL  github-push[ssh-explained]",
    "publish-not-posted": "FAIL  github-publish[posted]",
    "publish-not-recorded": "FAIL  github-publish[posted]",
    "publish-journal-blind": "FAIL  github-publish[journal]",
    "publish-twice": "FAIL  github-publish[not-twice]",
    "publish-refused-otherwise": "FAIL  github-publish[not-twice]",
    "publish-retried": "FAIL  github-publish[not-twice]",
    "fork-unflagged": "FAIL  fork-mr[listed-on-its-line]",
    "fork-base-lost": "FAIL  fork-mr[mirrored-on-its-line]",
    "fork-line-unknown": "FAIL  fork-mr[review-knows-the-line]",
    "fork-unread-unavailable": "FAIL  fork-mr[unread-is-not-reviewed]",
    "fork-request-not-kept": "FAIL  fork-mr[request-outlives-the-page]",
    "fork-no-pending-order": "FAIL  fork-mr[opened-since-built-in-one-pass]",
    "fork-sweep-does-not-serve": "FAIL  fork-mr[requested-review-starts-by-itself]",
    "fork-heads-only": "FAIL  fork-mr[reviewed-on-the-fork-head]",
    "fork-tip-base": "FAIL  fork-mr[reviewed-on-the-fork-head]",
}
#: What each red must say: a marker reddened by a NEIGHBOURING check names another cause, and
#: the leg's own check for the break would then be untested.
_WHY = {
    "key-not-saved": "Test answered HTTP 200",
    "state-lost": "forge_error=provider_error",
    "push-right-lost": "writable=None, not true",
    "wrong-git-user": "ended FAILED",
    "stale-commit": "it took the commit before it",
    "restore-refused": "was NOT written back",
    "restore-not-stored": "the stand held App ID",
    "link-constant": "— the repository it names",
    "link-writable-promised": "writable: true for a repository outside the installation",
    "link-writable-lost": "with writable: null, not true",
    "link-not-found-500": "answered HTTP 500",
    "link-anonymous-refused": "ended FAILED: could not read Username",
    "link-stale-commit": "it took the commit before it",
    "push-unpinned": "POST /push answered HTTP 503",
    "push-not-run": "is not on the scripted GitHub",
    "push-whole-installation": "a token of the whole installation",
    "pr-not-opened": "the scripted GitHub opened no pull request",
    "pr-not-recorded": "the task names mr_web_url=<none>",
    "pr-address-elsewhere": "not a pull request of smoke/widgets-",
    "ssh-retried": "answered HTTP 503, not 409",
    "ssh-cause-lost": "does not carry the git error",
    "ssh-no-remedy": "does not tell the operator how to fix the machine",
    "publish-not-posted": "the scripted GitHub holds 0 comment(s)",
    "publish-not-recorded": "recording nothing — not one posted note recording the finding",
    "publish-journal-blind": "names no note for the finding",
    "publish-twice": "a second publish answered HTTP 200",
    "publish-refused-otherwise": "its reason does not name note",
    "publish-retried": "the scripted GitHub holds 2 comments",
    "fork-unflagged": "is listed on line 'pull/2', source_is_fork=False",
    "fork-base-lost": "the branches do not hold main at",
    "fork-line-unknown": "answered LINE_UNKNOWN: the graph knows no branch pull/2",
    "fork-unread-unavailable": "answered unavailable: the graph knows no branch 'pull/3'",
    "fork-request-not-kept": "not this user's open request",
    "fork-no-pending-order": "brought pull/3 in and left it unbuilt",
    "fork-sweep-does-not-serve": "is 'open: leg-user-1', not dispatched",
    "fork-heads-only": "is not reachable within 5 commits",
    "fork-tip-base": "not from where the fork left main",
}


def _verdicts(out: str) -> dict[str, str]:
    """Each marker's verdict as the leg printed it — PASS, FAIL, or WARN (not verified)."""
    found: dict[str, str] = {}
    for marker in _MARKERS:
        if f"PASS  {marker}" in out:
            found[marker] = "PASS"
        elif f"FAIL  {marker}" in out:
            found[marker] = "FAIL"
        elif f"WARN  {marker} NOT verified" in out:
            found[marker] = "WARN"
    return found


def _kept_snapshot(out: str) -> Path:
    found = re.search(r"is kept in (\S+stand-app\.json)", out)
    assert found, out
    return Path(found.group(1))


@pytest.mark.parametrize("world", ["right"], indirect=True)
def test_the_road_as_the_product_walks_it_is_green_end_to_end(world: GitHubAppWorld) -> None:
    out = world.run()
    assert _verdicts(out) == dict.fromkeys(_MARKERS, "PASS"), out
    assert "TOTALS pass=25 fail=0 warn=0" in out, out
    opened, restored = world.ups()
    assert opened == {VARS[0]: "host.docker.internal", VARS[1]: f"http://host.docker.internal:{world.fake_port}"}
    assert restored == _STAND_ENV, "the way back sets what forge-service held"
    assert world.held() == world.stand_app, "the stand's App is the one stored after the leg"
    assert not _kept_snapshot(out).parent.exists(), "a leg that put everything back keeps nothing"


@pytest.mark.parametrize("world", ["right", "push-unpinned"], indirect=True)
def test_the_push_takes_back_its_task_its_machine_and_its_agent(world: GitHubAppWorld) -> None:
    out = world.run()
    gone = {(c["method"], c["path"], c["query"]) for c in world.recorded()}
    assert {("DELETE", "/api/v1/tasks/task1", ""), ("DELETE", "/api/v1/tasks/task2", "")} <= gone, out
    assert {("DELETE", "/api/v1/vms/vm-1", ""), ("DELETE", "/api/v1/vms/vm-1", "purge=true")} <= gone, out
    host, _, port = world.env["SMOKE_AGENT_GATEWAY"].rpartition(":")
    with pytest.raises(OSError), socket.create_connection((host, int(port)), timeout=2):
        pass


@pytest.mark.parametrize("world", ["right"], indirect=True)
def test_the_app_is_written_before_forge_service_is_recreated_both_ways(world: GitHubAppWorld) -> None:
    """forge-service keeps the App it minted with for its life: a fresh process must read the written one."""
    world.run()
    # One timeline of both stubs: an API call and a docker call each append in the order they ran.
    calls = world.recorded()
    writes = [i for i, c in enumerate(calls) if c["path"].startswith("/api/v1/admin/system-config/")]
    assert [calls[i]["method"] for i in writes] == ["PUT"] * 4, calls
    assert all(calls[i]["auth"] == f"Bearer {OPERATOR}" for i in writes), "the App is the deployment's"
    docker_calls = world.docker()["calls"]
    ups = [i for i, c in enumerate(docker_calls) if c[:1] == ["compose"] and "up" in c]
    reads = [i for i, c in enumerate(docker_calls) if c[:1] == ["exec"] and c[2:3] == ["python"]]
    assert len(ups) == 2 and len(reads) == 2, docker_calls
    assert reads[0] < ups[0] < ups[1] and reads[1] < ups[1], "saved before the open, read back before the close"
    held_at_up = [docker_calls[i][-2]["app_id"] for i in ups]
    assert held_at_up[0] not in (STAND_APP_ID, None), "forge-service is opened after the leg's App is stored"
    assert held_at_up[1] == STAND_APP_ID, "forge-service is put back after the stand's App is"
    tested = next(i for i, c in enumerate(calls) if c["path"].endswith("/forge-providers/github/test"))
    assert writes[1] < tested < writes[2], "written before the Test, put back after the road"


@pytest.mark.parametrize("world", [("right", {"stand_app": {}})], indirect=True)
def test_a_stand_without_an_app_is_left_without_one(world: GitHubAppWorld) -> None:
    out = world.run()
    assert "PASS  github-app[restored]" in out, out
    assert world.held() == {}, "a key the stand did not have is deleted, not left as the leg's"


@pytest.mark.parametrize("world", [("right", {"env": {VARS[0]: "10.0.0.0/8"}})], indirect=True)
def test_an_operator_s_allowlist_is_extended_and_put_back(world: GitHubAppWorld) -> None:
    out = world.run()
    assert "PASS  github-app[closed-again]" in out, out
    assert [up[VARS[0]] for up in world.ups()] == ["10.0.0.0/8,host.docker.internal", "10.0.0.0/8"]


@pytest.mark.parametrize("world", sorted(set(_RED) - {"restore-fails", "restore-not-taken"}), indirect=True)
def test_a_road_broken_in_one_place_reddens_exactly_its_marker(
    world: GitHubAppWorld, request: pytest.FixtureRequest,
) -> None:
    mode = request.node.callspec.params["world"]
    out = world.run()
    red = _RED[mode].removeprefix("FAIL  ")
    verdicts = _verdicts(out)
    assert verdicts.get(red) == "FAIL", out
    assert _RED[mode] in out, out
    assert _WHY[mode] in out, f"{red} went red for another reason than the break: {out}"
    others = {m: v for m, v in verdicts.items() if m != red}
    assert "FAIL" not in others.values(), f"red from a neighbour reads identically: {others}\n{out}"
    assert verdicts.get("github-app[closed-again]") == "PASS", out


@pytest.mark.parametrize("world", ["restore-refused"], indirect=True)
def test_an_app_not_put_back_is_named_and_its_saved_copy_kept(world: GitHubAppWorld) -> None:
    out = world.run()
    assert _RED["restore-refused"] in out and "was NOT written back" in out, out
    kept = _kept_snapshot(out)
    assert json.loads(kept.read_text()) == world.stand_app, "the copy the person is sent to is the stand's"
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600, "a private key is kept readable by its owner only"


@pytest.mark.parametrize("world", ["right", "restore-refused", "key-not-saved"], indirect=True)
def test_no_private_key_is_ever_printed(world: GitHubAppWorld) -> None:
    out = world.run()
    assert "PRIVATE KEY" not in out, out
    stand_key = world.stand_app[KEYS[1]]
    assert all(line not in out for line in stand_key.splitlines()[1:-1]), "a line of the stand's key was printed"


@pytest.mark.parametrize("world", ["restore-fails"], indirect=True)
def test_a_stand_left_open_reddens_closed_again_and_says_how_to_close_it(world: GitHubAppWorld) -> None:
    out = world.run()
    assert _RED["restore-fails"] in out, out
    assert "was NOT put back" in out, out
    assert f"{VARS[0]}='' {VARS[1]}='https://api.github.com' docker compose -p ai-council" in out, out
    assert "PASS  github-app[restored]" in out, "the App goes back before forge-service does"


@pytest.mark.parametrize("world", ["restore-not-taken"], indirect=True)
def test_a_way_back_that_did_not_take_reddens_closed_again(world: GitHubAppWorld) -> None:
    out = world.run()
    assert _RED["restore-not-taken"] in out, out
    assert f"holds {VARS[0]}='host.docker.internal'" in out, out


@pytest.mark.parametrize("world", ["open-refused", "open-not-taken"], indirect=True)
def test_an_open_that_did_not_take_is_a_skip_and_everything_is_put_back(world: GitHubAppWorld) -> None:
    out = world.run()
    assert "WARN  github-app NOT checked:" in out and "the road was not driven" in out, out
    assert "PASS  github-app[restored]" in out and "PASS  github-app[closed-again]" in out, out
    assert "TOTALS pass=2 fail=0 warn=1" in out, out
    assert world.ups()[1] == _STAND_ENV, world.ups()
    assert world.held() == world.stand_app
    assert not [c for c in world.recorded() if c["path"] == "/api/v1/admin/users"], "nobody was created"


@pytest.mark.parametrize(
    ("world", "reason"),
    [
        (("right", {"resolves": ["orch-0"]}), "forge-service cannot resolve host.docker.internal"),
        (("right", {"containers": {"forge-service": "forge-0"}}), "no orchestrator container"),
        (("right", {"label_hash": "drifted"}), "differs from its compose configuration"),
        (("right", {"tagged": "sha256:" + "b" * 64}), "its tag names"),
        (("right", {"env": {VARS[1]: None}}), f"runs without {VARS[1]}"),
        ("snapshot-unreadable", "the stand's GitHub App could not be read inside forge-service"),
    ],
    indirect=["world"],
)
def test_a_stand_the_leg_must_not_touch_is_a_declared_skip(world: GitHubAppWorld, reason: str) -> None:
    out = world.run()
    assert "WARN  github-app NOT checked:" in out and reason in out, out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
    assert world.ups() == [], "a skip must be decided before forge-service is recreated"
    assert world.recorded() == [], "a skip must be decided before anything is written"
    assert world.held() == world.stand_app


@pytest.mark.parametrize("world", ["right"], indirect=True)
def test_switched_off_the_leg_says_so_and_touches_nothing(world: GitHubAppWorld) -> None:
    out = world.run(SMOKE_GITHUB_APP_LEG="0")
    assert "SKIP  GitHub App leg (SMOKE_GITHUB_APP_LEG=0)" in out, out
    assert world.ups() == [] and world.recorded() == []


@pytest.mark.parametrize("world", ["right"], indirect=True)
def test_the_fork_road_switched_off_says_so_once(world: GitHubAppWorld) -> None:
    out = world.run(SMOKE_FORK_MR_LEG="0")
    assert out.count("SKIP  fork-mr on GitHub (SMOKE_FORK_MR_LEG=0)") == 1, out
    assert "fork-mr[" not in out, out
    assert "TOTALS pass=17 fail=0 warn=0" in out, out


@pytest.mark.parametrize("world", ["key-not-saved"], indirect=True)
def test_a_fork_road_that_cannot_start_says_so_per_marker(world: GitHubAppWorld) -> None:
    """The App never reached forge-service: each fork-mr marker is NOT verified, with the cause."""
    out = world.run(SMOKE_FORK_MR_LEG="1")
    road = (INTERNAL / "github-fork-lib.sh").read_text(encoding="utf-8")
    markers = re.findall(r"^_GF_MARKERS=\(([^)]*)\)", road, re.MULTILINE | re.DOTALL)
    assert markers, "github-fork-lib.sh names no _GF_MARKERS"
    for marker in markers[0].split():
        assert f"WARN  fork-mr[{marker}] NOT verified on GitHub — the App did not reach forge-service" in out, out
    assert "PASS  fork-mr[" not in out and "FAIL  fork-mr[" not in out, out


def test_the_sentences_the_leg_matches_are_the_product_s() -> None:
    """Derived from the producers: reworded, the live leg would misjudge a healthy product."""
    leg = LEG.read_text(encoding="utf-8")
    fake = (INTERNAL / "fake-github" / "fake_github.py").read_text(encoding="utf-8")
    git_http = (INTERNAL / "fake-forge" / "git_http.py").read_text(encoding="utf-8")
    lib = (INTERNAL / "stand-recreate-lib.sh").read_text(encoding="utf-8")
    assert 'log(f"listening on {args.host}:{server.server_port}")' in fake
    assert 'log(f"git upload-pack {path_info}' in git_http, "the leg counts the git requests by this line"
    assert 'grep -c "git .*$repo"' in leg
    app = (INTERNAL / "fake-github" / "github_app.py").read_text(encoding="utf-8")
    push_lib = (INTERNAL / "github-push-lib.sh").read_text(encoding="utf-8")
    assert 'log(f"push to {self.repo} with {pusher}")' in app and 'f"a token narrowed to {' in app
    assert '"push to $repo with a token narrowed to $repo"' in push_lib, "the narrowed marker reads that line"
    assert 'log(f"{self.command} {self.path} → {format % args}")' in fake, "the PR is counted off the access line"
    assert '"POST /repos/$repo/pulls → .* 201"' in push_lib
    from ai_council_shared.git_http import INSTEADOF_REMEDY_HINT  # noqa: PLC0415 — the remedy ssh-explained reads

    assert "--unset-all" in INSTEADOF_REMEDY_HINT and '*"--unset-all"*' in push_lib
    assert "Host key verification failed" in (INTERNAL / "fake-agent" / "fake_agent.py").read_text(encoding="utf-8")
    assert '"POST /repos/$repo/issues/$pr_number/comments → .* 201"' in push_lib, "the comments are counted off it"
    from review_service.publication import AlreadyPublished  # noqa: PLC0415 — the producer of the 409 sentence

    assert "(note 4000001)" in str(AlreadyPublished({"f": "4000001"})), "not-twice looks for the note it names"
    assert '*"(note $note)"*' in push_lib
    assert '_GA_SERVING="gRPC server started"' in leg
    from ai_council_shared import grpc_server  # noqa: PLC0415 — the producer of the serving line

    assert "gRPC server started" in Path(grpc_server.__file__).read_text(encoding="utf-8")
    assert "was NOT put back" in lib
    from state_service.system_config_rpcs import SUPPORTED_SYSTEM_CONFIG_KEYS  # noqa: PLC0415

    assert set(KEYS) <= set(SUPPORTED_SYSTEM_CONFIG_KEYS), "the leg writes keys state-service accepts"
    assert all(f'"{key}"' in leg or key in leg for key in KEYS)
    from forge_service.servicer import _get_named_repo  # noqa: PLC0415 — the producer of the 404 sentence

    assert '_GA_NOT_FOUND_WORDS="shows no repository"' in leg
    assert "shows no repository" in inspect.getsource(_get_named_repo)
