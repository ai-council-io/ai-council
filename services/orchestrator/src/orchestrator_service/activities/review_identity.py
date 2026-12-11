"""Where a review's repository is fetched from, and whose grants it reads under.

Two project facts the reviewer's checkout cannot be built without, and neither
belongs to the party that asks for the review. review-service knows WHICH line
is being reviewed and nothing else about the project: it holds exactly one
outbound channel (graph-service), and `knowledge/note/1149a495468347efa78da9a106d06e8a` records that a
repository's provider and clone URL live in state-service rather than in the
graph. So the caller sends an address of LINE facts and this activity resolves
the PROJECT facts — the same division `mint_ticket_distill_token` already makes,
which resolves the owner's role and the project's company here rather than
threading them through the poll listing (ADR-056 F5).

## What it does NOT do

It does not mint anything. Reading who the owner is and signing a token AS them
are two causes with two owners — a project with no owner is a configuration
problem, a deployment with no signing key is an install problem — and an
administrator sent to re-grant a healthy owner because the signing key is absent
has been sent to fix the wrong system. `mint_ingest_token` stays a separate
activity for that reason alone.

It also does not decide whether the address is USABLE. Emptiness here is data,
and the sentence a person reads is composed by `ReviewGroupsWorkflow`, which is
the layer that knows what the run was trying to do.

## The error model, and it is the one `resolve_repos_to_sync` already uses

A project that is GONE is data: the caller answers cleanly and no retry can help.
Anything else RAISES, so Temporal's activity retry can ride out a state-service
blip — and when the retries are exhausted the workflow names the outage as OURS
rather than reporting it as a missing owner. Conflating the two would send an
administrator to fix configuration that is perfectly fine.

Settled is then split once more, by who repairs it: a project or owner that is
gone is a fact about the INSTALLATION, while an id that does not parse is a fact
about the REQUEST, and the sentence a person acts on differs. See `_SETTLED_ASK`
for what that branch does NOT claim about today's reachability.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    GetUserRequest,
    Repository,
    StateServiceStub,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from grpclib import GRPCError
from grpclib import Status as GRPCStatus
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: What one resolution is allowed to take, end to end. Two unary reads and no
#: work of our own: a state-service that cannot answer in this is broken rather
#: than slow, and holding a review run open longer buys nothing.
#:
#: Declared ONCE. `ReviewGroupsWorkflow` spends it as `start_to_close_timeout`
#: and the stub below derives its transport deadline from the same object, so
#: the two caps cannot drift into a shorter one silently winning (case 4 of the
#: budgeted-RPC rule: the CALLER carries the budget).
REVIEW_IDENTITY_BUDGET_S = 30

#: Statuses that mean the ANSWER is settled: asking state-service again cannot
#: change it. A settled failure travels as DATA (``unknown_reason``) and never as
#: an exception, so it never enters the workflow's ``_MATERIAL_RETRY`` and never
#: wears the sentence written for OUR outage.
#:
#: That distinction is the whole reason this activity is errors-as-data. Both
#: halves are indistinguishable to Temporal — a deleted owner and an unreachable
#: state-service each exhaust three attempts and each surface as an activity
#: failure — while the people who fix them share nothing: one is a project whose
#: owner left, the other is a service that is down. Sending an administrator to
#: re-grant a healthy owner because a peer was restarting is the exact waste
#: `Carry the cause into the user-visible failure record` rule 3 forbids.
#:
#: Classified by STATUS rather than by call site deliberately. The first version
#: caught NOT_FOUND on ``get_project`` alone, which read as complete and was not:
#: an owner deleted between the two reads raises from ``get_user``. A permanent
#: condition must not depend on which of two reads happened to meet it.
#:
#: The set is split by WHO REPAIRS IT, because that is what the reader is told to
#: do next. A project that is gone, withheld, or in a state forbidding the read is
#: a fact about the INSTALLATION: the reviewed line outlived what it points at,
#: and the repair is in the project. A malformed identifier is a fact about the
#: REQUEST: this run was started with an id that does not parse, and re-creating
#: the project or re-granting its owner cannot help. One settled set under one
#: ``Next step:`` sends half of these readers to a system that is not broken —
#: the same waste rule 3 of `Carry the cause into the user-visible failure record`
#: forbids one level down.
_SETTLED_WORLD = frozenset({
    GRPCStatus.NOT_FOUND,
    GRPCStatus.PERMISSION_DENIED,
    GRPCStatus.FAILED_PRECONDITION,
})

#: What this does NOT claim: that a live path produces it. Measured 2026-09-08 —
#: ``get_project`` (state_service/servicer.py:1749) and ``get_user`` (:4349) each
#: raise NOTHING but NOT_FOUND, neither goes through ``_require_uuid``, and
#: ``projects.id`` is a Postgres ``UUID`` column (models.py:80), so an unparseable
#: id fails in the driver and arrives as UNKNOWN rather than INVALID_ARGUMENT.
#: This is defensive width, and it is here so that the width cannot carry the
#: WRONG sentence the day state-service starts validating its ids — not because
#: anything reaches it today.
_SETTLED_ASK = frozenset({GRPCStatus.INVALID_ARGUMENT})

_SETTLED_STATUSES = _SETTLED_WORLD | _SETTLED_ASK

#: The one ``Next step:`` that is identical at both reads: nothing about the
#: project is broken, so it names the run that ASKED rather than the thing asked
#: about.
_MALFORMED_NEXT_STEP = (
    "Next step: the identifier this run was started with does not parse — that is "
    "a defect in whatever started the review, not a state of the project, so "
    "re-creating the project or re-granting its owner will not help"
)


@activity.defn
async def resolve_review_identity(project_id: str, repo_id: str) -> dict[str, str]:
    """The clone URL for *repo_id*, and the identity the review runs as.

    ``remote`` is the address git will be pointed at. For a forge repository that
    is its ``canonical_url``; for a ``local`` one it is the ``local_path``, which
    the orchestrator can read because `/projects` is mounted there — so a local
    project, the common shape on a developer install, is reachable rather than
    permanently refused.

    ``provider`` and ``provider_repo_id`` are what a forge credential is minted
    AGAINST, and they come off the same repository row as ``remote`` — one read,
    three facts. Resolved here rather than by the activity that spends them
    because that one holds no state-service channel, and adding a second read of
    the same row would be a second place for it to go stale.

    Every emptiness travels with the reason for it, because the caller has to
    tell "this project has no owner" from "this project is not there", and the
    two arrive as the same absence otherwise.
    """
    stub, channel = create_stub(
        StateServiceStub,
        settings.state_service_host,
        timeout=deadline_for_budget(REVIEW_IDENTITY_BUDGET_S),
    )
    try:
        try:
            project_resp = await stub.get_project(GetProjectRequest(id=project_id))
        except GRPCError as exc:
            if exc.status in _SETTLED_STATUSES:
                return _answer(unknown_reason=_settled_reason(
                    exc,
                    what=(
                        f"this review's project ({project_id}) cannot be read on "
                        f"this installation"
                    ),
                    consequence="",
                    gone_next_step=(
                        "Next step: the reviewed line has outlived its project — "
                        "re-run the review from a project that still exists"
                    ),
                ))
            raise

        project = project_resp.project
        repository = _repository(project.repositories, repo_id)
        remote, remote_reason, remote_next_step = _remote_for(
            project.repositories, repository, repo_id,
        )

        owner_id = project.owner_id
        owner_role = ""
        if owner_id:
            # Read HERE rather than carried, exactly as `mint_ticket_distill_token`
            # does. The role is a property of the user at the moment the run
            # happens; one snapshotted when the review was requested would sign a
            # token with grants the owner may no longer have.
            #
            # Reading it live is also what makes the settled/transient split
            # necessary rather than theoretical: the owner can be deleted between
            # these two reads, and that answer is final.
            try:
                user_resp = await stub.get_user(GetUserRequest(id=owner_id))
            except GRPCError as exc:
                if exc.status in _SETTLED_STATUSES:
                    return _answer(unknown_reason=_settled_reason(
                        exc,
                        what=(
                            f"this project's owner ({owner_id}) cannot be read on "
                            f"this installation"
                        ),
                        consequence=(
                            ", so the reviewer had no identity to read the "
                            "knowledge base as"
                        ),
                        gone_next_step=(
                            "Next step: give the project an owner who still has "
                            "an account"
                        ),
                    ))
                raise
            owner_role = user_resp.user.role or "user"

        logger.info(
            "review identity for %s/%s: remote=%s owner=%s",
            project_id, repo_id, remote or "<none>", owner_id or "<none>",
        )
        return _answer(
            remote=remote,
            remote_reason=remote_reason,
            remote_next_step=remote_next_step,
            provider=repository.provider if repository else "",
            provider_repo_id=(
                repository.provider_repo_id if repository else ""
            ),
            owner_id=owner_id,
            owner_role=owner_role,
            company_id=project.company_id,
            repo_name=repository.name if repository else "",
        )
    finally:
        await close_channel_safely(channel)


def _settled_reason(
    exc: GRPCError,
    *,
    what: str,
    consequence: str,
    gone_next_step: str,
) -> str:
    """One settled refusal, with the ``Next step:`` chosen by STATUS.

    Both reads compose through here rather than writing their own sentence, so
    they cannot disagree about who repairs a malformed id. That disagreement
    would be invisible in review: each site reads correctly on its own, and only
    the PAIR is wrong — which is exactly how the call-site classifier this
    activity already replaced got past everyone.
    """
    next_step = (
        _MALFORMED_NEXT_STEP if exc.status in _SETTLED_ASK else gone_next_step
    )
    return f"{what}: {_settled(exc)}{consequence}. Nothing was reviewed. {next_step}"


def _settled(exc: GRPCError) -> str:
    """How state-service refused, in words a reader can act on.

    The status NAME rather than its number, and the server's own message when it
    sent one: "NOT_FOUND" and "INVALID_ARGUMENT" send the reader to two different
    places, and a bare "5" sends them to a search engine.
    """
    name = getattr(exc.status, "name", str(exc.status))
    return f"{name}{f' ({exc.message})' if exc.message else ''}"


def _repository(
    repositories: Iterable[Repository], repo_id: str,
) -> Repository | None:
    """The row this review is about, or ``None`` if the project has no such row.

    Split from the address below because the two answer different questions and
    the caller needs both: WHICH repository, and then what can be read off it.
    Folding them together is what made the provider unreachable without a second
    pass over the same list.
    """
    return next((repo for repo in repositories if repo.id == repo_id), None)


def _remote_for(
    repositories: Iterable[Repository], repo: Repository | None, repo_id: str,
) -> tuple[str, str, str]:
    """The clone address of one repository — or the fact of its absence, and its repair.

    Five absences, and each carries its OWN next step, because different people fix them
    in different places:

        no such repository    the request named an id the project does not hold; the
                              answer lists the ones it does, and whoever sent the id picks
        local, no path        the repository exists and Council cannot find it on disk
        local, path absent    recorded, and this installation's projects mount lacks it
        local, no git         the path is a folder, not a repository (`_local_address`)
        forge, no clone URL   the repository exists and has nowhere to be fetched from

    The step travels as its own value rather than being appended by the caller: until
    2026-09-22 every caller added "give the project's repository a clone URL" to all three,
    which for a repository that does not exist is a repair for nothing.

    What it does NOT do is guess WHY an id is unknown. It used to say "the line being
    reviewed outlived the repository it belongs to" — plausible on the branch road, where
    the id comes off a stored line, and false on the road that reached it live: the id
    came from an agent that had passed a repository's NAME, and nothing had outlived
    anything. The listing of what exists answers the reader either way.
    """
    if repo is None:
        held = ", ".join(
            f"{known.name or '?'} ({known.id})" for known in repositories
        ) or "none"
        return "", (
            f"this project has no repository with id {repo_id} "
            f"(its repositories: {held})"
        ), "address one of the repositories listed"
    name = repo.name or repo_id
    # An unset provider means a local repository — the same reading
    # `resolve_repos_to_sync` and `resolve_analyze_input` already take.
    if (repo.provider or "local") == "local":
        if repo.local_path:
            return _local_address(name, Path(repo.local_path))
        return "", (
            f"repository {name} is local and its path on this installation is not "
            f"recorded"
        ), "add the repository again with the path of its checkout under the projects mount"
    if repo.canonical_url:
        return repo.canonical_url, "", ""
    return "", (
        f"repository {name} carries no clone URL"
    ), "give the project's repository a clone URL"


#: How many git checkouts inside a folder a refusal names. The folder measured live held
#: three; past a handful the list stops helping anybody choose.
_CHECKOUTS_NAMED = 10


def _local_address(name: str, root: Path) -> tuple[str, str, str]:
    """A local repository's path when it holds git history, or why it cannot be read.

    A review compares commits, so a path is an ADDRESS only where git can answer: a
    `.git` directory, or the `.git` FILE a `git worktree` carries. Measured 2026-09-22 on
    the project the first live pre-commit review ended in: its one repository was the
    local folder `/projects/northwind-dwh`, which holds three git checkouts side by side and
    no history of its own. The fetch that tried answered "not a git repository", filed
    under "this is our side" — and the repair was in the project's configuration.

    Read from THIS container's view of the projects mount, which is the view the fetch
    would have had; a path present on the developer's machine and absent here is absent
    for every review Council could run.

    What it does NOT check is that the history is usable — a corrupt repository still
    has a `.git`, and git's own answer on the fetch names that case better than a guess
    here would.
    """
    if (root / ".git").exists():
        return str(root), "", ""
    if not root.is_dir():
        return "", (
            f"repository {name} is local and its path {root} is not present on this "
            f"installation's projects mount"
        ), (
            "check that the projects mount holds the checkout, or add the repository "
            "again with the path it has there"
        )
    checkouts = sorted(
        child.name for child in root.iterdir()
        if child.is_dir() and (child / ".git").exists()
    )
    held = (
        f"; the git checkouts inside it are {', '.join(checkouts[:_CHECKOUTS_NAMED])}"
        + (f" and {len(checkouts) - _CHECKOUTS_NAMED} more" if len(checkouts) > _CHECKOUTS_NAMED else "")
        if checkouts else ""
    )
    return "", (
        f"repository {name} is the local folder {root}, which is not a git repository "
        f"— a review compares commits and needs git history to read them from{held}"
    ), (
        "review each checkout in a project whose repository it is, or add each "
        "checkout to this project as a repository of its own"
    )


def _answer(
    *,
    remote: str = "",
    remote_reason: str = "",
    remote_next_step: str = "",
    provider: str = "",
    provider_repo_id: str = "",
    owner_id: str = "",
    owner_role: str = "",
    company_id: str = "",
    unknown_reason: str = "",
    repo_name: str = "",
) -> dict[str, str]:
    """Every key on every path.

    A dict rather than a dataclass for the reason `resolve_review_bases` returns
    one: it crosses the Temporal boundary, and the queue-boundary contract for a
    payload with fields belongs with the payload that has them. Built through
    this one helper so no path can answer with a key missing — the reader uses
    ``.get``, and an absent key and an empty one would then be one answer with
    two causes.
    """
    return {
        "remote": remote,
        "remote_reason": remote_reason,
        "remote_next_step": remote_next_step,
        "provider": provider,
        "provider_repo_id": provider_repo_id,
        "owner_id": owner_id,
        "owner_role": owner_role,
        "company_id": company_id,
        "unknown_reason": unknown_reason,
        # The repository's directory under the project root — the segment the graph's paths
        # carry, which a review's checkout of the one repository does not (`coordinates`).
        "repo_name": repo_name,
    }


__all__ = ["REVIEW_IDENTITY_BUDGET_S", "resolve_review_identity"]
