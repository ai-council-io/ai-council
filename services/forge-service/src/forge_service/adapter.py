"""ForgeAdapter protocol + wire-neutral dataclasses (T1.2, ADR-024).

ADR-024 calls for a single user-facing flow with two internal implementations
(``GitLabAdapter`` — T1.3, ``GitHubAdapter`` — T1.4).  The protocol defined
here is the authoritative shape every adapter must honour; the dataclasses
are the forge-neutral exchange format between adapters and the rest of the
system (API gateway, orchestrator polling workflows, UI).

Design constraints:

* **Protocol, not ABC** — adapters may be composed or wrapped (retry,
  circuit-breaker, middleware) and subclassing discipline is neither
  necessary nor desirable.  ``@runtime_checkable`` is deliberately
  omitted: Protocol's ``isinstance`` check is lossy (only attribute
  presence, not signatures) and is a well-known footgun; we rely on
  static checking (pyright) for structural conformance and on unit
  tests that exercise every method of every adapter.
* **IDs are strings** — both GitLab and GitHub return numeric IDs, but
  treating them as opaque strings keeps the surface uniform.  Parsing
  happens inside each adapter, not at the seam.
* **Timestamps are aware UTC** — ``datetime`` with ``tzinfo=timezone.utc``
  is the only accepted shape.  Naive datetimes are a bug.
* **No caching, no retry, no auth middleware here** — the protocol is
  *pure data movement*.  Cross-cutting concerns (token refresh on 401,
  keyset pagination, rate limiting) live inside each concrete adapter
  where forge-specific quirks can be handled precisely.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import ClassVar, Literal, Protocol

from ai_council_shared.merge_request_lines import review_line

#: What a forge call does to the repository it names (ADR-172).
#:
#: It decides which credential may serve the call. A READ of a public repository works
#: through any GitHub App installation token; a WRITE (push, a merge request, a comment)
#: needs the App installed on that repository's owner. A caller states its intent rather
#: than the resolver guessing it from the method name.
ForgeAccess = Literal["read", "write"]


@dataclass(frozen=True, slots=True)
class Repo:
    """A repository as seen by the user in the UI picker.

    ``canonical_url`` is the HTTPS URL the VM-agent will ``git clone``
    (e.g. ``https://gitlab.example.com/group/project.git``).  It is the
    durable identifier used by :mod:`state_service.models.Project`
    (planned T2.1) for cross-provider uniqueness.

    ``writable`` is what the FORGE said about this credential's right to push:
    ``True`` / ``False`` from GitHub's ``permissions.push`` or GitLab's access
    level, ``None`` when the payload carried no answer. ``None`` is not "no": a
    listing that omits permissions says nothing about them.
    """

    provider_repo_id: str
    full_name: str
    canonical_url: str
    default_branch: str
    private: bool
    description: str | None = None
    writable: bool | None = None


@dataclass(frozen=True, slots=True)
class Branch:
    name: str
    head_sha: str
    protected: bool = False


@dataclass(frozen=True, slots=True)
class Commit:
    """Single commit observed by a polling workflow.

    ``committed_at`` is the authoritative timestamp for delta detection;
    ``authored_at`` is carried through for display only.
    """

    sha: str
    message: str
    author_name: str
    author_email: str
    authored_at: datetime
    committed_at: datetime


class MergeRequestState(StrEnum):
    """Normalised MR state — maps GitLab ``state`` and GitHub ``state``/``merged``.

    * ``OPEN`` — GitLab ``opened``, GitHub ``open``
    * ``MERGED`` — GitLab ``merged``, GitHub ``closed`` + ``merged=true``
    * ``CLOSED`` — GitLab ``closed``, GitHub ``closed`` + ``merged=false``
    * ``LOCKED`` — GitLab ``locked``; GitHub has no equivalent (never emitted)
    """

    OPEN = "open"
    MERGED = "merged"
    CLOSED = "closed"
    LOCKED = "locked"


#: What a `MergeRequest` carries when nobody filled the triplet in. The reason
#: is deliberately non-empty: a default that said nothing would be
#: indistinguishable from "we asked the forge and it has none", and the whole
#: point of `DiffRefs.absent_because` is that those two call for different
#: actions.
_TRIPLET_NOT_POPULATED = (
    "this merge request was built by a producer that does not populate diff "
    "refs; nothing has asked the forge for them yet"
)


@dataclass(frozen=True, slots=True)
class LinePosition:
    """Where a line comment hangs (ADR-162): a new-side line the change ADDED.

    ``path`` and ``new_line`` name the line; the three commits name the diff it is
    read in. GitLab needs all three (the MR's :class:`DiffRefs`); GitHub reads
    ``head_sha`` alone. A line the change did not touch is not expressible here:
    GitLab wants the old side's number for it too, and nothing upstream records one.
    """

    path: str
    new_line: int
    base_sha: str
    start_sha: str
    head_sha: str


@dataclass(frozen=True, slots=True)
class DiffRefs:
    """The three commits GitLab needs to anchor a comment to a DIFF LINE.

    Not interchangeable, and the live stand proves it: MR ``!7`` of project 90
    carries ``base_sha=2d27c295`` against ``start_sha=5a4d9483`` (measured
    2026-09-02). Seven of the eight merge requests there have them equal, which
    is exactly why picking whichever is handy survives casual testing and then
    places comments against the wrong base on the merge requests where the base
    moved.

    ## Why the absence carries a reason instead of being ``None``

    There are two absences and they call for OPPOSITE actions::

        parsed from a LIST response    the forge HAS them; re-fetch by iid
        parsed from a DETAIL response  the forge has none; comment generally

    A bare ``None`` collapses those into one, and three empty strings are worse
    still — triplet-SHAPED but not a triplet, which downstream reads as "the
    base is the empty commit". So the type is always present and always says
    what it knows; ``usable`` is the single question every caller actually asks.

    ## What this does NOT carry

    No GitHub equivalent, by construction rather than by omission: GitHub
    anchors a review comment with ``commit_id`` + ``path`` + ``line`` and has no
    three-commit triplet to fetch. ``GitHubAdapter._parse_pr`` therefore sets an
    explicit reason instead of leaving the default — see the note there.
    """

    base_sha: str = ""
    head_sha: str = ""
    start_sha: str = ""
    #: Empty exactly when the triplet is usable. Names WHICH absence this is,
    #: in terms of what the caller should do next.
    absent_because: str = _TRIPLET_NOT_POPULATED

    @property
    def usable(self) -> bool:
        """Whether a comment can actually be placed with these.

        All three or nothing: a position built from two shas and an empty one
        is placed against the empty commit, which is worse than not placing it.
        """
        return bool(self.base_sha and self.head_sha and self.start_sha)


@dataclass(frozen=True, slots=True)
class Participant:
    """A person — or, on GitHub, a team — named on a merge request.

    ``username`` is the handle the forge filters and mentions by: GitLab's ``username``,
    GitHub's ``login``, a GitHub team as ``org/slug`` (a login cannot contain ``/``, so a
    team is never read as somebody's login). ``name`` is the display name when the forge
    sends one — GitLab does for every user; GitHub's pull-request listing carries only the
    login, so it stays empty there rather than being filled with a guess.
    """

    username: str
    name: str = ""


@dataclass(frozen=True, slots=True)
class MergeRequest:
    provider_mr_id: str
    number: int
    title: str
    description: str
    source_branch: str
    target_branch: str
    state: MergeRequestState
    web_url: str
    created_at: datetime
    updated_at: datetime
    #: The commit the merge produced on the target, empty while the MR is open.
    #:
    #: This is the field that matters for branch-scoped knowledge (ADR-061 §8):
    #: a squash or rebase merge replaces the source's commits with new ones, so
    #: reachability can no longer find them and a knowledge anchor pointing at
    #: the originals dangles. Re-anchoring onto THIS commit is what saves it.
    merge_commit_sha: str = ""
    #: True when the merge squashed the source's history. Informational — the
    #: re-anchoring uses ``merge_commit_sha`` either way; this only explains why
    #: the original commits are gone. Not every provider reports it.
    squash: bool = False
    #: The commit the source branch currently points at.
    #:
    #: Distinct from `merge_commit_sha`, which exists only AFTER a merge — that
    #: is, is empty for exactly the population an open-MR sweep watches. Both
    #: arrive in the LIST response (GitLab `sha`, GitHub `head.sha`) and were
    #: measured as two different values in one payload, so a parser filling one
    #: from the other looks correct on merged MRs and leaves every open one
    #: blank.
    #:
    #: This is what a watermark is compared against: it moves on every push to
    #: the source, and it is the reason enumerating open merge requests costs one
    #: listing rather than one listing plus a detail call per MR.
    head_sha: str = ""
    #: The three commits needed to place a comment on a line of this MR's diff.
    #:
    #: Always present, never ``None``: when the triplet is unavailable the value
    #: says WHY, because "the list endpoint does not carry it" (re-fetch) and
    #: "the forge has none" (comment generally) demand opposite actions. See
    #: :class:`DiffRefs`.
    diff_refs: DiffRefs = field(default_factory=DiffRefs)
    #: Where the head lives, as the forge names that repository (GitHub ``head.repo.full_name``).
    #: Empty when the forge does not name it: a deleted fork, or GitLab, whose merge requests
    #: carry only the source project's id.
    source_repository: str = ""
    #: The head lives outside the repository this merge request targets — a fork (ADR-181).
    #: Then ``source_branch`` is a name in ANOTHER repository and names nothing here; the head
    #: is reached through ``head_ref`` instead. GitHub's deleted fork (``head.repo`` null) counts:
    #: the one thing known then is that the head is not a branch of this repository.
    source_is_fork: bool = False
    #: The forge's own ref for the head IN THIS repository — ``refs/pull/<n>/head`` or
    #: ``refs/merge-requests/<iid>/head`` — fetchable here even when the head lives in a fork.
    head_ref: str = ""
    #: The fork's clone URL, for a forge whose target keeps no ref for the head (Bitbucket,
    #: ADR-213): the head is fetched from the fork itself — and only when the fork's host is the
    #: repository's own, which the orchestrator's mirror decides, not this field. Empty when the
    #: head is reached through ``head_ref``, and when the adapter could name no fork to fetch from.
    source_clone_url: str = ""
    #: The line such a merge request is reviewed on (``fork_line_of``). Set only together with
    #: ``source_clone_url``: a line is named only for a head Council can fetch.
    fork_line: str = ""
    #: Who opened the merge request; ``None`` when the payload named nobody. Both forges name
    #: one in every listing element (measured 2026-09-30: GitLab 45 of 45, GitHub 100 of 100).
    author: Participant | None = None
    #: Who is asked to review it, in the forge's order — and ``None`` when the payload did not
    #: answer, which is NOT the empty tuple: ``()`` is the forge saying "nobody".
    #:
    #: What it does NOT mean, on GitHub: "who reviews this". GitHub's listing names reviews still
    #: REQUESTED (``requested_reviewers`` and ``requested_teams``) and drops a person the moment
    #: they submit a review — in 10 of 10 pull requests sampled on 2026-09-30,
    #: ``GET /pulls/<n>/reviews`` named reviewers the listing did not. The rest is one call per
    #: pull request, which a listing that feeds a page on every open must not make. GitLab's
    #: ``reviewers`` keeps a reviewer after they reviewed, so there it is the whole answer.
    reviewers: tuple[Participant, ...] | None = None

    @property
    def line(self) -> str:
        """The Council line this merge request is reviewed on (``merge_request_lines``).

        Its source branch when the head lives in this repository; the line of its head ref
        (``pull/<n>``) when it lives in a fork — or, where the target keeps no head ref, the
        ``fork_line`` the adapter named. Computed here, once, so every reader of the wire — the
        review page, the MR sweep, the branch sweep — takes the same answer.
        """
        return review_line(
            source_branch=self.source_branch,
            source_is_fork=self.source_is_fork,
            head_ref=self.head_ref,
            fork_line=self.fork_line,
        )


@dataclass(frozen=True, slots=True)
class MergeRequestNote:
    provider_note_id: str
    author_username: str
    body: str
    created_at: datetime
    is_system: bool = False


@dataclass(frozen=True, slots=True)
class PushToken:
    """Provider-neutral result of a push-credential mint (ADR-024 §4).

    Returned by the provider-specific token providers
    (:class:`~forge_service.token_auth.TokenProvider`,
    :class:`~forge_service.github.auth.InstallationTokenProvider`) and
    consumed by adapter ``get_push_credential`` methods, which wrap it
    in :class:`PushCredential` with the provider's git-push username
    vocabulary (``oauth2`` for GitLab, ``x-access-token`` for GitHub).

    Kept as a neutral type because both forge families produce the
    same (token, expires_at) pair after their respective exchange
    flows — keeping it here avoids leaking provider-specific
    modules into cross-provider code paths.
    """

    token: str
    #: ``None`` when the forge did not say when the token expires — a token the person
    #: pasted, valid until the forge refuses it (ADR-213).
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class PushCredential:
    """Short-lived credential for ``git push`` (ADR-024 §4).

    The ``username`` is provider-specific (``oauth2`` for GitLab,
    ``x-access-token`` for GitHub); callers must pass ``(username, token)``
    verbatim to ``git credential fill``.
    """

    username: str
    token: str
    #: ``None`` when the forge did not say (see :class:`PushToken`).
    expires_at: datetime | None


@dataclass(frozen=True, slots=True)
class ForgeBranchProtection:
    """Branch protection state, normalised across GitLab and GitHub (T8.3.3).

    Per the T8.3 architecture decision (Option E — policy-aware push, not
    cached ``bool``), this is the **lossless** projection of forge-side
    protection rules that the Council-side ``PushPolicyEvaluator`` (T8.3.4)
    consumes to decide allow / require-confirmation / block, with reasons.

    The shape is the union of fields that drive push decisions today on both
    forges; provider-specific richness that doesn't affect a push decision
    (code-owners file location, signed-commit toggles, lock state, ...) is
    deliberately omitted.  Future fields (time-window restrictions, signed-
    commit requirements, audit-required confirmations) extend the dataclass
    via additional fields with safe defaults — old callers don't break.

    Field semantics:

    * ``protected`` — false when the branch has no protection rules at all.
      Used by the UI as a fast-path "no modal needed" hint.  Both adapters
      surface the unprotected case as a 404 from the protection endpoint;
      neither returns a partially-populated object with ``protected=False``
      because forges have no concept of "explicit unprotection".
    * ``required_approvals`` — minimum reviewers before merge (NOT before
      push; we still surface it to the UI so the user knows they're pushing
      into a branch that gates merge).  Zero when no approvals required.
    * ``allowed_pushers`` — opaque identifiers that may push.  GitLab
      flattens its push-access-levels into role labels (e.g.
      ``role:developer``, ``role:maintainer``) plus user/group ids
      (``user:<id>``, ``group:<id>``).  GitHub returns a flat list of
      ``user:<login>`` / ``team:<slug>`` strings.  An empty list means
      "no restriction beyond the protected flag itself" — typical for
      "anyone with write access can push".
    * ``required_status_checks`` — context names that must pass before push
      / merge.  Empty list when no required checks.
    * ``allows_force_push`` — whether force-push is enabled for this branch.
      Force-pushing through the agent is destructive; the policy evaluator
      should require an extra confirmation when this is True.
    * ``force_push_allowed_users`` — when ``allows_force_push`` is True with
      a per-user restriction (GitHub-only today), the allowed list.  Empty
      when force-push is fully open OR fully restricted by role rather than
      by user list.

    Adapters MUST surface "unprotected branch" via ``ForgeBranchProtection(
    protected=False)`` — never via ``None`` and never by raising.  This
    keeps the policy evaluator's call site uniform: it always receives a
    well-typed object and decides allow/block from the fields.
    """

    protected: bool
    required_approvals: int = 0
    allowed_pushers: tuple[str, ...] = ()
    required_status_checks: tuple[str, ...] = ()
    allows_force_push: bool = False
    force_push_allowed_users: tuple[str, ...] = ()
    #: Empty when the rules were read whole. Otherwise what could not be read and why — a
    #: connection the forge does not show the rules to, a rule the adapter cannot evaluate —
    #: worded for the person pushing. Not a refusal: the forge enforces its rules at push
    #: whatever Council could see (ADR-213).
    unreadable_because: str = ""


class ForgeAdapter(Protocol):
    """Forge-neutral operations backed by a concrete GitLab/GitHub client.

    One adapter instance serves one authenticated user.  Methods must
    never mutate shared state and must be safe to call concurrently
    from a single asyncio loop; concrete implementations own their
    own HTTP client (``httpx.AsyncClient``) and any token-refresh lock.
    """

    provider: ClassVar[str]
    """The provider literal (``"gitlab"`` or ``"github"``), matching the
    ``provider`` column in the P1 migration set.  Declared as
    :class:`ClassVar` because concrete adapters (``GitLabAdapter``,
    ``GitHubAdapter``) assign it on the class, not on each instance."""

    async def list_repos(self) -> list[Repo]:
        """Enumerate every repo the authenticated user can access.

        Paginates internally (keyset for GitLab per ADR-024 §6).
        """
        ...

    async def get_repo(self, repo_path: str) -> Repo:
        """One repository by its path on the forge — what a pasted link names (ADR-172).

        GitHub ``owner/repo``; GitLab ``group/sub/project`` (the numeric id works
        too). The listing cannot answer for a repository the credential sees without
        holding it — a public one outside the user's GitHub App installations — and
        that is exactly the repository a link is pasted for.

        Raises ``httpx.HTTPStatusError`` when the forge refuses (404 — no such
        repository, or one this credential may not see).
        """
        ...

    async def get_branches(self, provider_repo_id: str) -> list[Branch]:
        """List branches for a single repo."""
        ...

    async def poll_since(
        self,
        provider_repo_id: str,
        branch: str,
        since_sha: str | None,
    ) -> list[Commit]:
        """Return commits on ``branch`` strictly newer than ``since_sha``.

        If ``since_sha`` is ``None`` (first observation), returns the tip
        commit only — backfill is not the poller's responsibility.
        """
        ...

    async def create_mr(
        self,
        provider_repo_id: str,
        source_branch: str,
        target_branch: str,
        title: str,
        description: str,
    ) -> MergeRequest:
        """Open a merge/pull request.

        Returns the created MR so the caller can persist ``provider_mr_id``
        immediately.
        """
        ...

    async def get_mr_state(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
    ) -> MergeRequest:
        """Fetch the current state of a single MR."""
        ...

    async def list_open_mrs(
        self,
        provider_repo_id: str,
        limit: int = 100,
    ) -> list[MergeRequest]:
        """Open MRs for a repo, most recently updated first, whoever opened them.

        Repo-scoped for the same reason as :meth:`list_merged_mrs`: a colleague's
        merge request, opened from the forge UI, is exactly what a watcher must
        notice — nothing but ``task.mr_provider_id`` ties an MR to a Council
        entity today, so an MR Council did not create is invisible until this
        asks the repository about itself.

        No ``since``, deliberately. The merged listing takes a watermark because
        its question is "what merged since I last looked". An OPEN merge request
        that has not been touched since the watermark is still open and still
        under review, so filtering it out would hide precisely the stale ones a
        watcher most wants to see. The per-MR watermark comparison happens on
        ``MergeRequest.head_sha``, which this returns.
        """
        ...

    async def list_merged_mrs(
        self,
        provider_repo_id: str,
        since: datetime | None = None,
        limit: int = 100,
    ) -> list[MergeRequest]:
        """Merged MRs for a repo, newest first, **whoever opened them**.

        Council may not be in the loop at all: a human can open and merge a
        request from the forge UI, and the branch graph still has to learn that
        it happened (ADR-061 §6). So this asks the forge about the repository,
        never about MRs Council itself created.

        ``since`` filters on the forge's update timestamp — a watermark for
        incremental sweeps, not a correctness boundary: re-reporting a merge is
        harmless because recording it is idempotent.

        ``limit`` bounds the answer. A repository with thousands of merged MRs
        must not turn one sweep into an unbounded pagination walk; the watermark
        is what keeps steady-state cost small.
        """
        ...

    async def create_mr_note(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        body: str,
    ) -> MergeRequestNote:
        """Post a GENERAL note on an MR/PR and return the forge's own record.

        The mirror of :meth:`list_mr_notes` — same collection, opposite verb —
        so a published finding comes back through the polling that already
        exists rather than landing somewhere nothing reads.

        Two things this deliberately is not.

        It is not the INLINE form — :meth:`create_mr_line_comment` is. This is
        what everything else is published as: a finding with no line, several
        places, or a line the change did not add.

        It is not idempotent. ``POST`` creates, and neither forge offers an
        idempotency key on a note, so calling twice publishes twice. Whether
        this finding was already published is the review unit's identity to
        answer, before calling.

        Raises ``ValueError`` on an empty body — refused here so the reason
        names what happened, rather than arriving as the forge's 400 about a
        missing parameter.
        """
        ...

    async def create_mr_line_comment(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        body: str,
        position: LinePosition,
    ) -> MergeRequestNote:
        """Post a comment on one line of the MR's diff and return the forge's record.

        Raises ``ForgePositionRefusedError`` with the forge's own words when it will
        not place the comment there (GitLab 400, GitHub 422) — nothing was posted —
        and ``ValueError`` on an empty body or a position the forge could not use,
        refused before any request. Parsed by the adapter's note parser, so the
        comment reads back through :meth:`list_mr_notes` like any note.

        NOT idempotent, for the reason :meth:`create_mr_note` gives.
        """
        ...

    async def list_mr_notes(
        self,
        provider_repo_id: str,
        provider_mr_id: str,
        since: datetime | None = None,
    ) -> list[MergeRequestNote]:
        """List discussion comments / notes on an MR — line comments included.

        ``since`` — return only notes created strictly after this instant.
        Adapters should normalise system notes (approvals, label changes)
        with ``is_system=True`` so the polling workflow can filter them.
        """
        ...

    async def get_push_credential(
        self,
        provider_repo_id: str,
    ) -> PushCredential:
        """Mint a short-lived credential for ``git push`` to this repo.

        For GitLab this exchanges the refresh token for a scoped access
        token; for GitHub this issues an installation access token.
        Callers must treat the result as opaque and purge it from
        credential caches immediately after use.
        """
        ...

    async def get_branch_protection(
        self,
        provider_repo_id: str,
        branch: str,
    ) -> ForgeBranchProtection:
        """Return the branch protection state for ``branch``.

        Source of truth for the Council-side ``PushPolicyEvaluator``
        (T8.3.4).  Adapters surface "unprotected branch" via
        :class:`ForgeBranchProtection` with ``protected=False`` — never
        ``None``, never by raising.  Other failure modes (revoked
        installation, repo gone, network blip) propagate as
        :class:`httpx.HTTPStatusError` / :class:`httpx.HTTPError` and the
        servicer translates them per :meth:`_run_adapter`.
        """
        ...
