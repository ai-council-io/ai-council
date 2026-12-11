"""Store vendor-neutral external Finding/Measure into the graph (source-first, ADR-040).

Generic across providers: takes a :class:`SourceInfo` + lists of Finding/Measure
and writes ``:AnalysisSource`` / ``:Finding`` / ``:Measure`` nodes (+ ``REPORTED_BY``
/ ``DETECTED_IN`` / ``MEASURED_ON`` edges) via the existing BatchUpsert path.
``DETECTED_IN`` links to the ``:File`` (file-level — the 100% mapping contract from
phase 1.5); the enclosing Class/Function is resolved on read (graph-service
``resolve_location``). Re-storing is idempotent: prior nodes of the same source
AND scan unit are deleted first (unit-scoped, ADR-046), so a re-pull never
duplicates and a per-repo pull never erases sibling repos' results.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from ai_council_plugins.context import EdgeData, NodeData
from ai_council_plugins.providers import (
    Finding,
    Measure,
    NativeProvider,
    SourceInfo,
)
from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    QueryRequest,
)
from ai_council_shared.graph_batch import upsert_rows
from ai_council_shared.graph_labels import governed_exclusion, project_scope_match
from ai_council_shared.graph_query import query_rows
from ai_council_shared.grpc_client import close_channel_safely, create_stub

from analysis_worker.config import settings
from analysis_worker.storage import (
    _delete_vectors_for_fqns,
    _keyset_pages,
    _store_vectors,
    edge_row,
    node_row,
    send_in_batches,
)

# Transport deadline for this module's graph writes.  The generic 120 s default
# is sized for one batched upsert; the ingestion below runs a source-scoped
# cleanup Cypher (deletes every stale :Finding of the source, unbounded by the
# project's size) plus a whole batch series on ONE stub, and a project with
# tens of thousands of findings legitimately outruns that — the transport would
# then abort a healthy write and the whole external pull fails with a bare
# DEADLINE_EXCEEDED.  Sized at half the ``run_external_analysis`` activity's
# 10-minute start_to_close so the transport still fails first and names the
# stuck call, instead of Temporal killing the activity with no attribution.
_GRAPH_WRITE_DEADLINE_S: float = 300.0


def _file_fqn(project_id: str, file_path: str) -> str:
    return f"{project_id}::file/{file_path}"


def _source_fqn(project_id: str, source_id: str) -> str:
    return f"{project_id}::source/{source_id}"


# A finding's FQN segment must not change the FQN's SHAPE: readers parse these
# by splitting on "/" (graph_service.domain.search strips a repo segment that
# way), so whatever goes in here is one segment of this alphabet and no other.
_FQN_SEGMENT_SAFE = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def _is_fqn_segment_safe(value: str) -> bool:
    return bool(value) and set(value) <= _FQN_SEGMENT_SAFE


def _digest(*parts: str) -> str:
    """Short stable digest over the parts, NUL-joined so they cannot bleed."""
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:16]


def _finding_keys(findings: Sequence[Finding], seen: dict[tuple[str, str, str], int] | None = None) -> list[str]:
    """One stable FQN segment per finding, in the order given.

    Identity comes from WHAT the finding is, never from where it sat in the
    pull. The scheme this replaced was ``enumerate()``, so fixing one issue
    upstream renumbered every finding after it and the node at a given FQN
    silently became a different finding.

    Two tiers, and the first is strongly preferred:

    ``k-<vendor key>``
        the source's own id (SonarQube's ``issue.key``). A source that tracks
        issues across scans has already solved matching-after-the-code-moved;
        carrying its answer beats re-deriving one. The key is used verbatim
        only when it is a safe FQN segment — SANITISING IT WOULD BE WORSE THAN
        NOT USING IT, because ``a/b`` and ``a b`` both sanitise to ``a-b`` and
        two distinct findings would MERGE into one node.

    ``c-<digest>``
        no usable vendor key: a digest of rule, file and the source's line
        HASH, plus an occurrence number scoped to that same triple. The
        occurrence is what separates two identical findings in one file, and
        its scope is the group rather than the batch — a finding appearing
        elsewhere cannot renumber it.

    **Blind spot, stated where it is read.** The line number is deliberately
    absent from the anchor, because an edit above a finding shifts it while the
    finding is unchanged. It is used only when a provider supplies no ``hash``,
    and identity is then position-sensitive again.

    Measured on the live graph 2026-09-01, 4 709 external findings::

        located, hash present    4706
        located, hash absent        3   file-level rules (php:S113) — no line
                                        either, so the anchor is (rule, file)
                                        and is fully stable
        located, line but no hash   0   <- the only position-sensitive case

    So the exposure is narrower than "no hash means unstable": a whole-file rule
    has nothing to anchor to and needs nothing, because the file IS its location.
    The case that would bite is a LINE-scoped finding whose source reports no
    hash, and no such finding exists here today. Re-run the split above before
    trusting that on another provider.
    """
    seen = {} if seen is None else seen  # carried across the parts of one batch: see `_graph_data_parts`
    keys: list[str] = []
    for finding in findings:
        vendor_key = (finding.source_key or "").strip()
        if _is_fqn_segment_safe(vendor_key):
            keys.append(f"k-{vendor_key}")
            continue
        anchor = finding.hash or f"line:{finding.line}"
        group = (finding.rule_id, finding.file_path or "", anchor)
        occurrence = seen.get(group, 0)
        seen[group] = occurrence + 1
        keys.append("c-" + _digest(*group, str(occurrence)))
    return keys


def _measure_keys(measures: Sequence[Measure]) -> list[str]:
    """One stable FQN segment per measure — the metric it reports, not its slot.

    A measure has a natural key already: the metric, and the component it was
    measured on. Project-level measures (``file_path`` is None, phase 2.2.b.1) carry
    the metric alone; per-file ones add a digest of the path rather than the
    path itself, so the FQN keeps a fixed segment count for the readers that
    parse it.
    """
    keys: list[str] = []
    for measure in measures:
        metric = measure.metric_key if _is_fqn_segment_safe(measure.metric_key) \
            else "m-" + _digest(measure.metric_key)
        component = measure.file_path or measure.component_key or ""
        keys.append(metric if not component else f"{metric}-{_digest(component)}")
    return keys


@dataclass(frozen=True)
class _SourceScope:
    """Where one batch of a source's records lands: the project, the source, and the scan unit (ADR-046)."""

    project_id: str
    source: SourceInfo
    scan_unit: str

    @property
    def unit_segment(self) -> str:
        return f"{self.scan_unit}/" if self.scan_unit else ""

    @property
    def source_fqn(self) -> str:
        return _source_fqn(self.project_id, self.source.source_id)


def _clean(props: dict[str, object | None]) -> dict[str, object]:
    return {key: value for key, value in props.items() if value is not None}


def build_source_node(project_id: str, source: SourceInfo) -> NodeData:
    """Build the ``:AnalysisSource`` node for one source (native or external)."""
    # Languages this source actually covers (ADR-040 §6.1), stored as a JSON list
    # so the read side can flag uncovered project languages. Omitted when empty.
    covered = (
        json.dumps(list(source.covered_languages))
        if source.covered_languages
        else None
    )
    return NodeData(
        fqn=_source_fqn(project_id, source.source_id),
        label="AnalysisSource",
        properties=_clean({
            "source_id": source.source_id,
            "name": source.name,
            "kind": source.kind.value,
            "version": source.version,
            "edition": source.edition,
            "url": source.url,
            "covered_languages": covered,
        }),
    )


def _finding_graph_data(
    scope: _SourceScope, findings: Sequence[Finding], keys: Sequence[str],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Nodes + edges for *findings*, whose identities *keys* are (:func:`_finding_keys` of the whole batch)."""
    project_id, source_fqn = scope.project_id, scope.source_fqn
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    for finding, discriminator in zip(findings, keys, strict=True):
        fqn = f"{project_id}::finding/{scope.source.source_id}/{scope.unit_segment}{discriminator}"
        nodes.append(NodeData(
            fqn=fqn,
            label="Finding",
            properties=_clean({
                "scan_unit": scope.scan_unit or None,
                "source": finding.source,
                # Stored, and deliberately NOT projected by graph-service's
                # get_findings: the FQN already carries it, and no reader acts
                # on it yet. It is here as provenance — it is the id that opens
                # this finding in the SOURCE's own UI, which is the reason
                # somebody will eventually want it on the read path.
                "source_key": finding.source_key,
                "rule_id": finding.rule_id,
                "rule_name": finding.rule_name,
                "severity": finding.severity.value,
                "category": finding.category.value,
                "message": finding.message,
                "file_path": finding.file_path,
                "line": finding.line,
                "component_key": finding.component_key,
                "hash": finding.hash,
                "effort": finding.effort,
                "raw_severity": finding.raw_severity,
                "raw_type": finding.raw_type,
            }),
        ))
        edges.append(EdgeData(source_fqn=fqn, target_fqn=source_fqn, edge_type="REPORTED_BY"))
        if finding.file_path:
            edges.append(EdgeData(
                source_fqn=fqn,
                target_fqn=_file_fqn(project_id, finding.file_path),
                edge_type="DETECTED_IN",
            ))
    return nodes, edges


def _measure_graph_data(
    scope: _SourceScope, measures: Sequence[Measure], keys: Sequence[str],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Nodes + edges for *measures*, whose identities *keys* are (:func:`_measure_keys` of the whole batch)."""
    project_id, source_fqn = scope.project_id, scope.source_fqn
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    for measure, discriminator in zip(measures, keys, strict=True):
        fqn = f"{project_id}::measure/{scope.source.source_id}/{scope.unit_segment}{discriminator}"
        nodes.append(NodeData(
            fqn=fqn,
            label="Measure",
            properties=_clean({
                "scan_unit": scope.scan_unit or None,
                "source": measure.source,
                "metric_key": measure.metric_key,
                "value": measure.value,
                "unit": measure.unit,
                "component_key": measure.component_key,
                "file_path": measure.file_path,
            }),
        ))
        edges.append(EdgeData(source_fqn=fqn, target_fqn=source_fqn, edge_type="REPORTED_BY"))
        if measure.file_path:
            edges.append(EdgeData(
                source_fqn=fqn,
                target_fqn=_file_fqn(project_id, measure.file_path),
                edge_type="MEASURED_ON",
            ))
    return nodes, edges


def build_external_graph_data(
    project_id: str,
    source: SourceInfo,
    findings: list[Finding],
    measures: list[Measure],
    scan_unit: str = "",
) -> tuple[list[NodeData], list[EdgeData]]:
    """Build the source-first nodes + edges for one external source's results.

    ``scan_unit`` (ADR-046) is the per-repo scan unit this batch belongs to
    (the repository name; empty for legacy single-root projects). It stays in
    the FQN namespace even now that identities are stable: one vendor key can
    legitimately repeat across two SonarQube projects, so the unit is the half
    of the identity that says WHICH repository's finding this is.

    Every finding and measure carries the commit and date of the analysis its record came from
    (``revision`` / ``analyzed_at``, absent where the source did not say). The
    ``:AnalysisSource`` node does not: it is one per project and source, and a multi-repo project
    has one revision per unit.
    """
    nodes, edges = [build_source_node(project_id, source)], []
    for part_nodes, part_edges in _graph_data_parts(_SourceScope(project_id, source, scan_unit), findings, measures):
        nodes += part_nodes
        edges += part_edges
    return nodes, edges


#: Records built into nodes in one turn of the worker's loop (ADR-220). Ten times the largest source —
#: 71 420 findings and 324 260 measures — built in one went past the loop's bound on findings alone
#: (561 ms for the findings, measured 2026-10-24).
_RECORDS_PER_TURN = 2_000

_RecordT = TypeVar("_RecordT", Finding, Measure)


def _graph_data_parts(
    scope: _SourceScope, findings: Sequence[Finding], measures: Sequence[Measure],
) -> Iterator[tuple[list[NodeData], list[EdgeData]]]:
    """The batch's finding and measure nodes and edges, `_RECORDS_PER_TURN` records at a time.

    Identities are numbered over the WHOLE batch: a finding's occurrence number counts the earlier
    findings of its group (`_finding_keys`), and the count is carried from part to part (`seen`) — keyed
    afresh per part, two alike findings on either side of a boundary would become one node. Keyed in
    one pass, ten times the largest source's measures cost 319 ms of one turn (2026-10-24).
    """
    seen: dict[tuple[str, str, str], int] = {}
    yield from _parts(scope, findings, lambda part: _finding_keys(part, seen), _finding_graph_data)
    yield from _parts(scope, measures, _measure_keys, _measure_graph_data)


def _parts(
    scope: _SourceScope,
    records: Sequence[_RecordT],
    keys_of: Callable[[Sequence[_RecordT]], list[str]],
    build: Callable[[_SourceScope, Sequence[_RecordT], Sequence[str]], tuple[list[NodeData], list[EdgeData]]],
) -> Iterator[tuple[list[NodeData], list[EdgeData]]]:
    for start in range(0, len(records), _RECORDS_PER_TURN):
        part = records[start:start + _RECORDS_PER_TURN]
        nodes, edges = build(scope, part, keys_of(part))
        _stamp_analysis(nodes, part)
        yield nodes, edges


async def _graph_data_in_turns(
    scope: _SourceScope, findings: Sequence[Finding], measures: Sequence[Measure],
) -> tuple[list[NodeData], list[EdgeData]]:
    """`build_external_graph_data`, giving the loop a turn after every part."""
    nodes, edges = [build_source_node(scope.project_id, scope.source)], []
    for part_nodes, part_edges in _graph_data_parts(scope, findings, measures):
        nodes += part_nodes
        edges += part_edges
        await asyncio.sleep(0)
    return nodes, edges


def _stamp_analysis(nodes: list[NodeData], records: Sequence[Finding | Measure]) -> None:
    """Each node names the analysis its record came from (the builders emit one node per record,
    in order) — absent, never an empty string, where the source did not say: `""` would compare
    unequal to every commit and read as 'another commit', a verdict nobody reached."""
    for node, record in zip(nodes, records, strict=True):
        node.properties.update(_clean({
            "revision": record.analysed.revision,
            "analyzed_at": record.analysed.analyzed_at,
        }))


# Unit-scoped cleanup (ADR-046 / M2.5 invariant): a per-repo pull may delete
# ONLY its own unit's nodes plus nodes of units that no longer exist this run —
# never the sibling repos'. A project+source-wide DETACH DELETE here was the
# multi-repo wipe bug: each unit's pull erased every previous unit, so a
# 26-repo project kept findings for the LAST repo only. The graph Query proto
# carries string-only parameters, so ``known_units`` travels newline-joined
# (repo names are URL-segment slugs — a newline cannot occur in one).
_UNIT_SCOPE_CYPHER = (
    "AND (coalesce(n.scan_unit, '') = $unit "
    "OR NOT coalesce(n.scan_unit, '') IN split($known_units, '\\n')) "
)

# The cleanup finds the project's nodes through `Entity(project_id)` (`project_scope_match`): written as
# `MATCH (n {project_id: $pid}) WHERE n:Finding OR n:Measure` the cleanup planned as one scan per
# label over every project — measured 2026-10-23 on keycloak, 4 971 ms against 153 ms, the same
# 12 356 nodes. It travels through the Query RPC, whose plan guard reads an `:Entity` match as broad
# unless it names the governed labels it leaves alone (ADR-117).
#: f-strings rather than `+` over calls: the access-mode gate reads each Query RPC site's Cypher
#: statically (`test_query_rpc_write_access.py`), and a call is the one spelling it cannot read.
_CLEANUP_CYPHER = (
    f"{project_scope_match('n', None)}"
    f"AND (n:Finding OR n:Measure) AND n.source = $source AND {governed_exclusion('n')} "
    f"{_UNIT_SCOPE_CYPHER}"
    "DETACH DELETE n"
)

# The source's findings the graph holds, read a page at a time in fqn order through `Entity(project_id,
# fqn)` (ADR-220). Read whole, ten times keycloak's 7 142 is 71 420 rows in one reply, decoded with their
# point ids in one turn of the worker's loop. One stage is enough here, unlike the layer read: a page
# carries fqns only, and two nodes of one fqn are one point.
_OLD_FINDINGS_PAGE_ROWS = 2_000
_OLD_FINDING_FQNS_CYPHER = (
    "MATCH (n:Entity) USING INDEX n:Entity(project_id, fqn) "
    "WHERE n.project_id = $pid AND n.fqn > $after AND n:Finding "
    f"AND n.source = $source AND {governed_exclusion('n')} "
    f"{_UNIT_SCOPE_CYPHER}"
    f"WITH n ORDER BY n.project_id, n.fqn LIMIT {_OLD_FINDINGS_PAGE_ROWS} "
    "RETURN n.fqn AS fqn"
)


async def _drop_old_finding_vectors(stub: GraphServiceStub, project_id: str, params: dict[str, str]) -> None:
    """Delete the vectors of the source's findings the graph holds now, a page of them at a time — read
    before the graph cleanup deletes the nodes, because the fqns are what names the points."""

    async def read(after: str) -> list[dict[str, Any]]:
        return query_rows(await stub.query(QueryRequest(
            cypher=_OLD_FINDING_FQNS_CYPHER, parameters={**params, "after": after}, project_id=project_id)))

    async for rows in _keyset_pages(read, "fqn", _OLD_FINDINGS_PAGE_ROWS):
        await _delete_vectors_for_fqns([(row["fqn"], "Finding") for row in rows])


async def store_external_findings(
    project_id: str,
    source: SourceInfo,
    findings: list[Finding],
    measures: list[Measure],
    scan_unit: str = "",
    known_units: list[str] | None = None,
) -> tuple[int, int]:
    """Write a source's findings/measures to the graph + Qdrant (idempotent per unit).

    ``scan_unit``/``known_units`` (ADR-046): the per-repo unit this batch
    belongs to and the full unit set of the current run. The cleanup replaces
    this unit and prunes units that left the set (a removed repo, or the
    unit-less legacy scheme on the first per-unit run). The legacy call shape
    (no units) degenerates to the original full-source replace: ``unit=""``
    matches every unit-less node and no other unit is known, so everything of
    the source is replaced — byte-identical semantics for single-root projects.

    ``:Finding`` nodes are also vectorized into the ``quality`` collection so they
    are reachable by semantic search alongside native smells (source-first,
    ADR-040); the ``source`` lives in the vector payload. Returns
    ``(node_count, edge_count)``.
    """
    nodes, edges = await _graph_data_in_turns(_SourceScope(project_id, source, scan_unit), findings, measures)
    finding_nodes = [n for n in nodes if n.label == "Finding"]
    params = {
        "pid": project_id,
        "source": source.source_id,
        "unit": scan_unit,
        "known_units": "\n".join(known_units if known_units is not None
                                 else [scan_unit]),
    }
    stub, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=_GRAPH_WRITE_DEADLINE_S,
    )
    try:
        await _drop_old_finding_vectors(stub, project_id, params)

        # Source-scoped graph cleanup so a re-pull replaces, never duplicates.
        await stub.query(QueryRequest(
            cypher=_CLEANUP_CYPHER, parameters=params, project_id=project_id, write=True))
        async def _send_nodes(chunk: Sequence[NodeData]) -> None:
            await upsert_rows(stub, nodes=[node_row(n, project_id) for n in chunk])

        async def _send_edges(chunk: Sequence[EdgeData]) -> None:
            await upsert_rows(stub, edges=[edge_row(e) for e in chunk])

        # A large repository's findings are exactly where the transaction
        # memory pool runs out (huge-crm, 11.7k files, 2026-07-27): shrink and
        # replay instead of failing the whole external source.
        await send_in_batches(nodes, _send_nodes, what=f"findings/nodes({scan_unit})")
        await send_in_batches(edges, _send_edges, what=f"findings/edges({scan_unit})")
    finally:
        await close_channel_safely(channel)

    # Vectorize the fresh findings (own channel/stub inside the helper).
    # ``full_sync=False``: this path already dropped THIS source's stale vectors
    # above and is source-scoped — a full sync would prune other sources'
    # Finding vectors (same ``quality`` collection + ``Finding`` label).
    await _store_vectors(project_id, finding_nodes, full_sync=False)
    return len(nodes), len(edges)


async def store_native_source(project_id: str) -> None:
    """Upsert the native ``:AnalysisSource {id:"ai-council"}`` node (idempotent).

    Registers AI Council's own engine as a first-class source so it lists
    alongside external engines (``get_analysis_sources``) and the UI source
    selector stays generic (ADR-040 §6.2). The node is edge-less but purge-safe —
    orphan purge only targets file-backed labels, never ``:AnalysisSource``. The
    fqn is stable so the MERGE never duplicates across re-analyses.
    """
    node = build_source_node(project_id, NativeProvider().source_info())
    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        await upsert_rows(stub, nodes=[node_row(node, project_id)])
    finally:
        await close_channel_safely(channel)
