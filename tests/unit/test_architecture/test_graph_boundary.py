"""Who may write Cypher, and about what (ADR-078).

graph-service owns the graph. It also exposes a generic `Query(cypher, params)`
RPC, and for a long time the answer to "may I write Cypher here?" was a comment
in `repository.query` asking callers not to concatenate user input. At 58 call
sites in 14 files across five services, a request is not a mechanism.

Two rules, and only two, because both are checkable and both name a harm that
has actually happened:

**1. A GOVERNED label is read through the domain.** `:KnowledgeEntry` and
`:Convention` carry a read predicate — draft ownership, provisional expiry,
soft-delete, archive, branch scope — that exists in graph-service and nowhere
else. A query written elsewhere does not return LESS than it should; it returns
something wrong, and the wrongness is invisible because a shorter list and a
correct list look alike. Three separate readers proved it: the canonical export
carried every user's private drafts out of the product (AF-123), `brief_me_on`
served other people's drafts in the brief (2026-08-02), and the ticket detail
screen rendered notes their authors had deleted (AF-155). The governed set is
not listed here — it is derived from the guards themselves, see
`test_governed_labels_derived.py`.

**2. api-gateway writes no Cypher at all**, governed or not. It is a thin proxy;
that is a must-convention of this repository, and holding a projection means
holding the schema knowledge that goes with it. The ticket router is the proof:
what it really held was not "a convenient shortcut" but the JSON-array parsing
contract of a node another service writes.

## What deliberately stays

42 queries in `analysis-worker` and two `rag-service` modules read the CODE graph
and the analysis projections the same service writes — `Class`, `Function`,
`File`, `LayerMetadata`, `DetectedPattern`, `ArchGroup`, `Finding`. None of those
labels has a read-time rule, so moving them would buy proto surface and nothing
else. The criterion is about the harm, not about tidiness.

## Two directions, one registry

This is the build-time half. graph-service refuses a governed `Query` at runtime
too (`servicer.query`), reading the same `GOVERNED_LABELS`. The gate catches the
mistake in the commit; the refusal catches it in a deployed binary and in a
caller nobody scanned.
"""

from __future__ import annotations

import pathlib
import re

import pytest
from ai_council_shared.graph_labels import GOVERNED_LABELS

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
SERVICES = REPO_ROOT / "services"

#: The service that owns the graph is the one place Cypher belongs.
_OWNER = "graph-service"

#: The thin proxy. Stricter than everyone else: no Cypher of any kind.
_PROXY = "api-gateway"

#: Clauses that only appear in a query.
_CYPHER_MARKERS = (
    re.compile(r"\bMATCH\s*\("),
    re.compile(r"\bMERGE\s*\("),
    re.compile(r"\bCREATE\s*\("),
    re.compile(r"\bcypher\s*="),
)

#: A parenthesised `from ...graph.v1 import ( ... )` block, and a single-line
#: one. Read separately because a single-line import has no closing paren to
#: stop at, and a pattern that scans to the next `)` anywhere in the file
#: reported `routes/query.py` — which imports the RAG `QueryRequest`, a question
#: in natural language with nothing to do with the graph. A gate that cries
#: wolf on the neighbouring module gets deleted rather than obeyed.
_GRAPH_IMPORT_BLOCK = re.compile(
    r"from\s+ai_council_proto\.ai_council\.graph\.v1\s+import\s*\(([^)]*)\)",
    re.DOTALL,
)
_GRAPH_IMPORT_LINE = re.compile(
    r"from\s+ai_council_proto\.ai_council\.graph\.v1\s+import\s+([^(\n]+)",
)


def imports_graph_query_request(source: str) -> bool:
    """Does this module import the GRAPH `QueryRequest`, under any alias?"""
    imported = [m.group(1) for m in _GRAPH_IMPORT_BLOCK.finditer(source)]
    imported += [m.group(1) for m in _GRAPH_IMPORT_LINE.finditer(source)]
    return any(
        re.search(r"\bQueryRequest\b", names) for names in imported
    )

_COMMENT = re.compile(r"^\s*#")


def _service_modules(*, only: str = "", without: str = _OWNER) -> list[pathlib.Path]:
    """Modules under `services/`, filtered by which service they belong to.

    Named by inclusion or exclusion of ONE service rather than by a list of the
    others: a list of service names is the hand-maintained registry this
    repository keeps learning not to write, and it would go stale the first time
    a service is added.
    """
    return sorted(
        path
        for path in SERVICES.rglob("src/**/*.py")
        if "__pycache__" not in path.parts
        and (not only or only in path.parts)
        and (not without or without not in path.parts)
    )


def _code_lines(path: pathlib.Path) -> list[tuple[int, str]]:
    """Lines that are neither comments nor inside a docstring.

    A crude scanner on purpose: it must not need a Python parse to stay honest,
    and the failure mode of being crude is a false positive a human reads in one
    glance, not a silent pass. Prose that NAMES a label while explaining a
    decision is not a violation — every module here documents why its query
    moved, and a gate that punished the explanation would delete it.
    """
    lines: list[tuple[int, str]] = []
    in_doc = False
    quote = ""
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw
        if in_doc:
            if quote in line:
                in_doc = False
                line = line.split(quote, 1)[1]
            else:
                continue
        while True:
            opening = (
                min((line.find(q), q) for q in ('"""', "'''") if line.find(q) != -1)
                if ('"""' in line or "'''" in line)
                else None
            )
            if opening is None:
                break
            index, mark = opening
            rest = line[index + 3:]
            if mark in rest:
                line = line[:index] + rest.split(mark, 1)[1]
                continue
            line = line[:index]
            in_doc, quote = True, mark
            break
        if _COMMENT.match(line) or not line.strip():
            continue
        lines.append((number, line))
    return lines


def _governed_hits(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Lines naming a governed label inside something query-shaped."""
    labels = re.compile(
        r"[(\[]\s*\w*\s*:(" + "|".join(sorted(GOVERNED_LABELS)) + r")\b"
        r"|\bn:(" + "|".join(sorted(GOVERNED_LABELS)) + r")\b",
    )
    return [(number, line) for number, line in lines if labels.search(line)]


def test_there_are_modules_to_scan() -> None:
    """Guards the guard: an empty sweep would pass forever."""
    assert len(_service_modules()) > 100
    assert len(_service_modules(only=_PROXY, without="")) > 20
    assert GOVERNED_LABELS, "no governed labels — the scan below checks nothing"


@pytest.mark.parametrize(
    "module", _service_modules(), ids=lambda p: str(p.relative_to(SERVICES)),
)
def test_no_service_queries_a_governed_label(module: pathlib.Path) -> None:
    offenders = [
        f"{module.relative_to(SERVICES)}:{number}: {line.strip()[:90]}"
        for number, line in _governed_hits(_code_lines(module))
    ]
    assert not offenders, (
        f"Cypher outside {_OWNER} names a governed label "
        f"({', '.join(sorted(GOVERNED_LABELS))}). Whether a reader may see one "
        "is decided by a predicate that lives in graph-service, so this query "
        "does not return less than it should — it returns something wrong. "
        "Move it to a `graph_service.domain` module and give it an RPC "
        "(ADR-078):\n  " + "\n  ".join(offenders)
    )


@pytest.mark.parametrize(
    "module",
    _service_modules(only=_PROXY, without=""),
    ids=lambda p: str(p.relative_to(SERVICES)),
)
def test_the_gateway_holds_no_cypher_at_all(module: pathlib.Path) -> None:
    """The thin-proxy convention, made mechanical.

    Stricter than rule 1 and deliberately so: the gateway is where user input
    arrives, and "this particular query is harmless" is a judgement someone has
    to make correctly every time. A proxy that holds no query cannot get it
    wrong.
    """
    assert _PROXY in module.parts, "parametrisation drifted off api-gateway"
    lines = _code_lines(module)
    offenders = [
        f"{module.relative_to(SERVICES)}:{number}: {line.strip()[:90]}"
        for number, line in lines
        for marker in _CYPHER_MARKERS
        if marker.search(line)
    ]
    source = "\n".join(line for _, line in lines)
    if imports_graph_query_request(source):
        offenders.append(
            f"{module.relative_to(SERVICES)}: imports the graph QueryRequest",
        )
    assert not offenders, (
        "api-gateway is a thin proxy and holds no Cypher: a projection carries "
        "the schema knowledge that goes with it, and this is where user input "
        "arrives. Add a domain RPC on graph-service and call it (ADR-078):\n  "
        + "\n  ".join(offenders)
    )


class TestTheScanFindsWhatItIsFor:
    """Control cases. Without them both sweeps pass by finding nothing."""

    def test_a_governed_query_is_caught(self, tmp_path: pathlib.Path) -> None:
        module = tmp_path / "offender.py"
        module.write_text(
            'CYPHER = "MATCH (k:KnowledgeEntry {project_id: $pid}) RETURN k.fqn"\n',
            encoding="utf-8",
        )
        assert _governed_hits(_code_lines(module))

    def test_a_code_graph_query_is_not_caught(self, tmp_path: pathlib.Path) -> None:
        """The case that must come back CLEAN, or the rule is just 'no Cypher'."""
        module = tmp_path / "allowed.py"
        module.write_text(
            'CYPHER = "MATCH (n:Class {project_id: $pid}) RETURN n.fqn"\n',
            encoding="utf-8",
        )
        assert not _governed_hits(_code_lines(module))

    def test_prose_naming_a_label_is_not_a_violation(
        self, tmp_path: pathlib.Path,
    ) -> None:
        """Every migrated module explains itself by naming what moved."""
        module = tmp_path / "documented.py"
        module.write_text(
            '"""Reads (k:KnowledgeEntry) through the domain — see ADR-078."""\n'
            "# also mentions (c:Convention) in a comment\n"
            "VALUE = 1\n",
            encoding="utf-8",
        )
        assert not _governed_hits(_code_lines(module))

    def test_the_gateway_marker_catches_a_plain_match(
        self, tmp_path: pathlib.Path,
    ) -> None:
        module = tmp_path / "route.py"
        module.write_text(
            'CYPHER = "MATCH (t:Technology {project_id: $pid}) RETURN t.name"\n',
            encoding="utf-8",
        )
        hits = [
            line
            for _, line in _code_lines(module)
            for marker in _CYPHER_MARKERS
            if marker.search(line)
        ]
        assert hits

    def test_the_rag_query_request_is_not_mistaken_for_the_graph_one(self) -> None:
        """`rag.v1.QueryRequest` carries a question, not Cypher.

        The aliased single-line form is the one that actually misfired: it has
        no closing paren, so a scan-to-the-next-`)` pattern swallowed the rest
        of the file and found a `QueryRequest` that was never imported here.
        """
        assert not imports_graph_query_request(
            "from ai_council_proto.ai_council.rag.v1 import "
            "QueryRequest as ProtoQueryRequest\n"
            "from api_gateway.schemas.query import QueryRequest, QueryResponse\n"
            "x = foo(bar)\n",
        )
        assert imports_graph_query_request(
            "from ai_council_proto.ai_council.graph.v1 import (\n"
            "    QueryRequest,\n)\n",
        )
        assert imports_graph_query_request(
            "from ai_council_proto.ai_council.graph.v1 import "
            "QueryRequest as ProtoQueryRequest\n",
        )
