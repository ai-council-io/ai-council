"""The call-coverage registry says what each language's analysis actually builds — read by running it.

Every reader of CALLS (the graph views, `find_usages`, `find_path`) declares what a missing edge
means for the languages it shows, from `ai_council_shared.call_coverage`. That registry is a list
somebody maintains, so it is held here against the producer: each language's real L1 + L3 run over
a method calling another method of its own class — the one call every resolver answers — and the
edges that come back decide the verdict. No CALLS edge: the registry must say `not_built`. Every
edge at confidence 1.0: `exact`. Anything else: `heuristic`.

Measured on Keycloak, 2026-09-23 (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 1):
CALLS existed for Python only, and the readers answered empty and successfully for the eight other
languages, as if their code called nothing.

The verdict a reader gives travels WITH the data: every Function an L3 run writes is stamped
`call_coverage` with what its language's analysis built, and the readers read the stamps, not the
map. Measured the same day, on the stand just rebuilt with the Java resolver: the ego graph of
`TokenManager.AccessTokenResponseBuilder.build` declared "java: exact" beside zero edges, because
the graph under it had been written by the analysis before — 71 878 Java functions, none carrying
`call_sites`, and no CALLS edge outside Python in any project:

    MATCH (a:Entity)-[r:CALLS]->(b) WHERE a.language <> "python" RETURN count(r)          -> 0
    MATCH (f:Entity {project_id: $keycloak}) WHERE f:Function
      RETURN f.language, f.call_coverage, count(*), count(f.call_sites)   -> java | NULL | 71878 | 0
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from ai_council_plugins.context import Language
from ai_council_plugins.runner import run_analysis
from ai_council_shared.call_coverage import (
    CALL_COVERAGE,
    UNSTAMPED_CALL_COVERAGE,
    CallCoverage,
    call_coverage,
)
from analysis_worker.reanalyze import _run_plugins_for_file

from tests.unit.test_plugins.method_calling_its_sibling import A_CALL

if TYPE_CHECKING:
    from pathlib import Path


def test_every_language_has_a_verdict_and_a_fixture() -> None:
    languages = {language.value for language in Language}
    assert set(CALL_COVERAGE) == languages, "a language the analysis supports has no call-coverage verdict"
    assert {language.value for language in A_CALL} == languages


@pytest.mark.parametrize("language", list(Language), ids=lambda language: language.value)
def test_the_verdict_is_what_the_plugin_builds(tmp_path: Path, language: Language) -> None:
    rel, source = A_CALL[language]
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")

    results = run_analysis(tmp_path, "p", [language.value], layers=["L1", "L3"])

    l3 = results["L3_metrics"]
    functions = [n for n in l3.nodes if n.label == "Function"]
    assert len({n.fqn for n in functions}) >= 2, (
        f"the {language.value} fixture parsed into {len(functions)} functions — a broken fixture would "
        "read as 'this language builds no calls'"
    )
    assert {n.properties.get("language") for n in functions} == {language.value}, (
        "the readers name a function's language from its `language` property; a function without "
        "it would be declared nothing about"
    )
    calls = [e for e in l3.edges if e.edge_type == "CALLS"]
    if not calls:
        built = CallCoverage.NOT_BUILT
    elif all(e.properties.get("confidence") == 1.0 for e in calls):
        built = CallCoverage.EXACT
    else:
        built = CallCoverage.HEURISTIC
    assert CALL_COVERAGE[language.value] is built
    assert {n.properties.get("call_coverage") for n in functions} == {built.value}, (
        "every function carries, as data, what its language's analysis built — a reader of a graph "
        "written by an older analysis must not be told what today's analysis would build"
    )


def test_a_single_file_reanalysis_stamps_its_functions_too(tmp_path: Path) -> None:
    """The hook's per-file path runs L3 through its own plugin manager, not `run_analysis`."""
    rel, source = A_CALL[Language.JAVA]
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")

    nodes, _ = asyncio.run(_run_plugins_for_file("p", tmp_path, path, Language.JAVA, {}))

    # L6 writes the same functions again with its own properties only, and the store merges a node's
    # writes by fqn (`SET n += ...`) — so the stamp is read off the merge, as the graph will hold it.
    stored: dict[str, dict[str, object]] = {}
    for node in nodes:
        if node.label == "Function":
            stored.setdefault(node.fqn, {}).update(node.properties)
    assert len(stored) >= 2
    assert {props.get("call_coverage") for props in stored.values()} == {CallCoverage.EXACT.value}


class TestWhatAReaderIsTold:
    """`call_coverage(languages, written)`: `written` is what the stored functions say about themselves —
    (language, stamp, count) rows — and it, not the map, decides the verdict."""

    def test_one_entry_per_language_sorted_and_the_note_names_it(self) -> None:
        told = call_coverage(
            ["kotlin", "java", None, "java", ""], [("java", "exact", 5), ("kotlin", "not_built", 2)],
        )

        assert [(t["language"], t["coverage"]) for t in told] == [("java", "exact"), ("kotlin", "not_built")]
        assert all(t["language"] in t["note"] for t in told)

    def test_an_exact_verdict_says_a_missing_edge_is_not_a_missing_call(self) -> None:
        (java,) = call_coverage(["java"], [("java", "exact", 1)])

        assert "does not mean" in java["note"]

    def test_functions_written_before_the_stamp_are_told_what_was_built_then(self) -> None:
        """Keycloak's graph as it stood: Java unstamped, and no Java call edge in it."""
        java, python = call_coverage(["java", "python"], [("java", None, 71878), ("python", None, 12)])

        assert (java["coverage"], python["coverage"]) == ("not_built", "heuristic")
        assert "re-run the analysis" in java["note"], "today's analysis builds more than this graph holds"
        assert python["note"] == call_coverage(["python"], [("python", "heuristic", 1)])[0]["note"], (
            "an unstamped Python graph holds what Python's analysis builds today — nothing to re-run"
        )

    def test_a_graph_mixing_analyses_is_told_by_its_weakest_part_with_the_count(self) -> None:
        """A file re-analysed by the hook after the analysis gained call edges: its functions are
        stamped, the rest of the project is not."""
        (java,) = call_coverage(["java"], [("java", "exact", 70000), ("java", None, 1878)])

        assert java["coverage"] == "not_built"
        assert "1,878 of 71,878" in java["note"]
        assert "re-run the analysis" in java["note"]

    def test_a_weakest_part_matched_by_name_is_named_as_such(self) -> None:
        (python,) = call_coverage(["python"], [("python", "exact", 10), ("python", None, 3)])

        assert python["coverage"] == "heuristic"
        assert "3 of 13" in python["note"]

    def test_a_language_with_no_stored_functions_is_told_what_the_analysis_builds(self) -> None:
        (java,) = call_coverage(["java"], [])

        assert java["coverage"] == CALL_COVERAGE["java"].value

    def test_a_stamp_this_reader_does_not_know_is_never_read_as_covered(self) -> None:
        (java,) = call_coverage(["java"], [("java", "partial", 3)])

        assert java["coverage"] == "not_built"

    def test_a_language_the_registry_does_not_know_is_never_read_as_covered(self) -> None:
        (cobol,) = call_coverage(["cobol"], [])

        assert cobol["coverage"] == "not_built"

    def test_what_graphs_written_before_the_stamp_hold_does_not_move(self) -> None:
        assert dict(UNSTAMPED_CALL_COVERAGE) == {"python": CallCoverage.HEURISTIC}, (
            "this map describes graphs already written, before functions carried a stamp — a language "
            "whose analysis changes changes CALL_COVERAGE, never this"
        )
