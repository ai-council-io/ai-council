"""`graph-schema.md` is the single source of truth, so it has to know the truth.

CLAUDE.md says the Neo4j schema is defined ONLY in `docs/graph-schema.md` and
that every other document refers to it. When AF-28 built the export field
registry it measured what `:Convention` and `:KnowledgeEntry` really carry, and
the answer was fourteen properties more than the document had — every stamp that
decides how an entry STANDS (deleted, archived, provisional, promoted, draft
ownership, provenance) was absent from the one file people are told to read.

That is not a documentation nicety. Those properties are exactly the ones a
reader has to know about to reason correctly: `provisional_until` decides
whether an entry reaches an agent at all, `draft_owner_id` decides who may see
it, and the three convention deletion stamps are the difference between "an
operator removed this rule" and "it is switched off" — a distinction the export
collapsed once already, with a policy re-sync reviving what a human had deleted.

So the document is checked against the registry, in the direction that matters:
a property the code declares must APPEAR in the schema block. The reverse is not
enforced — the document legitimately describes more than the export cares about
(edges, indexes, prose), and a gate that demanded symmetry would fight the
document instead of protecting it.

## Where this gate runs

Until 2026-11-18 it read `docs/graph-schema.md`. The schema now lives in the knowledge base as
articles of consecutive sections (index `knowledge/note/1149a495468347efa78da9a106d06e8a`) and the
file is gone, so the gate reads the schema from a live stand's Neo4j through `tracker_from_stand.py`
and skips with the reason on a stand that does not carry the index. The knowledge base is a running
service, not a file in the checkout, which is why this is an integration test and not a unit one:

    uv run pytest tests/integration/test_graph_schema_documents_node_properties.py -q
"""

from __future__ import annotations

import functools
import pathlib
import re

from ai_council_shared.export.fields import NODE_FIELDS, Kind

from tests.integration import tracker_from_stand as stand

INDEX = "knowledge/note/1149a495468347efa78da9a106d06e8a"

#: Every article of the schema starts with this prefix; the index's table must name all of them.
_ARTICLE_TITLE = "^Схема графа \\(файл docs/graph-schema\\.md\\): .*"
#: Floor from the schema as it stood when it moved (2026-11-18: 8 articles, 2 337 lines).
_MIN_ARTICLES = 5


@functools.cache
def _schema() -> str:
    """The schema text: the index's articles joined in the file's order (read once per run)."""
    return stand.read_tracker(INDEX, "graph schema").text


def _node_block(label: str) -> str:
    """The `:Label { … }` block of the schema document.

    Read from the schema's own articles rather than from the registry, because the point of the
    check is that the text a human opens carries the property.
    """
    text = _schema()
    start = text.index(f":{label} {{")
    end = text.index("\n}", start)
    return text[start:end]


#: The pointer a label's block leaves in the file when it moves to the knowledge base (owner's
#: decision 2026-10-28, `knowledge/decision/ceb708f348f744308b9dfbe42bdbeed7`). Read off the file, so
#: a moved label is never listed here by hand.
_MOVED = re.compile(r"^:(\w+) — свойства узла перенесены в базу знаний[^\n]*\n\s*(knowledge/\w+/[0-9a-f]{32})", re.M)
#: A line that SAYS a block moved, whatever follows it. Every one must parse as `_MOVED`: a pointer in
#: another form is a block that left the file and is read by nothing — not by this module, not by the leg.
_ANNOUNCED = re.compile(r"^:(\w+) — свойства узла перенесены", re.M)
#: A label the document names as a node where it draws edges: `(:Label`, `(x:Label`. PascalCase only —
#: a relationship type written the same way in a comment (`(:MENTIONS)`) is not a node.
_NAMED_NODE = re.compile(r"(?<![\[\w])\(\w*:([A-Z][a-z]\w*)(?=[\s{)])")
_LEG = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "internal" / "schema-entry-leg.sh"


def _moved() -> dict[str, str]:
    return dict(_MOVED.findall(_schema()))


def _described(text: str) -> set[str]:
    """Labels the document describes: a `:Label {` block, a one-line `(:Label {…})`, or a pointer."""
    return set(re.findall(r"^:(\w+) \{", text, re.M)) | set(re.findall(r"\(:(\w+) \{", text)) | set(_moved())


def _label_problem(label: str) -> str:
    """Why `label` fails the contract, or "" when it holds."""
    if label in _moved():
        smoke = _LEG.with_name("e2e-smoke.sh").read_text(encoding="utf-8")
        if not (_LEG.is_file() and "schema_entry_leg" in smoke):
            return (
                f":{label} has moved to {_moved()[label]}, and nothing on the stand reads it: the property "
                f"check of a moved block lives in {_LEG.name}, sourced and called by e2e-smoke.sh"
            )
        # A block starts its line; `(me:Branch {project_id: …})` in a Cypher example is not one.
        if re.search(rf"^:{label} \{{", _schema(), re.M):
            return f":{label} has a pointer AND a block in the schema — two copies of one schema part drift"
        return ""
    block = _node_block(label)
    documented = set(re.findall(r"^\s{2}(\w+):", block, re.M))
    # Edges are not node properties: `bindings`, `documents` and `branches` are
    # projections of APPLIES_TO / DOCUMENTS / ANCHORED_IN, and the document
    # describes them in the edge sections where they belong.
    declared = {f.prop for f in NODE_FIELDS[label] if f.kind is not Kind.EDGE}
    # `fqn` is the identity every node carries and the document states once, in
    # the section about FQNs, rather than in each block.
    declared.discard("fqn")
    # Properties whose name begins with an underscore are internal markers the
    # domain writes for its own bookkeeping (`_seed_created`), not schema.
    declared = {p for p in declared if not p.startswith("_")}

    missing = sorted(declared - documented)
    if not missing:
        return ""
    return (
        f":{label} carries {missing} in the code and the schema document does "
        f"not mention them. That document is the single source of truth, and a stamp nobody can read "
        f"about is a stamp the next reader will collapse into something else — which is precisely how "
        f"the export lost three distinct reasons for a convention being inactive."
    )


def test_every_declared_property_is_in_the_schema_document() -> None:
    """A label whose block is in the schema is judged here; a moved one is judged on the stand.

    The property check of a block that lives in its own entry runs in smoke leg 16zk
    (`scripts/internal/schema-entry-leg.sh`), which reads the entry the pointer names. This test
    holds what it can hold without that leg: the moved label left a pointer to one entry, and the leg
    that reads moved pointers is wired into the gate. Every moved label is held so, the registry's or
    not (`:Branch` is not in it): the population is the registry and the pointers, both read off
    their source. The population is read at run time, so it is looped here and not parametrized —
    a parameter list would need the stand at collection.
    """
    problems = [_label_problem(label) for label in sorted(set(NODE_FIELDS) | set(_moved()))]
    assert not any(problems), "\n".join(p for p in problems if p)


def test_the_index_names_the_whole_schema() -> None:
    """The positive control: without it every check above passes over an empty text."""
    tracker = stand.read_tracker(INDEX, "graph schema")
    assert len(tracker.addresses) >= _MIN_ARTICLES, (
        f"the index names {len(tracker.addresses)} articles, below the floor of {_MIN_ARTICLES}"
    )
    unlisted = stand.unlisted_by_title(tracker, _ARTICLE_TITLE)
    assert not unlisted, "schema articles the index's table does not name, so no gate reads them: " + "; ".join(
        unlisted[:10]
    )


def test_every_move_the_file_announces_names_its_entry() -> None:
    """A pointer is read in one form only — the entry's address alone at the start of the next line —
    and a pointer in any other form is read by nothing: neither the test above nor the leg sees the
    label, so a block that left the file with a mistyped pointer is checked nowhere."""
    announced = _ANNOUNCED.findall(_schema())
    unread = sorted(set(announced) - set(_moved()))
    assert not unread, (
        f"{[':' + label for label in unread]} say their block moved, and no entry address follows on the next "
        f"line, so the leg reads nothing for them; write the pointer as the other moved labels have it"
    )


def test_every_label_the_document_names_is_described_in_it() -> None:
    """A block cut with no pointer left behind takes its label out of every check above: the registry
    names only some labels, and the pointers name only what moved. Where the document draws its edges
    it still names the node — `(:ClaimReviewRequest)-[:COMPARED]->…` — so a node it names must be
    described in it: by its block, a one-line `(:Label {…})`, or a pointer.

    What it does not see: a label the document no longer names anywhere in a node pattern. Cut the
    block together with every edge that names it, and nothing here can tell it ever existed.
    """
    text = _schema()
    undescribed = sorted(set(_NAMED_NODE.findall(text)) - _described(text))
    assert not undescribed, (
        f"the schema names {[':' + label for label in undescribed]} as nodes and describes none of them — no block, "
        f"no one-line property set, no pointer to the entry it moved to"
    )


def test_the_check_reads_a_real_block() -> None:
    """Guards the guard: a typo'd label would make every assertion vacuous, and a pointer pattern that
    parses nothing would send every label to the block check — where a moved one raises instead of
    being judged on the stand. The named-node pattern must reach a moved label too, or the check of a
    cut block holds only the labels still in the file."""
    assert "severity" in _node_block("Convention")
    assert "KnowledgeEntry" in _moved(), "the moved :KnowledgeEntry pointer no longer parses"
    named = set(_NAMED_NODE.findall(_schema()))
    assert "Convention" in _described(_schema())
    assert named & set(_moved()), "the document names no moved label as a node — the cut-block check judges none"
