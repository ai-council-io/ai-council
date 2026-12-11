"""The text of an entry a knowledge review on one line is about (ADR-233 BR-D5; BR-4.4d).

A review position is one entry's position on one line, and with revisions an entry has a text per line. So the
task handed out on a line, the verdict judged there and the position written there are about the text a reader
standing on that line gets (`revision_select`), never the head, whatever line the head stands on.

Every code task the sweep raises (`claim_reviews`) takes a line's text too: a revision anchored on a line makes its
entry that line's own — detection 0 and the old base — its position is written over the line's text, and a task is
raised about the hash the line reads (:func:`texts_on_line`; detection 1, a borrowed position, work not landed).
So does every pair task: an entry is listed for comparison on a line at the text that line reads, marked compared at
it, asked about with its neighbours' texts there, and a pending pair is turned round by the times of those texts
(:func:`pair_states_on_line`); the queue sizes a batch by the texts the lease's line reads.

So does the reviewer's calibration: a known answer — a declaration or an acquittal made over two heads, a position
written about a text, an answer a finished set carries — is asked or carried on a line only while that line reads
the very texts the answer is about (:func:`kept_on_their_lines`); a probe on a line reading another text of one of its
entries has no known answer there and is left out (BR-4.4d-3).

So do the answers that NAME an entry beside what review found: the mark a reader is told (its title, the titles of the
entries review relates it to, and whether it was set on another text than the reader's) under the reader's own scope,
and a journal row under its line's (:func:`names_read`, :func:`names_on_lines`; BR-4.4d-4).

What this does NOT do: the time a code task's verdict orders against code (the applier's ``written_at``) and the
quiet window of a code task are the entry's — a revision carries no time of its own there — and code is bound by the
entry (BR-D4). A pair, which asks about the NEWER of two texts, and the time a reviewer is shown, take each text's own
time (:data:`TEXT_WRITTEN_AT`).
"""

from __future__ import annotations

from collections.abc import Hashable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, TypeVar

from ai_council_shared.graph_labels import node_type_expr

from graph_service.domain import visibility
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.knowledge.revision_select import REVISED_TEXT, SELECTED_TEXT, TEXT_BY_ADDRESS, chosen

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence

    from graph_service.domain.claims import ClaimOp
    from graph_service.repository import Neo4jRepository

#: The node a calibration fixture lives on — read by its exact address only, never listed or delivered.
FIXTURE_LABEL = "KnowledgeReviewFixture"

_Key = TypeVar("_Key", bound=Hashable)

#: The lines named by FQN, with the coordinates a review on each stands on (:meth:`ReviewLine.of_branch`).
LINES_BY_FQN_CYPHER = """
// claim-reviews:lines-by-fqn
MATCH (b:Branch) WHERE b.fqn IN $line_fqns
RETURN b.fqn AS fqn, b.repo_id AS repo_id, b.name AS name, coalesce(b.incarnation, '1') AS incarnation
"""

#: The text chosen is live on the line: chosen, and not that line's deletion.
LIVE_ON_THE_LINE = "text IS NOT NULL AND NOT text.tombstone"

#: When the text ``text`` chosen of ``k`` was written: the head's edit, or the revision's own writing — what a pair
#: compares when it asks about the newer of two texts. A revision copied from a head when its own line edited it
#: carries the time of the copy, later than its text: such a text reads as newer, never as older than it is.
TEXT_WRITTEN_AT = (
    "CASE WHEN text IS NULL OR text.revision = '' THEN toString(k.updated_at) "
    "ELSE [(rev:KnowledgeRevision)-[:REVISION_OF]->(k) WHERE rev.fqn = text.revision | rev.created_at][0] END"
)

#: The entries a delta writes positions of, as its line reads them: the hash of each chosen text — what the verdict
#: was given about — and whether delivery shows it there, a held entry admitted (its verdict settles the hold,
#: HK-D25). One statement for the whole delta, read in its transaction:
#: the scope's parameters carry the line's reach, the size of the branch graph, and must cross once per delta, never
#: once per operation (KC-2.2 measured that shape at ten times: 122–133 s a delta against 17–19 s).
ENTRIES_OF_A_DELTA_CYPHER = f"""
// claims:entry
UNWIND $entry_fqns AS entry_fqn
MATCH (k:KnowledgeEntry {{fqn: entry_fqn}})
WITH k, {SELECTED_TEXT} AS text
RETURN k.fqn AS fqn, text.content_hash AS content_hash, {TEXT_WRITTEN_AT} AS written_at,
       {delivery_visibility_filter("k", admit_held=True)} AND {LIVE_ON_THE_LINE} AS reviewable
"""

#: Whether the project holds any revision at all — read by the address range of its entries, through the revisions'
#: index: a project without one has every entry's text in its head, on every line.
REVISIONS_IN_THE_PROJECT_CYPHER = """
// claims:revisions-in-the-project
MATCH (rev:KnowledgeRevision) WHERE rev.entry_fqn STARTS WITH $prefix
RETURN rev.fqn AS fqn LIMIT 1
"""

#: The entries a run's tasks are about — a knowledge entry, or a probe's calibration fixture (KC-2.36), found by the
#: same address through each label's index. A fixture documents nothing: the code it is about is the list it carries
#: (`bound`), and it has no revisions. Title, hash, length and time are the text the reviewer is staged
#: (`get_knowledge` on the lease's line): `TEXT_BY_ADDRESS`, as that read — the time a pair's «newer» is judged by.
TASK_ENTRIES_CYPHER = f"""
// claim-review-queue:entries
UNWIND $entries AS entry
OPTIONAL MATCH (k_entry:KnowledgeEntry {{fqn: entry}})
OPTIONAL MATCH (k_fixture:{FIXTURE_LABEL} {{fqn: entry}})
WITH coalesce(k_entry, k_fixture) AS k, k_fixture
WHERE k IS NOT NULL
CALL (k, k_fixture) {{
  OPTIONAL MATCH (k)-[:DOCUMENTS]->(e)
  RETURN e
  UNION
  UNWIND coalesce(k_fixture.bound, []) AS bound_fqn
  MATCH (e:Entity {{fqn: bound_fqn}})
  RETURN e
}}
WITH k, collect(DISTINCT CASE WHEN e IS NULL THEN NULL ELSE
       {{fqn: e.fqn, kind: {node_type_expr("e")}, path: coalesce(e.file_path, e.path, '')}} END
     ) AS bound
WITH k, bound, {TEXT_BY_ADDRESS} AS text
RETURN k.fqn AS fqn, coalesce(text.title, '') AS title, coalesce(k.type, '') AS entry_type,
       coalesce(text.content_hash, '') AS content_hash, size(coalesce(text.content, '')) AS chars,
       coalesce({TEXT_WRITTEN_AT}, '') AS written_at,
       coalesce(k.affected_patterns, '') AS affected_patterns, bound
"""


#: The title and hash of each entry as a reader reads it BY ADDRESS — for an answer that NAMES entries beside what
#: review found (a mark, a journal row): the text the reader's line chooses; the head where the line sees no text of
#: it; where the line deleted it, the text the deletion was made over (`REVISED_TEXT`). Needs ``ReadScope.params()``.
TEXT_NAMES_CYPHER = f"""
// claim-line-text:names
MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns
WITH k, {REVISED_TEXT} AS text
RETURN k.fqn AS fqn, coalesce({chosen("title", "text")}, '') AS title,
       coalesce({chosen("content_hash", "text")}, '') AS content_hash
"""


@dataclass(frozen=True)
class ReviewLine:
    """The line a review stands on: a project's branch in one repository — the coordinates travel as one value,
    as a reader's do (`visibility.ReaderLine`)."""

    project_id: str
    repo_id: str
    branch: str

    @classmethod
    def of_branch(cls, project_id: str, branch: Mapping[str, Any]) -> ReviewLine:
        """The line of a ``:Branch`` row read with its ``repo_id`` and ``name``."""
        return cls(project_id, str(branch.get("repo_id") or ""), str(branch.get("name") or ""))


async def line_text_scope(repo: Neo4jRepository, line: ReviewLine) -> visibility.ReadScope:
    """The scope a review on one line chooses an entry's text by: a reader standing on that line.

    Not behind `branch_scoped_reads`: positions are per line whether or not reads are narrowed. A project with no
    branch graph narrows nothing, and the head is the text.
    """
    return await visibility.read_scope(
        repo, project_id=line.project_id, line=visibility.ReaderLine(branch=line.branch, repo_id=line.repo_id),
    )


@dataclass(frozen=True)
class LineView:
    """How a delta's line reads: the lines it reaches, each at its distance, and the parameters that choose an
    entry's text on it."""

    hops: Mapping[str, int]
    text_params: Mapping[str, Any]
    #: The entries of the delta being applied, by FQN: ``content_hash`` and ``reviewable`` (:func:`with_entries`).
    entries: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)


async def line_view(repo: Neo4jRepository, line: ReviewLine) -> LineView:
    hops = await visibility.reader_lines(
        repo, project_id=line.project_id, repo_id=line.repo_id, branch=line.branch,
    )
    return LineView(hops=hops, text_params=(await line_text_scope(repo, line)).params())


async def with_entries(tx: Any, view: LineView, ops: Collection[ClaimOp]) -> LineView:  # noqa: ANN401 — the transaction
    """``view`` with the entries the operations ``ops`` of a delta write positions of, read in its transaction."""
    wanted = sorted({op.entry_fqn for op in ops})
    rows = await tx.query(ENTRIES_OF_A_DELTA_CYPHER, entry_fqns=wanted, uid="", **view.text_params)
    return replace(view, entries={str(row["fqn"]): row for row in rows})


def address_batches(entry_fqns: Collection[str], batch: int = 0) -> list[list[str]]:
    """``entry_fqns`` as the ``$entries`` of successive statements, ``batch`` addresses each (0 — all in one).

    A statement choosing a text is issued by the module that owns its Cypher, never passed in here: a text handed
    over as a parameter is one the plan gates (`test_no_lookup_by_*_scans_the_graph_neo4j`) cannot reconstruct.
    """
    wanted = sorted({fqn for fqn in entry_fqns if fqn})
    size = batch or len(wanted) or 1
    return [wanted[start:start + size] for start in range(0, len(wanted), size)]


async def texts_on_line(
    repo: Neo4jRepository, line: ReviewLine, entry_fqns: Collection[str],
) -> dict[str, Mapping[str, Any]]:
    """:data:`ENTRIES_OF_A_DELTA_CYPHER` outside a delta, by address: the hash of the text ``line`` reads of each
    entry, and whether review covers that text there (``reviewable``) — one statement."""
    wanted = sorted({fqn for fqn in entry_fqns if fqn})
    if not wanted:
        return {}
    params = (await line_text_scope(repo, line)).params()
    return {
        str(row["fqn"]): row
        for row in await repo.query(ENTRIES_OF_A_DELTA_CYPHER, entry_fqns=wanted, uid="", **params)
    }


async def on_the_line_s_text(
    repo: Neo4jRepository, line: ReviewLine, positions: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """One line's positions, each with the hash of the text that line reads of its entry (ADR-233, BR-4.4d-2).

    `OWN_POSITIONS_CYPHER` reads every served line at once and answers with the head's hash; only an entry with a
    revision can read otherwise, and those are read again here, on their line — one statement for the line. A
    position whose entry the line deleted, or no longer sees, raises nothing.
    """
    revised = await texts_on_line(repo, line, [str(p["entry_fqn"]) for p in positions if p.get("revised")])
    on_line: list[Mapping[str, Any]] = []
    for position in positions:
        text = revised.get(str(position["entry_fqn"])) if position.get("revised") else None
        if text is None:
            if not position.get("revised"):
                on_line.append(position)
        elif text.get("reviewable") is True:
            on_line.append({**position, "content_hash": str(text.get("content_hash") or "")})
    return on_line


async def states_on_line(
    repo: Neo4jRepository, line: ReviewLine, heads: Sequence[Mapping[str, Any]],
) -> dict[str, Mapping[str, Any]]:
    """Rows of entries read by their heads (``entry_fqn``, ``content_hash``, ``revised``) as ``line`` reads them, by
    address (BR-4.4d-2b): :func:`on_the_line_s_text`. An entry the line deleted, or no longer sees, is left out — a
    task about it would ask about a text nobody there reads."""
    return {str(row["entry_fqn"]): row for row in await on_the_line_s_text(repo, line, heads)}


async def states_on_lines(
    repo: Neo4jRepository,
    project_id: str,
    lines: Mapping[str, Mapping[str, Any]],
    heads: Sequence[Mapping[str, Any]],
    wanted: Collection[tuple[str, str]],
) -> dict[tuple[str, str], Mapping[str, Any]]:
    """:func:`states_on_line` for each ``(line_fqn, entry_fqn)`` of ``wanted``, by that pair — each of the ``lines``
    (``:Branch`` rows by FQN) reading only the entries asked of it."""
    found: dict[tuple[str, str], Mapping[str, Any]] = {}
    for line_fqn in sorted({on for on, _ in wanted}):
        asked = {entry for on, entry in wanted if on == line_fqn}
        line = ReviewLine.of_branch(project_id, lines[line_fqn])
        held = await states_on_line(repo, line, [row for row in heads if str(row["entry_fqn"]) in asked])
        found.update({(line_fqn, entry): row for entry, row in held.items()})
    return found


async def pair_states_on_line(
    repo: Neo4jRepository, line: ReviewLine, heads: Mapping[str, Mapping[str, Any]], entry_fqns: Collection[str],
) -> dict[str, Mapping[str, Any]]:
    """The rows of ``entry_fqns`` among ``heads`` (by address: ``content_hash``, ``updated_at``, ``revised`` and the
    reader's own columns, read by the head) as ``line`` reads them, for a pair task (BR-4.4d-2b).

    A row not ``revised`` is its head's. A revised one is read again on ``line`` — one statement — and takes the hash
    and the time of the text the line reads (:data:`TEXT_WRITTEN_AT`); an entry the line deleted, or does not see,
    is left out: nobody there reads a text of it to compare.
    """
    wanted = [fqn for fqn in sorted(set(entry_fqns)) if fqn in heads]
    texts = await texts_on_line(repo, line, [fqn for fqn in wanted if heads[fqn].get("revised")])
    on_line: dict[str, Mapping[str, Any]] = {}
    for fqn in wanted:
        if not heads[fqn].get("revised"):
            on_line[fqn] = heads[fqn]
        elif (text := texts.get(fqn)) is not None and text.get("reviewable") is True:
            on_line[fqn] = {
                **heads[fqn], "content_hash": str(text.get("content_hash") or ""),
                "updated_at": str(text.get("written_at") or ""),
            }
    return on_line


async def pending_pairs_on_lines(
    repo: Neo4jRepository, project_id: str, rows: Sequence[Mapping[str, Any]], lines: Mapping[str, Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Standing pair tasks still about their entry's text as their request's line reads it, both texts with their
    hash and time there (ADR-233, BR-4.4d-2b) — rows of `claim_reviews.PENDING_PAIRS_CYPHER`, ``lines`` the
    ``:Branch`` rows they name. A row with no revised entry is as the heads read it; one whose entry, or other entry,
    its line deleted or does not see stands as it was, and so does one on a line the graph no longer holds."""
    kept = [row for row in rows if not _a_pair_revised(row)]
    for line_fqn in sorted({str(row["line_fqn"]) for row in rows if _a_pair_revised(row)} & set(lines)):
        on_line = [row for row in rows if _a_pair_revised(row) and row["line_fqn"] == line_fqn]
        heads = _the_pairs_heads(on_line)
        texts = await pair_states_on_line(repo, ReviewLine.of_branch(project_id, lines[line_fqn]), heads, heads)
        kept.extend(_about_their_texts(on_line, texts))
    return kept


def _a_pair_revised(row: Mapping[str, Any]) -> bool:
    return bool(row.get("entry_revised") or row.get("other_revised"))


def _the_pairs_heads(rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Both entries of each pair row, as their heads read them."""
    heads: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        heads[str(row["entry_fqn"])] = {
            "content_hash": row["entry_hash_now"], "updated_at": row["written_at"], "revised": row["entry_revised"],
        }
        heads[str(row["other_entry_fqn"])] = {
            "content_hash": row["other_entry_hash"], "updated_at": row["other_written_at"],
            "revised": row["other_revised"],
        }
    return heads


def _about_their_texts(
    rows: Sequence[Mapping[str, Any]], texts: Mapping[str, Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """The pair rows whose entry the line reads at the text the request is about, with both texts' hash and time."""
    kept: list[Mapping[str, Any]] = []
    for row in rows:
        entry, other = texts.get(str(row["entry_fqn"])), texts.get(str(row["other_entry_fqn"]))
        if entry is not None and other is not None and entry["content_hash"] == row["entry_hash"]:
            kept.append({
                **row, "written_at": entry["updated_at"], "other_entry_hash": other["content_hash"],
                "other_written_at": other["updated_at"],
            })
    return kept


def revised_texts(*texts: tuple[str, str, object]) -> tuple[tuple[str, str], ...]:
    """Of ``texts`` — ``(entry_fqn, content_hash, revised)`` read by the heads — the ``(entry_fqn, content_hash)`` of
    the entries with a revision: the only ones a line can read otherwise than its head."""
    return tuple((fqn, content_hash) for fqn, content_hash, revised in texts if revised is True)


async def texts_read(
    repo: Neo4jRepository, project_id: str, asked: Collection[tuple[str, str]],
) -> dict[tuple[str, str], str]:
    """For each ``(line_fqn, entry_fqn)`` of ``asked``, the hash of the live text that line reads of the entry — none
    for an entry the line deleted or does not see. One statement names the lines, one per line reads the texts; a line
    the graph no longer holds reads none."""
    wanted = {(line_fqn, fqn) for line_fqn, fqn in asked if line_fqn and fqn}
    if not wanted:
        return {}
    read: dict[tuple[str, str], str] = {}
    for row in await repo.query(LINES_BY_FQN_CYPHER, line_fqns=sorted({line_fqn for line_fqn, _ in wanted})):
        line_fqn = str(row["fqn"])
        texts = await texts_on_line(
            repo, ReviewLine.of_branch(project_id, row), [fqn for on, fqn in wanted if on == line_fqn],
        )
        read.update(
            ((line_fqn, fqn), str(text.get("content_hash") or ""))
            for fqn, text in texts.items() if text.get("reviewable") is True
        )
    return read


async def kept_on_their_lines(
    repo: Neo4jRepository, project_id: str, asks: Mapping[_Key, tuple[str, Collection[tuple[str, str]]]],
) -> set[_Key]:
    """The keys of ``asks`` whose answer still stands on its line (ADR-233, BR-4.4d-3).

    Each ask is a line FQN and the texts ``(entry_fqn, content_hash)`` an answer on it is about, of the entries with a
    revision (:func:`revised_texts`): it is kept when the line is named and reads every one of them, live. An ask
    about no revised text is kept as its heads read it, whatever its line, and costs no statement. A known answer — a
    declaration, an acquittal, a position, an answer given — is about the texts it was given on, so on a line reading
    another text of one of its entries it is no answer at all."""
    read = await texts_read(repo, project_id, [
        (line_fqn, fqn) for line_fqn, texts in asks.values() for fqn, _ in texts
    ])
    return {
        key for key, (line_fqn, texts) in asks.items()
        if not texts or (line_fqn and all(read.get((line_fqn, fqn)) == content_hash for fqn, content_hash in texts))
    }


async def names_read(
    repo: Neo4jRepository,
    heads: Mapping[str, Mapping[str, Any]],
    scope: Callable[[], Awaitable[visibility.ReadScope]],
) -> dict[str, Mapping[str, Any]]:
    """``heads`` — entries read by their heads, by address, each with ``title``, ``content_hash`` and ``revised`` —
    with every revised one's title and hash as the reader of ``scope`` reads it (:data:`TEXT_NAMES_CYPHER`, BR-4.4d-4).
    ``scope`` is asked only when some entry is revised: a project with no revision pays nothing more."""
    revised = sorted(fqn for fqn, row in heads.items() if row.get("revised") is True)
    if not revised:
        return dict(heads)
    params = (await scope()).params()
    read = {str(row["fqn"]): row for row in await repo.query(TEXT_NAMES_CYPHER, fqns=revised, **params)}
    return {
        fqn: {**row, "title": read[fqn]["title"], "content_hash": read[fqn]["content_hash"]} if fqn in read else row
        for fqn, row in heads.items()
    }


async def names_on_lines(
    repo: Neo4jRepository, project_id: str, asked: Collection[tuple[str, str]],
) -> dict[tuple[str, str], Mapping[str, Any]]:
    """For each ``(line_fqn, entry_fqn)`` of ``asked``, the title and hash a reader standing on that line reads the
    entry with, by address (:data:`TEXT_NAMES_CYPHER`). One statement names the lines, one per line reads the names; a
    line the graph no longer holds reads none."""
    wanted = {(line_fqn, fqn) for line_fqn, fqn in asked if line_fqn and fqn}
    if not wanted:
        return {}
    read: dict[tuple[str, str], Mapping[str, Any]] = {}
    for row in await repo.query(LINES_BY_FQN_CYPHER, line_fqns=sorted({line_fqn for line_fqn, _ in wanted})):
        line_fqn = str(row["fqn"])
        params = (await line_text_scope(repo, ReviewLine.of_branch(project_id, row))).params()
        names = await repo.query(
            TEXT_NAMES_CYPHER, fqns=sorted(fqn for on, fqn in wanted if on == line_fqn), **params,
        )
        read.update(((line_fqn, str(name["fqn"])), name) for name in names)
    return read


async def project_has_revisions(repo: Neo4jRepository, project_id: str) -> bool:
    """:data:`REVISIONS_IN_THE_PROJECT_CYPHER`."""
    return bool(await repo.query(REVISIONS_IN_THE_PROJECT_CYPHER, prefix=f"{project_id}::"))


async def task_entries(repo: Neo4jRepository, line: ReviewLine, entry_fqns: Collection[str]) -> dict[str, Any]:
    """:data:`TASK_ENTRIES_CYPHER` by address, as the lease's ``line`` reads them."""
    batches = address_batches(entry_fqns)
    if not batches:
        return {}
    params = (await line_text_scope(repo, line)).params()
    return {
        str(row["fqn"]): row for row in await repo.query(TASK_ENTRIES_CYPHER, entries=batches[0], uid="", **params)
    }


def line_scope(line: str, *, revisions: bool = False) -> str:
    """Cypher: the entries of the line bound to ``line``'s own — anchored on it, or on a branch merged
    into it (KC-2.20) — as ``k``, each with its admitted anchor ``a`` and the line it is on, ``home``.

    ``revisions`` — an entry is also the line's own where a revision of it is anchored there or on a
    branch merged into it (ADR-233, BR-4.4d-2): an edit on a branch is that branch's text to review.
    ``a`` is then the revision's anchor. Every reader that judges a line's text asks for it; without it the
    walk takes the entries whose head is anchored here — what the listing of entries to pair across every line
    reads, which takes only entries with no revision, so a revision's anchor has nothing to add there and would
    walk the line's anchors a second time.

    Walked from the line, by each of the two edges, rather than filtered from every entry: on a base
    line every branch ever merged is a ``home``, and a page of a scan from the entries would read
    the whole base for each page.
    """
    admitted = (
        "coalesce(a.anchor_state, '') <> 'pending' "
        "AND coalesce(a.incarnation, '1') = coalesce(home.incarnation, '1')"
    )
    revised = (
        f"UNION "
        f"MATCH ({line})<-[a:ANCHORED_IN]-(rev:KnowledgeRevision)-[:REVISION_OF]->(k:KnowledgeEntry) "
        f"WITH k, a, {line} AS home WHERE {admitted} RETURN k, a, home "
        f"UNION "
        f"MATCH ({line})<-[:MERGED_INTO]-(home:Branch)<-[a:ANCHORED_IN]-(rev:KnowledgeRevision)"
        f"-[:REVISION_OF]->(k:KnowledgeEntry) "
        f"WHERE {admitted} RETURN k, a, home "
    ) if revisions else ""
    return (
        f"CALL ({line}) {{ "
        f"MATCH ({line})<-[a:ANCHORED_IN]-(k:KnowledgeEntry) WITH k, a, {line} AS home "
        f"WHERE {admitted} RETURN k, a, home "
        f"UNION "
        f"MATCH ({line})<-[:MERGED_INTO]-(home:Branch)<-[a:ANCHORED_IN]-(k:KnowledgeEntry) "
        f"WHERE {admitted} RETURN k, a, home {revised}}}"
    )


@dataclass(frozen=True)
class EntryNow:
    content_hash: str
    #: When the version now stored was written — the claim's side of the code order.
    written_at: str
    reviewable: bool
    #: Why the entry is held (HK-D25, `held`); "" when it is not — its verdict then settles nothing (`claim_hold`).
    held_reason: str = ""


@dataclass(frozen=True)
class Bound:
    """What an entry is bound to, as a verdict's code is taken from it: the code measured on its own
    (`claims.fine_bound`), and the whole parts of the code that measure it when that names nothing
    and the verdict named nothing either (`claims.whole_part_bound`, R-KR-57). Base FQNs."""

    fine: tuple[str, ...] = ()
    wide: tuple[str, ...] = ()


NOTHING_BOUND = Bound()


def applier_entries(rows: Collection[Mapping[str, Any]]) -> dict[str, tuple[EntryNow, Bound]]:
    """The applier's read of the entries verdicts on one line are about (``content_hash``, ``written_at``,
    ``reviewable``, ``bound`` and ``wide`` per row), by address."""
    return {
        str(row["fqn"]): (
            EntryNow(
                content_hash=str(row.get("content_hash") or ""),
                written_at=str(row.get("written_at") or ""),
                reviewable=row.get("reviewable") is True,
                held_reason=str(row.get("held_reason") or ""),
            ),
            Bound(
                fine=tuple(str(b) for b in row.get("bound") or [] if b),
                wide=tuple(str(w) for w in row.get("wide") or [] if w),
            ),
        )
        for row in rows
    }


def entries_by_line(
    line_fqns: Collection[str], named: Collection[tuple[str, str, str]],
) -> dict[str, set[str]]:
    """The entries each line's verdicts name, from ``(line_fqn, entry_fqn, other_entry_fqn)`` — a pair's both."""
    wanted: dict[str, set[str]] = {line_fqn: set() for line_fqn in line_fqns}
    for line_fqn, *entries in named:
        wanted.get(line_fqn, set()).update(fqn for fqn in entries if fqn)
    return wanted
