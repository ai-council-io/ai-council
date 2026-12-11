"""Provenance as data rather than prose (AM-10.1).

Provenance already exists in this base — as sentences. Entries say "verified live", "checked
by measurement", "reconciled with current code". None of it is queryable. Its readers today:
the cited files become `:TOUCHED` edges (`knowledge.link_touched_files`), which put an entry in
front of whoever opens those files; the source tells the knowledge review which entries are
ticket history (`claim_reviews.ticket_history`). The freshness check that first read both
(AM-10.2) went with the curator (KC-2.21): whether a claim still holds is the knowledge
review's mark now.

## What is stored, and what is deliberately not

The roadmap names three things: the commit a claim was made against, the files it cites, and
the source that produced it.

**The commit is not stored here.** The `ANCHORED_IN` edge already carries `commit_sha`, and
this project has an explicit precedent against denormalising a derivable value — see the entry
"Session `edited_files` derived from `client_hook_event` — no denormalised column". A copy on
the node would be a second source of truth that drifts from the one the branch machinery
maintains. A reader that needs the commit reads the anchor.

**Cited files and source kind are stored**, because nothing can derive them: only the writer
knows which files it read and what produced the entry.

## Absence is a first-class answer

817 entries already exist with no provenance, so every read treats absence as "unknown" —
never an error, and never confused with "recorded, cited nothing". `recorded` says which of
the two it is, because "I did not say" and "I checked and there were none" are different
claims, and a backfill that conflated them would overwrite a considered "cites nothing".
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ai_council_shared.agent_job_contract import TICKET_HISTORY_PROVENANCE

__all__ = [
    "BASIS_CITED",
    "BASIS_SESSION_WINDOW",
    "CITATION_PROPERTIES",
    "KNOWN_BASES",
    "KNOWN_SOURCES",
    "MAX_CITED_FILES",
    "PROVENANCE_BASIS",
    "PROVENANCE_FILES",
    "PROVENANCE_SOURCE",
    "PROVENANCE_WORK_REF",
    "SOURCE_DISTILL",
    "SOURCE_IMPORT",
    "provenance_props",
    "read_provenance",
]

PROVENANCE_SOURCE = "provenance_source"
PROVENANCE_FILES = "provenance_files"

#: Which unit of work produced the entry (AM-11.3). The SLOT half of a seed's identity:
#: the body hash answers "changed?", this answers "already captured?". One unit of work
#: gets at most one draft, so re-running the historical seed cannot duplicate.
PROVENANCE_WORK_REF = "provenance_work_ref"

#: An entry that arrived in an export bundle. Named because the import path needs
#: to say it: stamping "session" there attributed a copied claim to somebody
#: working in the target project, which is a claim about who to ask about it.
SOURCE_IMPORT = "import"

#: An entry a machine distilled from a ticket (ADR-056 phase 5). Named for the same reason
#: as `import`, and it was missing for longer: the distill agent writes through the
#: ordinary `store_knowledge` tool, which carries no provenance argument, so all 208
#: distilled entries on the reference installation claimed `session` — "a person wrote
#: this while working". The entry stays in the trusted layer (ADR-056 records why the
#: expiring provisional layer is the wrong home for it); it just stops claiming a human.
#: The word itself is the shared one the write path stamps from the job's token
#: (`agent_job_contract.provenance_source_for_job`), so the two cannot spell it apart.
SOURCE_DISTILL = TICKET_HISTORY_PROVENANCE

#: Where an entry came from. Kept a small closed set so the field stays queryable — the point
#: of provenance-as-data is being able to ask "which claims came from a scan".
KNOWN_SOURCES = frozenset({
    "session",   # an agent or human wrote it while working
    "scan",      # produced from an analysis pass
    "job",       # produced by a background job
    "mr",        # extracted from a merged change (AM-11.2)
    "seed",      # extracted from history during onboarding (AM-11.3)
    "distill",   # a machine distilled it from a ticket (ADR-056 phase 5, AF-68)
    "import",    # came in through a knowledge bundle
    "unknown",   # absent, or a source name this version does not recognise
})

#: How the provenance files were obtained — two different claims that one list used to carry.
#: ``cited``: somebody named the files the claim rests on (the author's ``cited_files``, an import,
#: a distillation). ``session_window``: the files the writing session touched since its previous
#: write, filled in by the knowledge-provenance hook. The second is evidence the WORK touched those
#: files (`:TOUCHED`), never that the entry is ABOUT them: measured 2026-10-28, a note on branch
#: visibility carried two documents its session had edited for another task, and the uncommitted-
#: work mark said the note described work in them. Absent on entries written before the basis was
#: recorded — readers treat that as "nobody can say", which grounds no claim about the entry.
PROVENANCE_BASIS = "provenance_basis"
BASIS_CITED = "cited"
BASIS_SESSION_WINDOW = "session_window"
KNOWN_BASES = frozenset({BASIS_CITED, BASIS_SESSION_WINDOW})

#: Every property a citation leaves on the text it cites (BR-4.3c-2b-3): a revision keeping a head's text before an
#: edit takes them with it, as the text they describe. ``provenance_work_ref`` is not among them: it names the unit of
#: work that produced the ENTRY, the slot a seed is kept to one draft by.
CITATION_PROPERTIES = (PROVENANCE_SOURCE, PROVENANCE_FILES, PROVENANCE_BASIS)

#: Upper bound on recorded paths. A whole-repo refactor cites thousands of files, and a node
#: property holding all of them is neither readable nor useful — the `:TOUCHED` edges are meant
#: for the files a claim actually rests on.
MAX_CITED_FILES = 50


@dataclass(frozen=True)
class Citation:
    """The files an entry rests on, and the repository roots their paths are read against.

    A hook cites a path from the project root, an agent from the repository root; `file_scope`
    reads both once it knows the roots (ADR-186). Without roots a repository-relative path is still
    found, by the slower suffix fallback; a path carrying the repository segment the project does
    NOT store is then not. The two travel together from the request to the edges they become, so
    they are one value rather than a pair of parameters on every function between.

    ``paths`` is ``None`` when nobody said which files the entry rests on, and an empty list when
    somebody said "none" — two answers the stored provenance keeps apart. Either way the citation
    names no file and is falsy, as the list it replaced was.

    ``basis`` says how the paths were obtained (``PROVENANCE_BASIS``, 2026-10-28): named by somebody
    (``cited``), or the files the writing session touched (``session_window``), which reach
    ``:TOUCHED`` without being read as what the entry is about. It travels with the paths for the
    same reason the roots do.
    """

    paths: Sequence[str] | None = None
    repo_roots: Sequence[str] = ()
    basis: str = BASIS_CITED

    def __bool__(self) -> bool:
        return bool(self.paths)

    def usable(self) -> list[str]:
        """The cited paths, trimmed, without the blank ones."""
        return [path for path in (str(raw).strip() for raw in self.paths or ()) if path]


#: An entry written without a word about its files (``Citation.paths is None``).
NO_CITATION = Citation()


def provenance_props(
    source: str,
    cited_files: Sequence[str],
    work_ref: str = "",
    basis: str = BASIS_CITED,
) -> dict[str, str]:
    """Node properties recording where an entry came from.

    An unrecognised ``source`` is labelled ``unknown`` rather than refused. Provenance is
    metadata ABOUT knowledge; rejecting the entry because its source name is unfamiliar would
    discard the knowledge in order to protect the label, which is the wrong thing to lose.

    Files are deduplicated and sorted so that two writes of the same claim produce the same
    property, and capped so one sweeping change cannot bloat a node.

    **The bare default with nothing behind it records NOTHING.** ``session`` is true of every
    writer, so it identifies none, and stamping it turns "nobody has said yet" into the
    positive claim "said it cites nothing" — the distinction :func:`read_provenance` exists to
    keep apart. Measured before this guard, over all 1183 entries of this project: 279 carried
    a source with no files behind it, every one written since the mechanism landed, so "nobody
    has said yet" was reachable only for the 774 entries that PRE-date provenance.

    A NAMED source survives an empty file list: "a machine seeded this from history" is a fact
    about the entry even when the file list could not be obtained. Only the default goes
    silent, and only when it carries neither files nor a work ref.

    ``basis`` says how the files were obtained (see `PROVENANCE_BASIS`). One this version does not
    know is left out rather than stored as either claim: as ``cited`` it would make the entry
    describe work in files nobody named.
    """
    kind = source if source in KNOWN_SOURCES else "unknown"
    files = sorted({str(path) for path in cited_files if str(path).strip()})
    if kind == "session" and not files and not work_ref.strip():
        return {}
    props = {
        PROVENANCE_SOURCE: kind,
        # Stored as JSON text: Neo4j list properties are awkward to filter on, and the tag
        # field on these nodes already uses this encoding.
        PROVENANCE_FILES: json.dumps(files[:MAX_CITED_FILES]),
    }
    if basis in KNOWN_BASES:
        props[PROVENANCE_BASIS] = basis
    # Absent unless the entry came from an identifiable unit of work. Writing an empty
    # string would make every session entry share one "slot" and collide in the seed check.
    if work_ref.strip():
        props[PROVENANCE_WORK_REF] = work_ref.strip()
    return props


def _decode_files(raw: object) -> list[str]:
    """Cited files from a row value, tolerating every shape a read path may hand over.

    A corrupt or unexpected value yields an empty list rather than raising: one bad row must
    not take out a listing, and provenance is an aid to judgement, not a load-bearing field.
    """
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        decoded = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(decoded, list):
        return []
    return [str(item) for item in decoded]


def read_provenance(row: dict[str, Any]) -> dict[str, Any]:
    """Provenance of an entry, with absence reported rather than guessed.

    ``recorded`` distinguishes "this entry never recorded provenance" from "it recorded that
    it cited nothing". Both give an empty file list, and only one of them means the entry
    should be treated as unverifiable.
    """
    source_raw = row.get(PROVENANCE_SOURCE)
    files_raw = row.get(PROVENANCE_FILES)
    return {
        # Returned verbatim, NOT re-validated against `KNOWN_SOURCES`. Writes are normalised
        # already, so a stored value outside the set means the data was written by a version
        # that knew a source this one does not. Relabelling it `unknown` would destroy that
        # information to satisfy a check the write path had already done.
        "source": str(source_raw) if source_raw else "unknown",
        "cited_files": _decode_files(files_raw),
        # "never recorded provenance" versus "recorded that it cited nothing" — both yield an
        # empty list, and only the first means the entry is unverifiable.
        "recorded": bool(source_raw) or files_raw not in (None, ""),
        "work_ref": str(row.get(PROVENANCE_WORK_REF) or ""),
        # "" — written before the basis was recorded, or by a version this one does not know.
        "basis": str(row.get(PROVENANCE_BASIS) or ""),
    }
