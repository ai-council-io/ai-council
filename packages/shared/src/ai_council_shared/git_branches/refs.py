"""The branches a clone holds: their tips and dates, and which deletions to defer."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from ai_council_shared.git_branches.runner import _REMOTE_HEAD_REF, _REMOTE_NAMESPACE, _is_ancestor, run_git
from ai_council_shared.merge_request_lines import (
    LOCAL_REF_NAMESPACE,
    line_of_local_ref,
    merge_request_number,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BranchRef:
    """One branch and the commit it points at.

    The pair travels together everywhere in this module, and that is deliberate.
    A branch NAME is not a revision git can resolve: in a Council-side clone only
    the checked-out branch has a local head, so ``git merge-base main stable``
    fails with *unknown revision* for 45 branches out of 46 while succeeding for
    the one that happens to be checked out. The tip SHA is read in the same sweep
    and always resolves — see :func:`infer_parent`.
    """

    name: str
    tip_sha: str
    #: When the tip commit was authored into history, canonical UTC
    #: (``%Y-%m-%dT%H:%M:%SZ``). Canonical rather than git's own offset form
    #: because readers compare these as STRINGS — a `+03:00` value sorts after a
    #: `Z` value three hours older, which would put a branch in the wrong side of
    #: any activity window. Empty when git did not report it: unknown, and every
    #: reader is required to treat it as unknown rather than as old.
    tip_committed_at: str = ""
    #: The merge request whose head this line is, or ``0`` for an ordinary branch (ADR-181).
    #: A merge request opened from a fork has no branch in this repository; the branch mirror
    #: keeps its head under ``refs/council/merge-requests/`` and it is reported here as a line of
    #: its own (``pull/<n>``, ``merge-requests/<iid>``). The sweep writes it like a branch and
    #: keeps it out of every history pass — see ``sync_branches._write_branches``.
    merge_request: int = 0


@dataclass(frozen=True)
class BranchReport:
    """What the clone said about its branches, and why if it could not say.

    The two empty cases are DIFFERENT facts and must not share a channel:

    * ``refs`` empty, reason empty — a repository with no commits yet. Valid, and
      ``prepare_project_root`` materialises one on purpose (ADR-046).
    * ``refs`` empty, reason set — git did not answer. Whatever reads this must
      not treat the silence as "this repository has no branches", because acting
      on that archives the knowledge of every branch it has.

    An EMPTY reason is therefore load-bearing: it means git answered. This is the
    same shape ``repo_tree`` already uses in
    this module, and it exists because collapsing the two states is precisely
    what left three projects' branch data frozen for six days (AF-379).
    """

    refs: list[BranchRef]
    unreadable_reason: str = ""


async def list_branches(repo_dir: Path) -> BranchReport:
    """Every branch visible in the clone, local heads and ``origin/*`` merged.

    Both are needed, and which one carries the truth depends on how the
    repository got here:

    * A Council-side clone of a forge project checks out ONE branch — every other
      branch exists only under ``refs/remotes/origin``. Reading local heads alone
      would see a single branch on a repository with fifty.
    * A ``local`` provider repository is a symlink to the user's own working
      tree, where the local heads are the real thing and there may be no remote
      at all.

    When a branch has both refs, the one that is NOT BEHIND the other wins. The
    naive "local always wins" was wrong for exactly one branch and wrong badly:
    the branch Council has checked out, whose local ref `git fetch` never moves.
    Its recorded tip then froze at whatever the last checkout left, so merges
    into the default branch were invisible and overlay diffs were measured
    against a commit the branch had left (D10).

    Local still wins when it is ahead or diverged — a `local` provider
    repository is a symlink to the user's working tree, where unpushed commits
    are the truth. ``origin/HEAD`` is skipped — it is a symbolic alias for the
    default branch, not a branch.

    The heads the branch mirror keeps for merge requests from forks (ADR-181) are reported too,
    each as the line ``pull/<n>`` / ``merge-requests/<iid>`` with ``merge_request`` set. A branch
    of the same name wins and the line is left out with a log line: the name is the repository's
    own, and two refs under one name would be one node in the graph.

    Returns an empty :class:`BranchReport` for a repository with no commits yet,
    which is a valid state: ``prepare_project_root`` materialises a freshly-cloned
    empty repository on purpose (ADR-046). When git could not answer AT ALL the
    report carries git's own sentence instead — see :class:`BranchReport`.
    """
    found: dict[str, str] = {}
    committed: dict[str, str] = {}
    #: Only the FIRST refusal is kept. Once git declines a repository it declines
    #: every read in it, so the second sentence is the same sentence; keeping both
    #: would make the record read like two independent faults.
    unreadable = ""

    rc, out, err = await run_git(
        repo_dir, "for-each-ref",
        "--format=%(refname)\t%(objectname)\t%(committerdate:iso-strict)",
        "refs/remotes/origin",
    )
    if rc != 0:
        unreadable = err or f"git for-each-ref exited {rc} with nothing to say"
    if rc == 0:
        for ref, sha in _parse_refs(out):
            if ref == _REMOTE_HEAD_REF or not ref.startswith(_REMOTE_NAMESPACE):
                continue
            found[ref[len(_REMOTE_NAMESPACE):]] = sha
        for ref, date in _parse_ref_dates(out).items():
            if ref.startswith(_REMOTE_NAMESPACE):
                committed[ref[len(_REMOTE_NAMESPACE):]] = date

    rc, out, err = await run_git(
        repo_dir, "for-each-ref",
        "--format=%(refname:short)\t%(objectname)\t%(committerdate:iso-strict)",
        "refs/heads",
    )
    if rc != 0 and not unreadable:
        unreadable = err or f"git for-each-ref exited {rc} with nothing to say"
    if rc == 0:
        local_dates = _parse_ref_dates(out)
        for name, sha in _parse_refs(out):
            remote_sha = found.get(name)
            if remote_sha and remote_sha != sha and await _is_ancestor(
                repo_dir, sha, remote_sha,
            ):
                # The local head is BEHIND: this is the branch Council checked
                # out, and `git fetch` does not move a checked-out ref. Keeping
                # it would report the default branch at a commit it left long
                # ago — which is how merges into it became invisible and every
                # overlay diff was measured against a stale base (D10, found
                # live 2026-08-02 after it had hidden behind analyses that
                # checked out and made the two agree again).
                continue
            # Otherwise the local head wins: for a `local` provider repository
            # the working tree is the truth, and unpushed commits must not be
            # discarded. Diverged refs land here too — neither is behind, and
            # dropping the local one would hide real work.
            found[name] = sha
            # The date travels with the SHA that won, or the two disagree the
            # moment a local head and its remote point at different commits.
            if name in local_dates:
                committed[name] = local_dates[name]

    merge_requests: dict[str, int] = {}
    rc, out, err = await run_git(
        repo_dir, "for-each-ref",
        "--format=%(refname)\t%(objectname)\t%(committerdate:iso-strict)",
        LOCAL_REF_NAMESPACE,
    )
    if rc != 0 and not unreadable:
        unreadable = err or f"git for-each-ref exited {rc} with nothing to say"
    if rc == 0:
        line_dates = _parse_ref_dates(out)
        for ref, sha in _parse_refs(out):
            line = line_of_local_ref(ref)
            if not line:
                continue
            if line in found:
                logger.warning(
                    "%s: a branch named %r exists, so the head of merge request !%d kept under "
                    "%s is not reported as a line of its own",
                    repo_dir, line, merge_request_number(line), ref,
                )
                continue
            found[line] = sha
            merge_requests[line] = merge_request_number(line)
            if ref in line_dates:
                committed[line] = line_dates[ref]

    return BranchReport(
        refs=[
            BranchRef(
                name=n, tip_sha=s, tip_committed_at=committed.get(n, ""),
                merge_request=merge_requests.get(n, 0),
            )
            for n, s in sorted(found.items())
        ],
        # A repository that answered some refs is not unreadable, whatever the
        # other namespace said: a clone with no `origin` remote at all is the
        # ordinary shape of a `local` project.
        unreadable_reason="" if found else unreadable,
    )


def deletions_to_defer(
    unseen: Iterable[str],
    *,
    unmirrored: Iterable[str],
    deletions_deferred: str,
    merge_request_lines: Iterable[str] = (),
    merge_request_lines_unvouched: str = "",
) -> set[str]:
    """Of the branches a sweep did not see in its clone, the ones nobody may call gone yet.

    ONE rule for both sides of the sweep seam (ADR-167): graph-service marks deleted only what
    this leaves out, and the orchestrator's vanished-branch rescue asks git only about the same
    remainder, so the two cannot disagree about which branch vanished.

    ``deletions_deferred`` is a REASON the mirror cannot vouch at all — it has not listed the
    forge for this clone yet, or its record is unreadable — and then every unseen branch waits.
    Otherwise only the forge heads the mirror has not fetched yet (``unmirrored``) wait. A local
    repository passes neither: its heads are the truth, and it has no mirror to wait for.

    Merge-request lines (ADR-181) have a mirror of their own, and its record is a separate fact:
    ``merge_request_lines_unvouched`` is a reason THAT mirror cannot vouch — it has not listed the
    forge's merge requests for this clone — and then every unseen line among
    ``merge_request_lines`` waits, while ordinary branches are judged as before.
    """
    missing = set(unseen)
    if deletions_deferred:
        return missing
    waiting = missing & set(unmirrored)
    if merge_request_lines_unvouched:
        waiting |= missing & set(merge_request_lines)
    return waiting


def _parse_refs(out: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for line in out.splitlines():
        name, _, rest = line.partition("\t")
        sha, _, _date = rest.partition("\t")
        if name and sha:
            rows.append((name.strip(), sha.strip()))
    return rows


def _parse_ref_dates(out: str) -> dict[str, str]:
    """``{ref: canonical UTC instant}`` from a three-column ``for-each-ref`` dump.

    Kept apart from :func:`_parse_refs` so the date is optional at every call
    site: a git that will not report ``committerdate`` costs the activity window
    its input, never the branch list itself.
    """
    dates: dict[str, str] = {}
    for line in out.splitlines():
        name, _, rest = line.partition("\t")
        _sha, _, raw = rest.partition("\t")
        canonical = _canonical_instant(raw.strip())
        if name and canonical:
            dates[name.strip()] = canonical
    return dates


def _canonical_instant(raw: str) -> str:
    """Git's ``iso-strict`` output as canonical UTC, or ``""`` if unreadable."""
    if not raw:
        return ""
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def checked_out_branch(repo_dir: Path) -> str:
    """The branch this working tree is ON, or ``""`` if there is none.

    Not a cosmetic question. Whatever is checked out is what analysis reads, so
    it is what the BASE graph describes — and for a local project that is the
    user's own working copy, sitting on whichever branch they happen to be on,
    not necessarily the repository's default branch (ADR-061 B4.5).

    Assuming the default instead makes two things silently wrong: the branch
    that IS the base gets an overlay of its difference from a base it already
    is, and a reader on the real default branch gets no overlay at all and is
    served the base graph — which describes someone else's branch.

    A detached HEAD returns ``""``: it is a commit, not a branch, and naming it
    would invent a branch that does not exist.
    """
    rc, out, _ = await run_git(repo_dir, "symbolic-ref", "--quiet", "--short", "HEAD")
    if rc != 0:
        return ""
    return out.strip()
