"""Named staging areas on the shared clones volume, and the containment they carry.

Six kinds of material are staged beside the live clones — exported branch
trees, task snapshots, review material, the trees a sighted reviewer stands in,
what the branch sweep remembers between passes, and the rule bodies a review
names instead of carrying. The first three had each
hand-rolled the same guard before acting on a path that arrived from elsewhere::

    staging_root = (settings.clones_dir / _SUBDIR).resolve()
    resolved = Path(candidate).resolve()
    try:
        resolved.relative_to(staging_root)
    except ValueError:
        logger.warning("refusing ... outside %s: %s", staging_root, resolved)
        return
    shutil.rmtree(resolved, ignore_errors=True)

Three copies of one rule, about to become four. What makes it worth one
implementation is the DIRECTION it fails in: these paths are ``rmtree`` and
``unlink`` targets on a volume that also holds every project's clone, so a guard
that reads a path wrongly does not return a wrong answer — it deletes somebody's
repository. That has happened in the neighbouring shape already: a reclaim that
resolved a symlink before unlinking it would have removed the operator's live
tree rather than the link (clone-root ownership invariant, 2026-07-11).

**Why the areas sit BESIDE the project roots, not inside them.** Two existing
mechanisms make staging inside ``<clones>/<project_id>/`` untenable, and neither
is avoidable: ``prepare_project_root._cleanup_stale_entries`` reduces that root
to an allow-list on every analysis run, so staged material is deleted by the next
run; and ``file_discovery._walk_files`` collects files sitting directly in the
walk root, so whatever survives is indexed into the graph as a file belonging to
no repository.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

#: The named areas of the shared clones volume, as directory names.
#:
#: They live here rather than beside their users because the LAYOUT is a
#: cross-service fact: the orchestrator writes, the analysis worker reads, and
#: (from step 5) a host runner reads review material. A name known in two places
#: is a name that can drift, and drift here means one component staging where
#: another cleans.
#:
#: None of them may equal a project id — the ids are uuids, so a collision is not
#: expressible — and none may be nested in another. Both properties are asserted
#: rather than left to a reader comparing strings.
BRANCH_OVERLAY_AREA = "branch-overlays"
TASK_SNAPSHOT_AREA = "task-analysis"

#: Review's own material, deliberately NOT under a project root and not shared
#: with the analysis clone (`ai_council_shared.review_material.ensure_material`,
#: run by the orchestrator's `resolve_review_bases` activity). It was declared
#: before it had a producer so that the disjointness above was a test first, and a
#: later step could not quietly stage inside a clone.
REVIEW_MATERIAL_AREA = "review-material"

#: The plain trees a sighted reviewer STANDS IN, one per review run
#: (`ai_council_shared.review_checkout`). A sibling of the material rather than a
#: directory inside it: the material root is a git repository whose `.git` is the
#: clock its sweep reads, and a tree written inside it would sit in that
#: repository's working copy.
REVIEW_CHECKOUT_AREA = "review-checkouts"

#: What the branch sweep remembers between passes about commits that do not change: the stable
#: patch-id of each commit it has diffed (``git_branches.PatchIds``, ADR-168). Derived data, one
#: small file per repository — losing it costs one pass the diffs it would have skipped. Beside
#: the clones for the reasons in this module's docstring: the analysis run's cleanup would delete
#: it from inside a project root, and file discovery would index it as a file.
BRANCH_SWEEP_CACHE_AREA = "branch-sweep-cache"

#: The bodies of the rules a review judges against, one file per rule IDENTITY, written by the
#: orchestrator (`stage_review_rules`) and read by the host worker (ADR-169). A review names each
#: rule by `staged_rule_name` and never carries its body, because the bodies are what filled one
#: review's workflow start to 12.9 MB in production (2026-09-25). Content-addressed and flat: the
#: name is derived from ``fqn@content_hash``, so every run that judges against the same rulebook
#: shares its files and an edited rule simply has a different one.
REVIEW_RULES_AREA = "review-rules"

#: The bodies of the knowledge entries one knowledge-review run judges (ADR-195, KC-2.4), written
#: by the orchestrator as ``<project>/<run>/<name>`` and read by the host worker — by name, for
#: the reason rules travel by name: one entry in this base weighs 410 KB. The run removes its own
#: directory when it ends.
KNOWLEDGE_REVIEW_AREA = "knowledge-review"

#: Every area, for the gate that asserts they do not overlap. Not a registry
#: whose completeness is load-bearing: nothing iterates it to APPLY anything, so
#: forgetting to add one loses a check, never breaks a path.
ALL_AREAS = (
    BRANCH_OVERLAY_AREA, TASK_SNAPSHOT_AREA, REVIEW_MATERIAL_AREA, REVIEW_CHECKOUT_AREA,
    BRANCH_SWEEP_CACHE_AREA, REVIEW_RULES_AREA, KNOWLEDGE_REVIEW_AREA,
)


#: Characters allowed in one path segment. Everything else collapses to ``-``.
_UNSAFE_SEGMENT = re.compile(r"[^A-Za-z0-9._-]+")

#: What an empty or fully-unsafe name becomes. A named directory beats a bare
#: ``-`` or an empty segment, which would silently address the parent.
_FALLBACK_SEGMENT = "segment"


@functools.lru_cache(maxsize=65_536)
def staged_rule_name(fqn: str, content_hash: str) -> str:
    """The file a rule's body is staged under in `REVIEW_RULES_AREA`, from the rule's identity.

    The two halves of the identity a review unit's fingerprint signs (``RuleIdentity``), so the
    name moves whenever the body does: a group naming a rule can only ever be handed the body it
    was signed with. ONE composition for every side — review-service names, the orchestrator
    stages — because two spellings of the same token would stage every body under a name no
    group asks for, and every review would then be refused as reading none of its rules.

    A digest rather than the identity itself because an identity carries ``::`` and ``/`` and
    runs to ~180 characters, and a review sends one name per rule per call. 128 bits of sha-256:
    a collision would need two rule identities of one installation to agree on them.

    Cached: a run names each rule once per call that reaches it — 3.8 million times for 1 420
    rules over 2 700 files — and the answer is a pure function of the two halves. The bound is
    far above any rulebook measured, so the cache only ever forgets identities long edited away.

    The token carries the staged FORMAT (:data:`STAGED_RULE_FORMAT`): a file staged in an older
    shape lies under an older name, so no group is ever handed a body without the header its
    instruction asks the reviewer to read (contract v14).
    """
    token = f"{fqn}@{content_hash}@{STAGED_RULE_FORMAT}"
    return f"{hashlib.sha256(token.encode('utf-8')).hexdigest()[:32]}.md"


#: The shape of a staged rule file, folded into its name (:func:`staged_rule_name`). ``named``:
#: the rule's name heads its body (:func:`staged_rule_text`).
STAGED_RULE_FORMAT = "named"


def staged_rule_text(name: str, body: str) -> str:
    """What a rule's staged file holds: its name between « and », then its body.

    The reviewer names the rule a finding breaks by copying this header into the reply's `rule`
    (`agent_job_contract.REVIEW_INSTRUCTION`), and review-service matches the copy against the
    names of the rules that call was given — so the header is the one place the name is spelled
    for the model. Before defect b23c7fb8 the body travelled alone and no finding could say which
    rule it applied.
    """
    return f"«{name.strip()}»\n\n{body}"


def slug_segment(raw: str) -> str:
    """Turn an arbitrary name into ONE path segment.

    A branch name legitimately contains ``/`` (``feat/x``), and pasted in raw it
    creates a nested directory the cleanup then cannot find again. ``..`` is
    reduced by the same rule rather than by a separate check — after collapsing
    every unsafe run and stripping leading dots, no separator and no climb can
    survive.
    """
    slug = _UNSAFE_SEGMENT.sub("-", raw).strip("-.")
    return slug or _FALLBACK_SEGMENT


@dataclass(frozen=True)
class StagingArea:
    """One named area under a shared volume, with containment on every path.

    ``volume`` is the deployment's clones directory; ``name`` is the area's own
    directory beneath it. Two areas on one volume never overlap, and neither
    overlaps a project root — asserted in the tests rather than left to a reader
    comparing strings.
    """

    volume: Path
    name: str

    @property
    def root(self) -> Path:
        """The area's own directory, AS CONFIGURED — deliberately not resolved.

        Paths built here cross a container boundary: the orchestrator stages the
        material and the analysis worker reads it, each with its own view of the
        shared volume. Resolving on the producing side would hand the consumer a
        path from the producer's namespace, and the consumer resolves anyway
        (``branch_overlay._resolve_within_clones`` resolves both sides), so
        resolving early buys nothing and can only turn a legitimate path into a
        refused one.

        :meth:`contain` resolves BOTH sides at the moment it judges, which is
        where resolution is load-bearing.
        """
        return Path(self.volume) / self.name

    def path(self, *segments: str) -> Path:
        """A path inside this area. Segments are used as given.

        Deliberately NOT slugged here: a caller passing a project id or a uuid
        must not have it silently rewritten, and a caller passing a branch name
        knows to call :func:`slug_segment` first. Silent rewriting would make two
        different inputs address one directory.
        """
        return self.root.joinpath(*segments)

    def contain(self, candidate: str | Path) -> Path | None:
        """The candidate resolved, or ``None`` when it lies outside this area.

        ``None`` rather than an exception because every caller is a cleanup on a
        ``finally`` path: refusing is a decision to report, not an error to raise
        over whatever failure is already in flight.

        Resolution happens BEFORE the comparison, and that is the whole guard — a
        symlink inside the area pointing at a live clone passes any check made on
        the unresolved path, and the ``rmtree`` then follows it.
        """
        text = str(candidate)
        if not text.strip():
            # An empty string resolves to the CURRENT DIRECTORY. Callers pass it
            # to mean "nothing was staged" (``export_branch_tree`` returns "" on
            # purpose), so this is an ordinary input, not a malformed one.
            return None
        root = self.root.resolve()
        resolved = Path(text).resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            logger.warning(
                "refusing to act on a path outside the %s staging area (%s): %s",
                self.name, root, resolved,
            )
            return None
        return resolved

    def remove(self, candidate: str | Path) -> bool:
        """Delete a staged path. ``False`` means REFUSED, never "failed to delete".

        Best-effort by design (``ignore_errors=True``): a busy mount or an
        immutable file must not turn a cleanup into the run's reported failure.
        The two outcomes are kept apart because only one of them is a defect — a
        refusal means a bad path reached here and somebody should look; a
        best-effort miss means the next sweep retries.

        Removing something that is not there is success: cleanup runs from a
        ``finally``, and a path the run never created must not manufacture a
        second, misleading failure.
        """
        resolved = self.contain(candidate)
        if resolved is None:
            return False
        if resolved.is_dir() and not resolved.is_symlink():
            shutil.rmtree(resolved, ignore_errors=True)
        else:
            # ``unlink`` on a symlink removes the LINK, never its target — which
            # is the behaviour wanted here, and the reason this branch does not
            # fall through to ``rmtree``.
            resolved.unlink(missing_ok=True)
        return True
