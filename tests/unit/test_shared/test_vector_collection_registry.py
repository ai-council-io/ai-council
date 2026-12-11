"""Every reader of the vector store reads the same set of collections (AF-144).

## What this catches, and why a comment could not

`architecture_insights` — the collection holding everything this project's people and agents
have WRITTEN about it, 1477 points on the live stand — was absent from four independent
hand-written lists at once:

* `rag_service.grpc_server.VECTOR_COLLECTIONS`, so `ask_question` could not return a knowledge
  entry at all, whatever its docstring promised;
* `api_gateway.routes.search.VECTOR_COLLECTIONS` and its `CollectionFilter`, so neither
  `search_code(semantic=true)` nor the UI's search could reach one;
* `mcp_server.telemetry.fingerprints._SEARCH_COLLECTIONS`, so a search of it would have been
  recorded as an unknown value — the capability would have looked unused rather than missing;
* `enforcement.SimilarityHandler._search_knowledge`, whose variable is named `knowledge` and
  which searched `architecture`.

Four authors, four omissions, no test. A fifth list would have gone the same way.

## How the expectation is derived

From `ai_council_shared.vector_collections`, IMPORTED and read at run time, never restated
here. The same direction as `test_hook_discipline.py` (which executes `HOOK_DEFS` rather than
matching it with a regex, after a matcher built from concatenated literals made one hook
invisible to six checks) and `test_every_rpc_is_delegated.py`.

The writers are checked in the same direction: every collection the analysis pipeline can
write to must be one a reader searches, or a search would be looking at three quarters of
what the product stores.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from ai_council_shared.vector_collections import (
    ANALYSIS_COLLECTIONS,
    KNOWLEDGE_COLLECTION,
    SEARCHABLE_COLLECTIONS,
    collection_kind,
)

_REPO = Path(__file__).resolve().parents[3]


class TestReadersAndWritersAgree:
    def test_the_knowledge_collection_is_searchable(self) -> None:
        """The regression itself, stated once.

        Everything else here is structural; this is the fact that was false in production.
        """
        assert KNOWLEDGE_COLLECTION in SEARCHABLE_COLLECTIONS

    def test_every_written_collection_is_searchable(self) -> None:
        """Derived from the WRITERS: the analysis pipeline's label map plus the knowledge index.

        A collection the product fills and no reader searches is storage nobody can reach —
        which is precisely the state `architecture_insights` was in.
        """
        from analysis_worker.storage import LABEL_TO_COLLECTION

        written = set(LABEL_TO_COLLECTION.values()) | {KNOWLEDGE_COLLECTION}
        unsearched = written - set(SEARCHABLE_COLLECTIONS)
        assert not unsearched, (
            f"written but never searched: {sorted(unsearched)} — either add them to "
            f"SEARCHABLE_COLLECTIONS or record why they are write-only"
        )

    def test_a_clear_empties_exactly_what_the_analysis_fills(self) -> None:
        """ADR-180: "Clear analysis data" empties ANALYSIS_COLLECTIONS and keeps the rest.

        Derived from the analysis writer's own map, both ways: a collection the analysis fills
        but the set omits would keep stale vectors after a clear; one the set names but the
        analysis never fills — the knowledge collection above all — would lose what a clear
        promises to keep.
        """
        from analysis_worker.storage import LABEL_TO_COLLECTION

        assert set(ANALYSIS_COLLECTIONS) == set(LABEL_TO_COLLECTION.values())
        assert KNOWLEDGE_COLLECTION not in ANALYSIS_COLLECTIONS
        assert set(SEARCHABLE_COLLECTIONS) == set(ANALYSIS_COLLECTIONS) | {KNOWLEDGE_COLLECTION}

    def test_every_collection_has_a_kind_word(self) -> None:
        """`collection_kind` falls back to the name, so a miss is silent unless asserted.

        The word is what tells a reader that `knowledge/decision/<hex>` is a written decision
        rather than a parsed class, so a collection without one degrades the answer quietly.
        """
        missing = [c for c in SEARCHABLE_COLLECTIONS if collection_kind(c) == c]
        assert not missing, f"no kind word for: {missing}"


class TestEveryReaderUsesTheRegistry:
    """Each reader is EXECUTED and its set compared, not grepped for."""

    def test_rag_service_ask_question(self) -> None:
        from rag_service.grpc_server import VECTOR_COLLECTIONS

        assert set(VECTOR_COLLECTIONS) == set(SEARCHABLE_COLLECTIONS)

    def test_api_gateway_semantic_search(self) -> None:
        from api_gateway.routes.search import VECTOR_COLLECTIONS

        assert set(VECTOR_COLLECTIONS) == set(SEARCHABLE_COLLECTIONS)

    def test_api_gateway_collection_filter_enum(self) -> None:
        """The public API contract, which is spelled out and therefore able to drift.

        `"all"` is the enum's own value and has no collection behind it; everything else must
        be exactly the registry.
        """
        from api_gateway.routes.search import CollectionFilter

        assert {m.value for m in CollectionFilter} == {"all", *SEARCHABLE_COLLECTIONS}

    def test_mcp_fingerprint_vocabulary(self) -> None:
        from mcp_server.telemetry.fingerprints import _SEARCH_COLLECTIONS

        assert frozenset({"all", *SEARCHABLE_COLLECTIONS}) == _SEARCH_COLLECTIONS

    def test_similarity_handler_searches_the_knowledge_collection(self) -> None:
        """Read from the SOURCE of the method, because the call is inside a coroutine.

        Executing it would need a vector-service double and would then only prove that the
        double was called with what the double was told to expect. The literal is what was
        wrong for as long as it was wrong, so the literal is what is checked — and it is
        checked to be the shared NAME, not a copy of its value.
        """
        from rag_service.enforcement import SimilarityHandler

        source = inspect.getsource(SimilarityHandler._search_knowledge)
        assert "KNOWLEDGE_COLLECTION" in source
        assert '"architecture"' not in source, (
            "the knowledge search is pointed at the architecture collection again — that is "
            "the AF-144 defect, and it makes the tool's promise of linked knowledge false"
        )


#: Argument names through which a collection is chosen. A literal HERE is a second copy of
#: something the registry owns; a literal anywhere else may be an unrelated word — `architecture`
#: is also a convention category, and flagging that would be a false alarm that gets the whole
#: check deleted by the first person it wakes up.
_COLLECTION_ARGUMENTS = frozenset({"collection_name", "collection"})


def _literal_collection_names(path: Path) -> set[str]:
    """Collection names spelled as literals where a collection is being CHOSEN.

    An AST walk over the keyword arguments that select a collection, rather than a substring
    scan of the file: prose naming a collection is prose, and this file exists to stop the
    project relying on prose.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set(SEARCHABLE_COLLECTIONS)
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg not in _COLLECTION_ARGUMENTS:
                continue
            value = keyword.value
            if isinstance(value, ast.Constant) and value.value in names:
                found.add(str(value.value))
    return found


def _collection_sequences(path: Path) -> list[tuple[str, ...]]:
    """Sequence literals whose members are ALL collection names — i.e. second registries.

    A different shape from the keyword argument above, and the gate was blind to it: AF-272
    lived in `routes/projects.py` as

        VECTOR_COLLECTIONS = ("code_elements", "architecture", "quality")

    — a module-level tuple, never passed as `collection_name=`, listing three of the four. So
    clearing a project purged three collections and left its knowledge vectors in Qdrant under
    a `project_id` that can be reused. The registry the tuple was copied from is the one place
    that knows there are four.

    ## Why "all members are collection names" and not "any string that is one"

    Measured over the whole tree: the loose form flags **21 files**, and roughly twenty are
    prose — `architecture` and `quality` are ordinary English words that appear as convention
    categories, route names and permission scopes. A gate with twenty false positives is a
    gate that gets deleted, which is how the omission it was written for survives.

    Two or more members, every one of them a collection name, is a shape nobody writes for
    another reason: the same sweep reports **zero** such literals in the tree today and
    exactly one in the pre-fix file. A single-element sequence is deliberately NOT flagged —
    `("architecture",)` is indistinguishable from the word.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set(SEARCHABLE_COLLECTIONS)
    found: list[tuple[str, ...]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Tuple | ast.List | ast.Set):
            continue
        values = [
            element.value
            for element in node.elts
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        ]
        if len(values) >= 2 and len(values) == len(node.elts) and all(v in names for v in values):
            found.append(tuple(values))
    return found


#: Files allowed to spell a collection name, and why. Everything else must import it.
_MAY_SPELL_A_COLLECTION = {
    "packages/shared/src/ai_council_shared/vector_collections.py",  # the registry itself
    "services/api-gateway/src/api_gateway/routes/search.py",        # the public enum, gated above
}


#: Trees this project writes. Generated stubs are output, and a test may name what it asserts.
_SOURCE_ROOTS = ("services", "packages/shared/src", "packages/analysis-plugins/src")
_SKIP_PARTS = {"__pycache__", "node_modules", ".venv", "build", "dist", "tests", "genproto"}


def _every_source_file() -> list[Path]:
    return [
        path
        for root in _SOURCE_ROOTS
        for path in (_REPO / root).rglob("*.py")
        if path.is_file() and not _SKIP_PARTS.intersection(path.parts)
    ]


def test_there_are_files_to_check() -> None:
    """Guard against the sweep walking an empty tree and reporting success."""
    assert len(_every_source_file()) > 100, "the source roots moved — this gate checks nothing"


def test_readers_do_not_hardcode_collection_names() -> None:
    """No second copy of a name the registry owns, anywhere.

    ## Why this stopped being a list of six files (AF-225)

    It was `@pytest.mark.parametrize` over six paths, chosen when the gate was written against
    "four authors, four omissions, no test". A gate against omissions, built on a list somebody
    maintains from memory, has exactly the failure mode it was built to prevent — and it had
    it: `api_gateway/routes/knowledge.py` spelled `"architecture_insights"` in a
    `collection_name=` argument for months, on the surface that serves the knowledge-similarity
    search, and this gate never looked at it because nobody added the path.

    Walking the trees costs a second and cannot forget a file.
    """
    offenders = {
        relative: sorted(spelled)
        for path in _every_source_file()
        if (relative := path.relative_to(_REPO).as_posix()) not in _MAY_SPELL_A_COLLECTION
        and (spelled := _literal_collection_names(path))
    }
    assert not offenders, (
        "collection names spelled as literals: "
        + "; ".join(f"{rel} → {names}" for rel, names in sorted(offenders.items()))
        + ". Import them from ai_council_shared.vector_collections so the next collection is "
        "one edit."
    )


def test_no_file_keeps_a_second_list_of_collections() -> None:
    """A copy of the registry, wherever it is spelled.

    The keyword-argument sweep above catches a name where a collection is CHOSEN. This one
    catches a name where the set of collections is RESTATED — the shape AF-272 hid in for
    months, on the path that purges a project's data.
    """
    offenders = {
        relative: sequences
        for path in _every_source_file()
        if (relative := path.relative_to(_REPO).as_posix()) not in _MAY_SPELL_A_COLLECTION
        and (sequences := _collection_sequences(path))
    }

    assert not offenders, (
        "these files restate the collection registry instead of importing it — a purge or a "
        "search built on the copy silently omits whatever the copy forgot: "
        + "; ".join(f"{path}: {seqs}" for path, seqs in sorted(offenders.items()))
    )


class TestTheSecondRegistrySweepCanSeeAndCanRefuse:
    def test_it_flags_a_restated_set(self, tmp_path: Path) -> None:
        module = tmp_path / "restated.py"
        module.write_text('PURGE = ("code_elements", "architecture", "quality")\n')

        assert _collection_sequences(module) == [
            ("code_elements", "architecture", "quality"),
        ]

    def test_a_single_name_is_not_a_registry(self, tmp_path: Path) -> None:
        """Control, and the reason the sweep is usable: `architecture` is an English word.
        Flagging one of them would put twenty prose hits in front of a reader."""
        module = tmp_path / "prose.py"
        module.write_text('CATEGORY = ("architecture",)\nLABEL = "quality"\n')

        assert _collection_sequences(module) == []

    def test_a_mixed_sequence_is_not_a_registry(self, tmp_path: Path) -> None:
        """Control: a tuple that merely CONTAINS a collection name is something else."""
        module = tmp_path / "mixed.py"
        module.write_text('TABS = ("architecture", "overview", "quality")\n')

        assert _collection_sequences(module) == []
