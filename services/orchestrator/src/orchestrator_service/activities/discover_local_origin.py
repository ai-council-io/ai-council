"""Local-provider origin discovery activity (ADR-033).

For ``provider=local`` workspace tasks, Council does not have a real git URL
to clone from — ``Project.canonical_url`` is the synthetic ``local://<uuid>``
sentinel.  This activity inspects the user's on-disk working tree
(host-mounted at ``<projects_dir>/<name>``) and answers two questions for the
``TaskLifecycleWorkflow`` fork:

  1. Does the local repo have a usable ``origin`` remote?  (If yes, the
     agent could clone via the existing forge-cred mint path.)
  2. Does that origin URL match a registered ``forge_installation`` so the
     existing ``get_forge_push_credential`` mint can authenticate?  (Required
     for private origins; public origins also fall through this branch but
     mint will return empty creds, which works for public clones.)

If either answer is "no", the workflow falls back to the bundle-stream path
(``build_local_bundle`` + ``dispatch_streaming_to_agent``) — handled at the
workflow level.

Errors-as-data: this activity never raises on a "not found" / "no origin" /
"no match" outcome.  Those are normal flow.  It only raises on hard failures
(``projects_dir`` mount missing, path traversal attempts).
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from pathlib import Path

import grpclib
from ai_council_proto.ai_council.forge.v1 import (
    ForgeServiceStub,
    ListReposRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    ListForgeInstallationsRequest,
    StateServiceStub,
)
from ai_council_shared.forge_providers import FORGE_PROVIDERS, AuthMethod
from ai_council_shared.git_branches.runner import GIT_TIMEOUT_SECONDS, SAFE_DIRECTORY_FLAGS
from ai_council_shared.git_remote import remote_identity
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: The forges a person connects by installing the deployment's App: their repositories are
#: cached on the installation row, so the origin is matched there without asking the forge.
_INSTALLATION_FORGES = tuple(sorted(
    key for key, spec in FORGE_PROVIDERS.items()
    if AuthMethod.APP_INSTALLATION in spec.auth_methods
))
#: The forges a person connects with a credential of their own: no cached list, the forge is
#: asked live (``ListRepos``) under that person's token.
_USER_SCOPED_FORGES = tuple(sorted(
    key for key, spec in FORGE_PROVIDERS.items()
    if AuthMethod.APP_INSTALLATION not in spec.auth_methods
))


@dataclass
class LocalDiscoveryResult:
    """Outcome of one origin discovery round-trip.

    All fields are empty strings when the corresponding facet is absent —
    no nullable wrappers — so the workflow's downstream branching reads as
    plain truthiness checks.

    * ``origin_url`` is non-empty iff the local repo had an ``origin``
      remote configured.  May still be unmatched against any forge.
    * ``matched_provider`` / ``matched_repo_id`` / ``matched_installation_id``
      / ``matched_canonical_url`` are non-empty iff ``origin_url`` matched a
      registered forge installation owned by ``user_id``.  All four fields
      move together.
    * ``matched_canonical_url`` is the forge's **HTTPS** clone URL for the
      matched repo (reconstructed as ``https://<host>/<path>.git``).  Path A
      clones + persists THIS rather than the raw ``origin_url`` — the origin
      is frequently a scp-like SSH remote (``git@host:path``) that the agent
      refuses to clone, and the persisted identity must match the forge's
      canonical HTTPS URL anyway.
    * ``head_sha`` echoes ``git rev-parse <branch>`` from the local tree so
      the workflow can record the snapshot the bundle (or upcoming clone)
      will land on, even if that information is later overwritten by the
      agent's fresh ``git rev-parse HEAD`` after extract.
    """

    origin_url: str = ""
    matched_provider: str = ""
    matched_repo_id: str = ""
    matched_installation_id: str = ""
    matched_canonical_url: str = ""
    head_sha: str = ""


@activity.defn
async def discover_local_origin(
    repository_url: str,
    user_id: str,
    branch: str,
) -> LocalDiscoveryResult:
    """Inspect the host-mounted working tree and try to match its origin.

    ``repository_url`` is the host filesystem path to the project's working
    tree (typically ``<projects_dir>/<name>``).  Same input shape that
    ``dispatch_local_bundle`` consumes — keeping a single source of truth
    for which directory the workflow is operating on avoids the previous
    two-source split (``project_name`` here vs. ``repository_url`` there).
    The activity validates that the resolved path stays under
    ``settings.projects_dir`` so a crafted project row cannot escape the
    read-only mount.
    ``user_id`` keys the ``forge_installation`` lookup — installations
    are per-user, so a discovered origin only counts as "matched" when it
    lives under one of *this* user's installations.
    ``branch`` is the task's target branch; used for the ``git rev-parse``
    sanity check.
    """
    if not repository_url:
        raise ValueError("repository_url is required")
    if not branch:
        raise ValueError("branch is required")

    repo_path = Path(repository_url).resolve()
    try:
        repo_path.relative_to(settings.projects_dir.resolve())
    except ValueError as exc:  # outside-mount attempt; fail loud.
        raise ValueError(
            f"repository_url {repository_url!r} resolves outside "
            f"projects_dir {settings.projects_dir}",
        ) from exc
    if not (repo_path / ".git").exists():
        # Brand-new "git init" projects also flow through here — empty
        # ``origin_url`` triggers the bundle path at the workflow level.
        # An entirely missing path is still surfaced (different from "no
        # .git") so an operator typo does not silently fall through.
        if not repo_path.exists():
            raise ValueError(
                f"project directory does not exist: {repo_path} — "
                f"check projects_dir mount and Project.repository_url",
            )
        logger.info(
            "discover_local_origin: %s has no .git directory — "
            "workflow will use bundle path",
            repo_path,
        )
        return LocalDiscoveryResult()

    origin_url = await _git_remote_url(repo_path)
    head_sha = await _git_rev_parse(repo_path, branch)

    if not origin_url:
        logger.info(
            "discover_local_origin: %s has no origin remote — "
            "workflow will use bundle path",
            repo_path,
        )
        return LocalDiscoveryResult(head_sha=head_sha)

    # Origin found — try to match it against this user's forge installations.
    # An unmatched URL is normal for self-hosted origins the user has not
    # registered, OR for public OSS mirrors; both fall through to bundle.
    match = await _match_origin_to_installation(user_id, origin_url)
    if match is None:
        # forge_installation rows exist only for the GitHub App flow; GitLab
        # connections live in ``user_oauth_token`` with no installation row, so
        # the lookup above never matches a GitLab origin.  Fall back to a live
        # repo lookup via forge-service (token-backed) so GitLab local projects
        # auto-promote too.
        match = await _match_origin_via_forge_repos(user_id, origin_url)
    if match is None:
        logger.info(
            "discover_local_origin: origin %s did not match any forge "
            "installation or live repo list for user=%s — bundle path",
            origin_url, user_id,
        )
        return LocalDiscoveryResult(origin_url=origin_url, head_sha=head_sha)

    provider, installation_id, repo_id, canonical_https = match
    logger.info(
        "discover_local_origin: origin %s matched installation=%s "
        "(provider=%s repo_id=%s canonical=%s)",
        origin_url, installation_id, provider, repo_id, canonical_https,
    )
    return LocalDiscoveryResult(
        origin_url=origin_url,
        matched_provider=provider,
        matched_repo_id=repo_id,
        matched_installation_id=installation_id,
        matched_canonical_url=canonical_https,
        head_sha=head_sha,
    )




async def _git_remote_url(repo: Path) -> str:
    """Return ``git remote get-url origin`` or empty string on any failure."""
    proc = await asyncio.create_subprocess_exec(
        "git", *SAFE_DIRECTORY_FLAGS,
        "-C", str(repo), "remote", "get-url", "origin",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with reaped(proc):
        try:
            stdout_bytes, _ = await asyncio.wait_for(
                proc.communicate(), timeout=bounded_timeout(GIT_TIMEOUT_SECONDS),
            )
        except TimeoutError:
            logger.warning("git remote get-url origin timed out in %s", repo)
            return ""
    if proc.returncode != 0:
        return ""
    return stdout_bytes.decode("utf-8", errors="replace").strip()


async def _git_rev_parse(repo: Path, ref: str) -> str:
    """Return ``git rev-parse <ref>`` or empty string when the ref is unknown."""
    proc = await asyncio.create_subprocess_exec(
        "git", *SAFE_DIRECTORY_FLAGS,
        "-C", str(repo), "rev-parse", ref,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with reaped(proc):
        try:
            stdout_bytes, _ = await asyncio.wait_for(
                proc.communicate(), timeout=bounded_timeout(GIT_TIMEOUT_SECONDS),
            )
        except TimeoutError:
            logger.warning("git rev-parse %s timed out in %s", ref, repo)
            return ""
    if proc.returncode != 0:
        return ""
    return stdout_bytes.decode("utf-8", errors="replace").strip()


async def _match_origin_to_installation(
    user_id: str, origin_url: str,
) -> tuple[str, str, str, str] | None:
    """Find a ``forge_installation`` whose repo list contains ``origin_url``.

    Returns ``(provider, installation_id, repo_id, canonical_https_url)`` on
    first match, or ``None`` when nothing this user owns covers the URL. The
    canonical URL is reconstructed as ``https://<host>/<path>.git`` from the
    matched host+path so it is a clonable HTTPS URL regardless of whether the
    local origin was SSH or HTTPS.

    Lookup strategy:

    * Iterate the forges connected through App installations
      (:data:`_INSTALLATION_FORGES`; ``installation_id`` is provider-unique).
    * Parse each installation's ``repos_json`` (free-form JSON list maintained
      by forge-service) and check for an entry whose URL matches the host +
      path of ``origin_url`` after light canonicalisation (case-insensitive
      host, ``.git`` suffix stripped, query/fragment dropped).
    * The first match wins; we do not try to disambiguate across multiple
      installations of the same provider.

    Returning ``None`` is **not** an error — most local projects in
    practice are unmatched and rightly fall back to the bundle path.
    """
    if not user_id or not origin_url:
        return None

    target_host, target_path = remote_identity(origin_url)
    if not target_host or not target_path:
        return None

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        for provider in _INSTALLATION_FORGES:
            try:
                resp = await stub.list_forge_installations(
                    ListForgeInstallationsRequest(
                        user_id=user_id, provider=provider,
                    ),
                )
            except grpclib.GRPCError:
                # state-service hiccup — same effect as no installations
                # for this provider; the workflow falls back to bundle.
                continue
            for installation in resp.installations:
                repo_id = _find_repo_id_in_installation(
                    installation.repos_json, target_host, target_path,
                )
                if repo_id:
                    canonical_https = f"https://{target_host}/{target_path}.git"
                    return (
                        installation.provider,
                        installation.installation_id,
                        repo_id,
                        canonical_https,
                    )
    finally:
        await close_channel_safely(channel)
    return None


async def _match_origin_via_forge_repos(
    user_id: str, origin_url: str,
) -> tuple[str, str, str, str] | None:
    """Match ``origin_url`` against the user's repos served live by forge-service.

    Fallback for forges with no cached ``forge_installation`` row — the forges a user
    connects with their own credential (:data:`_USER_SCOPED_FORGES`), whose connection
    lives only in ``user_oauth_token``.  forge-service ``ListRepos`` lists the user's
    repos live from that token; we canonicalise each repo's URL and match host+path,
    mirroring the installation matcher.

    Returns ``(provider, installation_id, repo_id, canonical_url)`` on first
    match — ``installation_id`` is empty for a user-scoped forge — or ``None`` when
    nothing matches.  Installation forges are intentionally NOT queried here: they are
    already covered by the installation cache, and a live per-task repo list for every
    user would be wasteful.
    """
    if not user_id or not origin_url:
        return None
    target_host, target_path = remote_identity(origin_url)
    if not target_host or not target_path:
        return None

    stub, channel = create_stub(ForgeServiceStub, settings.forge_service_host)
    try:
        for provider in _USER_SCOPED_FORGES:
            try:
                resp = await stub.list_repos(
                    ListReposRequest(user_id=user_id, provider=provider),
                )
            except grpclib.GRPCError:
                # No token on this forge / forge-service hiccup — same effect as no
                # match there; the next forge is asked, then the bundle path.
                continue
            for repo in resp.repos:
                host, path = remote_identity(repo.canonical_url)
                if host == target_host and path == target_path:
                    # Use the forge's own canonical_url so the persisted identity
                    # matches what a forge-registered project would carry.
                    return (provider, "", repo.provider_repo_id, repo.canonical_url)
    finally:
        await close_channel_safely(channel)
    return None


def _find_repo_id_in_installation(
    repos_json: str, target_host: str, target_path: str,
) -> str:
    """Scan one installation's ``repos_json`` for a matching repo entry.

    The list shape varies by provider; we accept any of the following keys
    for the URL field (``url``, ``html_url``, ``clone_url``, ``http_url``)
    and canonicalise each candidate the same way as the target.
    Returns the repo's ``id`` (provider-specific identifier — numeric on
    GitLab/GitHub, but kept as string here) or empty string on no match.
    """
    try:
        repos = json.loads(repos_json)
    except (TypeError, ValueError, json.JSONDecodeError):
        return ""
    if not isinstance(repos, list):
        return ""
    for entry in repos:
        if not isinstance(entry, dict):
            continue
        for key in ("url", "html_url", "clone_url", "http_url"):
            url = entry.get(key)
            if not isinstance(url, str):
                continue
            host, path = remote_identity(url)
            if host == target_host and path == target_path:
                repo_id = entry.get("id")
                if repo_id is None:
                    return ""
                return str(repo_id)
    return ""
