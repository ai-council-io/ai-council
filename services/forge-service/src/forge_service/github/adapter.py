"""GitHubAdapter — ForgeAdapter implementation over GitHub REST v3 (T1.4).

Scope delivered incrementally:

* T1.4.a — transport foundation + :meth:`list_repos`
* T1.4.b — :meth:`get_branches`, :meth:`poll_since`
* T1.4.c — :meth:`create_mr`, :meth:`get_mr_state`, :meth:`list_mr_notes`
* T1.4.d — :meth:`get_push_credential`
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, ClassVar
from urllib.parse import quote

import httpx
from ai_council_shared.merge_request_lines import head_ref_of

from forge_service.adapter import (
    Branch,
    Commit,
    DiffRefs,
    ForgeBranchProtection,
    LinePosition,
    MergeRequest,
    MergeRequestNote,
    MergeRequestState,
    Participant,
    PushCredential,
    Repo,
)
from forge_service.errors import ForgePositionRefusedError, forge_error_text
from forge_service.github.auth import InstallationTokenProvider
from forge_service.github.client import github_paginate


def _participant(user: object) -> Participant | None:
    """A GitHub user as the pull-request listing carries one: a login, and no display name.

    The listing's user object has no ``name`` (measured 2026-09-30 on 100 keycloak pull
    requests), so ``name`` stays empty rather than being filled with a guess; fetching it is
    one ``/users/<login>`` call per person.
    """
    if not isinstance(user, dict):
        return None
    login = str(user.get("login") or "")
    return Participant(username=login) if login else None


def _requested_reviewers(
    payload: dict[str, Any], base: dict[str, Any],
) -> tuple[Participant, ...] | None:
    """Whose review is still REQUESTED — people, then teams — or ``None`` when not said.

    What it does NOT answer: who reviews this pull request. GitHub drops a person from
    ``requested_reviewers`` the moment they submit a review; in 10 of 10 pull requests sampled
    on keycloak on 2026-09-30, ``GET /pulls/<n>/reviews`` named reviewers this listing did not.
    The rest costs one call per pull request, which a listing read on every page open must not
    make — so the answer is carried for exactly what it is, and the screen says so.

    A team is named as GitHub mentions it, ``org/slug``: a login cannot contain ``/``, so a
    team is never read as somebody's login. The org is the base repository's owner (teams
    belong to it); a payload that names no owner leaves the slug alone. Dropping teams instead
    would read a team-only request as "no review requested". The team shape is GitHub's
    documented Team object — keycloak requested no team on the day it was measured.

    ``None`` when the payload carries neither key: it said nothing about reviewers, and ``()``
    would claim it said "nobody".
    """
    people = payload.get("requested_reviewers")
    teams = payload.get("requested_teams")
    if not isinstance(people, list) and not isinstance(teams, list):
        return None
    base_repo = base.get("repo") or {}
    org = str((base_repo.get("owner") or {}).get("login") or "")
    if not org:
        org = str(base_repo.get("full_name") or "").partition("/")[0]
    named = [p for p in (_participant(user) for user in people or ()) if p is not None]
    for team in teams or ():
        slug = str(team.get("slug") or "") if isinstance(team, dict) else ""
        if slug:
            named.append(Participant(
                username=f"{org}/{slug}" if org else slug,
                name=str(team.get("name") or ""),
            ))
    return tuple(named)


#: GitHub caps ``per_page`` at 100. A short page also means the listing is
#: exhausted, which is how the pagination loop knows to stop.
_PR_PAGE_SIZE = 100


class GitHubAdapter:
    """GitHub REST-v3-backed :class:`~forge_service.adapter.ForgeAdapter`.

    One instance per GitHub App installation (not per-user — installations
    are the GitHub App scope unit).  The injected ``httpx.AsyncClient``
    must already be configured with :class:`GitHubAppAuth` so every
    request carries the right ``Authorization``, ``Accept``, and
    ``X-GitHub-Api-Version`` headers.  Configure via
    :func:`forge_service.github.client.build_github_client`.
    """

    provider: ClassVar[str] = "github"

    def __init__(
        self,
        client: httpx.AsyncClient,
        token_provider: InstallationTokenProvider | None = None,
    ) -> None:
        """Bind an httpx client and (optionally) its installation-token provider.

        ``token_provider`` is only required for :meth:`get_push_credential`
        (which needs direct access to the mint path, T1.4.d).  Every other
        method rides the client's injected auth flow.
        """
        self._client = client
        self._token_provider = token_provider

    async def list_repos(self) -> list[Repo]:
        """Paginate ``GET /installation/repositories`` for this installation.

        The endpoint wraps its array in
        ``{total_count, repository_selection, repositories: [...]}``,
        so we pass ``items_key="repositories"`` to extract the rows
        and still follow the standard ``Link: rel="next"`` pages.
        """
        repos: list[Repo] = []
        async for payload in github_paginate(
            self._client,
            "/installation/repositories",
            items_key="repositories",
        ):
            repos.append(self._parse_repo(payload))
        return repos

    async def get_repo(self, repo_path: str) -> Repo:
        """``GET /repos/{owner}/{repo}`` — one repository, installed or not (ADR-172).

        An installation token reads any PUBLIC repository, which is how a repository
        nobody can install our App on (keycloak/keycloak) becomes a project. The
        slash is the structural separator, left unencoded as in every other path here.
        """
        response = await self._client.get(f"/repos/{repo_path}")
        response.raise_for_status()
        return self._parse_repo(response.json())

    async def get_branches(self, provider_repo_id: str) -> list[Branch]:
        """GitHub ``GET /repos/{owner}/{repo}/branches`` — Link-paginated.

        ``provider_repo_id`` is the ``owner/repo`` slug (populated by
        :meth:`list_repos`).  The slash between owner and repo is a
        structural path separator and stays unencoded.
        """
        branches: list[Branch] = []
        path = f"/repos/{provider_repo_id}/branches"
        async for payload in github_paginate(self._client, path):
            branches.append(self._parse_branch(payload))
        return branches

    async def poll_since(
        self,
        provider_repo_id: str,
        branch: str,
        since_sha: str | None,
    ) -> list[Commit]:
        """Return commits on ``branch`` newer than ``since_sha``.

        First observation (``since_sha is None``) returns just the
        current tip commit — identical semantics to the GitLab
        adapter.  The branch endpoint nests the tip commit under
        ``payload["commit"]`` which is shaped like any other commit
        object, so the shared :meth:`_parse_commit` handles it.

        Delta observation uses the compare endpoint with a triple-dot
        spec (``BASE...HEAD``) — commits reachable from HEAD but not
        BASE.  If the branch was force-pushed past ``since_sha``
        GitHub returns ``{"commits": []}`` (the base becomes
        unreachable); polling stays idempotent.

        Branch name and SHA are URL-encoded *individually* so slash-
        bearing branches (``release/2026.04``) don't leak path
        separators, while the literal ``...`` separator between them
        is preserved.
        """
        if since_sha is None:
            path = (
                f"/repos/{provider_repo_id}/branches/"
                f"{quote(branch, safe='')}"
            )
            response = await self._client.get(path)
            response.raise_for_status()
            payload = response.json()
            return [self._parse_commit(payload["commit"])]

        base_enc = quote(since_sha, safe="")
        head_enc = quote(branch, safe="")
        path = f"/repos/{provider_repo_id}/compare/{base_enc}...{head_enc}"
        response = await self._client.get(path)
        response.raise_for_status()
        payload = response.json()
        return [self._parse_commit(c) for c in payload.get("commits") or []]

    async def create_mr(
        self,
        provider_repo_id: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
    ) -> MergeRequest:
        """Open a pull request via ``POST /repos/{owner}/{repo}/pulls``.

        Translates the Protocol's ``source_branch``/``target_branch``
        vocabulary into GitHub's ``head``/``base`` body fields at the
        adapter boundary.  ``description`` becomes ``body``.
        """
        path = f"/repos/{provider_repo_id}/pulls"
        response = await self._client.post(
            path,
            json={
                "title": title,
                "body": description,
                "head": source_branch,
                "base": target_branch,
            },
        )
        response.raise_for_status()
        return self._parse_pr(response.json())

    async def get_mr_state(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
    ) -> MergeRequest:
        """Fetch a single PR by its human-facing number.

        ``provider_mr_id`` stores GitHub's ``number`` (the integer
        visible in ``github.com/{owner}/{repo}/pull/N``), produced by
        :meth:`create_mr` and :meth:`_parse_pr`.
        """
        path = (
            f"/repos/{provider_repo_id}/pulls/"
            f"{quote(provider_mr_id, safe='')}"
        )
        response = await self._client.get(path)
        response.raise_for_status()
        return self._parse_pr(response.json())

    async def list_open_mrs(
        self,
        provider_repo_id: str,
        limit: int = 100,
    ) -> list[MergeRequest]:
        """Open PRs of a repo, most recently updated first.

        Simpler than :meth:`list_merged_mrs`, and the asymmetry is the point.
        That method filters client-side because ``state=closed`` also returns
        PRs closed WITHOUT merging, which produced no commit. ``state=open`` has
        no such contamination, so a client-side re-check here would be dead code
        wearing the appearance of diligence.

        No ``since``: an open PR that has not been touched is still open and
        still under review, so a watermark would hide exactly the stale pull
        requests a watcher most wants to see.
        """
        path = f"/repos/{provider_repo_id}/pulls"
        collected: list[MergeRequest] = []
        page = 1
        while len(collected) < limit:
            response = await self._client.get(
                path,
                params={
                    "state": "open",
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": _PR_PAGE_SIZE,
                    "page": page,
                },
            )
            response.raise_for_status()
            batch = response.json()
            if not batch:
                break
            collected.extend(self._parse_pr(item) for item in batch)
            if len(batch) < _PR_PAGE_SIZE:
                break
            page += 1
        return collected[:limit]

    async def list_merged_mrs(
        self,
        provider_repo_id: str,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[MergeRequest]:
        """Merged PRs of a repo, newest first — see the Protocol for the why.

        GitHub has no "merged" list filter: the closest is ``state=closed``,
        which also returns PRs closed WITHOUT merging. Those produced no commit
        and must be dropped, so the merged-ness test is client-side on
        ``merged_at``.

        ``since`` is likewise client-side: the pulls endpoint has no ``since``
        parameter (unlike issues). Sorting by ``updated`` descending lets the
        walk stop at the first PR at-or-before the watermark instead of
        paginating the repository's whole history.
        """
        path = f"/repos/{provider_repo_id}/pulls"
        collected: list[MergeRequest] = []
        page = 1
        while len(collected) < limit:
            response = await self._client.get(
                path,
                params={
                    "state": "closed",
                    "sort": "updated",
                    "direction": "desc",
                    "per_page": _PR_PAGE_SIZE,
                    "page": page,
                },
            )
            response.raise_for_status()
            batch = response.json()
            if not batch:
                break
            stop = False
            for item in batch:
                updated = datetime.fromisoformat(str(item["updated_at"]))
                if since is not None and updated <= since:
                    stop = True
                    break
                if not item.get("merged_at"):
                    continue
                collected.append(self._parse_pr(item))
                if len(collected) >= limit:
                    break
            if stop or len(batch) < _PR_PAGE_SIZE:
                break
            page += 1
        return collected[:limit]

    async def create_mr_note(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        body: str,
    ) -> MergeRequestNote:
        """Post a GENERAL comment on a PR — the mirror of :meth:`list_mr_notes`.

        `/issues/{n}/comments`, not `/pulls/{n}/comments`: every pull request IS
        an issue on GitHub, conversation comments live on the issue, and the
        pulls collection holds INLINE review comments, which need a position
        this method does not carry. Posting there would be rejected or would
        land where the existing reader does not look.

        Parsed by the same `_parse_comment` the reader uses — see the GitLab
        twin for why the parse is shared rather than repeated.

        NOT idempotent: `POST` creates, and GitHub offers no idempotency key on
        a comment. Dedup belongs to the caller, on the review unit's identity.
        """
        if not body.strip():
            msg = "cannot publish an empty note body"
            raise ValueError(msg)
        path = f"/repos/{provider_repo_id}/issues/{provider_mr_id}/comments"
        response = await self._client.post(path, json={"body": body})
        response.raise_for_status()
        return self._parse_comment(response.json())

    async def create_mr_line_comment(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        body: str,
        position: LinePosition,
    ) -> MergeRequestNote:
        """Post a review comment on one ADDED line of the PR's diff (ADR-162).

        `POST /pulls/:n/comments` with the head commit as `commit_id`, the path, the
        new-side `line` and `side: RIGHT`. GitHub has no three-commit triplet: the
        head names the diff. A 422 is the position refused
        (`ForgePositionRefusedError`, in GitHub's words); anything else keeps the
        ordinary mapping. Parsed by `_parse_comment`, as the reader parses one.
        """
        if not body.strip():
            msg = "cannot publish an empty comment body"
            raise ValueError(msg)
        if not position.head_sha.strip():
            msg = "GitHub places a line comment on the pull request's head commit; missing: head_sha"
            raise ValueError(msg)
        path = f"/repos/{provider_repo_id}/pulls/{quote(provider_mr_id, safe='')}/comments"
        response = await self._client.post(path, json={
            "body": body,
            "commit_id": position.head_sha,
            "path": position.path,
            "line": position.new_line,
            "side": "RIGHT",
        })
        if response.status_code == 422:  # noqa: PLR2004 - GitHub's word for "cannot place it"
            raise ForgePositionRefusedError(forge_error_text(response))
        response.raise_for_status()
        return self._parse_comment(response.json())

    async def list_mr_notes(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        since: datetime | None = None,
    ) -> list[MergeRequestNote]:
        """List human comments on a PR, filtered server-side by ``since``.

        GitHub stores PR conversation comments at the **issues** endpoint
        (``/issues/{number}/comments``) because pull requests are issues
        in GitHub's data model.  The endpoint natively supports
        ``?since=<ISO8601>``, which reduces payload dramatically on
        long-lived PRs — we pass it through rather than paginating
        everything and filtering client-side like the GitLab adapter.

        ``since`` on the server is ``updated_at >= since`` (inclusive,
        keyed on *updated* not *created*), while the Protocol contract
        is "strictly after the given instant" against *created_at*.
        A lightweight client-side filter (``note.created_at <= since``
        → skip) bridges the gap: drops exact-cutoff comments and drops
        any that slip through because they were edited but not newly
        created.  The result is the chronological ``created_at`` order
        the GitHub endpoint already returns for ``sort=created&direction=asc``.

        GitHub PR comments are human conversation only; structural
        events (merge, label, assign) live on a separate ``/events``
        endpoint that this adapter doesn't touch, so ``is_system`` is
        always ``False``.
        """
        path = (
            f"/repos/{provider_repo_id}/issues/"
            f"{quote(provider_mr_id, safe='')}/comments"
        )
        params: dict[str, Any] = {
            "sort": "created",
            "direction": "asc",
        }
        if since is not None:
            params["since"] = (
                since.astimezone(UTC)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )

        notes: list[MergeRequestNote] = []
        # Two collections, one feed (ADR-162): the conversation lives on the issue,
        # comments on a LINE live on the pull request. A journal reading only the
        # first could not see a finding placed on a line, and would publish it again.
        line_comments = (
            f"/repos/{provider_repo_id}/pulls/"
            f"{quote(provider_mr_id, safe='')}/comments"
        )
        for collection in (path, line_comments):
            async for payload in github_paginate(self._client, collection, params=params):
                note = self._parse_comment(payload)
                if since is not None and note.created_at <= since:
                    continue
                notes.append(note)
        # Chronological across both, which is the order the contract promises.
        notes.sort(key=lambda note: note.created_at)
        return notes

    async def get_push_credential(
        self,
        provider_repo_id: str,
    ) -> PushCredential:
        """Mint a short-lived ``git push`` credential for one GitHub repo.

        GitHub installation access tokens are **installation-scoped** by
        default (granting whichever repos the installation was given at
        setup time).  For push, we pass ``provider_repo_id`` through to
        :meth:`InstallationTokenProvider.mint_push_token` so the provider
        can narrow the minted token to that single repo via the
        ``repositories`` body field on
        ``POST /app/installations/{id}/access_tokens`` — ADR-024 §4
        principle of least privilege.

        The exchange lives in the provider (T1.5) — the adapter only
        knows the git-push username vocabulary (``x-access-token`` for
        GitHub, per ADR-024 §4).  A missing ``token_provider`` raises
        ``RuntimeError`` loud rather than silently returning a stale
        cache.
        """
        if self._token_provider is None:
            raise RuntimeError(
                "GitHubAdapter requires an InstallationTokenProvider for "
                "get_push_credential; pass token_provider=... to the constructor",
            )
        mint = await self._token_provider.mint_push_token(repo=provider_repo_id)
        return PushCredential(
            username="x-access-token",
            token=mint.token,
            expires_at=mint.expires_at,
        )

    async def get_branch_protection(
        self,
        provider_repo_id: str,
        branch: str,
    ) -> ForgeBranchProtection:
        """GitHub ``GET /repos/{owner}/{repo}/branches/{branch}/protection``.

        GitHub returns 404 when the branch has no protection — surfaced
        as ``ForgeBranchProtection(protected=False)``.  403 (no admin
        scope on the installation) propagates as
        :class:`httpx.HTTPStatusError` so the operator sees a clear
        misconfiguration rather than a "no protection" false negative.

        Mapping:

        * ``required_pull_request_reviews.required_approving_review_count``
          → ``required_approvals`` (zero when missing).
        * ``required_status_checks.contexts`` → ``required_status_checks``.
        * ``allow_force_pushes.enabled`` → ``allows_force_push``.
        * ``restrictions.users[].login`` + ``restrictions.teams[].slug``
          → ``allowed_pushers`` with provider-side prefixes
          (``user:<login>`` / ``team:<slug>``).  When ``restrictions`` is
          absent (no per-user/team restriction on push), the list is
          empty — meaning "anyone with write access can push".
        * GitHub does not surface a ``force_push_allowed_users`` list at
          the protection-rules layer; force-push restrictions are
          all-or-nothing (``allow_force_pushes.enabled``).  Field stays
          ``()``.

        The ``branch`` segment is URL-encoded so slash-bearing branches
        (``release/2026.04``) survive intact.
        """
        path = (
            f"/repos/{provider_repo_id}/branches/"
            f"{quote(branch, safe='')}/protection"
        )
        response = await self._client.get(path)
        if response.status_code == 404:
            return ForgeBranchProtection(protected=False)
        response.raise_for_status()
        return self._parse_protection(response.json())

    @staticmethod
    def _parse_branch(payload: dict[str, Any]) -> Branch:
        """Map a GitHub branch JSON blob to :class:`Branch`.

        GitHub's branch payload nests ``commit.sha`` (the tip SHA) and
        exposes ``protected: bool`` at the top level.  ``protection``
        (the detailed protection rules object) is ignored — we only
        care that branch protection exists.
        """
        return Branch(
            name=str(payload["name"]),
            head_sha=str(payload["commit"]["sha"]),
            protected=bool(payload.get("protected", False)),
        )

    @staticmethod
    def _parse_protection(payload: dict[str, Any]) -> ForgeBranchProtection:
        """Map a GitHub branch-protection JSON blob to :class:`ForgeBranchProtection`.

        See :meth:`get_branch_protection` for the full mapping rationale.
        Defensive against missing nested objects (some fields are
        omitted by GitHub when not configured rather than emitting an
        empty inner object).
        """
        reviews = payload.get("required_pull_request_reviews") or {}
        required_approvals = int(
            reviews.get("required_approving_review_count") or 0,
        )

        status_checks = payload.get("required_status_checks") or {}
        contexts_raw = status_checks.get("contexts") or ()
        required_status_checks = tuple(str(c) for c in contexts_raw)

        allow_force = payload.get("allow_force_pushes") or {}
        allows_force_push = bool(allow_force.get("enabled", False))

        restrictions = payload.get("restrictions") or {}
        allowed_pushers: list[str] = []
        for user in restrictions.get("users") or ():
            login = user.get("login") if isinstance(user, dict) else None
            if login:
                allowed_pushers.append(f"user:{login}")
        for team in restrictions.get("teams") or ():
            slug = team.get("slug") if isinstance(team, dict) else None
            if slug:
                allowed_pushers.append(f"team:{slug}")

        return ForgeBranchProtection(
            protected=True,
            required_approvals=required_approvals,
            allowed_pushers=tuple(allowed_pushers),
            required_status_checks=required_status_checks,
            allows_force_push=allows_force_push,
            force_push_allowed_users=(),
        )

    @staticmethod
    def _parse_commit(payload: dict[str, Any]) -> Commit:
        """Map a GitHub commit JSON blob to :class:`Commit`.

        GitHub commits carry a nested structure: top-level ``sha``
        plus a ``commit`` subdict holding ``{author, committer, message}``
        where author/committer each carry ``{name, email, date}``.
        The same shape is returned by branch-tip, compare, and single-
        commit endpoints — so one parser covers them all.

        Timestamps are ISO 8601 with trailing ``Z``; ``fromisoformat``
        parses them as aware-UTC on Python 3.11+.
        """
        sha = str(payload["sha"])
        inner = payload.get("commit") or {}
        author = inner.get("author") or {}
        committer = inner.get("committer") or {}
        return Commit(
            sha=sha,
            message=str(inner.get("message") or ""),
            author_name=str(author.get("name") or ""),
            author_email=str(author.get("email") or ""),
            authored_at=datetime.fromisoformat(str(author["date"])),
            committed_at=datetime.fromisoformat(str(committer["date"])),
        )

    @staticmethod
    def _map_pr_state(state: str, merged: bool) -> MergeRequestState:
        """Normalise GitHub's ``(state, merged)`` pair to :class:`MergeRequestState`.

        GitHub's ``state`` is only ``open`` or ``closed``; a merged PR
        is ``closed`` with ``merged=true``.  Unknown ``state`` values
        (future GitHub schema break) raise ``KeyError`` — fail loud
        rather than silently defaulting.  GitHub has no equivalent of
        GitLab's ``locked`` state, so ``LOCKED`` is never emitted.
        """
        if state == "open":
            return MergeRequestState.OPEN
        if state == "closed":
            return (
                MergeRequestState.MERGED
                if merged
                else MergeRequestState.CLOSED
            )
        raise KeyError(state)

    @staticmethod
    def _parse_pr(payload: dict[str, Any]) -> MergeRequest:
        """Map a GitHub pull-request JSON blob to :class:`MergeRequest`.

        ``provider_mr_id`` stores the ``number`` field — the integer
        visible in the web URL (``github.com/{o}/{r}/pull/N``) — as a
        string.  Head and base refs live nested under ``head.ref`` and
        ``base.ref``; those are the branch names the adapter's
        write-side vocabulary calls ``source_branch`` / ``target_branch``.
        Null ``body`` coerced to empty string (PRs with no description
        are legitimate).
        """
        number = int(payload["number"])
        state = GitHubAdapter._map_pr_state(
            str(payload["state"]),
            bool(payload.get("merged", False)),
        )
        head = payload.get("head") or {}
        base = payload.get("base") or {}
        source_repository, source_is_fork = GitHubAdapter._head_repository(head, base)
        return MergeRequest(
            provider_mr_id=str(number),
            number=number,
            title=str(payload["title"]),
            description=str(payload.get("body") or ""),
            source_branch=str(head.get("ref", "")),
            target_branch=str(base.get("ref", "")),
            state=state,
            web_url=str(payload["html_url"]),
            created_at=datetime.fromisoformat(str(payload["created_at"])),
            updated_at=datetime.fromisoformat(str(payload["updated_at"])),
            merge_commit_sha=str(payload.get("merge_commit_sha") or ""),
            # Read off the same `head` object this parser already trusts for
            # `ref`, in the same list payload — so it travels with a field the
            # merged listing has been relying on. NOT verified against a live
            # GitHub: this deployment has no installation, and that limit is
            # stated here rather than left for a reader to assume away.
            head_sha=str(head.get("sha", "")),
            # GitHub does not say HOW a PR was merged in the PR payload — a
            # squash and an ordinary merge look identical here. Left False on
            # purpose rather than guessed: the flag is informational, and the
            # re-anchoring that actually matters uses ``merge_commit_sha``,
            # which GitHub fills for every merge strategy (ADR-061 §8).
            #
            # No diff refs, and the reason is stated rather than left at the
            # default. GitHub has no three-commit triplet to fetch: a review
            # comment is anchored with ``commit_id`` + ``path`` + ``line``, so
            # this is a different model, not an unfinished implementation. A
            # bare default would read as the latter and invite somebody to
            # "complete" it by filling ``base.sha``/``head.sha`` into two of the
            # three slots — which leaves the value unusable anyway, after the
            # work. Placing an inline comment on GitHub is its own shape and
            # belongs with whatever builds it.
            diff_refs=DiffRefs(
                absent_because=(
                    "GitHub has no diff_refs: a pull-request review comment is "
                    "anchored by commit_id, path and line rather than by a "
                    "base/head/start triplet"
                ),
            ),
            source_repository=source_repository,
            source_is_fork=source_is_fork,
            head_ref=head_ref_of("github", number),
            author=_participant(payload.get("user")),
            reviewers=_requested_reviewers(payload, base),
        )

    @staticmethod
    def _head_repository(
        head: dict[str, Any], base: dict[str, Any],
    ) -> tuple[str, bool]:
        """``(where the head lives, whether that is a fork)`` from one pull-request payload.

        GitHub names both ends' repositories (``head.repo.full_name``, ``base.repo.full_name``).
        A fork's pull request names another repository in ``head.repo`` — measured 2026-09-28 on
        ``keycloak/keycloak``, 98 of the 100 most recently updated open ones. A DELETED fork
        leaves ``head.repo`` null while the pull request stays open, and it is still a fork: the
        head is not a branch here, only ``refs/pull/<n>/head`` is.

        A payload with no ``repo`` key at all says nothing, and nothing is assumed from it: the
        request is taken to come from this repository, which is how every payload was read
        before the question was asked.
        """
        if "repo" not in head:
            return "", False
        head_repo = head.get("repo") or {}
        base_repo = base.get("repo") or {}
        source = str(head_repo.get("full_name") or "")
        target = str(base_repo.get("full_name") or "")
        if not source:
            return "", True
        return source, bool(target) and source.lower() != target.lower()

    @staticmethod
    def _parse_comment(payload: dict[str, Any]) -> MergeRequestNote:
        """Map a GitHub issues-comment JSON blob to :class:`MergeRequestNote`.

        Always emits ``is_system=False``.  GitHub partitions PR activity:
        human comments at ``/issues/{n}/comments`` (this endpoint),
        structural events (merge, label, assign) at ``/issues/{n}/events``.
        The adapter only pulls comments, so nothing it sees is a system
        note by construction.
        """
        user = payload.get("user") or {}
        return MergeRequestNote(
            provider_note_id=str(payload["id"]),
            author_username=str(user.get("login", "")),
            body=str(payload.get("body") or ""),
            created_at=datetime.fromisoformat(str(payload["created_at"])),
            is_system=False,
        )

    @staticmethod
    def _parse_repo(payload: dict[str, Any]) -> Repo:
        """Map a GitHub repository JSON blob to :class:`Repo`.

        GitHub exposes ``private: bool`` directly — no ``internal``
        middle-ground like GitLab.  ``clone_url`` is the HTTPS URL
        expected by :class:`~forge_service.adapter.Repo.canonical_url`
        (it's what the VM agent will ``git clone``).  Empty repos
        legitimately carry ``"default_branch": null`` (or absent); the
        fallback to ``"main"`` matches the GitLab side.
        """
        default_branch = payload.get("default_branch")
        full_name = str(payload["full_name"])
        # ``permissions`` is the credential's own rights on this repository as GitHub
        # sees them. Absent from a payload → unknown, never "read-only".
        permissions = payload.get("permissions")
        writable = (
            bool(permissions.get("push", False)) if isinstance(permissions, dict) else None
        )
        # Use ``full_name`` ("owner/repo") as the provider-scoped ID because
        # every GitHub collection endpoint the adapter hits lives under
        # ``/repos/{owner}/{repo}/…`` — GitHub does not expose the numeric
        # ``id`` on those paths.  Picking full_name here keeps the rest of
        # the adapter able to build URLs without an extra lookup hop.
        return Repo(
            provider_repo_id=full_name,
            full_name=full_name,
            canonical_url=str(payload["clone_url"]),
            default_branch=str(default_branch) if default_branch else "main",
            private=bool(payload.get("private", False)),
            description=payload.get("description"),
            writable=writable,
        )
