"""Knowledge written over work its writer had not committed (R-KR-55, R-KR-54, KC-2.22).

## What it does not do

- It does not read git. The writer's tree is read by the writer's own hook right after the write
  (`knowledge-tree.sh`, a fire-and-forget PostToolUse hook on the knowledge-writing tools), and
  graph-service only intersects that reading with the files the entry is about. An entry no hook
  reported on — written from the UI, by a job with no tree, by a client without the hooks, or before
  this existed — carries no state at all and is told nothing; ``unknown`` is what a hook that could
  not read its tree reported, never a guess about an entry nobody reported on.
- It does not prove that the work which reached the line is THE work the entry describes beyond what a
  fingerprint says. A file is on the line once the line's copy equals the writer's working copy, or
  has changed since the entry was written (`:File.file_fingerprint`); from then on a change of the
  code is what detection 1 of the review sweep asks about.
- A file the writer had uncommitted that the entry neither documents nor cites is not the entry's
  business — and "cites" means a citation somebody made (`ABOUT_COLUMNS`): files the writing session
  merely touched are not. A dirty path the line does not hold (a new file) is kept only when the entry
  cites it.
- A reading arrives a moment after the write. A sweep in between takes the entry as written over
  committed code; the reading then stops its code checks until the work lands.
- A revision's work that waits past `LANDING_WINDOW` is not asked of the reviewer: the code task is about an
  entry, and what a revision of a line holds is the business of the review of revisions (BR-4.6).

## What it does

A reading belongs to the TEXT its write produced (ADR-233, BR-4.3b-2): the entry, or the revision of the writer's
line an edit from another line wrote, named by the address the write answered with (``<entry>@<n>``). The files
it is about are the entry's either way (BR-D4: the links to code are the entry's), and the line it is judged on is
the line that text stands on.

`record_written_over` keeps, on the text, the state of its writer's tree when it was written:
``uncommitted_state`` (`read` / `unknown`), ``uncommitted_over`` (the tree's HEAD) and
``uncommitted_files`` — each file the entry is about that was uncommitted, as ``{"was": …, "work": …}``:
the fingerprint the entry's line had for it then ("" — the line did not hold it, null — held it
unmeasured) and the writer's working copy's ("" — deleted in the tree, null — not measured). A file
whose line copy already IS the working copy is not waited for: a line read from the working tree (a
local project, its files re-analysed as they are edited) may hold the work before it is committed.
Every reading replaces the last: an entry rewritten from a clean tree loses the mark.

`landed_work` is the sweep's half. A file whose copy on the line now equals the working copy, or moved
since the write — or appeared, or went — has landed and leaves the record; an entry with none left is
``landed``, and each anchor of that text still without a point takes the observation its line is at in that
pass (`LANDED_CYPHER`, ADR-233 BR-D1). A file the line held unmeasured takes the
line's first fingerprint as its own unless that is the working copy (it cannot say whether the work came
with it, and a review asked a week later is the safe side of that). An entry still waiting past
`LANDING_WINDOW` becomes ``overdue``: the sweep asks the reviewer about it (R-KR-54) — one request per
text, line and commit, so a pass that names it again finds it already asked — and its code is checked
again from then on: the reviewer has looked, waiting longer hides nothing. An overdue entry's work
still lands when it comes.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from graph_service.domain.anchors import ANCHOR_ANCHORED, text_by_fqn
from graph_service.domain.claims import entity_identity, line_layers
from graph_service.domain.file_scope import anchors_for_paths
from graph_service.domain.provenance import BASIS_CITED, PROVENANCE_BASIS

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

__all__ = [
    "LANDING_WINDOW",
    "MAX_DIRTY_PATHS",
    "MAX_ENTRIES_PER_READING",
    "READING_PROPERTIES",
    "STATE_LANDED",
    "STATE_OVERDUE",
    "STATE_READ",
    "STATE_UNKNOWN",
    "TREE_STATES",
    "LandedWork",
    "OverdueWork",
    "TreeState",
    "about_columns",
    "awaits_its_work",
    "landed_work",
    "record_written_over",
    "unchanged_since_written",
]

STATE_READ = "read"
STATE_UNKNOWN = "unknown"
STATE_LANDED = "landed"
STATE_OVERDUE = "overdue"
#: What a hook may report. ``landed`` and ``overdue`` are the sweep's, never a writer's.
TREE_STATES = frozenset({STATE_READ, STATE_UNKNOWN})
#: How long work may stay off the entry's line before the reviewer is asked about it (R-KR-54: the
#: owner's seven days, KC-D7).
LANDING_WINDOW = timedelta(days=7)
#: Entries one sweep pass looks at — the ones looked at longest ago first, so a backlog larger than a
#: pass is walked in turn rather than the same page read forever.
LANDING_ENTRIES_PER_PASS = 2_000
#: The most dirty paths one reading carries; the hook stops there and says so (`truncated`).
#: `knowledge-tree.sh` spells the same number; a test holds the two equal.
MAX_DIRTY_PATHS = 2_000
#: The most entries one reading is recorded on — a batch write's entries.
MAX_ENTRIES_PER_READING = 100
#: A fingerprint as the line's rule writes it (`span_fingerprint`: 32 hex digits of a sha256).
_FINGERPRINT = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True)
class TreeState:
    """The writer's tree as its hook read it.

    ``root`` is the tree's top directory on the writer's machine and ``dirty`` every path git called
    modified, added, deleted, renamed or untracked, relative to it — a path from the repository's root,
    which is what the path resolver reads. ``root`` names nothing in the graph and is never joined to them:
    an absolute path resolves to no file (ADR-186); ``fingerprints`` the working copy of
    each by the line's rule ("" — deleted in the tree; a path missing — not measured); ``truncated`` —
    the hook stopped at `MAX_DIRTY_PATHS`, so a path missing from ``dirty`` may still be uncommitted.
    """

    state: str
    head: str = ""
    root: str = ""
    dirty: tuple[str, ...] = ()
    truncated: bool = False
    fingerprints: Mapping[str, str] = field(default_factory=dict)
    #: HEAD measured against the default branch in the writer's tree (``head_ahead``): the default's
    #: name as the hook learned it from Council, and ``yes`` / ``no`` / ``unknown``.
    ahead_of: str = ""
    ahead: str = "unknown"

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> TreeState:
        """Read a hook's reading; anything it cannot read is refused rather than guessed at."""
        state = str(payload.get("state") or "")
        if state not in TREE_STATES:
            msg = f"unknown tree state {state!r}; a hook reports one of {sorted(TREE_STATES)}"
            raise ValueError(msg)
        dirty = payload.get("dirty") or []
        if not isinstance(dirty, list) or not all(isinstance(p, str) for p in dirty):
            msg = "dirty must be a list of paths relative to the tree's root"
            raise ValueError(msg)
        if len(dirty) > MAX_DIRTY_PATHS:
            msg = f"a reading carries at most {MAX_DIRTY_PATHS} dirty paths, got {len(dirty)}"
            raise ValueError(msg)
        prints = payload.get("fingerprints") or {}
        if not isinstance(prints, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and (v == "" or _FINGERPRINT.fullmatch(v))
            for k, v in prints.items()
        ):
            msg = "fingerprints must map a dirty path to its working copy's fingerprint, or '' when deleted"
            raise ValueError(msg)
        return cls(
            state=state,
            head=str(payload.get("head") or ""),
            root=str(payload.get("root") or "").rstrip("/"),
            dirty=tuple(dict.fromkeys(p.strip("/") for p in dirty if p.strip("/"))),
            truncated=bool(payload.get("truncated") is True),
            fingerprints={k.strip("/"): v for k, v in prints.items() if k.strip("/")},
            **_head_ahead(payload.get("head_ahead")),
        )


def _head_ahead(raw: object) -> dict[str, str]:
    """The ``head_ahead`` measurement of a reading, or nothing when the hook did not send one."""
    if not isinstance(raw, dict):
        return {}
    ahead = str(raw.get("ahead") or "unknown")
    return {"ahead_of": str(raw.get("default") or ""), "ahead": ahead if ahead in {"yes", "no"} else "unknown"}


#: The writer's HEAD kept on each entry the write produced, when the hook measured it AHEAD of the
#: default branch Council has for this project (ADR-061 amendment 2026-10-28). A ref the hook named is
#: not trusted by its name alone: it must be a default branch of THIS project, or the measurement was
#: made against something else and says nothing. Read back as the branch's own work by the branch listing.
WRITTEN_AHEAD_CYPHER = """
// uncommitted:written-ahead
MATCH (k:KnowledgeEntry {project_id: $pid})
WHERE k.fqn IN $fqns
  AND EXISTS { MATCH (d:Branch {project_id: $pid}) WHERE d.is_default = 'true' AND d.name = $default }
SET k.written_ahead_of_default = $head
RETURN count(k) AS written
"""


async def record_written_ahead(
    repo: Neo4jRepository, project_id: str, entry_fqns: Sequence[str], tree: TreeState,
) -> int:
    """Keep the writer's HEAD on these entries as their branch's own work, when it was ahead of the
    default. Nothing is written for any other answer: ``no`` and ``unknown`` prove nothing."""
    if tree.ahead != "yes" or not tree.head or not tree.ahead_of or not entry_fqns:
        return 0
    rows = await repo.query(
        WRITTEN_AHEAD_CYPHER, pid=project_id, fqns=list(entry_fqns), default=tree.ahead_of, head=tree.head,
    )
    return int(rows[0]["written"]) if rows else 0


def awaits_its_work(alias: str) -> str:
    """Cypher: the entry bound to ``alias`` describes work not yet on its line (R-KR-54). Its code is
    not checked while it waits: a difference between the entry and the line's code is then the
    work's absence, not the entry's error.

    A CASE and not an AND on purpose: its readers ask NOT of it, which makes an AND a disjunction, and
    beside an index seek Neo4j may answer one with a seek per branch
    (knowledge/note/9bdce8a557d84e7abda3ef48fe905b4c)."""
    return (
        f"(CASE WHEN coalesce({alias}.uncommitted_state, '') = '{STATE_READ}' "
        f"THEN coalesce({alias}.uncommitted_files, '{{}}') <> '{{}}' ELSE false END)"
    )


#: The files an entry bound to ``k`` is ABOUT, as two columns: ``paths`` — the files of what it
#: documents — and ``cited`` — its provenance files, only when somebody CITED them. Files its writing
#: session merely touched (`BASIS_SESSION_WINDOW`), and files of no recorded basis (every entry
#: written before 2026-10-28, most of them filled in by the same hook), ground no claim about the
#: entry: 2026-10-28 a note on branch visibility was marked as describing uncommitted work in two
#: documents its session had edited for another task. One spelling for every reader of the rule —
#: the mark, `written_against` and the sweep — so they cannot disagree about it.
def about_columns(entry: str, text: str = "") -> str:
    """:data:`ABOUT_COLUMNS` of the text bound to ``text`` (the entry itself when omitted): what it documents is its
    entry's, bound to ``entry`` — the links to code stay with the entry (BR-D4) — and what it cites is the text's own,
    as a citation belongs to the text it cites (BR-4.3c-2b-3)."""
    cites = text or entry
    return (
        f"[({entry})-[:DOCUMENTS]->(s) WHERE coalesce(s.file_path, s.path) IS NOT NULL"
        " | coalesce(s.file_path, s.path)] AS paths, "
        f"CASE WHEN {cites}.{PROVENANCE_BASIS} = '{BASIS_CITED}' THEN {cites}.provenance_files END AS cited"
    )


ABOUT_COLUMNS = about_columns("k")
#: :data:`ABOUT_COLUMNS` of a text bound to ``t`` whose entry is bound to ``k`` — an entry, or a revision of a line.
_TEXT_ABOUT_COLUMNS = about_columns("k", "t")

#: The text a reading names, bound to ``t``, and the entry it is a text of, bound to ``k`` — the entry itself, or the
#: entry a revision is OF (``<entry>@<n>``). Each label is sought by its own ``fqn`` index (``anchors.text_by_fqn``).
_THE_TEXT_AND_ITS_ENTRY = (
    f"{text_by_fqn('$fqn', '', alias='t')}"
    "WITH t WHERE t.project_id = $pid "
    "OPTIONAL MATCH (t)-[:REVISION_OF]->(head:KnowledgeEntry) "
    "WITH t, coalesce(head, t) AS k "
)

#: The text's line (the first branch the text is anchored on) and the files its entry is about.
ENTRY_FILES_CYPHER = f"""
// uncommitted:entry-files
{_THE_TEXT_AND_ITS_ENTRY}
OPTIONAL MATCH (t)-[:ANCHORED_IN]->(b:Branch)
WITH t, k, b ORDER BY b.fqn
WITH t, k, collect(b)[0] AS line
RETURN line.fqn AS line_fqn, line.repo_id AS repo_id, line.name AS branch, {_TEXT_ABOUT_COLUMNS}
"""

#: Every property a reading leaves on the text it was made for: what :data:`WRITE_CYPHER` sets, and what the sweep
#: moves on after. A reading describes one text (ADR-233, BR-4.3): a revision keeping a head's text before an edit
#: takes these with it, and the edited head starts without them.
READING_PROPERTIES = (
    "uncommitted_state", "uncommitted_over", "uncommitted_files", "uncommitted_line", "uncommitted_at",
    "uncommitted_landed_at", "uncommitted_checked_at", "written_against",
)

WRITE_CYPHER = f"""
// uncommitted:write
{text_by_fqn('$fqn', '')}WITH k WHERE k.project_id = $pid
SET k.uncommitted_state = $state, k.uncommitted_over = $over, k.uncommitted_files = $files,
    k.uncommitted_line = $line, k.uncommitted_at = $at, k.uncommitted_landed_at = null,
    k.uncommitted_checked_at = null, k.written_against = $against
"""

FILE_FINGERPRINTS_CYPHER = """
// uncommitted:file-fingerprints
MATCH (f:File) WHERE f.fqn IN $fqns
RETURN f.fqn AS fqn, f.file_fingerprint AS fingerprint
"""


def _cited(raw: object) -> list[str]:
    if isinstance(raw, list):
        return [str(p) for p in raw if p]
    try:
        parsed = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    return [str(p) for p in parsed if p] if isinstance(parsed, list) else []


@dataclass(frozen=True)
class _OnLine:
    identity: str
    path: str
    #: None — the line holds the file and never measured it (stored before `file_fingerprint`).
    fingerprint: str | None


async def _on_line(
    repo: Neo4jRepository,
    paths: Sequence[str],
    layers: Sequence[str],
    repo_roots: Sequence[str],
) -> dict[str, _OnLine]:
    """Each path as the line has it, through the one path resolver; absent — not on the line, or a
    path naming two files."""
    anchors = await anchors_for_paths(repo, list(paths), layers, repo_roots)
    chosen = {path: found[-1] for path, found in anchors.items() if found}
    rows = await repo.query(FILE_FINGERPRINTS_CYPHER, fqns=sorted({a.file_fqn for a in chosen.values()}))
    prints = {str(row["fqn"]): row["fingerprint"] for row in rows}
    return {
        path: _OnLine(
            identity=entity_identity(anchor.file_fqn, anchor.layer),
            path=anchor.path,
            fingerprint=None if prints.get(anchor.file_fqn) is None else str(prints[anchor.file_fqn]),
        )
        for path, anchor in chosen.items()
    }


async def _layers(repo: Neo4jRepository, project_id: str, repo_id: str, branch: str) -> list[str]:
    if not branch:
        return [project_id]
    return await line_layers(repo, project_id=project_id, repo_id=repo_id, branch=branch)


def _names_cited(path: str, cited: Sequence[str]) -> bool:
    return any(path == c or c.endswith(f"/{path}") or path.endswith(f"/{c}") for c in cited)


@dataclass(frozen=True)
class _About:
    """The files an entry is about, read off `ABOUT_COLUMNS`."""

    documented: tuple[str, ...]
    cited: tuple[str, ...]

    @classmethod
    def of(cls, row: Mapping[str, Any]) -> _About:
        return cls(
            documented=tuple(str(p) for p in row["paths"] or []), cited=tuple(_cited(row["cited"])),
        )

    def paths(self) -> list[str]:
        """What has to be resolved on the line to judge a file against this entry."""
        return [*self.cited, *self.documented]

    def identities(self, found: Mapping[str, _OnLine]) -> set[str]:
        return {f"file/{p}" for p in self.documented} | {found[c].identity for c in self.cited if c in found}

    def holds(self, path: str, on_line: _OnLine | None, identities: set[str]) -> bool:
        """Is ``path`` — as the line resolves it, or a file the line does not hold — this entry's?"""
        return on_line.identity in identities if on_line is not None else _names_cited(path, self.cited)


async def unchanged_since_written(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    written: Mapping[str, Mapping[str, str | None]],
) -> set[str]:
    """The entries whose every file is on the line now exactly as the entry was written against it
    (`written_against`, KC-2.29): written together with their code, and nothing they are about moved.

    An entry with no such record, a file nobody measured (None) on either side, or a file the line
    no longer resolves to one copy is left out — it is no known answer «this entry holds». The paths
    are the line's stored spellings, resolved exactly; a new file kept under the writer's own path is
    resolved only when the line stores it under the same one.
    """
    if not written:
        return set()
    layers = await _layers(repo, project_id, repo_id, branch)
    on_line = await _on_line(repo, sorted({p for files in written.values() for p in files}), layers, ())
    return {
        fqn for fqn, files in written.items()
        if files and all(
            fingerprint is not None and path in on_line and on_line[path].fingerprint == fingerprint
            for path, fingerprint in files.items()
        )
    }


async def record_written_over(
    repo: Neo4jRepository,
    *,
    project_id: str,
    entry_fqn: str,
    tree: TreeState,
    repo_roots: Sequence[str] = (),
    now: datetime | None = None,
) -> bool:
    """Keep what the writer's tree said about the work this entry is about (R-KR-55).

    ``entry_fqn`` names the text the write produced: an entry, or a revision (``<entry>@<n>``). Returns False when
    it names no text of this project — nothing is written. A reading that stopped
    at its ceiling and found none of the entry's files cannot say they were committed: ``unknown``.
    """
    rows = await repo.query(ENTRY_FILES_CYPHER, fqn=entry_fqn, pid=project_id)
    if not rows:
        return False
    row = rows[0]
    at = (now or datetime.now(UTC)).isoformat()
    line = str(row["line_fqn"] or "")
    uncommitted: dict[str, dict[str, str | None]] = {}
    #: Every file the entry is about, as the entry saw it (KC-2.29): the writer's copy of a dirty one,
    #: the line's of a clean one; None — nobody measured it.
    against: dict[str, str | None] = {}
    state = tree.state
    if state == STATE_READ:
        layers = await _layers(repo, project_id, str(row["repo_id"] or ""), str(row["branch"] or ""))
        entry = _About.of(row)
        written = {path: path for path in tree.dirty}
        found = await _on_line(repo, [*written.values(), *entry.paths()], layers, repo_roots)
        about = entry.identities(found)
        for on in found.values():
            if on.identity in about:
                against.setdefault(on.path, on.fingerprint)
        for path, asked in written.items():
            work = tree.fingerprints.get(path)
            if asked in found and found[asked].identity in about:
                against[found[asked].path] = work
                if work is None or found[asked].fingerprint != work:
                    uncommitted[found[asked].path] = {"was": found[asked].fingerprint, "work": work}
            elif asked not in found and _names_cited(path, entry.cited) and work != "":
                against[path] = work
                uncommitted[path] = {"was": "", "work": work}
        if tree.truncated and not uncommitted:
            state = STATE_UNKNOWN
    await repo.query(
        WRITE_CYPHER, fqn=entry_fqn, pid=project_id, state=state,
        over=tree.head if state == STATE_READ else "",
        files=json.dumps(dict(sorted(uncommitted.items()))), line=line, at=at,
        against=json.dumps(dict(sorted(against.items())) if state == STATE_READ else {}),
    )
    return True


@dataclass(frozen=True)
class OverdueWork:
    """An entry whose work has not reached its line in `LANDING_WINDOW`."""

    entry_fqn: str
    line_fqn: str
    #: The commit its writer's tree stood on.
    over: str
    files: tuple[str, ...]


@dataclass(frozen=True)
class LandedWork:
    """One sweep pass over the entries waiting for their work: how many it looked at, how many lost
    the mark, and every entry overdue after it — the ones that became overdue now and the ones still
    waiting since."""

    looked: int
    landed: int
    overdue: tuple[OverdueWork, ...]


_WAITING = (
    f"coalesce(t.uncommitted_state, '') IN ['{STATE_READ}', '{STATE_OVERDUE}'] "
    "AND coalesce(t.uncommitted_files, '{}') <> '{}'"
)

#: Every text waiting for its work — an entry, or a revision of a line (BR-4.3b-2), each bound to ``t`` with the
#: entry whose files it is about bound to ``k``.
AWAITING_CYPHER = f"""
// uncommitted:awaiting
CALL () {{
  MATCH (t:KnowledgeEntry {{project_id: $pid}}) WHERE {_WAITING}
  RETURN t, t AS k
  UNION
  MATCH (t:KnowledgeRevision {{project_id: $pid}}) WHERE {_WAITING}
  MATCH (t)-[:REVISION_OF]->(k:KnowledgeEntry)
  RETURN t, k
}}
OPTIONAL MATCH (b:Branch {{fqn: t.uncommitted_line}})
RETURN t.fqn AS fqn, t.uncommitted_state AS state, t.uncommitted_files AS files,
       t.uncommitted_over AS over, t.uncommitted_at AS at, t.uncommitted_line AS line_fqn,
       t:KnowledgeRevision AS revision, b.repo_id AS repo_id, b.name AS branch, {_TEXT_ABOUT_COLUMNS}
ORDER BY coalesce(t.uncommitted_checked_at, ''), t.fqn
LIMIT $limit
"""

#: The landing also gives each live anchor of a landed text — an entry or a revision — with no point yet the
#: observation its line is at now (ADR-233, BR-D1; the other rules of the point are ``anchor_points``'); a
#: completed anchor takes that tip as its commit, the one commit the handle can name that is known to hold the work.
LANDED_CYPHER = f"""
// uncommitted:landed
UNWIND $rows AS row
{text_by_fqn('row.fqn', 'row')}
SET k.uncommitted_files = row.files, k.uncommitted_state = row.state, k.uncommitted_checked_at = $at,
    k.uncommitted_landed_at = CASE WHEN row.state = '{STATE_LANDED}' THEN $at
                                   ELSE k.uncommitted_landed_at END
WITH k, row WHERE row.state = '{STATE_LANDED}'
CALL (k) {{
  MATCH (k)-[a:ANCHORED_IN]->(b:Branch)
  WHERE a.point_seq IS NULL AND b.tip_seq IS NOT NULL
    AND coalesce(a.incarnation, '1') = coalesce(b.incarnation, '1')
  SET a.point_seq = b.tip_seq, a.point_sha = b.tip_sha
  SET a.commit_sha = CASE WHEN a.anchor_state = '{ANCHOR_ANCHORED}' THEN b.tip_sha ELSE a.commit_sha END
}}
"""


def _still_waiting(file: Mapping[str, str | None], now: _OnLine | None) -> dict[str, str | None] | None:
    """The file's record while it has not reached the line, or None once it has: the line's copy is
    the working copy, or has moved since the write (appeared, gone, changed). A line copy that was
    unmeasured takes its first fingerprint as what it is measured against from here."""
    was, work = file.get("was"), file.get("work")
    if now is None:
        return dict(file) if was == "" and work != "" else None
    if now.fingerprint is None:
        return dict(file)
    if work and now.fingerprint == work:
        return None
    if was is None:
        return {"was": now.fingerprint, "work": work}
    return dict(file) if now.fingerprint == was else None


def _left_waiting(
    fqn: str,
    files: Mapping[str, Mapping[str, str | None]],
    about: _About,
    on_line: Mapping[str, _OnLine],
) -> dict[str, dict[str, str | None]]:
    """What an entry still waits for: each file it is about that has not reached its line.

    A file it is NOT about leaves the record here — kept by a mark written before the basis of its
    provenance counted (`ABOUT_COLUMNS`), it was a file the writing session touched, and waiting for
    it was the false «[WORK NOT ON LINE YET]». Logged, so a mark that shrank says why.
    """
    identities = about.identities(on_line)
    left: dict[str, dict[str, str | None]] = {}
    ungrounded: list[str] = []
    for path, file in files.items():
        if not about.holds(path, on_line.get(path), identities):
            ungrounded.append(path)
            continue
        still = _still_waiting(file, on_line.get(path))
        if still is not None:
            left[path] = still
    if ungrounded:
        logger.info(
            "uncommitted: %s no longer waits for %s — the entry is not about them (session-window or "
            "unknown-basis provenance)", fqn, ", ".join(sorted(ungrounded)),
        )
    return left


async def landed_work(
    repo: Neo4jRepository,
    *,
    project_id: str,
    repo_roots: Sequence[str] = (),
    now: datetime | None = None,
) -> LandedWork:
    """Drop from each waiting text the files that reached its line; name the entries that waited too long.

    One page of `LANDING_ENTRIES_PER_PASS` a pass, the texts looked at longest ago first; a text
    becomes overdue in the pass that looks at it after `LANDING_WINDOW`, at most one full walk late. Only
    an overdue ENTRY is named for the reviewer: a revision's overdue work is no code task (module docstring).
    """
    moment = now or datetime.now(UTC)
    rows = await repo.query(AWAITING_CYPHER, pid=project_id, limit=LANDING_ENTRIES_PER_PASS)
    by_line: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        by_line.setdefault((str(row["repo_id"] or ""), str(row["branch"] or "")), []).append(row)
    looked: list[dict[str, str]] = []
    landed = 0
    overdue: list[OverdueWork] = []
    for (repo_id, branch), entries in by_line.items():
        layers = await _layers(repo, project_id, repo_id, branch)
        waiting = {str(e["fqn"]): json.loads(str(e["files"] or "{}")) for e in entries}
        abouts = {str(e["fqn"]): _About.of(e) for e in entries}
        on_line = await _on_line(repo, _paths_to_ask(waiting, abouts), layers, repo_roots)
        for entry in entries:
            fqn = str(entry["fqn"])
            left = _left_waiting(fqn, waiting[fqn], abouts[fqn], on_line)
            state, asked = _judged(entry, left, moment)
            landed += int(state == STATE_LANDED)
            overdue.extend([asked] if asked is not None else [])
            looked.append({"fqn": fqn, "files": json.dumps(dict(sorted(left.items()))), "state": state})
    if looked:
        # Every entry looked at is stamped, changed or not: the next pass starts where this one ended.
        await repo.query(LANDED_CYPHER, rows=looked, at=moment.isoformat())
    return LandedWork(looked=len(rows), landed=landed, overdue=tuple(overdue))


def _judged(
    text: Mapping[str, Any], left: Mapping[str, Any], moment: datetime,
) -> tuple[str, OverdueWork | None]:
    """A waiting text's state after this pass, and the review request it owes: ``landed`` with nothing left to wait
    for, ``overdue`` once it has waited past `LANDING_WINDOW`. Only an overdue ENTRY is asked of the reviewer."""
    if not left:
        return STATE_LANDED, None
    state = str(text["state"])
    if state == STATE_READ and _older_than(str(text["at"] or ""), moment - LANDING_WINDOW):
        state = STATE_OVERDUE
    if state != STATE_OVERDUE or text["revision"]:
        return state, None
    return state, OverdueWork(
        entry_fqn=str(text["fqn"]), line_fqn=str(text["line_fqn"] or ""), over=str(text["over"] or ""),
        files=tuple(sorted(left)),
    )


def _paths_to_ask(waiting: Mapping[str, Mapping[str, Any]], abouts: Mapping[str, _About]) -> list[str]:
    """Every path a line's entries wait for or are about — one read of the line answers them all."""
    return sorted({p for w in waiting.values() for p in w} | {p for a in abouts.values() for p in a.paths()})


def _older_than(stamp: str, cutoff: datetime) -> bool:
    try:
        written = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    return written.replace(tzinfo=written.tzinfo or UTC) < cutoff
