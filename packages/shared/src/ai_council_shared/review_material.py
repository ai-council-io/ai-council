"""The repository Council fetches for a review, and what it could not reach.

**What this does NOT do**, first, because both limits follow from the design and
neither is visible from the name:

* It does not fetch a ref by NAME. Callers name commits, because a review's
  subject is two immutable ends — a name re-pointed between the fetch and the
  read would change the subject without changing the answer.
* It does not clean up. The material root is a :class:`~ai_council_shared.staging.StagingArea`
  path and removal belongs to that area, which already refuses a candidate
  outside its own root; a second remover here would be a second answer to "may
  this path be deleted", on a volume holding every project's clone.
* It does not accept a directory. :func:`ensure_material` takes the AREA and
  composes the path, so materialising into the analysis clone is unconstructible
  rather than forbidden — see its docstring for why a rule would not have held.
* It does not hold a root against git run by anything else. Runs that share a root
  take turns on its lock file (:data:`MATERIAL_LOCK_NAME`, an advisory ``flock``),
  which binds only writers that come through :func:`ensure_material` — every
  Council writer today — on hosts that see the volume as a local filesystem.

## Why review has its own tree

`changed_files` and `diff_hunks` are git commands and need a `repo_dir`. Two
neighbouring trees exist and neither will do:

    the ANALYSIS clone   Council-managed root; production has already met
                         "target directory exists and is not a git repo", and a
                         second clone operation once saw a partial repository
                         with no readable HEAD and rmtree'd a live clone. It is
                         also not where an agent's cwd belongs.
    an EXPORTED tree     `export_tree` uses `git archive`, which produces content
                         and no `.git`, so no git command can run inside it.

There is a cheaper-looking fourth option — READ the analysis clone to answer "do
we hold this sha", which the design already permits for a path list — and it is
the dangerous one.

**The probe must name where it is run, and that is not a formality**: two
sessions measured this and got 58 and 41 from the same directory. Run it INSIDE
a container that mounts `/projects`::

    ls /projects >/dev/null 2>&1 && echo mounted || echo absent   # <- the control
    n=0; for p in /clones/*/*/.git; do [ -e "$p" ] && n=$((n+1)); done; echo "$n"
    s=0; for p in /clones/*/*/.git; do [ -f "$p/shallow" ] && s=$((s+1)); done; echo "$s"

Measured 2026-09-02, both vantage points, same `/clones`::

                              in a container      on the host
    /projects                 mounted             ABSENT
    clones with .git          58                  41
    carrying .git/shallow      6                   6   huge-crm, TabKit,
                                                       big-crm, ai-council,
                                                       v2rayN, stt_salute
    of those 6, symlinked      0                   -

All 84 depth-2 symlinks point at `/projects/<name>`, a CONTAINER path — a
local-provider repository is a symlink into the developer's own working tree. On
the host every one of them dangles, so `[ -e ]` skips it and `-L` cannot follow
it either. `find -L` is therefore NOT a self-carrying control: it answers 58 in
the container and 41 on the host, so a reader who runs it outside would conclude
this paragraph is wrong and see no reason why.

So the denominator depends on the question and both answers are right: 6 of 41
(14.6%) of Council's OWN clones, 6 of 58 (10.3%) of everything review could be
asked about.

A shallow clone answers `cat-file -e` with "absent" for a commit the remote
plainly has, which is the exact confusion this module exists to remove — and
review may not deepen that clone, because it belongs to analysis. So the reading
is silently wrong on 6 repositories including this project's own. That is worse
than uniformly wrong: unanimity reads as a broken instrument and invites a second
look, a 90% answer reads as a finding and gets acted on.

The same measurement supplies a SECOND, independent reason: for those 17, "the
analysis clone" IS the developer's live working tree, moving under the reader and
not Council's to depend on. Even at zero shallow clones the reading would be
wrong.

The design document says the analysis copy is shortened (`--depth=N`) as though
that were universal; it is true of a seventh of Council's own clones, and the
argument survives the correction.

## The three answers, and the middle one is why this module exists

    resolvable            git found the commit
    unresolved_reason     git looked as deep as it was allowed and did not
    unreadable_reason     git could not be asked at all

A base absent from the remote and a base merely deeper than the fetch are the
SAME empty answer from `cat-file`, and only the second is fixed by trying harder.
So the refusal names the depth it stopped at: "not found" sends a reader to check
the sha, "not found within N commits" lets them choose between raising N and
checking the sha, and they cannot choose without the number.

An EMPTY ``unreadable_reason`` means git answered — the same load-bearing
emptiness `BranchReport.unreadable_reason` already carries in this package, for
the same reason.
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from ai_council_shared.git_branches.fork_point import ForkPoint, review_fork_point
from ai_council_shared.git_branches.runner import spawn_git
from ai_council_shared.git_http import (
    GIT_TOKEN_ENV,
    GIT_USER_ENV,
    credential_helper_args,
    identity_url_rewrite_args,
)
from ai_council_shared.merge_request_lines import fork_shares_the_host
from ai_council_shared.staging import StagingArea
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout

logger = logging.getLogger(__name__)

#: A fetch crosses the network, so it cannot share the 30-second plumbing budget
#: `git_branches.runner.run_git` uses — that one is deliberately short because a local
#: `rev-list` that hangs is broken rather than slow. Deepening a large history
#: over a slow forge is neither.
#:
#: PUBLIC so the Temporal activity that runs this spends the SAME object as its
#: `start_to_close_timeout`. Two literals are two caps and they drift, which is
#: the whole subject of the budget convention.
#:
#: Named `*_TIMEOUT_SECONDS` and NOT `*_BUDGET_S`, deliberately and not to dodge
#: a gate: the `*_BUDGET_S` suffix opts a constant into
#: `test_activity_budget_deadlines.py`, which requires three things of anything
#: wearing it — the value exceeds the generic 120 s gRPC default, an activity
#: opens a stub with `deadline_for_budget(it)`, and a workflow spends it. Nothing
#: here opens a gRPC stub at all: this budget is spent on `git`. The suffix would
#: assert two falsehoods. `PROVISION_TIMEOUT_SECONDS` is the existing precedent
#: for the same shape.
REVIEW_MATERIAL_TIMEOUT_SECONDS = 300.0

#: How far the first fetch reaches. A review's base is usually the branch point,
#: which is near the tip; starting deep would pay for history no review reads.
#: How long a CALLER may wait for a base-resolution to come back.
#:
#: The third rung of a ladder whose first two are the fetch itself
#: (`REVIEW_MATERIAL_TIMEOUT_SECONDS`) and Temporal's allowance for the activity
#: (`RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS`, in the orchestrator, one margin
#: above the fetch). Each rung must outlive the one below it, or the shorter cap
#: fires and reports a timeout that names the wrong layer.
#:
#: It lives HERE rather than beside the Temporal cap because it has TWO readers in
#: two services — the orchestrator servicer that awaits the workflow, and whatever
#: calls `ResolveReviewBases` and must derive its transport deadline. A gateway
#: cannot import an orchestrator module, so a copy on that side was the only
#: alternative, and a copy is the second cap this whole ladder exists to prevent.
def resolve_bases_wait_seconds() -> float:
    """The whole-call ceiling, two margins above the fetch it wraps.

    TWO margins, not one: the first buys Temporal room above the activity, the
    second buys the caller room above Temporal. Written as arithmetic on the one
    constant rather than as 360, so raising the fetch bound moves every rung.

    Every layer above reads it rather than restating it: api-gateway's transport
    deadline (`routes/review.py`, ``deadline_for_budget`` of this), mcp-server's
    client (`gateway_client.BASES_READ_TIMEOUT_SECONDS`, one rung more), and the
    scoped nginx location for `.../review-bases` (`ui/nginx-server-common.conf`,
    600 s) — the one layer that cannot import it, so a gate compares them.
    """
    return REVIEW_MATERIAL_TIMEOUT_SECONDS + 2 * _RUNG_MARGIN_SECONDS


#: One rung of the ladder above. Named so the arithmetic reads as a decision
#: rather than as two anonymous thirties.
_RUNG_MARGIN_SECONDS = 30.0

DEFAULT_INITIAL_DEPTH = 50

#: The file inside a material root that runs sharing the root take turns on. Every knowledge-
#: review slot of a project materialises the same root, and the slots start together; git keeps
#: no turn of its own between two `remote set-url` (the config lock refuses the second) or two
#: fetches (`shallow.lock`). Measured 2026-10-13: four parallel `set-url` on one repository, 53
#: of 120 calls refused. Inside the root so the stale-material sweep removes it with the root;
#: never a git `*.lock`, which `clear_git_debris` would treat as debris.
MATERIAL_LOCK_NAME = ".council-material.lock"

#: How often a run waiting for its turn asks again. The holder's fetch takes seconds to minutes.
_TURN_POLL_SECONDS = 0.2

#: How far deepening may go before the run says so. Bounded rather than
#: unlimited: an unbounded deepen on a wrong sha walks the whole history and
#: reports the same refusal a hundred times slower.
DEFAULT_DEEPEN_LIMIT = 5000


@dataclass(frozen=True)
class GitCredential:
    """A short-lived clone credential, or the absence of one.

    Both halves or neither: half a credential is not a credential, and emitting
    the helper alone would DISABLE an operator's ambient auth for a public
    repository that legitimately relies on it — the reasoning
    `credential_helper_args` already carries, restated here because this type is
    what callers see.
    """

    username: str = ""
    token: str = ""

    @property
    def usable(self) -> bool:
        return bool(self.username and self.token)


@dataclass(frozen=True)
class MaterialAccess:
    """How the review clone reaches what it fetches, beyond the remote's address.

    ``creds`` is the remote's credential, or none for a public repository. ``head_remote`` is a
    second repository that holds the head when the remote does not: a merge request's fork, for a
    forge that keeps no ref for the head in the target (Bitbucket, ADR-213). It is asked only for
    commits the remote did not serve, and only when it sits on the remote's own host — the
    credential is the remote's, and sent anywhere else it would be handed to whoever answers.
    """

    creds: GitCredential | None = None
    head_remote: str = ""


@dataclass(frozen=True)
class _Reach:
    """What every network command of one materialisation carries (ADR-025).

    The credential, and every URL it may touch pinned to itself, so an ambient ``insteadOf`` cannot
    re-route a fetch — naming ``origin`` is no immunity: git rewrites the URL the name resolves to.
    ``head_remote`` is empty when none was given or it was refused for its host.
    """

    creds: GitCredential | None
    pins: tuple[str, ...]
    head_remote: str

    @classmethod
    def of(cls, remote: str, access: MaterialAccess) -> _Reach:
        head = access.head_remote
        if head and not fork_shares_the_host(head, remote):
            logger.warning(
                "the review clone does not fetch from %s: it is not on the host of %s, whose "
                "credential it carries", head, remote,
            )
            head = ""
        return cls(creds=access.creds, pins=tuple(u for u in (remote, head) if u), head_remote=head)

    def argv(self) -> list[str]:
        """What goes between ``git`` and the verb: the pins, then the credential helper."""
        creds = self.creds
        helper = credential_helper_args(creds.username, creds.token) if creds else []
        return [*identity_url_rewrite_args(*self.pins), *helper]

    def env(self) -> dict[str, str] | None:
        """The environment the helper reads the credential from; ``None`` keeps the inherited one."""
        creds = self.creds
        if not (creds and creds.username and creds.token):
            return None
        return {**os.environ, GIT_USER_ENV: creds.username, GIT_TOKEN_ENV: creds.token}

    @property
    def sources(self) -> tuple[str, ...]:
        """Where a commit is asked for, in order: the remote, then the head's own repository."""
        return ("origin", self.head_remote) if self.head_remote else ("origin",)

    @property
    def off_heads_source(self) -> str:
        """Where a commit no head of the remote contains is deepened from."""
        return self.head_remote or "origin"


@dataclass(frozen=True)
class MaterialClone:
    """What one materialisation reached, and what stopped it.

    The three fields are three different facts and none is derivable from
    another: ``resolvable`` empty with both reasons empty means the caller
    wanted nothing.
    """

    resolvable: frozenset[str]
    #: Named commits git looked for and did not find within the depth reached.
    #: Carries the depth, because the number decides the reader's next action.
    unresolved_reason: str = ""
    #: Non-empty only when git could not be asked — a refused remote, a missing
    #: binary, a timeout. EMPTY means git answered.
    unreadable_reason: str = ""
    #: Whether the initial depth had to be exceeded. Reported rather than
    #: inferred from a count: a caller tuning `initial_depth` needs to know it
    #: was too small even when the deepening succeeded.
    deepened: bool = False
    #: Where the branch left its base, when the caller asked (`fork_of`); ``None`` when it did
    #: not. A fork the clone could not reach within the limit keeps ``needs_history`` and says
    #: how deep it went, so the reader can tell "no such point" from "not dug far enough".
    fork: ForkPoint | None = None


async def _run(
    repo_dir: Path | None,
    *args: str,
    reach: _Reach | None = None,
) -> tuple[int, str]:
    """One git command on the network budget. Returns ``(rc, stderr)``.

    A command that crosses the network carries *reach*: its URLs pinned against an ambient
    ``insteadOf`` (ADR-025), and its credential as a credential HELPER plus two environment
    variables, never in the URL and never in argv: a token in the remote URL survives in
    `.git/config` after the fetch, and one in argv is readable from `/proc` by anything on the
    box. The same shape the VM-side clone uses, for the same reason — this is the second consumer
    of that decision, not a new one.

    Goes through `git_branches.runner.spawn_git` rather than spawning here: that is
    the single site every Council-side git process starts from, so the
    safe-directory flags cannot be forgotten by a new module. A derived gate
    fails the build on a bare call site, and this module would have been one.
    """
    prefix = ("-C", str(repo_dir)) if repo_dir is not None else ()
    try:
        proc = await spawn_git(
            *(reach.argv() if reach else ()), *prefix, *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=reach.env() if reach else None,
        )
    except OSError as exc:
        return 127, f"git is not runnable: {exc}"
    budget = bounded_timeout(REVIEW_MATERIAL_TIMEOUT_SECONDS)
    async with reaped(proc):
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=budget)
        except TimeoutError:
            return 124, f"git {args[0] if args else ''} timed out after {budget}s"
    return proc.returncode or 0, stderr.decode("utf-8", "replace").strip()


async def _resolves(repo_dir: Path, sha: str) -> bool:
    """Whether this repository holds *sha* as a commit.

    `cat-file -e` exits non-zero both for "absent" and for "not a repository",
    which is why the caller establishes the repository first and reads this only
    afterwards.
    """
    rc, _ = await _run(repo_dir, "cat-file", "-e", f"{sha}^{{commit}}")
    return rc == 0


async def ensure_material(
    area: StagingArea,
    *segments: str,
    remote: str,
    wanted: Sequence[str],
    access: MaterialAccess | None = None,
    initial_depth: int = DEFAULT_INITIAL_DEPTH,
    deepen_limit: int = DEFAULT_DEEPEN_LIMIT,
    fork_of: tuple[str, str] | None = None,
) -> MaterialClone:
    """Materialise *remote* under ``area.path(*segments)``, deep enough for *wanted*.

    *access* carries the remote's credential and, for a merge request whose head the remote does
    not hold, the fork that does (:class:`MaterialAccess`).

    With ``fork_of=(base_tip, head)`` it also finds where the branch left its base
    (`git_branches.review_fork_point`) and deepens until it can — the answer a branch review
    compares against (ADR-169). Deepening is RELATIVE (``--deepen``) so a clone a previous
    run already dug deep is never cut back, and it is bounded by ``deepen_limit`` like the
    search for a base: a fork further back than that is named with the depth it stopped at.

    Commits the clone already holds are NOT fetched again (ADR-169). A review is dispatched
    in parts and every part runs this prologue; the fetch it used to make unconditionally
    cost a minute a part on production (big-crm, 2026-09-25) for commits already on disk.

    **The path is COMPOSED, never accepted**, and that is the acceptance criterion
    "a review run does not touch the analysis clone" — held by construction rather
    than by a rule somebody must remember. A caller cannot hand this function
    ``repo_tree(clones_dir, project_id, repo_name)``: there is no parameter for a
    directory. `git init` + `fetch` + deepening inside a live analysis clone is
    exactly the shape of the incident behind the separate root — a second clone
    operation once met a partial repository with no readable HEAD and rmtree'd a
    live one, with its `tmp_pack`.

    The same move as `OverlayKey` and `author_finding`'s composed scope: shift
    REACHABILITY rather than add a check, because a check is only as good as the
    next author's attention and this one guards a volume holding every project's
    clone.

    Reuses an existing root rather than re-cloning: a review run is retried, and
    a fresh clone per attempt pays for the whole history again. Runs that share the
    root take turns (:func:`_wait_for_turn`): the slots of one project start
    together, and git refuses a second writer of the same config or shallow file.

    Never raises. Every failure is one of the two reasons on the result, because
    this sits on a path whose product is a review — losing the run over a fetch
    would cost strictly more than reporting what could not be reached.
    """
    # COMPOSED and then CONTAINED, because composing alone is not enough: the
    # area and a project's analysis clone are SIBLINGS under one volume, and
    # `path` uses segments as given, so a `..` walks out of the area into a live
    # clone. Found by the test that went looking for it, not by reading.
    repo_dir = area.path(*segments)
    if area.contain(repo_dir) is None:
        return MaterialClone(
            resolvable=frozenset(),
            unreadable_reason=(
                f"{repo_dir} lies outside the review material area "
                f"({area.root}); the volume it points into holds every "
                f"project's analysis clone"
            ),
        )
    if not wanted:
        # Answered without touching the network, and WITHOUT creating the root:
        # a caller with nothing to resolve has nothing to materialise, and a
        # directory left behind would outlive a run that did no work.
        return MaterialClone(resolvable=frozenset())

    try:
        repo_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return MaterialClone(
            resolvable=frozenset(),
            unreadable_reason=f"could not create the review material root: {exc}",
        )
    turn, reason = await _wait_for_turn(repo_dir)
    if turn is None:
        return MaterialClone(resolvable=frozenset(), unreadable_reason=reason)
    try:
        return await _materialise(
            repo_dir, remote=remote, wanted=wanted, reach=_Reach.of(remote, access or MaterialAccess()),
            initial_depth=initial_depth, deepen_limit=deepen_limit, fork_of=fork_of,
        )
    finally:
        os.close(turn)


async def _wait_for_turn(repo_dir: Path) -> tuple[int | None, str]:
    """Hold *repo_dir* alone: ``(descriptor, "")`` to close when done, or ``(None, reason)``.

    An exclusive ``flock`` on :data:`MATERIAL_LOCK_NAME`, asked without blocking and asked again
    while another run holds it — a blocking ``flock`` would stop the event loop every other
    activity of the worker runs on. The lock dies with its descriptor, so a run that crashed
    holds nothing. A wait longer than the material budget is named, not waited out: Temporal's
    allowance for the activity would end it with no cause.
    """
    path = repo_dir / MATERIAL_LOCK_NAME
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    except OSError as exc:
        return None, f"could not open the review material root's lock {path}: {exc}"
    budget = bounded_timeout(REVIEW_MATERIAL_TIMEOUT_SECONDS)
    deadline = time.monotonic() + budget
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd, ""
        except BlockingIOError:
            if time.monotonic() >= deadline:
                os.close(fd)
                return None, (
                    f"another review run kept the material root {repo_dir} for longer than "
                    f"{budget:.0f}s, so this one could not fetch into it"
                )
            await asyncio.sleep(_TURN_POLL_SECONDS)
        except OSError as exc:
            os.close(fd)
            return None, f"could not lock the review material root {repo_dir}: {exc}"


async def _materialise(
    repo_dir: Path,
    *,
    remote: str,
    wanted: Sequence[str],
    reach: _Reach,
    initial_depth: int,
    deepen_limit: int,
    fork_of: tuple[str, str] | None,
) -> MaterialClone:
    """The body of :func:`ensure_material`, run while this run holds the root."""
    reason = await _ensure_repository(repo_dir, remote=remote)
    if reason:
        return MaterialClone(resolvable=frozenset(), unreadable_reason=reason)

    held = {sha for sha in wanted if await _resolves(repo_dir, sha)}
    if len(held) < len(set(wanted)):
        rc, stderr = await _run(
            repo_dir, "fetch", "--depth", str(max(1, initial_depth)), "origin",
            reach=reach,
        )
        if rc != 0:
            return MaterialClone(
                resolvable=frozenset(),
                unreadable_reason=f"could not fetch {remote}: {stderr}",
            )

    resolved = {sha for sha in wanted if await _resolves(repo_dir, sha)}
    missing = [sha for sha in wanted if sha not in resolved]
    if missing:
        # Before digging through the heads: ask for the commits themselves. A pull request opened
        # from a fork has its head under the forge's own ref only (`refs/pull/<n>/head`), so no
        # depth of the heads ever reaches it (ADR-181) — or, on a forge that keeps no such ref, in
        # the fork alone (ADR-213). Protocol v2 serves any object the remote holds, and a remote
        # that will not serve one by id leaves it to the deepening below.
        resolved |= await _fetch_by_id(
            repo_dir, missing, depth=max(1, initial_depth), reach=reach,
        )
        missing = [sha for sha in wanted if sha not in resolved]
    if not missing:
        fork, fork_deepened, fork_reason = await _find_fork(
            repo_dir, fork_of, resolved=resolved, start=max(1, initial_depth),
            limit=deepen_limit, reach=reach,
        )
        return MaterialClone(
            resolvable=frozenset(resolved), unreadable_reason=fork_reason,
            deepened=fork_deepened, fork=fork,
        )

    deepened, depth, deepen_reason = await _deepen_until(
        repo_dir, missing=missing, resolved=resolved,
        start=max(1, initial_depth), limit=deepen_limit, reach=reach,
    )
    if deepen_reason:
        return MaterialClone(
            resolvable=frozenset(resolved),
            unreadable_reason=deepen_reason,
            deepened=deepened,
        )

    still_missing = sorted(sha for sha in wanted if sha not in resolved)
    unresolved = ""
    if still_missing:
        unresolved = (
            f"not reachable within {depth} commits of the tip: "
            + ", ".join(still_missing)
            + " — raise the depth if the sha is right, or check the sha"
        )
    fork, fork_deepened, fork_reason = await _find_fork(
        repo_dir, fork_of, resolved=resolved, start=max(1, initial_depth),
        limit=deepen_limit, reach=reach,
    )
    return MaterialClone(
        resolvable=frozenset(resolved),
        unresolved_reason=unresolved,
        unreadable_reason=fork_reason,
        deepened=deepened or fork_deepened,
        fork=fork,
    )


async def _find_fork(
    repo_dir: Path,
    fork_of: tuple[str, str] | None,
    *,
    resolved: set[str],
    start: int,
    limit: int,
    reach: _Reach,
) -> tuple[ForkPoint | None, bool, str]:
    """The fork point of ``fork_of``, deepening while the clone is too shallow to see it.

    Returns ``(fork, deepened, unreadable_reason)``. ``fork`` is ``None`` when nothing was
    asked, and also when either end is not in the clone — that refusal is the caller's
    ``unresolved_reason`` already, and a second sentence about the same missing commit
    would only restate it. ``unreadable_reason`` is set when git could not be ASKED (a
    deepen the remote refused), which is ours to fix and not a fact about the branch.

    The steps grow by doubling, as in `_deepen_until`, and their SUM is bounded by
    ``limit``: each ``--deepen`` digs that many commits further than the clone already
    reaches, so a limit on the sum is a limit on how far behind the tips it may look.
    """
    if fork_of is None:
        return None, False, ""
    base_tip, head = fork_of
    if base_tip not in resolved or head not in resolved:
        return None, False, ""
    fork = await review_fork_point(repo_dir, base_tip=base_tip, head=head)
    step = max(1, start)
    dug = 0
    deepened = False
    # An end no head of the remote contains — a fork's pull request head — is deepened by id beside
    # the heads (ADR-181), from the fork when the remote never held it (ADR-213). Asked once: which
    # heads contain a commit does not change while the clone only grows deeper.
    off_heads = await _off_the_heads(repo_dir, fork_of) if fork.needs_history else []
    while fork.needs_history and dug < limit:
        step = min(step, limit - dug)
        rc, stderr = await _run(
            repo_dir, "fetch", f"--deepen={step}", "origin", reach=reach,
        )
        if rc == 0 and off_heads:
            rc, stderr = await _run(
                repo_dir, "fetch", f"--deepen={step}", reach.off_heads_source, *off_heads, reach=reach,
            )
        if rc != 0:
            return fork, deepened, f"could not deepen the review clone: {stderr}"
        dug += step
        deepened = True
        step *= 2
        fork = await review_fork_point(repo_dir, base_tip=base_tip, head=head)
    if fork.needs_history:
        fork = ForkPoint(needs_history=True, reason=(
            f"{fork.reason}; the clone was dug {dug} commits deeper than its tips and the "
            f"point was still not in sight — raise the depth limit ({limit} commits) if "
            f"this branch really is that old"
        ))
    return fork, deepened, ""


async def _fetch_by_id(
    repo_dir: Path,
    shas: Sequence[str],
    *,
    depth: int,
    reach: _Reach,
) -> set[str]:
    """Fetch each of *shas* by its object id; return the ones the clone now holds.

    One fetch per commit rather than one for all: a remote that does not hold ONE of them ends
    the whole fetch with "not our ref", and the others would be lost with it. A review asks for
    two commits at most, so the price is a round trip, not a storm. What the remote did not serve
    is asked of the head's own repository, when there is one (:attr:`_Reach.sources`).

    **What this does NOT do**: tell "the remote does not hold it" from "the remote will not serve
    an id it was not asked for by name" (a protocol-v0 server without
    ``uploadpack.allowReachableSHA1InWant``). Both leave the commit unfetched, and the caller then
    deepens the heads as it always did, so neither answer is lost — only named later, by the
    depth the deepening reached.
    """
    fetched: set[str] = set()
    for source in reach.sources:
        for sha in [sha for sha in shas if sha not in fetched]:
            rc, stderr = await _run(
                repo_dir, "fetch", "--depth", str(max(1, depth)), source, sha, reach=reach,
            )
            if rc != 0:
                logger.info("the review clone could not fetch %s by id from %s: %s", sha, source, stderr)
            elif await _resolves(repo_dir, sha):
                fetched.add(sha)
    return fetched


async def _off_the_heads(repo_dir: Path, commits: Sequence[str]) -> list[str]:
    """The *commits* no remote-tracking head of the clone contains, in the order given.

    Those are what deepening the heads cannot deepen: a fork's pull-request head is held by id
    and hangs from no branch of the remote. A commit git cannot answer about is counted as off
    the heads — deepening it by id costs one fetch, missing it costs the fork point.
    """
    off: list[str] = []
    for sha in dict.fromkeys(commits):
        rc, out, _ = await _git_output(
            repo_dir, "for-each-ref", "--count=1", "--format=%(refname)",
            "--contains", sha, "refs/remotes/origin/",
        )
        if rc != 0 or not out.strip():
            off.append(sha)
    return off


async def _git_output(repo_dir: Path, *args: str) -> tuple[int, str, str]:
    """One LOCAL git read: ``(rc, stdout, stderr)`` on the network budget's reaper."""
    try:
        proc = await spawn_git(
            "-C", str(repo_dir), *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return 127, "", f"git is not runnable: {exc}"
    budget = bounded_timeout(REVIEW_MATERIAL_TIMEOUT_SECONDS)
    async with reaped(proc):
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=budget)
        except TimeoutError:
            return 124, "", f"git {args[0] if args else ''} timed out after {budget}s"
    return (
        proc.returncode or 0,
        stdout.decode("utf-8", "replace"),
        stderr.decode("utf-8", "replace").strip(),
    )


async def _ensure_repository(repo_dir: Path, *, remote: str) -> str:
    """Make *repo_dir* a repository whose ``origin`` is *remote*. Returns a reason.

    `init` + `remote` rather than `clone`: clone refuses a directory that already
    holds anything, and this root legitimately survives between attempts.

    The origin is READ first and written only when it is missing or points
    elsewhere — the usual root is already right, and a write is what takes the
    config lock. The reason names the step that failed: `set-url` used to fall back
    to `add` on any failure, so a config git could not lock was reported as "remote
    origin already exists" (2026-10-13).
    """
    if not (repo_dir / ".git").exists():
        rc, stderr = await _run(repo_dir, "init", "--quiet")
        if rc != 0:
            return f"could not initialise the review material root: {stderr}"

    # The CONFIGURED url, never `git remote get-url`: that answers the URL git has already put
    # through `insteadOf`, so on a machine carrying a rewrite a correct origin reads as another
    # and is written again on every run (ADR-025).
    rc, current, stderr = await _git_output(repo_dir, "config", "--get", "remote.origin.url")
    if rc == 0 and current.strip() == remote:
        return ""
    if rc == 0:
        verb = "set-url"
    elif rc == _NO_SUCH_KEY:
        verb = "add"
    else:
        return f"could not read the review material root's origin: {stderr}"
    rc, stderr = await _run(repo_dir, "remote", verb, "origin", remote)
    if rc != 0:
        return f"could not point the review material root at {remote}: {stderr}"
    return ""


#: `git config --get` exits with this when the key is not set — here, no origin yet; any other
#: failure is a reason of its own.
_NO_SUCH_KEY = 1


async def _deepen_until(
    repo_dir: Path,
    *,
    missing: Sequence[str],
    resolved: set[str],
    start: int,
    limit: int,
    reach: _Reach,
) -> tuple[bool, int, str]:
    """Deepen by doubling until everything in *missing* resolves or *limit* is hit.

    Doubling rather than a fixed step: the distance to a base is unknown, and a
    fixed step turns a distant base into many round trips over the network.
    Mutates *resolved* — the caller keeps whatever was reached even when the rest
    was not, because a refusal about one sha that discards the others makes the
    whole run unusable.
    """
    depth = start
    deepened = False
    while depth < limit:
        depth = min(limit, depth * 2)
        deepened = True
        rc, stderr = await _run(
            repo_dir, "fetch", "--depth", str(depth), "origin", reach=reach,
        )
        if rc != 0:
            return deepened, depth, f"could not deepen the review clone: {stderr}"
        for sha in missing:
            if sha not in resolved and await _resolves(repo_dir, sha):
                resolved.add(sha)
        if all(sha in resolved for sha in missing):
            return deepened, depth, ""
    return deepened, depth, ""


__all__ = [
    "DEFAULT_DEEPEN_LIMIT",
    "DEFAULT_INITIAL_DEPTH",
    "REVIEW_MATERIAL_TIMEOUT_SECONDS",
    "resolve_bases_wait_seconds",
    "MaterialAccess",
    "MaterialClone",
    "ensure_material",
]
