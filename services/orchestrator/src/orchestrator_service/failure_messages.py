"""How a failure is worded for the person who reads it: the cause, its root, and the next step.

Shared by workflows and activities alike, which is why it sits at the package root and not under
``workflows/`` — an activity that imports a workflow module drags the workflow into the activity
worker (RF-3.1, gated by ``test_no_activity_reaches_a_workflow``). Pure functions only — no
activity imports, no I/O — so a workflow module imports it without the sandbox pass-through.
"""

from __future__ import annotations

import re

from temporalio.exceptions import ApplicationError

#: Temporal's failure converter stamps a raised ``grpclib.GRPCError`` as
#: ``GRPCError: (<Status.FAILED_PRECONDITION: 9>, 'no agent connected …', None)``
#: — a Python repr, fine in a log and unreadable in a chat bubble. The only part
#: a person needs is the server's own sentence.
_GRPC_REPR = re.compile(
    r"^GRPCError:\s*\(<Status\.[A-Z_]+:\s*\d+>,\s*(?P<quote>['\"])(?P<msg>.*?)"
    r"(?P=quote)\s*,.*\)$",
    re.DOTALL,
)


def exception_said(exc: BaseException) -> str:
    """What ``exc`` says — or, when it says nothing, what it IS.

    For an exception raised INSIDE an activity and recorded as data (``"error": …``). Several
    stringify to the empty string — ``asyncio.QueueFull()``, ``TimeoutError()``,
    ``asyncio.CancelledError()`` — and a job record reading ``Parse error: `` is a failure with
    no stated cause, which is how the review load world's analysis was reported (ADR-169).
    A message that exists is kept word for word: the raiser phrased it for this failure.
    """
    said = str(exc).strip()
    return said or f"{type(exc).__name__} (an exception with no message)"


def activity_reason(exc: BaseException) -> str:
    """The activity's own failure message, not Temporal's wrapper.

    ``ActivityError`` stringifies to "Activity task failed", which tells an
    operator nothing; the message the activity raised (e.g. the SonarQube
    pre-flight's "…status=DB_MIGRATION_NEEDED… run the migration…") is on its
    cause. Surfacing that is the whole point of showing an error at all — in an
    analysis error list, or in the chat row that tells a user why their turn
    never started.

    An ``ApplicationError`` the WORKFLOW raised itself is the opposite shape:
    it carries the explanation and chains the anonymous wrapper as its cause
    (``raise ApplicationError("…rebuild the worker…") from activity_failure``).
    Reaching for the cause there would discard the only sentence worth reading
    and print "Activity task failed" — which is the exact failure mode this
    helper exists to prevent, one level up.

    ## What it does NOT do, and the hop it used to stop short of

    It reads the chain NEAREST-FIRST, never deepest-first: the outermost
    explanation wins, because that is the one written for this failure rather
    than for the one underneath it.

    Until 2026-09-10 it took exactly ONE ``__cause__``, which is right for a
    caller awaiting an ACTIVITY and one hop short for a caller awaiting a
    WORKFLOW::

        WorkflowFailureError("Workflow execution failed")
          -> ActivityError("Activity task failed")     <- one hop lands HERE
               -> ApplicationError("…could not read Username…")

    The middle link is the anonymous wrapper this helper exists to skip, so the
    caller was handed the one string the docstring above calls useless.
    Measured on the first live `review_local_changes` run: the activity had
    composed the URL, git's own words and "Nothing was reviewed", and the
    servicer — calling this helper, correctly — reported "Activity task
    failed".
    """
    if isinstance(exc, ApplicationError) and str(exc):
        return str(exc)
    # Nearest-first: the first link that says something IN ITS OWN WORDS. A
    # walk to the deepest cause would prefer the bottom of the chain even when
    # an outer layer explains the failure better, which is the mirror of the
    # defect above rather than a fix for it.
    seen: set[int] = set()
    cause = exc.__cause__
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, ApplicationError) and str(cause):
            return str(cause)
        cause = cause.__cause__
    return str(exc.__cause__) if exc.__cause__ else str(exc)


def human_reason(exc: BaseException) -> str:
    """:func:`activity_reason`, trimmed for a surface a PERSON reads.

    Same underlying message, minus the transport repr wrapped around it. Used
    for chat rows; log lines keep the raw form, where the status code is worth
    having.
    """
    reason = activity_reason(exc).strip()
    match = _GRPC_REPR.match(reason)
    return match.group("msg") if match else reason


#: Marker forge-service stamps on ``FAILED_PRECONDITION`` when the user's OAuth
#: grant is dead and only an interactive re-Connect can revive it (see the
#: forge token-expiry decision: typed reauth end to end).
_REAUTH_MARKER = "forge_reauth_required"

#: Substrings meaning the credential mint never reached a verdict — the forge
#: subsystem was unreachable or broke inside. Nothing is wrong with the user's
#: connection, so pointing them at Settings would send them hunting a
#: non-problem.
_FORGE_INFRA_SUBSTRINGS: tuple[str, ...] = (
    "UNAVAILABLE",
    "DEADLINE_EXCEEDED",
    "ConnectTimeout",
    "Internal Server Error",
    "Too many open files",
    "Connection refused",
    # The credential activity's own wording when forge-service cannot be
    # reached at all (DNS, refused connection, stream cut).
    "unreachable",
)


def credential_failure_hint(credential_error: str, *, retry: str) -> str:
    """The one action that actually resolves *credential_error*.

    Three distinguishable worlds, each with a different owner:
    the grant is dead (user must re-Connect), the forge subsystem is down
    (operator must fix it), or the project simply has no usable forge
    connection (owner must connect one).

    *retry* is what the reader should do once the world is repaired, in this
    road's own words — "run the analysis again", "run the review again". It is
    REQUIRED and has no default on purpose. All three sentences used to end in
    "run the analysis again", which was correct while analyze was the only
    caller and silently wrong the moment the reviewer reused the helper: a
    person reading a review refusal was sent to press a button that is not on
    their page, by a sentence that names the right system and reads
    authoritatively. A default would let the next road inherit that by saying
    nothing.
    """
    if _REAUTH_MARKER in credential_error:
        return (
            f"the forge connection needs to be re-authorised — reconnect it in "
            f"Settings → Git Forges, then {retry}."
        )
    lowered = credential_error.lower()
    if any(needle.lower() in lowered for needle in _FORGE_INFRA_SUBSTRINGS):
        return (
            f"forge-service did not answer — check that it is healthy, then "
            f"{retry}."
        )
    return (
        f"check the forge connection of the project owner in Settings → Git "
        f"Forges, then {retry}."
    )


#: git's words for a forge that ANSWERED and refused — what a private repository
#: says to an anonymous request. This is the one failure a credential that could
#: not be minted can cause, so only these words make the mint the root cause.
#: `correct access rights` is git's own pointer at access, printed with every
#: refused read over a transport that has no HTTP status to show.
_REFUSED_BY_THE_FORGE: tuple[str, ...] = (
    "could not read Username",
    "Authentication failed",
    "Access denied",
    "Invalid username or password",
    "Repository not found",
    "you don't have permission",
    "correct access rights",
    "returned error: 401",
    "returned error: 403",
    "returned error: 404",
)

#: git's words for a failure that came before any connection to the forge
#: existed: the name did not resolve, or the connection was refused, timed out
#: or had no route.
#:
#: Not ``TRANSIENT_REMOTE_ERROR_PATTERNS`` (``ai_council_shared.git_http``):
#: that list answers "worth one more attempt", so it holds the auth-shaped
#: ``could not read Username`` beside the network's words.
_NO_CONNECTION_MADE: tuple[str, ...] = (
    "Could not resolve host",
    "Temporary failure in name resolution",
    "Failed to connect to",
    "Connection timed out",
    "Connection refused",
    "Network is unreachable",
    "No route to host",
)

#: Council's own words for a git it stopped because it had not finished:
#: ``git <verb> timed out after Ns`` (``review_material``, ``review_checkout``,
#: ``git_branches``) and ``Operation timed out after Ns`` (``clone_repo``).
_STALLED: tuple[str, ...] = ("timed out after",)


def _said(reason: str, wordings: tuple[str, ...]) -> bool:
    lowered = reason.lower()
    return any(wording.lower() in lowered for wording in wordings)


def root_cause_lines(*, reason: str, credential_error: str, retry: str) -> list[str]:
    """The lines after git's own that name the cause and who repairs it.

    **What it does not do.** It judges from git's WORDS — they are all that
    reaches the composer. A refusal worded otherwise than ``_REFUSED_BY_THE_FORGE``
    is not blamed on the credential: the mint's failure is still printed, as a
    fact of the attempt, and the reader connects them. It does not know whether
    the repository is public; the mint's own sentence says so when forge-service
    knows. And it adds nothing when no credential failed: git's line then names
    what broke.

    **The rule.** Every road that can reach a repository anonymously shares one
    trap: the fallback keeps public projects working and, on a private one, lets
    git's ``could not read Username`` stand as the failure — which reads as the
    user's own grant being dead no matter what actually broke. So a failed mint
    is named as the ROOT CAUSE of a refusal. Of a refusal only: a missing
    credential cannot stop a connection, stall a transfer or cut a pack short.
    Measured on keycloak 2026-09-29, where every failure after a failed mint was
    blamed on it: !53281 could not connect to github.com and !53284's fetch hung
    until Council's five-minute ceiling, and both sent the reader to Settings →
    Git Forges, where nothing was wrong.
    """
    if not credential_error:
        return []
    if _said(reason, _REFUSED_BY_THE_FORGE):
        return [
            "Root cause: forge credentials were unavailable, so the repository was "
            "accessed without authentication (which only works for public "
            f"repositories). The credential mint reported: {credential_error}",
            f"Next step: {credential_failure_hint(credential_error, retry=retry)}",
        ]
    lines: list[str] = []
    if _said(reason, _NO_CONNECTION_MADE):
        lines = [
            "Root cause: git could not connect to the forge at all — the name did "
            "not resolve, or the connection was refused, timed out or had no "
            "route. Nothing is authenticated before a connection exists, so the "
            "forge connection is not what failed.",
            "Next step: check that this Council installation can reach the forge "
            f"over the network (DNS, firewall, proxy or VPN), then {retry}.",
        ]
    elif _said(reason, _STALLED):
        lines = [
            "Root cause: git did not finish talking to the forge within its time "
            "allowance — the network or the forge stalled. A forge refusing an "
            "anonymous request answers at once, so the forge connection is not "
            "what failed.",
            "Next step: check that this Council installation reaches the forge "
            f"over the network without stalls (DNS, firewall, proxy or VPN), then {retry}.",
        ]
    lines.append(
        "The credential mint failed in the same attempt too, so the repository "
        "was read without authentication; that explains only a refusal from a "
        f"private repository, and this failure is not one. It reported: {credential_error}",
    )
    return lines


def review_checkout_refusal(*, reason: str, credential_error: str = "") -> str:
    """Cause 6 of `_equip_for_sight`, composed once for both paths.

    A transient failure that outlives its attempts is raised by
    `resolve_review_bases` and a settled one comes back as data, so the sentence
    is built in two different places. Composing it here means a reader cannot
    tell them apart — and must not need to, because the repair is identical.

    The retry verb is fixed rather than a parameter: there is exactly one road
    through this refusal, and naming it here is what keeps "run the analysis
    again" from leaking onto a review page.
    """
    lines = [
        f"Council could not build the review checkout: {reason}. "
        f"Nothing was reviewed",
    ]
    lines.extend(root_cause_lines(
        reason=reason, credential_error=credential_error, retry="run the review again",
    ))
    return "\n".join(lines)


def clone_failure_message(
    *, subject: str, reason: str, credential_error: str = "", retry: str,
) -> str:
    """Compose the clone/fetch failure a PERSON reads on the analysis page.

    ``reason`` is the git-level error the activity reported. On its own that
    is a symptom: when the credential mint failed earlier in the same attempt,
    the repository was accessed anonymously, and a private remote then answers
    with something that reads like an authentication problem
    (``could not read Username``) no matter what actually broke. Naming the
    credential failure as the cause — and who can fix it — is the difference
    between "reconnect your GitLab" and "restart forge-service". Unless git
    never connected to the forge at all: then the network is the cause, and
    :func:`root_cause_lines` says so instead.

    ``subject`` names the step ("Project root preparation for project <id>").
    """
    lines = [f"{subject} failed: {reason}"]
    lines.extend(root_cause_lines(
        reason=reason, credential_error=credential_error, retry=retry,
    ))
    return "\n".join(lines)


def branch_refresh_failure_message(
    *, repo: str, failures: list[str], credential_error: str = "",
) -> str:
    """The row a branch pass writes for a repository whose forge it could not read (defect E).

    It is an ERROR, not a state, because of what happens next: the sweep reads the clone, so
    this pass swept the branches as Council last read them and reported them as current. The
    consequence is stated in the sentence for that reason. The credential root cause is
    composed exactly as the clone road composes it (``clone_failure_message``), because the trap
    is the same one: a mirror that ran without a credential fails on a private forge with git's
    auth-shaped words, whatever actually broke.
    """
    return clone_failure_message(
        subject=f"Reading the branches of {repo or 'the repository'} from its forge",
        reason=(
            f"{'; '.join(failures)} — this pass swept its branches as Council last read them"
        ),
        credential_error=credential_error,
        retry="re-read the branches",
    )


def merge_request_refresh_failure_message(*, repo: str, failures: list[str]) -> str:
    """The row a branch pass writes when it could not follow the merge requests from forks (ADR-181).

    An ERROR for the same reason as :func:`branch_refresh_failure_message`: the sweep that follows
    reads the clone, so every merge request opened from a fork stays as Council last read it — and
    one opened since cannot be reviewed at all, because its line does not exist.

    **No credential root cause, unlike the branches' sentence.** It is written only when the
    branch mirror of the same pass READ the forge (a repository it could not read gets the branch
    sentence alone), so the heads failed with the access the branches succeeded with; and a listing
    the forge refused carries forge-service's own words. Measured on keycloak 2026-09-28: the
    push-credential mint failed ("the GitHub App installation cannot reach keycloak/keycloak"), the
    anonymous mirror read every branch, and a batch of heads failed on a race in git — blaming the
    credential sent the reader to install an App that would have changed nothing.
    """
    return (
        f"Reading the merge requests opened from forks into {repo or 'the repository'} failed: "
        f"{'; '.join(failures)} — they stay as Council last read them, and one opened since "
        "cannot be reviewed"
    )
