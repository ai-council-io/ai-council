"""The conventions reader asks the graph for exactly what the L6 producer writes.

`CONVENTIONS_CYPHER` combines each language's totals weighted by the count beside every score, and
leaves out a package carrying a score WITHOUT its count. Both halves read property names the
producer chose — so the pairs are checked against the producer twice: against its declared
`CONVENTION_SCORES`, and against the package node the REAL L6 plugin writes over a real tree. A
reader asking for a count nobody writes would weigh every package at nothing and report "not
measured" for ever, with every unit test green.

The weighting itself — and that a pre-2026-09-23 value without a count is not carried forward — is
measured against a real Neo4j in `tests/integration/test_conventions_weighted_neo4j.py`.
"""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.l6_conventions.common import CONVENTION_SCORES as PRODUCER_PAIRS
from ai_council_plugins.runner import run_analysis
from graph_service.domain.quality import CONVENTION_SCORES as READER_PAIRS
from graph_service.domain.quality import CONVENTIONS_CYPHER

_JAVA = """package org.acme;

/** Greets. */
public class Greeter {
    public String greet(String name) {
        return name;
    }
}
"""


def test_the_reader_reads_the_pairs_the_producer_declares() -> None:
    assert READER_PAIRS == PRODUCER_PAIRS


def test_the_real_package_aggregate_carries_every_pair(tmp_path: Path) -> None:
    source = tmp_path / "src/main/java/org/acme/Greeter.java"
    source.parent.mkdir(parents=True)
    source.write_text(_JAVA, encoding="utf-8")
    l6 = run_analysis(tmp_path, "p", ["java"], layers=["L1", "L3", "L6"])["L6_conventions"]
    packages = [n.properties for n in l6.nodes if n.label not in ("Class", "Function")]
    assert len(packages) == 1
    for score, count in READER_PAIRS:
        assert score in packages[0], f"the reader weighs {score}, the producer does not write it"
        assert count in packages[0], f"the reader weighs by {count}, the producer does not write it"


def test_the_query_weighs_every_score_by_its_count() -> None:
    for score, count in READER_PAIRS:
        assert f"toFloat(pkg.{score}) * toFloat(pkg.{count})" in CONVENTIONS_CYPHER
        assert f"pkg.{count} IS NOT NULL" in CONVENTIONS_CYPHER
        assert f"CASE WHEN {count} > 0 THEN {score}_sum / {count} END AS {score}" in CONVENTIONS_CYPHER
    assert "avg(" not in CONVENTIONS_CYPHER, "an average of averages ignores what each measured"
