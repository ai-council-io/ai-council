"""What goes into a vector must be prose about the thing, within the cap (AF-143/AF-144).

## The two defects this exists to make impossible

**One.** `knowledge_index` built its embedding text as
`f"KnowledgeEntry: {fqn} | title: {title} | type: {t} | {content}"`. With a real FQN that
prefix is 111 of the 160 characters the embedder is given: 49 characters of title survived and
the body never arrived. Every knowledge vector in the base therefore shared an identical-shaped
~100-character head, two unrelated entries sat at cosine 0.751, and the curator's clustering
had to be redesigned around a similarity floor that was an artefact of the prefix.

**Two.** `node_to_text` looked for a property called `pattern_type`. Nothing has ever written
that key — `:DetectedPattern` writes `type` (graph schema `knowledge/note/1149a495468347efa78da9a106d06e8a`) —
so the only property it found on a pattern node was `evidence`, and the whole embedded text was that property's JSON
dump. Measured live: the question "rank fusion evidence_answer retrieval" came back as five
`DetectedPattern` rows, matched on the literal word "evidence".

Both are the same failure: a producer's idea of what a node carries drifted from what the
writers write, and nothing executed the two against each other.

## How the roster is derived

Not from a list in this file. Every `VectorPoint(...)` construction in the tree is found by
AST, and the expression passed to `text=` must be a CALL — of a named producer, which this file
then executes. An author who writes a fresh f-string inline fails the first check; an author
who writes a new producer that front-loads a locator fails the second.

The node side is executed against the reference project (`run_analysis`, ~1.2 s, pure Python,
no containers), so the properties under test are the ones the plugins actually produce rather
than the ones anyone remembers.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest
from ai_council_plugins.context import NodeData
from ai_council_plugins.runner import run_analysis
from ai_council_shared.embedding_text import EMBEDDING_MAX_CHARS, evidence_to_prose
from ai_council_shared.graph_query import query_rows
from analysis_worker.serialization import stringify_properties
from analysis_worker.storage import (
    LABEL_TO_COLLECTION,
    node_to_text,
    project_node_properties,
)
from rag_service.knowledge_index import knowledge_embedding_text

from tests.graph_query_doubles import query_reply

_REPO = Path(__file__).resolve().parents[3]
_PROJECT = _REPO / "tests" / "reference" / "projects" / "python_clean_arch"

#: A UUID anywhere in the embedded head is the AF-143 defect returning: it is the single most
#: expensive thing that can occupy the cap, and it says nothing about the subject.
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

#: A serialized structure, recognised by its punctuation rather than by a field name — the
#: field name is exactly what drifted last time.
_JSON_DUMP = re.compile(r'\{"|\[\{|":\s*\[')


def _vector_point_sites() -> list[tuple[Path, int, ast.expr | None]]:
    """Every `VectorPoint(...)` in the tree, with the expression it passes to `text=`."""
    sites: list[tuple[Path, int, ast.expr | None]] = []
    for path in sorted((_REPO / "services").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover - a broken file is another test's problem
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name != "VectorPoint":
                continue
            text_arg = next((k.value for k in node.keywords if k.arg == "text"), None)
            sites.append((path, node.lineno, text_arg))
    return sites


class TestEveryWriterGoesThroughANamedProducer:
    def test_there_are_writers_to_check(self) -> None:
        """The roster is derived, so an empty roster would make every other check vacuous.

        This repository has shipped exactly that before: a gate asserting `is not None` about a
        function with a default, and a matcher that silently found 14 of 15 hooks.
        """
        writers = {path.name for path, _, _ in _vector_point_sites()}
        assert {"storage.py", "knowledge_index.py"} <= writers

    def test_the_embedded_text_is_never_built_inline(self) -> None:
        """`text=` must be a call, not an f-string assembled at the point of use.

        Not style. A producer with a name can be executed by the checks below; an expression
        buried in a `VectorPoint(...)` can only be read, and reading is what failed for as long
        as the knowledge prefix existed.
        """
        offenders = [
            f"{path.relative_to(_REPO)}:{line}"
            for path, line, arg in _vector_point_sites()
            if not isinstance(arg, ast.Name | ast.Call)
        ]
        assert not offenders, (
            f"embedding text built inline at {offenders} — give it a named producer so the "
            f"contract in ai_council_shared.embedding_text can be executed against it"
        )


class TestTheKnowledgeProducer:
    def test_the_head_is_the_title_not_a_locator(self) -> None:
        fqn_shaped_title = "How the branch overlay is recomputed after a merge"
        text = knowledge_embedding_text(
            title=fqn_shaped_title, entry_type="decision", content="body " * 200,
        )
        head = text[:EMBEDDING_MAX_CHARS]
        assert head.startswith(fqn_shaped_title)
        assert not _UUID.search(head)

    def test_a_long_title_survives_whole(self) -> None:
        """The median title in the live base is 83 characters; the old format kept 49."""
        title = "A" * 140
        head = knowledge_embedding_text(
            title=title, entry_type="note", content="irrelevant",
        )[:EMBEDDING_MAX_CHARS]
        assert title in head

    def test_the_type_is_carried(self) -> None:
        """`decision` versus `changelog` is a distinction questions are asked in."""
        text = knowledge_embedding_text(title="X", entry_type="decision", content="")
        assert "decision" in text

    def test_an_entry_with_no_type_does_not_emit_a_dangling_label(self) -> None:
        assert knowledge_embedding_text(title="X", entry_type="", content="") == "X"


class TestEvidenceIsProseNotAJsonDump:
    def test_reasons_and_roles_survive(self) -> None:
        rendered = evidence_to_prose(
            '{"reasons": ["naming: UserRepository", "repo_methods: 2"], '
            '"interface": "UserRepository"}',
        )
        assert "naming: UserRepository" in rendered
        assert "interface: UserRepository" in rendered
        assert '{"' not in rendered

    def test_a_purely_numeric_evidence_contributes_nothing(self) -> None:
        """`avg_ca: 1.0, ce_score: 0.93` — no query is ever nearer to 0.93."""
        assert evidence_to_prose('{"avg_ca": 1.0, "ce_score": 0.93, "cycle_count": 1}') == ""

    def test_a_malformed_value_is_kept_rather_than_erased(self) -> None:
        assert evidence_to_prose("not json at all") == "not json at all"

    def test_none_and_empty_are_empty(self) -> None:
        assert evidence_to_prose(None) == ""
        assert evidence_to_prose("   ") == ""


@pytest.fixture(scope="module")
def reference_nodes() -> dict[str, list[NodeData]]:
    """Vectorizable nodes of the reference project, grouped by label.

    The real pipeline, so the properties are the ones the plugins write. Pure Python — no
    containers — and about a second.
    """
    results = run_analysis(_PROJECT, "bookshop", ["python"])
    by_label: dict[str, list[NodeData]] = {}
    for layer in results.values():
        for node in (layer.nodes if layer and layer.nodes else []):
            if node.label in LABEL_TO_COLLECTION:
                by_label.setdefault(node.label, []).append(node)
    return by_label


class TestNodeTextAgreesWithWhatTheWritersWrite:
    def test_the_fixture_produces_several_vectorizable_labels(self) -> None:
        """Guard against a fixture change quietly emptying the checks below."""
        nodes = run_analysis(_PROJECT, "bookshop", ["python"])
        labels = {
            n.label
            for layer in nodes.values()
            for n in (layer.nodes if layer and layer.nodes else [])
            if n.label in LABEL_TO_COLLECTION
        }
        assert len(labels) >= 8, f"only {sorted(labels)} — the fixture stopped covering labels"

    def test_no_label_is_described_only_by_its_locators(
        self, reference_nodes: dict[str, list[NodeData]],
    ) -> None:
        """Every label must put SOMETHING descriptive before the fqn tail.

        This is the check that would have caught `pattern_type`: with nothing but `evidence`
        matching, a `DetectedPattern`'s head began with a JSON dump and its only real
        information — the pattern's type — never reached the vector.
        """
        bare: list[str] = []
        for label, nodes in sorted(reference_nodes.items()):
            head = node_to_text(nodes[0])[:EMBEDDING_MAX_CHARS]
            # The locator tail this function appends last. Anything before it is description.
            described = head.split(f"{label}: ")[0].strip(" |")
            if not described:
                bare.append(label)
        assert not bare, (
            f"{bare} reach the embedder as nothing but their fqn — the properties their "
            f"writer writes are not in _DISCRIMINATIVE_PROPERTIES"
        )

    def test_no_serialized_structure_reaches_the_embedder(
        self, reference_nodes: dict[str, list[NodeData]],
    ) -> None:
        dumped = [
            label
            for label, nodes in sorted(reference_nodes.items())
            for node in nodes[:5]
            if _JSON_DUMP.search(node_to_text(node)[:EMBEDDING_MAX_CHARS])
        ]
        assert not dumped, f"JSON dumped into the embedding text of: {sorted(set(dumped))}"

    def test_the_detected_pattern_carries_its_type(
        self, reference_nodes: dict[str, list[NodeData]],
    ) -> None:
        """The regression itself, named.

        `:DetectedPattern` has no `name` and no `description`; `type` ("repository",
        "observer", …) is the one word that says what it is, and it is what a question asks in.
        """
        patterns = reference_nodes.get("DetectedPattern")
        assert patterns, "the reference project stopped producing patterns"
        node = patterns[0]
        stored_type = str(node.properties.get("type") or "")
        assert stored_type, "the writer stopped storing `type` — update the producer with it"

        head = node_to_text(node)[:EMBEDDING_MAX_CHARS]
        # The DESCRIBED part only — everything before the `DetectedPattern: <fqn>` locator.
        #
        # Written as `stored_type in head` first, and that version PASSED the mutation it was
        # written to catch: a pattern's fqn is `pattern/repository:UserRepository`, so the word
        # "repository" is in the locator whether or not the property ever reached the text.
        # A check that its own defect satisfies is not a check.
        described = head.split("DetectedPattern: ")[0]
        assert stored_type in described, (
            f"pattern type {stored_type!r} is not in the described part {described!r} — it "
            f"reaches the embedder only through the fqn tail, which is what AF-144 was"
        )

    def test_no_uuid_occupies_the_cap(
        self, reference_nodes: dict[str, list[NodeData]],
    ) -> None:
        offenders = [
            label
            for label, nodes in sorted(reference_nodes.items())
            for node in nodes[:5]
            if _UUID.search(node_to_text(node)[:EMBEDDING_MAX_CHARS])
        ]
        assert not offenders, f"a uuid is inside the embedded head of: {sorted(set(offenders))}"


class TestTheScanFeedsTheProducerEverythingItReads:
    """The hop between the graph scan and `node_to_text` — the one AF-223 starved.

    Every test above executes the producer against nodes as their WRITER produced them. The
    production path does not: `vectorize_project_from_graph` selects a fixed set of scalar
    columns out of the merged graph node first, and the producer only ever sees that
    projection. So the producer can be entirely correct — it was — while the vector it
    produces on a real project is missing the one property that says what the node is.

    That is what happened for months: the selection list still named `pattern_type`, a key no
    writer writes, while `_DISCRIMINATIVE_PROPERTIES` had been corrected to `type` by AF-144.
    Every `:DetectedPattern` in every live index therefore still carried nothing but the JSON
    dump of `evidence` — the defect ADR-077(b) records as closed.

    These tests take the projection from the OTHER side of the seam: what the writers actually
    produce, run through the real projection, compared against the unprojected text. Nothing
    here lists a key, so nothing here can drift the way the list did.
    """

    @staticmethod
    def _as_scanned(node: NodeData) -> dict[str, Any]:
        """Node properties as the scan reads them back: stored as the writer stores them
        (`stringify_properties`), returned through graph-service's own reply codec (ADR-218)."""
        [row] = query_rows(query_reply(stringify_properties(node.properties)))
        return row

    def test_the_projection_loses_nothing_the_producer_would_have_used(
        self, reference_nodes: dict[str, list[NodeData]],
    ) -> None:
        starved: list[str] = []
        for label, nodes in sorted(reference_nodes.items()):
            for node in nodes[:5]:
                scanned = NodeData(
                    fqn=node.fqn,
                    label=node.label,
                    properties=project_node_properties(self._as_scanned(node)),
                )
                if node_to_text(scanned) != node_to_text(node):
                    starved.append(
                        f"{label}: scan gives {node_to_text(scanned)!r}, "
                        f"writer allows {node_to_text(node)!r}"
                    )
        assert not starved, (
            "the graph scan does not select every property the embedding-text producer reads, "
            "so the vector of a real project is poorer than any test of the producer can "
            "show: " + "; ".join(starved[:5])
        )

    def test_the_pattern_type_survives_the_projection(
        self, reference_nodes: dict[str, list[NodeData]],
    ) -> None:
        """AF-223 itself, named, on the label that proved it.

        Stated against the projection rather than against the field list: a list-equality
        assertion would pass the moment someone edits the list to match a wrong producer, and
        that symmetry is how the two copies stayed wrong together.
        """
        patterns = reference_nodes.get("DetectedPattern")
        assert patterns, "the reference project stopped producing patterns"
        node = patterns[0]
        stored_type = str(node.properties.get("type") or "")
        assert stored_type, "the writer stopped storing `type`"

        projected = project_node_properties(self._as_scanned(node))
        assert projected.get("type") == stored_type, (
            f"the scan drops `type` ({stored_type!r}); a :DetectedPattern then reaches the "
            f"embedder as the JSON dump of its `evidence`, which is AF-144 all over again "
            f"one hop earlier"
        )
