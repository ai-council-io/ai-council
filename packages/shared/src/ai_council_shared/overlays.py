"""Identity of a graph overlay (ADR-061 §5).

Shared because two services need the same answer and a second copy of a format
string is a drift waiting to happen: graph-service builds the id when it writes
and reads an overlay, api-gateway builds it when it tears one down after a task
is deleted. If those two ever disagreed the teardown would miss, and an overlay
outliving its task is a picture of code nobody has, served to whoever reads that
branch.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Separator inside a synthetic overlay project id.
OVERLAY_MARK = "::overlay/"


@dataclass(frozen=True)
class OverlayKey:
    """What an overlay is keyed on, produced by a builder in this module.

    **What this does NOT do.** It does not make the wrong key unconstructible:
    ``OverlayKey(task_id)`` is legal Python anywhere. What it removes is the
    accidental case — passing a bare string that LOOKS like a key — which is the
    one that actually happened. Deliberately wrapping a raw id still reaches the
    old defect, and no type can stop that; measured 2026-09-01, no call site
    outside this module constructs one (0 of 0, the search finding its own two
    uses in here as its control).

    A type rather than a string, and that is the whole point of it. Three call
    sites built a task overlay's id; two passed ``task_overlay_key(task_id)`` and
    the third passed the RAW task id, so the teardown addressed
    ``{pid}::overlay/{tid}`` while the writer used ``{pid}::overlay/task/{tid}``.
    `DELETE_PROJECT_DATA_BATCH` matches the scope EXACTLY, so the delete hit a
    scope that had never held a node and reported success.

    The module's docstring already warned that a second copy of the FORMAT would
    drift. It did not warn about this, because nothing was copied — what diverged
    was what callers PASSED IN. A type closes that: the divergence stops being
    something attention has to catch and becomes something the language refuses.
    """

    value: str


def _require_key(key: object) -> OverlayKey:
    if not isinstance(key, OverlayKey):
        raise TypeError(
            "an overlay key must come from a builder in this module and be an "
            f"OverlayKey, not {type(key).__name__} — a hand-spelled key carries "
            "no guarantee that it tracks the builder",
        )
    return key


def overlay_project_id(project_id: str, overlay_key: OverlayKey) -> str:
    """The synthetic ``project_id`` an overlay's nodes live under.

    Overlays reuse project isolation rather than inventing a second scoping
    mechanism. Every graph query already filters by ``project_id``, so a base
    read excludes overlay nodes **without a single query being edited**. The
    alternative — an ``overlay_id`` property plus ``WHERE ... IS NULL`` in
    hundreds of places — is unsafe by construction: one missed query leaks a
    task's nodes into the shared graph, and nothing reports it.

    Tearing an overlay down is then the existing project-data delete, which
    ADR-061 §12 requires when a branch dies.
    """
    key = _require_key(overlay_key)
    if not project_id.strip() or not key.value.strip():
        raise ValueError("an overlay id needs both a project and a key")
    if OVERLAY_MARK in project_id:
        raise ValueError(f"{project_id!r} is already an overlay id")
    return f"{project_id}{OVERLAY_MARK}{key.value}"


def is_overlay_project_id(project_id: str) -> bool:
    """Whether this id addresses an overlay rather than a project's base graph."""
    return OVERLAY_MARK in project_id


def base_project_id(project_id: str) -> str:
    """The real project behind an overlay id, or the id itself."""
    return project_id.split(OVERLAY_MARK, 1)[0]


def overlay_prefix(project_id: str) -> str:
    """The prefix every overlay scope of ``project_id`` starts with (ADR-180).

    What it does NOT cover: the project's base scope — that is the id itself — and the nodes a
    project owns under no scope at all. A purge takes both the base id and this prefix.

    The mark carries the separator, so a project whose id merely extends another's (``p10``
    after ``p1``) is never under it. Deleting a project used to match its id exactly and left
    every ``<pid>::overlay/…`` scope behind: 1.58 million nodes of 18 deleted projects on the
    stand on 2026-09-28, all of them in branch overlays.
    """
    if not project_id:
        raise ValueError("an overlay prefix needs a project id; empty would name no project")
    if is_overlay_project_id(project_id):
        raise ValueError(
            f"{project_id!r} is itself an overlay and has no overlays of its own — "
            "take the prefix of its base project",
        )
    return f"{project_id}{OVERLAY_MARK}"


def branch_overlay_key(repo_id: str, branch: str) -> OverlayKey:
    """Overlay key for a branch's committed difference from the base.

    Keyed on ``(repo_id, branch)``, not on the branch name: two repositories of
    one project routinely both have ``main`` (ADR-046), and one key for both
    would serve one repository's graph as the other's.

    NOT keyed on the tip commit. A tip-keyed overlay would be a new, empty
    overlay after every push — correct for a moment and useless in general,
    since the whole point is to have the branch's difference ready when someone
    reads. Staleness is handled by recomputing into the same overlay, which is
    what incremental analysis (B4.4) is for.
    """
    if not repo_id.strip() or not branch.strip():
        raise ValueError("a branch overlay needs both a repository and a branch")
    return OverlayKey(f"branch/{repo_id}/{branch}")


def task_overlay_key(task_id: str) -> OverlayKey:
    """Overlay key for a task's uncommitted working copy (ADR-061 §4).

    Separate from the branch overlay of the same branch on purpose: a task's
    work tree contains changes nobody else can see, and merging the two would
    publish them to everyone reading that branch.
    """
    if not task_id.strip():
        raise ValueError("a task overlay needs a task id")
    return OverlayKey(f"task/{task_id}")


def task_overlay_id(project_id: str, task_id: str) -> str:
    """The synthetic ``project_id`` a task's overlay lives under.

    One call instead of two, so a caller cannot pair the wrong key with the right
    project. Every site that writes, reads or TEARS DOWN a task overlay should
    use this rather than composing the two steps: composing them is what let the
    teardown diverge from the writer for months.
    """
    return overlay_project_id(project_id, task_overlay_key(task_id))


def branch_overlay_id(project_id: str, repo_id: str, branch: str) -> str:
    """The synthetic ``project_id`` a branch's overlay lives under."""
    return overlay_project_id(project_id, branch_overlay_key(repo_id, branch))


#: Property marking an overlay node as AUTHORED about the branch rather than
#: DERIVED from a file in it.
#:
#: Shared for the reason this module exists: **review-service writes it and
#: graph-service's overlay prune reads it**, in both of its passes (ADR-171). A second
#: spelling on either side would not fail — it would make the prune quietly take the
#: review's verdicts and findings, which is the same silent miss the overlay id itself
#: is defined here to prevent.
OVERLAY_AUTHORED = "overlay_authored"

#: Graph properties are strings (`overlay_stub = 'true'`); a boolean here would
#: compare false against every row.
_AUTHORED = "true"


def authored_overlay_props() -> dict[str, str]:
    """Properties an overlay node carries so the overlay prune leaves it to its author.

    An overlay holds two kinds of node. A DERIVED one — a file's code, a stub kept solely
    to give an edge an end, a package node there because its modules differed — describes
    the branch's difference from the base's tip, and the prune is right to take it when
    that difference goes. An AUTHORED one — a review's verdict, finding or state — is about
    the branch's change as its AUTHOR measured it, and whether it still stands is the
    author's to say: review measures a branch from where it left its base (ADR-169), so on
    a merged branch the overlay's difference is empty while the review's change is not.

    Neither of the prune's signals — "the file no longer differs", "the node has no edges"
    — says anything about the second kind, so it says what it is (ADR-171).
    """
    return {OVERLAY_AUTHORED: _AUTHORED}


def authored_overlay_predicate(var: str) -> str:
    """Cypher fragment: true for a node stamped by :func:`authored_overlay_props`.

    Returned rather than written out at the query, so the reader's predicate and
    the writer's property come from one source and cannot drift apart.
    """
    return f"coalesce({var}.{OVERLAY_AUTHORED}, '') = '{_AUTHORED}'"
