"""Council-side task-local analysis → JSON quality report (T11.5, ADR-027 amended).

ADR-027 originally placed task-local L1-L10 on the VM agent. Amended (2026-05-28,
option C): the council-agent is deliberately minimal and Council is the central
control plane + source of truth, so task-local analysis runs HERE on Council's
analysis engine. The agent ships the task's work-tree snapshot (T11.5.b); the
orchestrator reconstructs it on a scratch copy of the project's base clone and
calls :func:`run_task_local_report` against that path (T11.5.c).

This module is the JSON-only capability: run the L1-L10 plugin pipeline against a
filesystem path WITHOUT touching Neo4j/Qdrant (ADR-027 rejects task-overlay in the
graph — task analysis is ephemeral), and extract a formalized quality report.
The delta-vs-main is computed by the caller (T11.5.c) using Council's existing
main-branch graph; this module produces the absolute report only.

Report schema: ``knowledge/note/f0d1e89d6d4b43ca815bd94f63dcafeb`` (v1.0).
"""

from __future__ import annotations

import io
import logging
import shutil
import tarfile
import tempfile
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from ai_council_plugins.context import AnalysisResult, EdgeData, NodeData
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from ai_council_shared.graph_batch import upsert_rows
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.overlays import overlay_project_id, task_overlay_key

from analysis_worker.config import settings
from analysis_worker.project_settings import fetch_smell_exclusions
from analysis_worker.storage import (
    MergedGraph,
    edge_row,
    merge_layer_results,
    overlay_difference,
    overlay_row,
    rebase_edge,
    rebase_node,
    send_in_batches,
)

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisResult

# Report format version — bumped on breaking schema changes. Mirrors the
# knowledge/note/b1f9404e39d64bfab20365ec3b29e08a discipline; consumers (UI, pre-merge MR summary) gate on it.
# 1.1 (T11.5.c.2.b): each smell now carries ``entity_fqn`` + ``file_path`` so the
# delta-vs-main step can match task smells against ``graph.GetSmells`` (which is
# keyed on the same fields) — without them the two identity spaces don't align.
REPORT_FORMAT_VERSION = "1.1"

# Node labels that carry quality signals, bucketed into report sections.
_SMELL_LABELS = ("ArchSmell", "CodeSmell")


def _num(value: object) -> float | None:
    """Coerce a node property to a number, or None if not numeric."""
    if isinstance(value, bool):  # bool is an int subclass — exclude
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def build_task_report(
    results: dict[str, AnalysisResult],
    *,
    project_id: str = "",
    languages: list[str] | None = None,
    generated_at: str = "",
) -> dict[str, Any]:
    """Extract a formalized task-local quality report from L1-L10 output.

    Pure transform over the plugin pipeline result — no I/O, deterministic — so
    it is unit-testable with crafted ``AnalysisResult``s and reused by both the
    async runner here and any future caller. Extraction is defensive
    (``props.get`` with defaults) so a plugin adding/renaming a property never
    breaks report generation; the schema doc lists the stable fields.

    ``generated_at`` is injected by the caller (ISO-8601) rather than read from
    the clock here, to keep the function pure/testable; empty when unset.
    """
    smells: list[dict[str, Any]] = []
    quality_scores: list[dict[str, Any]] = []
    fitness_functions: list[dict[str, Any]] = []
    patterns: list[dict[str, Any]] = []
    errors: list[str] = []
    classes = functions = files = 0
    complexities: list[float] = []

    for result in results.values():
        if result.errors:
            errors.extend(result.errors)
        for node in result.nodes:
            label = node.label
            props = dict(node.properties)
            if label in _SMELL_LABELS:
                smells.append({
                    "fqn": node.fqn,
                    "smell_type": props.get("smell_type", ""),
                    "category": props.get("category", ""),
                    "severity": props.get("severity", ""),
                    "description": props.get("description", ""),
                    # Entity + file the smell sits on — identity keys for the
                    # delta-vs-main match (graph.GetSmells exposes the same).
                    "entity_fqn": props.get("entity_fqn") or "",
                    "file_path": props.get("file_path") or "",
                })
            elif label == "QualityAssessment":
                quality_scores.append({
                    "fqn": node.fqn,
                    "attribute": props.get("attribute", ""),
                    "sub_attribute": props.get("sub_attribute", ""),
                    "score": _num(props.get("score")),
                })
            elif label == "FitnessFunction":
                fitness_functions.append({
                    "fqn": node.fqn,
                    "name": props.get("name", ""),
                    "status": props.get("status", ""),
                    "quality_attribute": props.get("quality_attribute", ""),
                    "severity": props.get("severity", ""),
                })
            elif label == "DetectedPattern":
                patterns.append({
                    "fqn": node.fqn,
                    "type": props.get("type", ""),
                    "confidence": _num(props.get("confidence")),
                })
            elif label == "Class":
                classes += 1
            elif label == "Function":
                functions += 1
                cc = _num(props.get("cyclomatic_complexity"))
                if cc is not None:
                    complexities.append(cc)
            elif label == "File":
                files += 1

    metrics: dict[str, Any] = {
        "functions_analysed": functions,
        "classes_analysed": classes,
    }
    if complexities:
        metrics["avg_cyclomatic"] = round(sum(complexities) / len(complexities), 2)
        metrics["max_cyclomatic"] = max(complexities)

    return {
        "format_version": REPORT_FORMAT_VERSION,
        "generated_at": generated_at,
        "project_id": project_id,
        "languages": list(languages or []),
        "summary": {
            "files": files,
            "classes": classes,
            "functions": functions,
            "smells": len(smells),
            "patterns": len(patterns),
        },
        "smells": smells,
        "quality_scores": quality_scores,
        "fitness_functions": fitness_functions,
        "patterns": patterns,
        "metrics": metrics,
        "errors": errors,
    }


async def run_task_local_report(
    project_path: str,
    project_id: str,
    languages: list[str] | None = None,
    *,
    generated_at: str = "",
    task_id: str = "",
    changed_paths: Collection[str] | None = None,
) -> dict[str, Any]:
    """Run the full L1-L10 pipeline against *project_path* (NO graph writes) and
    return the formalized task-local report.

    Uses the plugin runner directly (``run_analysis_collected``) rather than
    ``core.run_layered_analysis`` because the latter persists per-layer to
    Neo4j/Qdrant — task-local analysis must be ephemeral (ADR-027). Intended to
    be called from an orchestrator activity (T11.5.c) against the reconstructed
    work-tree scratch dir.

    The project's smell exclusions apply here too: the report is diffed against
    the smells stored for main, and main's are already suppressed — without the
    same filter every excluded path would surface as a task-introduced smell.
    """
    from ai_council_plugins.runner import run_analysis_collected

    results = await run_analysis_collected(
        project_path=project_path,
        project_id=project_id,
        languages=languages or None,
        layers=None,
        smell_exclusions=await fetch_smell_exclusions(project_id),
    )
    # The same run also describes the code the agent is looking at (ADR-061 §4).
    # Until now that graph was computed and dropped: the pipeline ran L1-L10 over
    # the work tree, a report was formalised out of it, and the only description
    # of the agent's UNCOMMITTED state went nowhere — while `read_layers` already
    # resolves a `working` layer for a task, which nothing filled.
    if task_id and changed_paths:
        nodes, edges = merge_layer_results(results)
        await store_task_overlay(
            MergedGraph(nodes, edges),
            project_id=project_id,
            overlay_id=overlay_project_id(project_id, task_overlay_key(task_id)),
            changed_paths=changed_paths,
        )

    return build_task_report(
        results,
        project_id=project_id,
        languages=languages or [],
        generated_at=generated_at,
    )


def _is_safe_member(member: tarfile.TarInfo, dest: Path) -> bool:
    """True iff a tar member extracts to a path inside *dest*.

    Guards against path-traversal (``../``), absolute paths, and symlink/hardlink
    members whose target escapes the scratch dir — a malicious snapshot must not
    write outside the sandbox.
    """
    if member.islnk() or member.issym():
        # Refuse links entirely: their target could point anywhere. The snapshot
        # producer (T11.5.b) only adds regular files, so links are never legit.
        return False
    target = (dest / member.name).resolve()
    try:
        target.relative_to(dest.resolve())
    except ValueError:
        return False
    return True


async def analyze_task_snapshot(
    snapshot_targz: bytes,
    project_id: str,
    languages: list[str] | None = None,
    *,
    generated_at: str = "",
    task_id: str = "",
    changed_paths: Collection[str] | None = None,
    repo_segment: str = "",
) -> dict[str, Any]:
    """Extract a work-tree snapshot (T11.5.b) and produce its task-local report.

    Safely extracts the gzip'd tar into a throwaway scratch dir, runs the
    JSON-only L1-L10 report against it, and removes the scratch dir afterwards
    (success or failure). The scratch dir is the materialized task working tree
    that ``GetWorkTreeSnapshot`` shipped from the VM — Council never persists it.

    ``repo_segment`` names the repository directory the snapshot is MISSING (D2).
    The walk root stays the scratch dir either way, so the segment reaches every
    path-derived fqn by moving the TREE rather than by rewriting anything —
    the same move ``export_branch_tree`` makes on the branch road, and the reason
    both roads need only one decision instead of a rewrite at every producer.

    Empty means the snapshot already speaks the project's coordinates: on a
    container stand the agent prefixes its own arcnames. Prefixing there would
    put the tree one segment AHEAD of the changed set that addresses it.
    """
    scratch = Path(tempfile.mkdtemp(prefix="task-analysis-"))
    try:
        # The extraction target moves; the WALK root does not. Containment is
        # still judged against the target, so a member that escapes `into` is
        # dropped exactly as before.
        into = scratch / repo_segment if repo_segment else scratch
        into.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(snapshot_targz), mode="r:gz") as tar:
            # Two layers of defence: drop unsafe members (traversal/links) up
            # front, then extract with the 3.12 ``data`` filter (rejects
            # absolute paths / escaping links) on the survivors.
            safe = [m for m in tar.getmembers() if _is_safe_member(m, into)]
            tar.extractall(into, members=safe, filter="data")
        return await run_task_local_report(
            str(scratch),
            project_id,
            languages,
            generated_at=generated_at,
            task_id=task_id,
            changed_paths=changed_paths,
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


class GraphOutput(Protocol):
    """What ``store_task_overlay`` actually needs: nodes and edges.

    Narrower than ``AnalysisResult`` on purpose. An overlay is written from the
    output of ALL layers folded together (``storage.merge_layer_results``), and
    an ``AnalysisResult`` carries a single ``layer`` and ``language`` — values
    that merged output has no honest answer for. Demanding one would mean
    inventing them, and the invention would travel into whatever reads next.
    """

    nodes: list[NodeData]
    edges: list[EdgeData]


async def store_task_overlay(
    results: GraphOutput,
    *,
    project_id: str,
    overlay_id: str,
    changed_paths: Collection[str],
) -> tuple[int, int]:
    """Persist a task's analysis output as its working-copy overlay (ADR-061 §5).

    Until now this output was computed and dropped: the pipeline ran L1-L10 over
    the work tree, a smell report was formalised out of it, and the graph it had
    built went nowhere. That graph is the only description of the code an agent
    is actually looking at.

    Everything is re-addressed into the overlay's namespace first. Nodes are
    MERGEd on FQN, so writing them under their base FQNs would not create an
    overlay — it would overwrite the project's real nodes with one stand's
    uncommitted state, silently (see :func:`analysis_worker.storage.rebase_fqn`).

    The analysis itself still runs under the REAL project id, because the report
    formalised from the same results is diffed against main's smells by FQN.

    Returns ``(nodes, edges)`` written. Never raises: the report is the caller's
    product and must survive an unavailable graph — a missing overlay costs
    precision on the next read, a failed activity costs the whole analysis.
    """
    # The DIFFERENCE, never the whole tree (ADR-061 §5): a copy of 46k nodes per
    # branch is not a design anyone can run.
    nodes, edges = overlay_difference(
        list(getattr(results, "nodes", []) or []),
        list(getattr(results, "edges", []) or []),
        changed_paths,
    )
    if not nodes and not edges:
        return 0, 0

    moved_nodes = [rebase_node(n, project_id, overlay_id) for n in nodes]
    moved_edges = [rebase_edge(e, project_id, overlay_id) for e in edges]

    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        async def _send_nodes(chunk: Sequence[NodeData]) -> None:
            await upsert_rows(stub, nodes=[overlay_row(n, overlay_id) for n in chunk])

        async def _send_edges(chunk: Sequence[EdgeData]) -> None:
            await upsert_rows(stub, edges=[edge_row(e) for e in chunk])

        # Sequential, like every other graph write here: concurrent edge MERGEs
        # deadlock when batches touch the same nodes.
        await send_in_batches(moved_nodes, _send_nodes, what="overlay/nodes")
        await send_in_batches(moved_edges, _send_edges, what="overlay/edges")
    except Exception:
        logger.warning(
            "could not store the working-copy overlay %s — the report stands",
            overlay_id, exc_info=True,
        )
        return 0, 0
    else:
        logger.info(
            "overlay %s: %d nodes, %d edges", overlay_id,
            len(moved_nodes), len(moved_edges),
        )
        return len(moved_nodes), len(moved_edges)
    finally:
        await close_channel_safely(channel)
