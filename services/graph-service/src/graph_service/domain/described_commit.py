"""The commit a line's code nodes describe, and what may be signed with a commit (KR-66, KR-67).

What this does NOT do, first:

- A branch with no overlay is outside it: it is signed on its tip, as before.
- On a line with an overlay, which layer answers for a symbol is read off the layers' NODES — the
  line's own overlay, then each ancestor's nearest first (`visibility.read_layers`), then the base
  line; a stub answers for nothing — not off the layer that holds the symbol's FILE, as the signer
  reads it (`claims.symbols_on_line`). A symbol the line's overlay holds is judged by the overlay
  alone, wherever the reader took it from.
- An ancestor's layer is judged by that ancestor's moment alone: the line does not record which commit
  of the ancestor it was built on, so no commit is compared there. An ancestor whose watermark carries
  no moment has its layer signed as before.
- A base line nobody recorded a described commit on — no analysis ended since the record exists — is
  signed on its tip, as before; an overlay whose watermark carries no moment (built before the moment
  was written) has its own layer signed as before. An absent record is not "never compared": every
  check of such a project would otherwise stand pending until its next analysis or recompute.
- A repository whose base line is not in the graph when its analysis ends takes no record
  (`record_described_commits` names it): the branch pass writes the line, and until an analysis ends
  with the line there it goes by its tip.
- Two analyses of one repository at once: the first to end records its commit while the second still
  writes nodes, and what the second wrote before that moment is vouched for under the first's commit.
- The two moments compared are the database's transaction clock, in milliseconds: a node rewritten
  in the very tick of the record is taken as not rewritten.
- A node with no ``updated_at`` is never vouched for; one deleted since is not seen here — the
  signer's own read no longer finds it either.

The analysis writes code nodes (``n.updated_at = datetime()`` on every write) and, as its last write,
says which commit they describe. A fingerprint read off a base-line node is the code of commit C only
when the line was said to describe C and the node was not written after that was said. An overlay's
recompute writes its nodes the same way and, last, the watermark — ``overlay_sha`` with its moment
``overlay_described_at`` by the same clock (`branches.SET_OVERLAY_SHA`). On a line with an overlay, C
is ``overlay_sha``; a node of the overlay is its code only if not written after the watermark, a node
of an ancestor's overlay only if not written after that ancestor's watermark, and a node of the base
line only if the base line is said to describe the overlay's base (``overlay_base_sha``) and the node
was not written after that. Otherwise the fingerprint is spelled
`UNKNOWN_FINGERPRINT`: the check stands pending, and the completion of pending checks
(`claim_measuring`) takes it up once the graph describes the line's commit.

Every signer of graph fingerprints goes through `not_vouched`: the verdict's capture
(`claim_application`), the completion (`claim_measuring`), the carry (`claim_carrying`) and the
baseline of the sweep (`claim_reviews`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from ai_council_shared.overlays import branch_overlay_key, overlay_project_id

from graph_service.domain import visibility
from graph_service.domain.claims import NODES_STATEMENT_FQNS, UNKNOWN_FINGERPRINT, CodeCheck

if TYPE_CHECKING:
    from collections.abc import Mapping

    from graph_service.repository import Neo4jRepository

#: One statement for every repository of the project: the commit and the moment are written together,
#: by the database's clock — the clock the nodes' ``updated_at`` is written by. It creates no line.
RECORD_CYPHER = """
// described-commit:record
MATCH (b:Branch {project_id: $project_id})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND toLower(toString(coalesce(b.is_base, ''))) = 'true'
  AND b.repo_id IN keys($commits)
SET b.described_sha = $commits[b.repo_id], b.described_at = datetime()
RETURN b.repo_id AS repo_id
"""

DESCRIBED_CYPHER = """
// described-commit:of-line
MATCH (b:Branch {fqn: $line})
RETURN b.described_sha AS sha, toString(b.described_at) AS at
"""

#: The fingerprint is the expression `claims.NODES_CYPHER` reads a symbol's by — the signer compares
#: the two, so they must be one expression.
NOT_REWRITTEN_CYPHER = """
// described-commit:not-rewritten
MATCH (n:Entity) WHERE n.fqn IN $fqns AND n.updated_at <= datetime($described_at)
RETURN n.fqn AS fqn,
       coalesce(n.ast_fingerprint, n.content_fingerprint, n.file_fingerprint) AS fingerprint
"""

#: A line with an overlay: the commit its overlay was built for and the moment that was written, the
#: overlay's base, and what the base line it was built over is said to describe — one read. The base
#: line is sought by the name the watermark recorded, not among every line of the project: a base line
#: that is not that one any more answers nothing, and that layer is not judged.
OVERLAY_DESCRIBED_CYPHER = """
// described-commit:of-overlay-line
MATCH (b:Branch {fqn: $line})
OPTIONAL MATCH (base:Branch {project_id: $project_id, name: b.overlay_base_branch})
  USING INDEX SEEK base:Branch(project_id, name)
  WHERE base.repo_id = b.repo_id AND toLower(toString(coalesce(base.is_base, ''))) = 'true'
WITH b, head(collect(base)) AS base
RETURN b.repo_id AS repo_id, b.name AS name, b.overlay_sha AS sha, toString(b.overlay_described_at) AS at,
       coalesce(b.overlay_base_sha, '') AS base_sha, base.described_sha AS base_described_sha,
       toString(base.described_at) AS base_at
"""

#: The nodes of one layer by fqn, whatever their moment — which layer holds a symbol is the question —
#: with whether each was written by ``$at`` (never, for a node with no ``updated_at`` or no ``$at``).
#: The fingerprint and the stub are the expressions `claims.NODES_CYPHER` reads them by.
LAYER_NODES_CYPHER = """
// described-commit:layer-nodes
MATCH (n:Entity) WHERE n.fqn IN $fqns
RETURN n.fqn AS fqn,
       coalesce(n.ast_fingerprint, n.content_fingerprint, n.file_fingerprint) AS fingerprint,
       toLower(toString(coalesce(n.overlay_stub, ''))) = 'true' AS stub,
       coalesce(n.updated_at <= datetime($at), false) AS at_rest
"""

#: The lines named as a line's ancestors (`visibility.read_layers`): which of them have an overlay, and
#: the moment each overlay's watermark was written. Sought by name through the project's index; a
#: line of another repository by the same name is answered too and left out by its scope.
ANCESTOR_LINES_CYPHER = """
// described-commit:ancestor-lines
MATCH (b:Branch {project_id: $project_id})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IN $names
RETURN b.repo_id AS repo_id, b.name AS name, coalesce(b.overlay_computed_at, '') <> '' AS has_overlay,
       toString(b.overlay_described_at) AS at
"""

#: `LAYER_NODES_CYPHER` over several layers at once, each node compared with its own layer's moment
#: (``$at`` by layer; a layer with no moment compares with nothing, and its nodes are never at rest).
ANCESTOR_NODES_CYPHER = """
// described-commit:ancestor-nodes
MATCH (n:Entity) WHERE n.fqn IN $fqns
RETURN n.fqn AS fqn,
       coalesce(n.ast_fingerprint, n.content_fingerprint, n.file_fingerprint) AS fingerprint,
       toLower(toString(coalesce(n.overlay_stub, ''))) = 'true' AS stub,
       coalesce(n.updated_at <= datetime($at[n.project_id]), false) AS at_rest
"""


def reads_overlay(line: Mapping[str, Any]) -> bool:
    """Whether ``line``'s code — and so the commit a review of it checks out — is its overlay's."""
    return bool(line.get("has_overlay")) and bool(line.get("overlay_sha")) and not line.get("is_base")


@dataclass(frozen=True)
class _Node:
    """A node of one layer: the fingerprint of its code, and whether it was not written after the
    moment its layer was said to describe a commit."""

    fingerprint: str
    at_rest: bool


async def record_described_commits(
    repo: Neo4jRepository, *, project_id: str, commits: Mapping[str, str],
) -> tuple[list[str], list[str]]:
    """Write which commit each repository's base-line nodes describe — ``commits`` is
    ``{repo_id: sha}``, said by an analysis after its last write of code nodes.

    Returns the repositories whose base line took the record, and those with no base line in the
    graph: nothing is recorded for these, and their line goes by its tip until an analysis ends with
    the line written.
    """
    rows = await repo.query(RECORD_CYPHER, project_id=project_id, commits=dict(commits))
    recorded = sorted({str(row["repo_id"]) for row in rows})
    return recorded, sorted(set(commits) - set(recorded))


async def not_vouched(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], commit: str, read: Mapping[str, str | None],
) -> frozenset[str]:
    """The identities of ``read`` whose fingerprint may not be signed with ``commit``.

    ``read`` — fingerprints the caller has just read off ``line``'s code, by identity; ``commit`` —
    the commit the line stands on, which the caller is about to sign them with. An identity with no
    fingerprint is not judged: there is nothing to sign.
    """
    asked = sorted(identity for identity, fingerprint in read.items() if fingerprint)
    if not asked:
        return frozenset()
    if reads_overlay(line):
        return await _overlay_not_vouched(repo, project_id, str(line["fqn"]), commit, read)
    if not line.get("is_base"):
        return frozenset()
    rows = await repo.query(DESCRIBED_CYPHER, line=str(line["fqn"]))
    described = dict(rows[0]) if rows else {}
    if not described.get("sha"):
        return frozenset()
    if described["sha"] != commit:
        return frozenset(asked)
    held = await _not_rewritten(repo, project_id, asked, str(described["at"]))
    return frozenset(identity for identity in asked if held.get(identity) != read[identity])


async def _not_rewritten(
    repo: Neo4jRepository, project_id: str, identities: list[str], described_at: str,
) -> dict[str, str]:
    """The fingerprint of each base-line node of ``identities`` not written after ``described_at``."""
    prefix = f"{project_id}::"
    fqns = [f"{prefix}{identity}" for identity in identities]
    held: dict[str, str] = {}
    for start in range(0, len(fqns), NODES_STATEMENT_FQNS):
        rows = await repo.query(
            NOT_REWRITTEN_CYPHER, fqns=fqns[start:start + NODES_STATEMENT_FQNS], described_at=described_at,
        )
        held.update({str(row["fqn"])[len(prefix):]: str(row["fingerprint"] or "") for row in rows})
    return held


async def _overlay_not_vouched(
    repo: Neo4jRepository, project_id: str, line_fqn: str, commit: str, read: Mapping[str, str | None],
) -> frozenset[str]:
    """`not_vouched` on a line with an overlay: a symbol the overlay holds is judged by the overlay's
    moment, one an ancestor's overlay holds by that ancestor's, any other by its base line's record at
    the overlay's base."""
    asked = sorted(identity for identity, fingerprint in read.items() if fingerprint)
    rows = await repo.query(OVERLAY_DESCRIBED_CYPHER, line=line_fqn, project_id=project_id)
    described = dict(rows[0]) if rows else {}
    if described.get("sha") != commit:
        return frozenset(asked)
    layer = overlay_project_id(project_id, branch_overlay_key(str(described["repo_id"]), str(described["name"])))
    overlay = await _layer_nodes(repo, layer, asked, described.get("at"))
    withheld = {i for i, node in overlay.items() if described.get("at") and not _vouches(node, read[i])}
    under = [i for i in asked if i not in overlay]
    return frozenset(withheld | await _under_overlay_not_vouched(repo, project_id, described, under, read))


async def _under_overlay_not_vouched(
    repo: Neo4jRepository, project_id: str, described: Mapping[str, Any], under: list[str],
    read: Mapping[str, str | None],
) -> set[str]:
    """Of the symbols the line's own overlay does not hold, those not vouched for: one an ancestor's
    overlay holds is judged by that ancestor's moment, any other by its base line's record."""
    if not under:
        return set()
    ancestors = await _ancestor_nodes(repo, project_id, described, under)
    withheld = {i for i, node in ancestors.items() if node is not None and not _vouches(node, read[i])}
    rest = [i for i in under if i not in ancestors]
    if rest and described.get("base_described_sha"):
        base = await _layer_nodes(repo, project_id, rest, described.get("base_at"))
        on_base = described["base_described_sha"] == described["base_sha"]
        withheld |= {i for i in rest if _base_withholds(base.get(i), str(read[i]), on_base=on_base)}
    return withheld


def _vouches(node: _Node, fingerprint: str | None) -> bool:
    """Whether ``node`` — of a layer whose moment is known — vouches for ``fingerprint``."""
    return node.at_rest and node.fingerprint == fingerprint


async def _ancestor_nodes(
    repo: Neo4jRepository, project_id: str, described: Mapping[str, Any], identities: list[str],
) -> dict[str, _Node | None]:
    """The code nodes the line's ancestors' overlays hold of ``identities``, by identity — the nearest
    ancestor's when several hold one. None for a node of an ancestor whose watermark carries no moment:
    that layer answers for the symbol and does not judge it."""
    moments = await _ancestor_moments(repo, project_id, str(described["repo_id"]), str(described["name"]))
    addresses = {
        f"{layer}::{identity}": (rank, layer, identity) for rank, layer in enumerate(moments) for identity in identities
    }
    keys = list(addresses)
    nearest: dict[str, tuple[int, _Node | None]] = {}
    for start in range(0, len(keys), NODES_STATEMENT_FQNS):
        rows = await repo.query(ANCESTOR_NODES_CYPHER, fqns=keys[start:start + NODES_STATEMENT_FQNS], at=moments)
        for row in rows:
            rank, layer, identity = addresses[str(row["fqn"])]
            if row["stub"] or nearest.get(identity, (-1, None))[0] > rank:
                continue
            node = _Node(str(row["fingerprint"] or ""), bool(row["at_rest"]))
            nearest[identity] = (rank, node if moments[layer] else None)
    return {identity: node for identity, (_rank, node) in nearest.items()}


async def _ancestor_moments(
    repo: Neo4jRepository, project_id: str, repo_id: str, name: str,
) -> dict[str, str | None]:
    """The overlay scope of each ancestor of the line that has an overlay, farthest first — the order
    `visibility.read_layers` gives the signer — with the moment its watermark was written, or None."""
    layers = [
        layer for layer in await visibility.read_layers(repo, project_id=project_id, repo_id=repo_id, branch=name)
        if layer.kind == "ancestor"
    ]
    if not layers:
        return {}
    names = sorted({layer.branch for layer in layers})
    rows = await repo.query(ANCESTOR_LINES_CYPHER, project_id=project_id, names=names)
    held = {
        overlay_project_id(project_id, branch_overlay_key(str(row["repo_id"]), str(row["name"]))): row.get("at")
        for row in rows if row["has_overlay"]
    }
    return {layer.scope: held[layer.scope] or None for layer in layers if layer.scope in held}


def _base_withholds(node: _Node | None, fingerprint: str, *, on_base: bool) -> bool:
    """Whether a symbol of a line with an overlay, read from under the overlay, is not vouched for by
    its base line's ``node``. A node that is not there, or at rest with other code, did not answer for
    it — an ancestor's overlay did — and does not judge it."""
    if node is None:
        return False
    if node.fingerprint == fingerprint:
        return not (on_base and node.at_rest)
    return not node.at_rest


async def _layer_nodes(
    repo: Neo4jRepository, layer: str, identities: list[str], at: object,
) -> dict[str, _Node]:
    """The code nodes ``layer`` holds of ``identities`` — a stub holds no code — by identity."""
    prefix = f"{layer}::"
    fqns = [f"{prefix}{identity}" for identity in identities]
    nodes: dict[str, _Node] = {}
    for start in range(0, len(fqns), NODES_STATEMENT_FQNS):
        rows = await repo.query(LAYER_NODES_CYPHER, fqns=fqns[start:start + NODES_STATEMENT_FQNS], at=at)
        nodes.update({
            str(row["fqn"])[len(prefix):]: _Node(str(row["fingerprint"] or ""), bool(row["at_rest"]))
            for row in rows if not row["stub"]
        })
    return nodes


async def signable(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], commit: str, read: Mapping[str, str | None],
) -> dict[str, str | None]:
    """``read`` as it may be signed with ``commit``: a fingerprint the graph does not vouch for at
    that commit comes back `UNKNOWN_FINGERPRINT`; the rest, an unmeasured None included, as read."""
    withheld = await not_vouched(repo, project_id, line, commit, read)
    return {i: UNKNOWN_FINGERPRINT if i in withheld else fingerprint for i, fingerprint in read.items()}


async def signable_by_entry(
    repo: Neo4jRepository,
    project_id: str,
    line: Mapping[str, Any],
    commit: str,
    read: Mapping[str, Mapping[str, str]],
) -> dict[str, dict[str, str]]:
    """`signable` for fingerprints grouped by the entry they were read for — one judgement for all."""
    flat = {identity: fingerprint for found in read.values() for identity, fingerprint in found.items()}
    withheld = await not_vouched(repo, project_id, line, commit, flat)
    return {
        entry: {i: UNKNOWN_FINGERPRINT if i in withheld else fingerprint for i, fingerprint in found.items()}
        for entry, found in read.items()
    }


async def signable_check(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], check: CodeCheck,
) -> CodeCheck:
    """``check`` — just read off ``line`` for its own commit — as it may be signed with that commit."""
    withheld = await not_vouched(repo, project_id, line, check.commit, check.fingerprints)
    if not withheld:
        return check
    return replace(check, fingerprints={
        i: UNKNOWN_FINGERPRINT if i in withheld else fingerprint for i, fingerprint in check.fingerprints.items()
    })
