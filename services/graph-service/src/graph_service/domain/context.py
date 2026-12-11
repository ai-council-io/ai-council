"""Unified context for a file path — conventions, arch group, smells, knowledge.

Used by the PostToolUse(Read) hook to enrich Claude's context when reading files.
Single query endpoint replaces multiple separate calls.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import project_scope_match

from graph_service.domain import visibility
from graph_service.domain.claim_delivery import Delivery, deliver
from graph_service.domain.claim_revision_conflicts import CONFLICT_REVIEW
from graph_service.domain.conventions import (
    AUTHORING_DELIVERY_AUDIENCES,
    conventions_for_anchored_paths,
    delivery_key,
)
from graph_service.domain.file_scope import anchors_for_paths, contents_of, reader_anchor
from graph_service.domain.knowledge.reads import get_knowledge_for_entities, knowledge_by_address
from graph_service.domain.redelivery import without_held
from graph_service.queries.helpers import int_or_none

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

    from graph_service.repository import Neo4jRepository

# Architecture group for an entity
#: What a held entry's address line carries of a revision conflict its text is in (BR-4.6c).
_CONFLICT_KEYS = ("revision_conflict", CONFLICT_REVIEW)

ARCH_GROUP_BY_FQN_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid})-[:BELONGS_TO]->"
    "(g:ArchGroup {project_id: $pid}) "
    "RETURN g.name AS group_name, g.architecture_style AS style "
    "LIMIT 1"
)

# Native smells for a file — keyed by file_path, not by the DETECTED_IN edge.
#
# L8 writes smells with file_path + entity_fqn/start_line as node *properties*,
# but the DETECTED_IN edge is unreliable (observed: ~320 edge-less smells on one
# project). file_path is the robust key — the same one external findings use — so
# native and external problems resolve identically and stay unified per file.
SMELLS_BY_PATH_CYPHER = (
    project_scope_match("s", "ArchSmell")
    + "AND s.file_path = $file_path "
    "RETURN s.smell_type AS type, s.severity AS severity, "
    "s.entity_fqn AS entity_fqn, s.start_line AS start_line, "
    "s.description AS description "
    "ORDER BY CASE toLower(coalesce(s.severity, 'medium')) "
    "WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 "
    "WHEN 'low' THEN 3 ELSE 4 END "
    "LIMIT 20"
)

# External findings (source-first, ADR-040) for the exact file. Findings attach
# to File/Function and are file-scoped, so they are keyed by file_path — unlike
# native smells (matched by entity FQN above). Together they form the unified
# problem view for the file the user is about to edit; source is metadata.
EXTERNAL_FINDINGS_BY_PATH_CYPHER = (
    project_scope_match("f", "Finding")
    + "AND NOT f:ArchSmell AND f.file_path = $file_path "
    "RETURN f.source AS source, coalesce(f.rule_id, f.rule_name) AS kind, "
    "f.severity AS severity, f.message AS message, f.line AS line "
    "ORDER BY CASE toLower(coalesce(f.severity, 'medium')) "
    "WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 "
    "WHEN 'low' THEN 3 ELSE 4 END, f.line "
    "LIMIT 15"
)

# Git co-change neighbours (COUPLED_WITH) for the file — the "these usually
# change together, check them too" hint. Matched in both directions (the edge is
# stored source<target but the coupling is symmetric).
COCHANGE_BY_FILE_CYPHER = (
    "MATCH (f:File {project_id: $pid})-[r:COUPLED_WITH]-(other:File {project_id: $pid}) "
    "WHERE f.fqn IN $fqns "
    "RETURN DISTINCT other.path AS path, r.strength AS strength, "
    "r.co_changes AS co_changes "
    "ORDER BY r.strength DESC LIMIT 8"
)

async def get_context_for_path(
    repo: Neo4jRepository,
    project_id: str,
    file_path: str,
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
    held: Collection[str] = (),
    repo_roots: Sequence[str] = (),
    scopes: list[str] | None = None,
) -> dict[str, Any]:
    """Get unified context for a file path.

    Returns conventions, architecture group, smells, and knowledge
    for the entity closest to the given file path.

    ``held`` holds the `delivery_key`s of the entries the reader was shown whole inside its
    window (KC-0.1); matching KNOWLEDGE entries are withheld, addressed one row each in
    ``withheld``, counted in ``withheld_knowledge``, and ``knowledge_candidates`` says how many
    matched the path before either the delivery limit or that withholding — the four are meant
    to be read together and are useless apart.
    Conventions are never withheld — a rule the reader has seen is still the rule. An
    empty collection withholds nothing, which is what every way of not knowing produces
    (see :mod:`graph_service.domain.redelivery`).

    ``scopes`` are the layers the reader sees — base first, then the overlays of the reader's
    branch (`servicer._delivery_reader`, the one place every path road asks). The file is looked
    for in all of them, so a file created on the branch is found, and the rules are the ones
    `conventions_for_anchored_paths` gives the review road on the same branch — bound in the base,
    evaluated live on the overlays. Smells, findings and bound knowledge are the base's: the
    analysis writes them there, and knowledge reads the reader's branch by its own predicate.
    """
    result: dict[str, Any] = {
        "entity_fqn": "",
        "conventions": [],
        "architecture_group": None,
        "smells": [],
        "findings": [],
        "knowledge": [],
        "co_change": [],
        # How many entries this response withheld as already delivered. ALWAYS present,
        # including on the early return below: a reader must be able to tell "nothing was
        # withheld" from "this response predates the field", and the key would otherwise
        # vanish on exactly the paths that never filter.
        #
        # Kept beside `withheld` below, which carries the same fact as rows. Redundant on
        # purpose and gated against drift by a test: this int is what a hook installed
        # before `withheld` existed reads, and skew is normal operation here — the hook is
        # installed per developer by `install-hooks.sh`, graph-service is a container on
        # its own deploy schedule. Removing it would hand every stale hook the original
        # defect back, counting withheld entries as never sent.
        "withheld_knowledge": 0,
        # WHICH entries were withheld — one address row each (`fqn`, `title`, `type`), no
        # body. The count above says how much the reader is not being re-sent; only this
        # says how to reach any of it, and the two are read together.
        #
        # The reader's hook said it holds these (KC-0.1), and its window of context is one
        # the hook tracks; still, a context can be emptied in ways no hook sees, and a
        # knowledge FQN is the argument `get_knowledge` takes, so naming one IS the road back —
        # which is where this parts company with conventions, whose names are not addresses
        # and must therefore not be printed in place of bodies.
        #
        # ALWAYS present, for the same reason as the two keys around it.
        "withheld": [],
        # How many entries matched this path at all, before the delivery limit and before the
        # withholding above. It rides on each ENTRY too (`KNOWLEDGE_CANDIDATES_PROJECTION`),
        # whose docstring already calls it "a property of the delivery, repeated on each of
        # its rows" — and a property of the delivery carried only by its rows is gone when the
        # rows are. That happens on the response where it matters most: withhold everything
        # and the reader holds some of this file's knowledge, none of the rest, and no number
        # anywhere says how much rest there is. Measured live 2026-09-08 — the second call of
        # a session returned `withheld_knowledge: 10` beside an empty list and a lost 148.
        # ALWAYS present, for the same reason as the key above it.
        "knowledge_candidates": 0,
        # What replaced the approach this file implements, when every entry about it was replaced
        # (R-KR-32). ALWAYS present.
        "replaced_approach": [],
    }

    # One resolution for everything below (ADR-186): the path names its `:File` node — written
    # for every file in every language — and the file speaks for the modules mapped to it and for
    # everything they define (`file_scope`). The hook sends the path from the project root, an
    # agent calling check_conventions_before_editing a repository-relative or an absolute one;
    # all three name the same file. Until ADR-186 this road guessed a `python_module` from the
    # path and read rules and knowledge on what it found and nothing below it, so a rule bound to
    # a Java class, or to any method in any language, never reached the file.
    layers = scopes or [project_id]
    anchors = (await anchors_for_paths(repo, [file_path], layers, repo_roots)).get(file_path, [])

    # The rules come from the one implementation of "which rules reach this path", the review
    # runner's too. A path rule (ADR-111) speaks for the PATH, so it arrives even when no file is
    # found: that is what reaches a file about to be created (ADR-140), read from the repository
    # root whichever spelling the caller sent (ADR-148). Project-scope rules are left out — the
    # UserPromptSubmit hook delivers them — and this is the hooks' channel, an authoring turn by
    # construction: the review runner reads through its own entry point with its own audiences.
    rules = await conventions_for_anchored_paths(
        repo, project_id, [file_path], {file_path: anchors},
        caller_user_id=caller_user_id, audiences=AUTHORING_DELIVERY_AUDIENCES,
        repo_roots=repo_roots, project_rules=False, scopes=scopes,
    )
    result["conventions"] = _delivered_conventions(rules.get(file_path, []))
    if not anchors:
        return result
    # The base's copy when there is one — the problems and the bound knowledge live there — and
    # the branch's own otherwise: a file created on the branch has no base copy at all.
    anchor = reader_anchor(anchors, project_id)
    # The richest entity — the module, when the file was parsed — names the context.
    entity_fqns = list(anchor.fqns)
    primary_fqn = entity_fqns[0]
    result["entity_fqn"] = primary_fqn

    # Smells and findings are keyed by the path STRING stored on the node, so
    # they must be asked for in the project's own spelling of it — a caller
    # passing a repo-blind or absolute path would otherwise get zero problems
    # while its rules resolved fine. The :File node is the authority on that
    # spelling.
    problem_path = anchor.path or file_path
    # Knowledge documenting the file, its modules, or anything they define.
    speaks_for = await contents_of(repo, entity_fqns, [project_id])

    # Fetch arch group, smells, findings, knowledge in parallel. Both native
    # smells and external findings are keyed by file_path — one resolution
    # strategy, so the unified problem view does not drop edge-less smells.
    import asyncio
    arch_rows, smell_rows, finding_rows, knowledge_entries = await asyncio.gather(
        repo.query(ARCH_GROUP_BY_FQN_CYPHER, fqn=primary_fqn, pid=project_id),
        repo.query(SMELLS_BY_PATH_CYPHER, pid=project_id, file_path=problem_path),
        repo.query(
            EXTERNAL_FINDINGS_BY_PATH_CYPHER, pid=project_id, file_path=problem_path,
        ),
        get_knowledge_for_entities(
            repo, project_id, speaks_for, caller_user_id,
            line=line,
            apply_branch_scope=apply_branch_scope,
        ),
    )
    # Co-change runs after the gather (not inside it) so it is deterministically
    # the last query — get_knowledge_for_entities issues a variable number of its
    # own queries, and interleaving them would make call-order brittle.
    cochange_rows = await repo.query(
        COCHANGE_BY_FILE_CYPHER, pid=project_id, fqns=entity_fqns,
    )

    if arch_rows:
        row = arch_rows[0]
        name = row.get("group_name", "")
        style = row.get("style", "")
        if name:
            result["architecture_group"] = f"{name} ({style})" if style else name

    result["smells"] = [
        {
            "type": r.get("type", ""),
            "severity": r.get("severity", ""),
            "entity_fqn": r.get("entity_fqn", ""),
            "description": r.get("description", ""),
            "start_line": int_or_none(r.get("start_line")),
        }
        for r in smell_rows
        if r.get("type")
    ]

    # External findings for this file (source-first) — unified with native smells
    # in the consumer, source kept as metadata.
    result["findings"] = [
        {
            "source": r.get("source", ""),
            "kind": r.get("kind", ""),
            "severity": r.get("severity", ""),
            "message": r.get("message", ""),
            "line": int_or_none(r.get("line")),
        }
        for r in finding_rows
        if r.get("source")
    ]

    # Read off the rows BEFORE the filter: the count describes what matched, not what
    # survived. Taken from the delivered list it would shrink with every withholding and
    # report the reader's own context back to them as the population.
    candidates = max((int(e.get("candidates") or 0) for e in knowledge_entries), default=0)

    # Each entry's position for this reader, and what the reader is told about it (KC-2.8) — or,
    # while the project's review applies verdicts on its own, that it is not verified yet (Q-KR-03).
    # A position in the archive is false since its entry was written: the entry is not delivered
    # and not counted (R-KR-26).
    async def read_inherited(addresses: list[str]) -> list[dict[str, Any]]:
        # A replacement inherits the replaced entry's place (R-KR-25): read with this reader's
        # visibility and line, measured against the code the reader opened.
        return await knowledge_by_address(
            repo, project_id, speaks_for, addresses, caller_user_id,
            line=line, apply_branch_scope=apply_branch_scope,
        )

    delivery = await deliver(
        repo, knowledge_entries, project_id=project_id,
        # The reader's line under the one lever every branch-aware read consults; with it off every
        # reader reads the base, and its positions are the default line's.
        line=line, apply_branch_scope=apply_branch_scope,
        read_inherited=read_inherited,
    )
    # The replacements are delivered here as well, so they count among what speaks for this code.
    result["knowledge_candidates"] = max(0, candidates - len(delivery.archived)) + len(delivery.inherited)
    result["replaced_approach"] = delivery.replaced_approach

    delivered, withheld = without_held(delivery.entries, held)
    _address_the_held(withheld, delivery)
    result["knowledge"] = delivered
    result["withheld"] = withheld
    # Derived here rather than carried separately from the filter: one write site is what
    # keeps the two representations from becoming two answers.
    result["withheld_knowledge"] = len(withheld)

    result["co_change"] = [
        {
            "path": r.get("path", ""),
            "strength": r.get("strength"),
            "co_changes": int_or_none(r.get("co_changes")),
        }
        for r in cochange_rows
        if r.get("path")
    ]

    return result


def _address_the_held(withheld: list[dict[str, Any]], delivery: Delivery) -> None:
    """What a held entry's address line carries beside the address: the reader holds the body, and what happened since
    it was shown is news the line must carry — a verdict applied since («outdated», «replaced»), why a held replacement
    is on this file at all (it names nothing the reader opened), and a revision conflict its text is in with review's
    verdict on it (BR-4.6c: another branch's edit reached the line)."""
    entries = {str(e.get("fqn") or ""): e for e in delivery.entries}
    for row in withheld:
        fqn = str(row.get("fqn") or "")
        if (claim := delivery.claims.get(fqn)) is not None:
            row["claim"] = claim
        entry = entries.get(fqn, {})
        row.update({key: entry[key] for key in ("inherited_from", *_CONFLICT_KEYS) if entry.get(key)})


def _delivered_conventions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The rules this road hands the hook and `check_conventions_before_editing`, each once.

    Entity-bound rules come first, then path rules. A rule both queries return — one moved
    from `entity` to `path` can keep the APPLIES_TO edges its old conditions made — is kept
    once, under the same key every other delivery road uses (`conventions.delivery_key`, the
    rule's FQN): two distinct rules that share a name both arrive.

    `content_hash` is projected by the queries and deliberately NOT carried into these
    dicts: nothing on the authoring road signs a rule identity, and a field with no reader
    is a field no hop will be checked at. The review runner reads it through
    `get_conventions_for_path`, where it IS signed. `path_globs` stays behind for the same
    reason — the match is already made.
    """
    seen: set[str] = set()
    delivered: list[dict[str, Any]] = []
    for r in rows:
        key = delivery_key(r)
        if key in seen:
            continue
        seen.add(key)
        delivered.append({
            "fqn": r.get("fqn", ""),
            "name": r.get("name", ""),
            "description": r.get("description", ""),
            "severity": r.get("severity", "should"),
            "category": r.get("category", "architecture"),
        })
    return delivered
