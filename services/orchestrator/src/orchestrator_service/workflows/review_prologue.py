"""Standing a review run's material up, for every workflow that needs a tree.

Extracted from `ReviewGroupsWorkflow._equip_for_sight` when a SECOND workflow
needed the same five steps: `ReviewChangeWorkflow` measures what a review would
cover, and to do that it must stand in the same clone the reviewer will stand in,
resolved from the same project facts, refusing for the same causes.

**Shared rather than repeated, and the reason is the sentences.** Eight causes of
refusal are deliberately not collapsed, because eight different people repair
them — and `test_no_two_causes_share_a_sentence` asserts they are pairwise
distinct. A second copy of these branches would satisfy that test (it reads one
workflow) while shipping a second wording of every cause: two roads telling one
reader two different things about one broken installation, and nothing able to
notice.

## What this does NOT do

It does not mint the graph token. That belongs to the run that reads the graph,
and a measurement does not: it opens a diff in a checkout and answers with paths.
Minting for it would put a credential in a history nobody needs it in.

It does not materialise anything twice. `ensure_material` reuses the root it
finds, so a measurement followed by a review pays for one fetch — and the review
workflow's own prologue finds the clone already on disk.

## Replay

Extraction moved no command and reordered none: the same two `execute_activity`
calls happen in the same order with the same arguments, one stack frame deeper.
ADR-047 rule 5 — nondeterminism compares command TYPES and order — so both
recorded histories (`review_groups_blind.json`, `review_groups_sighted.json`)
stay valid, and the replay test is the check rather than this paragraph.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.workflows.review_groups import ReviewMaterialAddress

    from orchestrator_service.activities.review_identity import (
        REVIEW_IDENTITY_BUDGET_S,
    )
    from orchestrator_service.activities.review_material import (
        RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS,
    )
    from orchestrator_service.failure_messages import (
        activity_reason,
        review_checkout_refusal,
    )

#: Materialising and minting are both retryable — a network blip on the fetch or a
#: momentary state outage is not a reason to lose the run. Bounded, because an
#: unbounded retry would hold the run open forever on a genuinely wrong sha.
#:
#: Lives here rather than in either workflow because both spend it, and a second
#: policy object would be a second answer to "how many attempts is a fetch worth"
#: that only diverges once somebody tunes one of them.
MATERIAL_RETRY = RetryPolicy(maximum_attempts=3)


#: The repair for an absent address when the identity did not name its own. Only a
#: history recorded before 2026-09-22 reaches it: since then the identity activity sends
#: the step that fits the absence it met (`review_identity._remote_for`).
_ADDRESS_NEXT_STEP_BEFORE_IT_TRAVELLED = "give the project's repository a clone URL"


def identity_refusal(identity: Mapping[str, Any]) -> str:
    """Why this identity cannot address a review checkout, or ``""`` when it can.

    ONE reading for every road that fetches a review's repository: the sighted prologue
    below and the pre-commit base check (`ResolveReviewBasesWorkflow`). Until 2026-09-22
    the second read three fields of the identity and dropped the rest, so where this
    function refused it fetched the CALLER's remote instead — anonymously, for a local
    project whose checkout names a private forge, and even for a repository the identity
    had just reported missing. A second copy of these branches is how the two came to
    disagree, so there is none.

    ## The order, and what each answer means

    A project or owner that is GONE comes back VERBATIM: only the activity knows which
    settled condition it met, and they are repaired by different people, so the sentence
    is built where the cause is known rather than completed here from a fragment.

    An absent ADDRESS carries its own repair from the activity (`remote_next_step`),
    because three absences have three owners — a repository the project does not hold,
    a local one with no recorded path, a forge one with no clone URL.

    An absent OWNER is decided before any fetch, though the token it gates is minted
    after: paying for a checkout first would spend a clone on a run that cannot read
    anything anyway, and the fetch's own credential mint runs AS this owner — an empty
    one would reach it as a machine-shaped "missing identity" string and word the refusal
    for a reader whose real problem is an ownerless project.
    """
    unknown = str(identity.get("unknown_reason", ""))
    if unknown:
        return unknown
    if not str(identity.get("remote", "")):
        next_step = (
            str(identity.get("remote_next_step", ""))
            or _ADDRESS_NEXT_STEP_BEFORE_IT_TRAVELLED
        )
        return (
            f"this review asked for a checkout and Council has no address to "
            f"fetch it from: {identity.get('remote_reason', '')}. Nothing was "
            f"reviewed. Next step: {next_step}"
        )
    if not str(identity.get("owner_id", "")):
        # BOTH consequences, because the roads through here need different halves of
        # it: a measurement or a base check never opens the graph and still cannot
        # fetch a private repository as nobody, while a review additionally judges
        # against rules it could not read. A sentence naming only the graph would read
        # as irrelevant on a road that has no graph.
        return (
            "this review has no owner, so Council can fetch the repository as "
            "nobody and read the knowledge base under nobody's grants — the "
            "reviewer would have judged against rules and decisions it could not "
            "see. Nothing was reviewed. Next step: give the project an owner"
        )
    return ""


def identity_outage_refusal(exc: ActivityError) -> str:
    """The identity could not be READ — our outage, not the project's configuration.

    The cause this design creates: a caller-side address could not fail this way. Named
    as ours so nobody goes looking at the project's configuration, which is fine.
    """
    return (
        f"Council could not read this project's configuration, so the "
        f"reviewer's checkout could not be addressed: {activity_reason(exc)}. "
        f"Nothing was reviewed. Next step: check that state-service is "
        f"reachable, then run the review again"
    )


def unreadable_material_refusal(material: Mapping[str, Any]) -> str:
    """Why git could not be asked about the review checkout, or ``""`` when it answered.

    The credential reason OUTRANKS git's symptom when there is one. A private remote
    answers an anonymous fetch with `could not read Username`, which reads as the user's
    own grant being dead whatever actually broke — the 2026-07-23 shape. The settled
    failure is composed here and the transient one by the activity before it raises
    (`review_checkout_refusal` both times), so a reader cannot tell the two apart and
    must not need to.
    """
    unreadable = str(material.get("unreadable_reason", ""))
    if not unreadable:
        return ""
    return review_checkout_refusal(
        reason=unreadable,
        credential_error=str(material.get("credential_reason", "")),
    )


async def stand_up_material(
    address: ReviewMaterialAddress,
) -> tuple[str, dict[str, Any]]:
    """A clone at both ends of the change, or the reason there is none.

    See `_stand_up` for everything below; this entry asks no fork question, so its
    commands and their arguments are exactly those recorded before ADR-169.
    """
    refusal, identity, _ = await _stand_up(address, fork_of=None)
    return refusal, identity


async def stand_up_material_at_fork(
    address: ReviewMaterialAddress,
) -> tuple[str, dict[str, Any], dict[str, str]]:
    """`stand_up_material`, and where the branch left ``address.base_sha``'s line.

    Returns ``(refusal, identity, fork)`` where ``fork`` carries ``fork_sha`` and
    ``merged_at``. A fork the clone could not name is a REFUSAL here, worded for the reader
    of the review: without it there is no range to review that is the branch's own
    (ADR-169). So is an answer with no fork keys at all — an activity one release behind
    answers without them, and reviewing ``tip..head`` in its place is the defect this road
    exists to remove.
    """
    refusal, identity, material = await _stand_up(
        address, fork_of=[address.base_sha, address.head_sha],
    )
    if refusal:
        return refusal, {}, {}
    if "fork_sha" not in material:
        return (
            "the orchestrator's review clone did not answer where this branch left its base "
            "— its material step predates that question — so the only range it could measure "
            "is the base's tip against the branch, which carries other people's work. "
            "Nothing was reviewed. Next step: deploy the orchestrator from the same release "
            "as review-service"
        ), {}, {}
    fork_sha = str(material.get("fork_sha", ""))
    if not fork_sha:
        reason = str(material.get("fork_reason", "")) or "the clone gave no reason"
        return (
            f"this review cannot name where the branch left its base: {reason}. Nothing was "
            f"reviewed"
        ), {}, {}
    return "", identity, {
        "fork_sha": fork_sha, "merged_at": str(material.get("merged_at", "")),
    }


async def _stand_up(
    address: ReviewMaterialAddress, *, fork_of: list[str] | None,
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """The shared body: ``(refusal, identity, material)``.

    Returns ``(refusal, identity)``. An EMPTY refusal means the material stands —
    the same load-bearing emptiness `MaterialClone.unreadable_reason` and
    `ChangedFiles.unreadable_reason` already carry in this codebase, and for the
    same reason: a caller must tell "done" from "could not be asked" without a
    second field. ``identity`` is the project's resolved facts, empty on refusal;
    a caller that mints anything needs the owner out of it.

    ## Both halves can only happen in a workflow

    Materialising needs git and the `/clones` volume; minting the fetch's own
    credential needs the deployment signing key. review-service has neither —
    measured on the live install: orchestrator `git=yes /clones=rw`,
    review-service neither. That is why it sends an ADDRESS and this turns it
    into a path.

    ## Every refusal names WHO fixes it

    Causes are deliberately not collapsed, because different people repair them.
    Two of them look identical from the caller's side (no material) and have
    opposite remedies: a project whose owner cannot be resolved is a
    CONFIGURATION problem, a deployment with no signing key is an INSTALL
    problem, and sending an administrator to re-grant a healthy owner wastes
    their time.

    ## The order is the cost

    Cheapest and most caller-owned first. Both ends of the comparison are
    decidable from the input alone, so that check costs no activity at all — a
    run that fetched a clone before noticing would have spent it on a comparison
    it cannot make.
    """
    if not address.ends_resolved:
        # The predicate lives on the address so review-service can ask it before
        # dispatching — it cannot import this module, and a second copy of the
        # rule here is how the two came to disagree in the first place.
        return (
            "this review asked for a checkout without resolving both ends of the "
            "comparison, so the reviewer could have stood in a tree that lacks the "
            "reviewed commit. Nothing was reviewed. Next step: resolve the base "
            "and the head before the run starts"
        ), {}, {}

    # Both are non-empty past that guard, so the pair is written out rather than
    # filtered: the old `[sha for sha in (...) if sha]` had to be read together
    # with its own length check to see what it contained, and the check is now
    # one line up and answers a different shape.
    wanted = [address.base_sha, address.head_sha]

    # The PROJECT facts. Resolved HERE rather than carried in the address because
    # this is the chokepoint every sighted run passes through: a step placed here
    # cannot be forgotten by a caller that does not exist yet, while a step placed
    # in the caller must be remembered by every road ever added.
    # (A caller-side tri-state address would tell "unresolved" from source I4's
    # deliberate blindness just as well — distinguishability is necessary and it
    # is not what decides the placement. See `ReviewMaterialAddress`.)
    # Supporting: review-service holds one outbound channel (graph-service) and
    # the clone URL lives in state-service.
    try:
        identity = await workflow.execute_activity(
            "resolve_review_identity",
            args=[address.project_id, address.repo_id],
            start_to_close_timeout=timedelta(seconds=REVIEW_IDENTITY_BUDGET_S),
            retry_policy=MATERIAL_RETRY,
        )
    except ActivityError as exc:
        return identity_outage_refusal(exc), {}, {}
    refusal = identity_refusal(identity)
    if refusal:
        return refusal, {}, {}
    remote = str(identity["remote"])
    owner_id = str(identity["owner_id"])

    args: list[Any] = [
        address.project_id,
        address.repo_id,
        remote,
        wanted,
        # What the repository's credential is minted against. The SECRET
        # never travels: the activity mints and spends it in one
        # process, because every argument here is written to workflow
        # history in the clear and kept for the namespace's retention.
        owner_id,
        str(identity.get("provider", "")),
        str(identity.get("provider_repo_id", "")),
    ]
    if fork_of is not None:
        # Appended only when asked, so the road without the question schedules the very
        # arguments it always did (ADR-047 rule 5 makes either safe; this keeps the
        # recorded histories byte-identical to what they replay against).
        args.append(fork_of)
    try:
        material = await workflow.execute_activity(
            "resolve_review_bases",
            args=args,
            start_to_close_timeout=timedelta(
                seconds=RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS,
            ),
            retry_policy=MATERIAL_RETRY,
        )
    except ActivityError as exc:
        # A TRANSIENT failure that outlived its three attempts. The activity
        # composed the finished sentence before raising, so it is returned
        # VERBATIM — the same treatment `unknown_reason` gets, and for the same
        # reason: only the activity knows which failure it met, and completing a
        # sentence here from a fragment would word someone else's cause.
        return activity_reason(exc), {}, {}
    # Carried whole rather than summarised, because they say different things and
    # send the reader to different places: `unreadable` is "git could not be
    # asked" and names OUR outage; `unresolved` names the depth git stopped at,
    # which is what lets a reader choose between raising it and checking the sha.
    unreadable = unreadable_material_refusal(material)
    if unreadable:
        return unreadable, {}, {}
    unresolved = str(material.get("unresolved_reason", ""))
    if unresolved:
        return (
            f"the review checkout does not contain both ends of this change: "
            f"{unresolved}. Nothing was reviewed"
        ), {}, {}
    return "", dict(identity), dict(material)


async def resolve_commits(
    project_id: str, repo_id: str, identity: Mapping[str, Any], commits: list[str],
) -> tuple[set[str], str]:
    """Make the review clone of a repository hold ``commits`` as well — ``(resolvable, refusal)``.

    For a road that has already stood its material up (`stand_up_material`) and needs more commits
    than the two ends of one change: a knowledge review's code tasks each diff from the commit their
    entry was last checked on (KC-2.19). One fetch for all of them, under the identity that first
    call resolved — the same seven arguments every road to `resolve_review_bases` carries. A
    ``refusal`` means nothing could be asked; otherwise ``resolvable`` names the commits git found,
    and a commit missing from it is past the clone's depth or absent from the remote.
    """
    if not commits:
        return set(), ""
    try:
        material = await workflow.execute_activity(
            "resolve_review_bases",
            args=[
                project_id, repo_id, str(identity.get("remote", "")), list(commits),
                str(identity.get("owner_id", "")), str(identity.get("provider", "")),
                str(identity.get("provider_repo_id", "")),
            ],
            start_to_close_timeout=timedelta(seconds=RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS),
            retry_policy=MATERIAL_RETRY,
        )
    except ActivityError as exc:
        return set(), activity_reason(exc)
    unreadable = unreadable_material_refusal(material)
    if unreadable:
        return set(), unreadable
    return {str(sha) for sha in material.get("resolvable", [])}, ""


__all__ = [
    "MATERIAL_RETRY",
    "identity_outage_refusal",
    "identity_refusal",
    "resolve_commits",
    "stand_up_material",
    "stand_up_material_at_fork",
    "unreadable_material_refusal",
]
