"""What a file speaks for — the one answer every delivery road asks (ADR-186).

**What this does NOT do.** A delivery road never walks down from a directory or a package: a file
is the widest place it expands, because a directory's contents are a subtree, and a brief of
``services/`` would otherwise carry the rules of every file under it. (The knowledge review does
walk down — `FILES_UNDER_CYPHER`, R-KR-57 — for another question: which files measure an entry
bound to a whole directory.) Code inside a file — a class, a function, a method — speaks on the
entity roads for itself, for what it contains (a class for its methods, as a file for its classes)
and for what HOLDS it: the code around it, its file and that file's modules (`entity_speaks_for`,
amendment of 2026-10-27); a package or a directory speaks for itself alone. It finds only files the
graph holds: a file that does not exist yet is reached by path rules, through the path the caller
names it by, never as a file. And an absolute path names nothing here: its end does not say whose file
it is, and `keycloak/.gitignore` ends the way `ai-council/.gitignore` does (measured 2026-10-28,
knowledge/note/620c5d5d4a3a41b987b3235681e7b473). Whether a file is this project's is answered where
the file lies: the hooks (`council-hooks/src/placement.rs`) and the tools (`mcp_server.caller_paths`) ask git and send
a path from a repository's root, or nothing.

A file path reaches a rule or an entry of knowledge through one question, asked the same way on
every road — the Read/Edit hook and ``check_conventions_before_editing``
(`context.get_context_for_path`), the review runner and the task workspace
(`conventions.get_conventions_for_paths`), ``brief_me_on`` and ``explore_entity`` (the entity
reads in `conventions` and `knowledge`):

1. The path names ONE ``:File`` node per layer (`anchors_for_paths`). The filesystem scan writes a
   ``:File`` for every file in every language, so this end does not depend on the language.
2. The file speaks for every node MAPPED_TO it — the module each language's parser builds for the
   file, whatever that module's FQN looks like (a dotted ``python_module``, a path-shaped
   ``java_file``, an extensionless ``ts_module``).
3. And for everything those define — `CONTENT_EDGES`, the edges by which the graph says one node
   contains another, walked from the file and its modules.

Until ADR-186 three implementations answered this question, each broken on a different language.
The review road matched ``/{path}`` against every FQN and demanded one hit per layer — and a Java,
Kotlin, C#, C or C++ module is named by its path too, so the file and its module both matched and
the path resolved to nothing. The hook's road guessed a ``python_module`` from the path and never
looked below what it found. ``brief_me_on`` took the single best entity and read nothing it
contained. And none of them followed ``HAS_METHOD``, so a rule on a method reached no road at all.
Measured 2026-09-30 on the stand: an entity rule bound to a Keycloak class reached neither
``check_conventions_before_editing`` nor ``brief_me_on`` by the file's path, and on this project
(Python) the hook did not deliver "Never truncate convention text" to 78 files whose functions it
is bound to.

The producer half of the contract — every module MAPPED_TO its file, every class and function
reachable from its file through `CONTENT_EDGES` — is held for every language the analysis supports
by ``tests/unit/test_plugins/test_every_code_entity_is_reachable_from_its_file.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from graph_service.domain.knowledge.counting import TEXT_INDEX_HINT

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from graph_service.repository import Neo4jRepository

#: The edges by which one node CONTAINS another — a directory its files, a file what it defines, a
#: class its methods. The code tree and the breadcrumb walk these (`tree`, `entity`), and so does
#: every delivery road, from this one definition: a containment edge added to the graph is added
#: here, and every reader follows it. Until ADR-186 delivery walked ``CONTAINS|DEFINES`` while the
#: tree walked ``HAS_METHOD`` too, and 72 778 Keycloak methods were outside every delivery.
CONTENT_EDGES = "CONTAINS|DEFINES|HAS_METHOD"

#: How deep a file's contents go: file → class → nested class → method is three; five leaves room.
CONTENT_DEPTH = 5


def declared_in(node: str) -> str:
    """A Cypher expression: the path of the file ``node``'s declaration lies in, NULL when none is known.

    The node's own ``file_path`` first — the file its ``start_line`` counts in, and the only answer for
    a free function its language's module node defines (`:RustFile`, `:KotlinFile`: no ``:File``
    defines it) and for a method declared in another file than its class (a Rust ``impl`` elsewhere, a
    C++ out-of-line definition, a C# partial class: the class's file is the wrong one), and one row for
    a twin several ``:File`` define (ADR-197). A module node of any language carries no ``file_path``:
    its file is the ``:File`` it is MAPPED_TO (the least path, should there be two), and a ``:File`` is
    its own. No edge from a defining ``:File`` is asked: every node such an edge reaches carries
    ``file_path`` (knowledge/note/bd3dc00b2d1341dd9682f7944cf24f83 — the measurement and its probe).
    An expression rather than OPTIONAL MATCHes, so a node stays one row, and a pattern comprehension
    rather than a ``COLLECT {}`` subquery: a subquery's own ``RETURN`` and ``ORDER BY`` would sit
    inside the reader's projection, where gates reading a query's text look.
    """
    mapped = f"[({node})-[:MAPPED_TO]->(mapped:File) | mapped.path]"
    least = (
        f"reduce(least = null, found IN {mapped} | "
        "CASE WHEN least IS NULL OR found < least THEN found ELSE least END)"
    )
    return f"coalesce({node}.file_path, CASE WHEN {node}:File THEN {node}.path END, {least})"


def contents_walk(start: str, target: str) -> str:
    """A Cypher pattern binding ``target`` to ``start`` and to everything ``start`` contains.

    Depth 0 included, so the start itself is one of its targets. ``start`` must already be bound;
    ``target`` is bound here, as an ``:Entity``.
    """
    return f"({start})-[:{CONTENT_EDGES}*0..{CONTENT_DEPTH}]->({target}:Entity)"


#: How deep a directory's files go — the deepest path of the largest measured repository is under
#: twenty segments (Keycloak's Java packages); thirty-two leaves room. The walk is over a tree.
FILES_DEPTH = 32

#: The files a node is about when it is about a whole part of the code (R-KR-57): a file itself; the
#: file a module is MAPPED_TO; every file under a directory — or under the directory a package is
#: MAPPED_TO — however deep; the files of the modules a package CONTAINS. Each root once, with at
#: most ``$cap`` of its files (by FQN) and how many there are. The delivery roads do not ask this
#: (see the module's first paragraph): it is the knowledge review's question, what a binding to
#: ``services/…/tools`` is measured by when its entry names no code (`claims.stand_in_code`).
FILES_UNDER_CYPHER = f"""
// file-scope:files-under
UNWIND $roots AS root
MATCH (r:Entity {{fqn: root}})
CALL (r) {{
    OPTIONAL MATCH (r)-[:MAPPED_TO]->(mapped) WHERE mapped:File OR mapped:Directory
    WITH coalesce(mapped, r) AS top
    MATCH (top)-[:CONTAINS*0..{FILES_DEPTH}]->(f:File)
    RETURN f
    UNION
    MATCH (r)-[:CONTAINS*1..{FILES_DEPTH}]->(:CodeModule)-[:MAPPED_TO]->(f:File)
    RETURN f
}}
WITH root, f ORDER BY f.fqn
WITH root, collect(DISTINCT f.fqn) AS files
RETURN root, files[..$cap] AS files, size(files) AS total
"""

def holders_of(file: str, holder: str) -> str:
    """The inverse of `FILES_UNDER_CYPHER`, as a ``CALL`` clause for a bound ``:File`` ``file``: binds
    ``holder`` to every node that is about it as a whole — the file, the modules MAPPED_TO it, every
    directory above it, the packages MAPPED_TO those directories or CONTAINING its module. The review
    asks it when a branch changes a file (detection 2): which entries are bound to a part of the code
    holding it."""
    return (
        f"CALL ({file}) {{ "
        f"MATCH ({file})<-[:CONTAINS*0..{FILES_DEPTH}]-({holder}:Entity) "
        f"WHERE {holder} = {file} OR {holder}:Directory RETURN {holder} "
        f"UNION "
        f"MATCH ({file})<-[:CONTAINS*0..{FILES_DEPTH}]-(:Directory)<-[:MAPPED_TO]-({holder}:Entity) RETURN {holder} "
        f"UNION "
        f"MATCH ({file})<-[:MAPPED_TO]-(:CodeModule)<-[:CONTAINS*0..{FILES_DEPTH}]-({holder}:Entity) RETURN {holder} "
        f"}}"
    )


@dataclass(frozen=True)
class FileAnchor:
    """A file as one layer of the graph holds it: its ``:File`` node and the modules mapped to it."""

    layer: str
    file_fqn: str
    #: The path as the project stores it — the spelling the path-keyed reads (smells, findings)
    #: must use, whatever spelling the caller sent.
    path: str
    module_fqns: tuple[str, ...] = ()

    @property
    def fqns(self) -> tuple[str, ...]:
        """The modules first — the richest entity names the context — then the file itself."""
        return (*self.module_fqns, self.file_fqn)


# How much a candidate path is worth, lowest first. A path the caller wrote exactly as the project
# stores it beats one qualified by a repository root, and both beat the suffix fallback.
_EXACT_RANK = 0
_ROOTED_RANK = 1
_SUFFIX_RANK = 1_000_000


def cosmetic_clean(path: str) -> str:
    """The same path with what no store ever holds removed: surrounding space, ``./`` runs, a
    trailing slash.

    A LEADING slash is deliberately kept: it is how `stored_spellings` recognises an absolute path,
    which names nothing here. Stripping it — which `search._normalise_path` used to do before this
    road went through the resolver — turns a path on somebody's machine into a claim about the
    project's root.

    It lives here because every road asks `stored_spellings`, so a cosmetic form one caller sends
    is understood by all of them rather than by whichever caller remembered to trim it.
    """
    cleaned = path.strip()
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.rstrip("/") if cleaned != "/" else cleaned


def stored_spellings(path: str, repo_roots: Sequence[str] = ()) -> dict[str, int]:
    """Every stored path that could BE this path, with how exactly it names it (lower is closer).

    What it does not do: guess. A relative path is compared as written, and with a repository root
    added or removed — the repository roots are the project's own (state-service), not inferred from
    the path. A tail of it is never asked, because it names a shallower file:
    ``services/x/pyproject.toml`` must never answer as the root ``pyproject.toml`` when the nested one
    is not in the graph.

    An absolute path has no spelling at all (see the module's docstring). The hooks send the path from
    the project root (``<repo>/services/…``); a tool sends what `mcp_server.caller_paths` found, from
    the repository's root; a project may store its files with the repository segment or without it.
    """
    path = cosmetic_clean(path)
    if not path or path.startswith("/"):
        return {}
    ranks: dict[str, int] = {path: _EXACT_RANK}
    for root in repo_roots:
        if not root:
            continue
        prefix = f"{root}/"
        rooted = path.removeprefix(prefix) if path.startswith(prefix) else prefix + path
        if rooted:
            ranks.setdefault(rooted, _ROOTED_RANK)
    return ranks


#: The files a batch of paths may name, by their stored path, with the modules mapped to each. Any
#: node MAPPED_TO a ``:File`` is its module: the label a language gives its module is not read.
#:
#: Both halves of the predicate are served by the composite index ``idx_file_project_path``, and the
#: plan is pinned in the text for the reason ADR-137 and ADR-169 pinned the delivery reads: a plan
#: is chosen from estimates, and the estimates move as the graph grows. Read on the stand,
#: 2026-09-30, batched through UNWIND with three layers: ``NodeIndexSeek`` on
#: ``File(project_id, path)``.
#:
#: The modules are read FROM the file found, whatever the estimates say: an unlabelled ``m`` leaves the
#: planner no index to start at, so expanding from ``f`` is the only plan. With ``(m:Entity)`` —
#: as an ``OPTIONAL MATCH`` and as a pattern comprehension alike — the start is the planner's choice,
#: and it sometimes chose ``m``: a seek on ``Entity(project_id)`` per path, every entity of the project
#: for every file. Measured 2026-10-08 on 30 220 files with no module edges: 2 000 paths took 80 s
#: (9 066 049 db hits for 50 of them) in one run and 1.9 s in another, the same graph and text. A plan
#: that depends on the moment is not one a timing test can hold; the text is pinned instead
#: (`test_the_delivery_reads_pin_their_plans.py`). Only a module points ``MAPPED_TO`` at a file, so the
#: label adds nothing the edge does not say.
PATH_FILES_CYPHER = (
    "UNWIND $wanted AS w "
    "MATCH (f:File) USING INDEX f:File(project_id, path) "
    "WHERE f.project_id IN $pids AND f.path IN w.spellings "
    "RETURN w.path AS path, f.project_id AS layer, f.fqn AS fqn, f.path AS stored, "
    "[(f)<-[:MAPPED_TO]-(m) WHERE m.project_id = f.project_id | m.fqn] AS modules"
)

#: The fallback for a relative path none of its spellings named: a ``:File`` whose FQN ends with it
#: on a segment boundary (``file/<repo>/<path>``) — what reaches a repository-relative path when
#: the project's roots could not be read. Pinned to the TEXT index for the reason
#: `knowledge.counting.TEXT_INDEX_HINT` gives; the label is a filter after it.
PATH_SUFFIX_FILES_CYPHER = (
    "UNWIND $wanted AS w "
    f"MATCH (n:Entity) {TEXT_INDEX_HINT}"
    "WHERE n.fqn ENDS WITH w.suffix AND n.project_id IN $pids AND n:File "
    "RETURN w.path AS path, n.project_id AS layer, n.fqn AS fqn, n.path AS stored, "
    "[(n)<-[:MAPPED_TO]-(m) WHERE m.project_id = n.project_id | m.fqn] AS modules"
)


def choose_files(
    rows: Iterable[Mapping[str, Any]],
    ranks: Mapping[str, Mapping[str, int]],
    ties: dict[str, list[str]] | None = None,
) -> dict[str, dict[str, FileAnchor]]:
    """One file per (path, layer): the closest spelling wins, and a tie is no answer.

    ``ranks`` is `stored_spellings` per asked path; a row whose stored path is not among them came
    from the suffix fallback and ranks last. Two different files at the closest rank are the
    caller's path naming two files — two repositories with the same relative path, or a suffix
    two files share — and that layer then answers nothing rather than whichever row came first.
    ``ties``, when given, receives each such path with the stored paths it named, so a caller
    can say which files the path could mean instead of only that it meant none.
    """
    best: dict[tuple[str, str], tuple[int, list[FileAnchor]]] = {}
    for row in rows:
        path, layer, fqn = str(row.get("path") or ""), str(row.get("layer") or ""), str(row.get("fqn") or "")
        if not (path and layer and fqn):
            continue
        stored = str(row.get("stored") or "")
        rank = ranks.get(path, {}).get(stored, _SUFFIX_RANK)
        anchor = FileAnchor(
            layer=layer, file_fqn=fqn, path=stored,
            module_fqns=tuple(sorted({str(m) for m in row.get("modules") or () if m})),
        )
        current = best.get((path, layer))
        if current is None or rank < current[0]:
            best[(path, layer)] = (rank, [anchor])
        elif rank == current[0] and anchor.file_fqn not in {a.file_fqn for a in current[1]}:
            current[1].append(anchor)
    chosen: dict[str, dict[str, FileAnchor]] = {}
    for (path, layer), (_rank, anchors) in best.items():
        if len(anchors) == 1:
            chosen.setdefault(path, {})[layer] = anchors[0]
        elif ties is not None:
            ties[path] = sorted({*ties.get(path, ()), *(anchor.path for anchor in anchors)})
    return chosen


async def anchors_for_paths(
    repo: Neo4jRepository,
    paths: Sequence[str],
    layers: Sequence[str],
    repo_roots: Sequence[str] = (),
    ties: dict[str, list[str]] | None = None,
) -> dict[str, list[FileAnchor]]:
    """The file each path names in each layer, with its modules — at most two queries per batch.

    A path missing from the answer names no file the graph holds in any of ``layers``, or names
    two of them. Layers are the base project plus the reader's branch overlays (ADR-061 §9): one
    file legitimately lives in the base and in every overlay that touched it, so uniqueness is
    judged per layer, never across the answer.
    """
    wanted_paths = [path for path in dict.fromkeys(paths) if path]
    if not wanted_paths:
        return {}
    ranks = {path: stored_spellings(path, repo_roots) for path in wanted_paths}
    rows = await repo.query(
        PATH_FILES_CYPHER,
        wanted=[{"path": path, "spellings": list(ranks[path])} for path in wanted_paths],
        pids=list(layers),
    )
    found = {str(row.get("path") or "") for row in rows}
    unfound = [path for path in wanted_paths if path not in found and not path.startswith("/")]
    if unfound:
        rows = [*rows, *await repo.query(
            PATH_SUFFIX_FILES_CYPHER,
            wanted=[{"path": path, "suffix": f"/{path}"} for path in unfound],
            pids=list(layers),
        )]
    chosen = choose_files(rows, ranks, ties)
    order = {layer: index for index, layer in enumerate(layers)}
    return {
        path: sorted(by_layer.values(), key=lambda a: order.get(a.layer, len(order)))
        for path, by_layer in chosen.items()
    }


def reader_anchor(anchors: Sequence[FileAnchor], project_id: str) -> FileAnchor:
    """The one copy of a file an answer about ONE entity names: the base's when the base holds
    the file — knowledge and problems are anchored there — else the first layer that does.

    The hook's road (`context.get_context_for_path`) and `ResolveFilePaths` both name a file by
    it, so the two cannot answer the same path with two identities.
    """
    return next((anchor for anchor in anchors if anchor.layer == project_id), anchors[0])


def place_paths(paths: Sequence[str], anchors: Mapping[str, Sequence[FileAnchor]]) -> dict[str, str]:
    """The PROJECT's spelling of each path — one of the two a path rule is matched against; the
    caller's is the other (`conventions.conventions_for_anchored_paths` reads both).

    A file the graph holds answers with its stored path (`anchors`, base layer first), so a rule
    restricted to one repository reaches it even when the caller left the repository out. Any other
    path — a file nobody has analysed yet — answers as written, which `path_matches_globs` reads with
    or without the repository segment by itself. An absolute one reaches no path rule (`glob_spellings`).
    """
    places: dict[str, str] = {}
    for path in dict.fromkeys(paths):
        found = anchors.get(path) or ()
        places[path] = found[0].path if found and found[0].path else path
    return places


def glob_spellings(places: Mapping[str, str], paths: Iterable[str]) -> list[str]:
    """Every spelling a path rule may be matched against: the project's and the caller's, without
    the absolute ones.

    A glob is written from a repository root and an absolute path is not from one. Matched as
    written, `**/*.md` — `**` being any number of directories (ADR-183) — reads every Markdown file
    on the machine as this project's documentation.
    """
    return sorted(s for s in {*places.values(), *paths} if not s.startswith("/"))


#: What each start contains in its OWN layer, stubs left out — the entities of a branch file that
#: an overlay's live rule evaluation asks about. An overlay stub is an unchanged base node kept
#: only to give an edge an end; what reaches it comes from the base's stored edges.
LAYER_CONTENTS_CYPHER = (
    "UNWIND $fqns AS start "
    "MATCH (s:Entity {fqn: start}) WHERE s.project_id IN $pids "
    f"MATCH {contents_walk('s', 't')} WHERE t.project_id = s.project_id "
    "AND coalesce(t.overlay_stub, '') <> 'true' "
    "RETURN start, collect(DISTINCT t.fqn) AS fqns"
)


async def contents_by_start(
    repo: Neo4jRepository, starts: Sequence[str], layers: Sequence[str],
) -> dict[str, list[str]]:
    """Per start, the start and everything it contains in its own layer — one query for the batch."""
    if not starts:
        return {}
    rows = await repo.query(LAYER_CONTENTS_CYPHER, fqns=list(starts), pids=list(layers))
    return {
        str(row.get("start") or ""): sorted({str(f) for f in row.get("fqns") or () if f})
        for row in rows
        if row.get("start")
    }


#: The file an entity IS, when it is one: a ``:File`` itself, or a node MAPPED_TO one (a module).
#: Anything else — a class, a package, a directory — has no file here; `ENTITY_HOLDERS_CYPHER` then
#: finds what holds it.
ENTITY_FILE_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn}) WHERE n.project_id IN $pids "
    "OPTIONAL MATCH (n)-[:MAPPED_TO]->(mapped:File) WHERE mapped.project_id = n.project_id "
    "WITH n, CASE WHEN n:File THEN n ELSE mapped END AS f "
    "OPTIONAL MATCH (m:Entity)-[:MAPPED_TO]->(f) WHERE m.project_id = f.project_id "
    "RETURN f.fqn AS file, collect(DISTINCT m.fqn) AS modules LIMIT 1"
)

#: Everything a batch of starts contains, starts included — one query for the whole batch.
CONTENTS_CYPHER = (
    "UNWIND $fqns AS start "
    "MATCH (s:Entity {fqn: start}) WHERE s.project_id IN $pids "
    f"MATCH {contents_walk('s', 't')} WHERE t.project_id IN $pids "
    "RETURN collect(DISTINCT t.fqn) AS fqns"
)


async def contents_of(
    repo: Neo4jRepository, starts: Sequence[str], layers: Sequence[str],
) -> list[str]:
    """``starts`` and everything they contain, starts first — for reads that take a list of FQNs."""
    if not starts:
        return []
    rows = await repo.query(CONTENTS_CYPHER, fqns=list(starts), pids=list(layers))
    contained = sorted({str(f) for row in rows for f in row.get("fqns") or () if f})
    return list(dict.fromkeys([*starts, *contained]))


#: What HOLDS an entity that lives in a file: the nearest file-level holder up its containment edges —
#: a ``:File``, or a module MAPPED_TO one — with the code between (an enclosing class), then that file
#: and every module mapped to it. No row for an entity no file holds (a package, a directory): nothing
#: above a file is a holder, so a brief never climbs into a directory's or a package's knowledge.
#:
#: The walk starts at the entity, pinned to its index for the reason `PATH_FILES_CYPHER` gives — an
#: unlabelled holder side leaves the planner nothing else to start from, and it must not try.
ENTITY_HOLDERS_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn}) USING INDEX n:Entity(fqn) WHERE n.project_id IN $pids "
    f"MATCH p = (h:Entity)-[:{CONTENT_EDGES}*1..{CONTENT_DEPTH}]->(n) "
    "WHERE all(x IN nodes(p) WHERE x.project_id = n.project_id) "
    "AND (h:File OR EXISTS { MATCH (h)-[:MAPPED_TO]->(:File) }) "
    "WITH p ORDER BY length(p) LIMIT 1 "
    "WITH [x IN nodes(p)[..-1] | x.fqn] AS chain, head(nodes(p)) AS h "
    "OPTIONAL MATCH (h)-[:MAPPED_TO]->(mapped:File) WHERE mapped.project_id = h.project_id "
    "WITH chain, CASE WHEN h:File THEN h ELSE mapped END AS f "
    "OPTIONAL MATCH (m:Entity)-[:MAPPED_TO]->(f) WHERE m.project_id = f.project_id "
    "RETURN chain, f.fqn AS file, collect(DISTINCT m.fqn) AS modules"
)


@dataclass(frozen=True)
class EntityScope:
    """What an entity read asks about for one entity: what the entity IS, and what HOLDS it.

    ``own`` is the entity and what it contains — for a file, its modules and everything they define;
    for a class, its methods. ``holders`` is,
    for an entity inside a file, the code that encloses it, its file and that file's modules: a rule
    or an entry about the file is about the code in it, and the path roads already deliver it to
    whoever reads the file. Readers rank the target's own entries before its holders'.
    """

    own: tuple[str, ...]
    holders: tuple[str, ...] = ()

    @property
    def fqns(self) -> list[str]:
        """Everything the read asks about, the target's own first."""
        return list(dict.fromkeys([*self.own, *self.holders]))


async def entity_speaks_for(
    repo: Neo4jRepository, fqn: str, layers: Sequence[str],
) -> EntityScope:
    """What an entity read (``brief_me_on``, ``explore_entity``) asks about for ``fqn``.

    A file — its ``:File`` node or any module mapped to it — speaks for the file, all of its modules
    and everything they define. An entity inside a file — a class, a function, a method — speaks for
    itself and what it contains, and is held by the code around it, its file and the file's modules
    (`ENTITY_HOLDERS_CYPHER`). Anything else — a package, a directory — speaks for itself alone.

    Until 2026-10-27 an entity inside a file spoke for itself alone, so the same code carried less
    asked by name than by path: on keycloak `brief_me_on("DefaultBruteForceProtector")` answered "No
    saved knowledge" while the brief of its file carried seven tickets bound to the file and its
    module (`knowledge/note/8c78851ce7374f6e95e88c81f5ac2622`).
    """
    rows = await repo.query(ENTITY_FILE_CYPHER, fqn=fqn, pids=list(layers))
    file_fqn = str(rows[0].get("file") or "") if rows else ""
    if not file_fqn:
        return await _held_scope(repo, fqn, layers)
    starts = [*_fqns(rows[0].get("modules")), file_fqn]
    return EntityScope(own=tuple(dict.fromkeys([fqn, *await contents_of(repo, starts, layers)])))


def _fqns(values: Iterable[Any] | None) -> list[str]:
    """The non-empty FQNs of a projected list, each once, in a stable order."""
    return sorted({str(value) for value in values or () if value})


async def _held_scope(repo: Neo4jRepository, fqn: str, layers: Sequence[str]) -> EntityScope:
    """An entity that is not a file. Code a file holds (`ENTITY_HOLDERS_CYPHER`) speaks for itself and
    what it contains — a class for its methods, as a file for its classes — and is held by the code
    around it, its file and the file's modules. Anything else (a package, a directory) speaks for itself
    alone: its contents are a subtree, and ADR-186 does not walk one."""
    held = await repo.query(ENTITY_HOLDERS_CYPHER, fqn=fqn, pids=list(layers))
    holder_file = str(held[0].get("file") or "") if held else ""
    if not holder_file:
        return EntityScope(own=(fqn,))
    own = tuple(await contents_of(repo, [fqn], layers))
    chain = [str(c) for c in held[0].get("chain") or () if c]
    holders = dict.fromkeys([*chain, *_fqns(held[0].get("modules")), holder_file])
    return EntityScope(own=own, holders=tuple(h for h in holders if h not in own))


@dataclass(frozen=True)
class PathEntities:
    """What one path speaks for: the spelling the project stores, and the entities under it."""

    #: The project's own spelling. Every path-keyed read — a file's problems, its findings — must
    #: use THIS and not what the caller sent, which is the whole reason this road exists.
    stored: str
    #: The file, its modules, and everything they define. Modules first, as `FileAnchor.fqns`
    #: orders them: the richest entity names the context.
    fqns: tuple[str, ...]


async def entities_for_paths(
    repo: Neo4jRepository,
    paths: Sequence[str],
    project_id: str,
    layers: Sequence[str] | None = None,
    repo_roots: Sequence[str] = (),
    ties: dict[str, list[str]] | None = None,
) -> dict[str, PathEntities]:
    """`entity_speaks_for` asked by PATH instead of by FQN — three queries for the whole batch.

    The road a caller takes when it has a changed file and wants what the graph knows about it:
    the diff enrichment of a workspace task (`MapPathsToFqn`, ADR-034), and anything else that
    starts from a path and needs entities rather than rules.

    A path missing from the answer names no file the graph holds, or names two — and the second
    case is NOT the first: ``ties`` receives the stored paths it could mean, so the caller can say
    "two files, these" instead of "not in the graph". Synthesising an FQN for a tie would be a
    guess about a file that IS in the graph, twice.

    Until 2026-10-16 `MapPathsToFqn` had a resolver of its own — exact equality against
    ``:File.path`` — and therefore answered "not in the graph" for every changed file of every
    project that stores paths with a repository segment. On keycloak that silently emptied the
    diff panel's rules, problems and reach (`knowledge/note/bb491d8b23ec44d8966d571a0f038d57`).
    """
    read_layers = list(layers) if layers else [project_id]
    found = await anchors_for_paths(repo, paths, read_layers, repo_roots, ties)
    if not found:
        return {}
    anchored = {path: reader_anchor(anchors, project_id) for path, anchors in found.items()}
    contents = await contents_by_start(
        repo,
        sorted({fqn for anchor in anchored.values() for fqn in anchor.fqns}),
        read_layers,
    )
    return {
        path: PathEntities(
            stored=anchor.path,
            fqns=tuple(dict.fromkeys([
                *anchor.fqns,
                *(fqn for start in anchor.fqns for fqn in contents.get(start, ())),
            ])),
        )
        for path, anchor in anchored.items()
    }
