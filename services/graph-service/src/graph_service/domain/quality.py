"""Quality smells, scores, fitness functions, and conventions domain logic."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ai_council_proto.ai_council.state.v1 import (
    ListSystemConfigKeysRequest,
    StateServiceStub,
)
from ai_council_shared.graph_labels import CODE_PACKAGE_MARKER, project_scope_match
from ai_council_shared.grpc_client import close_channel_safely, create_stub

from graph_service.domain import file_scope
from graph_service.domain.fqn import extract_display_name
from graph_service.queries.helpers import (
    float_or_none,
    int_or_none,
    parse_json_list,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

# An external analysis-source connection is stored in state-service
# ``system_config`` under this key prefix (``analysis_source.<source_id>``,
# ADR-040 phase 4). We only read the KEY metadata (never the encrypted value) to
# learn which sources are connected.
_EXTERNAL_SOURCE_KEY_PREFIX = "analysis_source."

# Display names for connected-but-not-yet-pulled sources. The canonical registry
# lives in ``ai_council_plugins.providers.factory`` — not imported here to keep
# graph-service free of the heavy analysis-plugins package. Unknown ids fall
# back to a title-cased source_id.
_SOURCE_DISPLAY_NAMES = {"sonarqube": "SonarQube"}


async def list_connected_external_sources(
    state_service_host: str,
) -> list[dict[str, str]]:
    """External sources with a configured connection (``source_id`` + name).

    Reads only the ``system_config`` KEY METADATA (``ListSystemConfigKeys`` —
    never the encrypted value/token) and filters the ``analysis_source.*``
    namespace. Lets :func:`get_analysis_sources` surface a connected-but-not-
    yet-pulled source so the UI can opt a project into it for the FIRST time
    (without it, the start-analysis toggle only ever appeared for sources that
    had already produced findings — a chicken-and-egg deadlock). Best-effort:
    a state-service outage yields ``[]`` and the merge is simply skipped.
    """
    stub, channel = create_stub(StateServiceStub, state_service_host)
    try:
        resp = await stub.list_system_config_keys(ListSystemConfigKeysRequest())
    except Exception:  # noqa: BLE001 — best-effort enrichment, never fail the read
        logger.warning(
            "could not list system_config keys for analysis sources", exc_info=True,
        )
        return []
    finally:
        await close_channel_safely(channel)

    connected: list[dict[str, str]] = []
    for entry in resp.entries:
        key = entry.key or ""
        if not key.startswith(_EXTERNAL_SOURCE_KEY_PREFIX):
            continue
        source_id = key[len(_EXTERNAL_SOURCE_KEY_PREFIX):]
        if not source_id:
            continue
        connected.append({
            "source_id": source_id,
            "name": _SOURCE_DISPLAY_NAMES.get(source_id, source_id.title()),
        })
    return connected

#: What a problem row carries, and the order it comes in — written once so the whole-project read
#: and the per-path read of the same problems cannot drift into two answers.
_SMELL_ROW = (
    "OPTIONAL MATCH (s)-[:DETECTED_IN]->(entity) "
    "RETURN s.smell_type AS type, s.severity AS severity, "
    "s.category AS category, s.description AS description, "
    "s.file_path AS file_path, s.start_line AS start_line, "
    "s.entity_fqn AS entity_fqn, "
    "collect(DISTINCT entity.fqn) AS detected_entities "
)
_WORST_FIRST = (
    "ORDER BY CASE s.severity "
    "WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
    "WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END"
)

SMELLS_CYPHER = project_scope_match("s", "ArchSmell") + _SMELL_ROW + _WORST_FIRST

#: The problems standing in named files — the question a completion checkpoint and a review ask,
#: and the one a project's whole problem list is a 4 MB answer to (keycloak: 7 125 rows, 4.3 MB,
#: of which the checkpoint keeps 15).
#:
#: Keyed by `file_path`, like every per-file problem read here: ~320 ArchSmells on this project
#: carry `file_path` + `entity_fqn` as properties with no `DETECTED_IN` edge at all, so the edge
#: is not a key anything may depend on (phase 5.2.b). The paths must be the spellings the PROJECT
#: stores — `file_scope.anchors_for_paths`, never the caller's — which `get_smells_for_paths`
#: does for its caller.
SMELLS_FOR_PATHS_CYPHER = (
    project_scope_match("s", "ArchSmell")
    + "AND s.file_path IN $file_paths "
    + _SMELL_ROW
    + _WORST_FIRST
    + " LIMIT $limit"
)

#: The worst N problems of a project, for a caller that renders a page and no paths — the same
#: read as `SMELLS_CYPHER` with its cap moved to the server. A separate text rather than one with
#: an `OR size($file_paths) = 0`: a disjunction stops the planner using the index it was given
#: (ADR-137 measured 194x between two spellings of one predicate).
SMELLS_PAGE_CYPHER = (
    project_scope_match("s", "ArchSmell") + _SMELL_ROW + _WORST_FIRST + " LIMIT $limit"
)

#: The project's own counts, for a reader that was handed a page of its problems: a count over the
#: index costs 143 ms where the rows cost seconds, and a page cannot be counted by its own length
#: without turning "15 of 7 125" into "15 of 15".
SMELLS_TOTALS_CYPHER = (
    project_scope_match("s", "ArchSmell")
    + "RETURN s.severity AS severity, count(*) AS cnt"
)

QUALITY_SCORES_CYPHER = (
    "MATCH (q:QualityAssessment {project_id: $pid}) "
    "RETURN q.attribute AS attribute, q.sub_attribute AS sub_attribute, "
    "q.score AS score, q.evidence AS evidence "
    "ORDER BY q.attribute, q.sub_attribute"
)

FITNESS_CYPHER = (
    "MATCH (ff:FitnessFunction {project_id: $pid}) "
    "RETURN ff.name AS name, ff.quality_attribute AS quality_attribute, "
    "ff.threshold AS threshold, ff.current_value AS current_value, "
    "ff.status AS ff_status, ff.severity AS severity, "
    "ff.offenders AS offenders, ff.offender_kind AS offender_kind "
    "ORDER BY CASE ff.status "
    "WHEN 'fail' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END"
)

#: Each convention score L6 writes on a language's root package, beside the count of entities it
#: stands on. The same pairs as the producer's `l6_conventions.common.CONVENTION_SCORES` — held
#: equal by `tests/unit/test_graph_service/test_conventions_are_weighted_by_what_was_measured.py`.
CONVENTION_SCORES: tuple[tuple[str, str], ...] = (
    ("naming_style_score", "naming_judged"),
    ("type_hint_coverage", "type_hint_measured"),
    ("docstring_coverage", "docstring_applicable"),
)


def _weighted_convention_columns() -> str:
    """`sum(score * count) / sum(count)` per score, over packages carrying BOTH, else NULL.

    What it does NOT do: average the averages (50 TypeScript functions weighed as much as 8 000
    Java ones), or count a package that carries a score without its count — those were written
    before 2026-09-23 by an instrument that read every language as Python, and are not carried
    forward. Nothing measured anywhere is NULL — "not measured" — never 0.
    """
    columns = []
    for score, count in CONVENTION_SCORES:
        both = f"pkg.{score} IS NOT NULL AND pkg.{count} IS NOT NULL"
        columns.append(
            f"sum(CASE WHEN {both} THEN toFloat(pkg.{score}) * toFloat(pkg.{count}) END) "
            f"AS {score}_sum, "
            f"sum(CASE WHEN {both} THEN toInteger(pkg.{count}) END) AS {count}"
        )
    return ", ".join(columns)


CONVENTIONS_CYPHER = (
    project_scope_match("pkg", CODE_PACKAGE_MARKER)
    + f"WITH {_weighted_convention_columns()} "
    "RETURN " + ", ".join(
        f"CASE WHEN {count} > 0 THEN {score}_sum / {count} END AS {score}, {count}"
        for score, count in CONVENTION_SCORES
    )
)


async def get_smells(
    repo: Neo4jRepository, project_id: str,
) -> dict[str, Any]:
    """Get architectural smells for a project."""
    rows = await repo.query(SMELLS_CYPHER, pid=project_id)
    smells, by_severity = _smell_rows(rows)
    return {"smells": smells, "total": len(smells), "by_severity": by_severity}


async def get_smells_for_paths(
    repo: Neo4jRepository,
    project_id: str,
    paths: Sequence[str],
    limit: int,
) -> dict[str, Any]:
    """The problems standing in ``paths``, worst first, plus the PROJECT's own totals.

    What it does NOT do: answer for a path the graph does not hold. A path resolves through
    `file_scope.anchors_for_paths` — the one road from a path to what the graph knows (ADR-186) —
    because the caller's spelling and the project's are routinely different: the Stop hook sends
    `services/src/main/java/…` for a file this project stores as `keycloak/services/src/…`, and a
    literal comparison of the two answers zero problems for a file that has 7. How many paths the
    graph did not place is returned rather than left to look like an absence of problems.

    Only the project's BASE layer: this read has no reader's branch, and a branch's own findings
    are a review's answer, not a file's standing problems.

    The totals are the project's, counted over the index, so a reader handed a page of 15 can say
    what it is a page OF.
    """
    wanted = [path for path in dict.fromkeys(paths) if path]
    stored: list[str] = []
    if wanted:
        anchors = await file_scope.anchors_for_paths(repo, wanted, [project_id])
        stored = sorted({
            anchor.path for found in anchors.values() for anchor in found if anchor.path
        })
        rows = (
            await repo.query(
                SMELLS_FOR_PATHS_CYPHER,
                pid=project_id,
                file_paths=stored,
                limit=limit if limit > 0 else _NO_CAP,
            )
            if stored
            else []
        )
    elif limit > 0:
        rows = await repo.query(SMELLS_PAGE_CYPHER, pid=project_id, limit=limit)
    else:
        # Neither a path nor a cap: the whole project, which `get_smells` already answers.
        return await get_smells(repo, project_id)

    smells, counted = _smell_rows(rows)
    by_severity = {
        str(row.get("severity") or "unknown"): int(row.get("cnt") or 0)
        for row in await repo.query(SMELLS_TOTALS_CYPHER, pid=project_id)
    }
    return {
        "smells": smells,
        # The project's, never `len(smells)` — see SMELLS_TOTALS_CYPHER. A count that came back
        # with no rows at all is not a zero: it means the count did not answer, and then the
        # page's own rows are all this read knows.
        "total": sum(by_severity.values()) if by_severity else len(smells),
        "by_severity": by_severity or counted,
        # True because this read filtered BY PATH, even when nothing matched: a reader told
        # otherwise would take an empty list for the whole project's clean bill. False when the
        # caller asked for a page of the project and named no file.
        "filtered_to_paths": bool(wanted),
        "paths_resolved": len(stored),
        "paths_unresolved": len(wanted) - len(stored),
    }


#: What a path-filtered read takes when its caller named no cap: the paths are the bound there,
#: and a set of files carrying more problems than this is a finding of its own.
_NO_CAP = 10_000


def _smell_rows(
    rows: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """The rows of a problem read as the wire carries them, and their counts by severity."""
    smells: list[dict[str, Any]] = []
    by_severity: dict[str, int] = {}

    for row in rows:
        severity = str(row.get("severity", "medium"))
        detected = parse_json_list(row.get("detected_entities", []))
        raw_affected = [e for e in detected if e]
        affected = [
            {"fqn": str(e), "name": extract_display_name(str(e))}
            for e in raw_affected
        ]
        smells.append({
            "type": row.get("type", ""),
            "severity": severity,
            # Native taxonomy: "code" | "architecture". The consumer normalises
            # "code" → "code_smell" to share one category axis with external
            # findings (source-first, ADR-040).
            "category": row.get("category", ""),
            "description": row.get("description", ""),
            "affected_entities": affected,
            "file_path": row.get("file_path"),
            "start_line": int_or_none(row.get("start_line")),
            "entity_fqn": row.get("entity_fqn"),
        })
        by_severity[severity] = by_severity.get(severity, 0) + 1

    return smells, by_severity


def not_marked_not_an_issue(var: str) -> str:
    """The feed's exclusion of a finding a person marked "not an issue" (ADR-162).

    A mark is a `:ReviewDismissal` in the project's base scope, keyed by the line the
    finding lives on (`line_scope`, the finding's own `project_id`) and its
    fingerprint. Only a model finding can carry one, so the test is guarded by that.
    One shared fragment rather than four copies, so the four queries cannot come to
    disagree about what "marked" means.

    The guard is coalesced so it reads true or false on its own: an analyzer's row has
    no `source_kind`. Measured on a real Neo4j (2026-09-24, mutation M1 in
    `tests/integration/test_a_mark_leaves_every_reader_neo4j.py`): without the
    coalesce the analyzer's row survives anyway — it has no fingerprint, so the
    `EXISTS` is false and `null AND false` is false. The coalesce keeps that from
    resting on the second half.

    What it does not do: hide the finding from the change's own page. The review page
    lists a marked finding in its own section; the feed, which ranks, leaves it out.
    """
    return (
        f"NOT (coalesce({var}.source_kind, '') = 'model' AND EXISTS {{ "
        f"MATCH (d:ReviewDismissal {{project_id: $pid, line_scope: {var}.project_id}}) "
        f"WHERE d.fingerprint = {var}.fingerprint }}) "
    )


GET_FINDINGS_CYPHER = (
    # External findings (source-first, ADR-040): :Finding nodes that are NOT
    # native smells (native ArchSmell carries the :Finding marker but is served
    # by /smells). Source is data, so a single query covers every external engine.
    # The model's vocabulary, for the same reason as the three feed queries
    # below: a review judgement carries `rule`/`judgement`/`source_kind` where an
    # analyzer carries `rule_id`/`message`/`source`, and a row arriving with all
    # of them NULL renders as a blank line rather than as an absence anybody
    # notices. A model finding is a `:Finding` that is not an `:ArchSmell`, so it
    # already belongs to this population by the predicate that was here.
    project_scope_match("f", "Finding", project="$pids", operator="IN")
    + "AND NOT f:ArchSmell "
    # A finding a person marked "not an issue" on its change is set aside (ADR-162).
    "AND " + not_marked_not_an_issue("f") +
    "RETURN coalesce(f.source, f.source_kind, '') AS source, "
    "coalesce(f.rule_id, f.rule) AS rule_id, f.rule_name AS rule_name, "
    "f.severity AS severity, f.category AS category, "
    "coalesce(f.message, f.judgement) AS message, "
    # The reviewer's short name for the problem (ADR-160); only a model finding
    # has one, so an analyzer's row reads it as empty rather than as missing.
    "coalesce(f.title, '') AS title, "
    "CASE WHEN f.project_id = $pid THEN 'base' ELSE 'branch' END AS origin, "
    "f.project_id AS origin_scope, "
    "f.file_path AS file_path, f.line AS line "
    "ORDER BY f.severity, f.file_path"
)


async def get_findings(
    repo: Neo4jRepository, project_id: str, *, scopes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Findings for a project, grouped by source and severity.

    Called "external" until 2026-09-10 and no longer only that — see the query.
    `origin` says which line each row came from, under the same caveat as the
    kinds feed: the overlay is partial by construction, so a `base` row means the
    branch was not asked about it, never that it is still true there.

    A review finding lives only in its branch's overlay (a base line is never
    reviewed), so it reaches this list only when the caller names a branch —
    `GET /findings?branch=` (ADR-162), which the Quality screen sends once a
    reader picks a branch. With no branch named the answer is the base alone,
    exactly what it always was.
    """
    rows = await repo.query(
        GET_FINDINGS_CYPHER, pid=project_id, pids=_scopes(project_id, scopes),
    )
    findings: list[dict[str, Any]] = []
    by_source: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    for row in rows:
        source = str(row.get("source") or "")
        severity = str(row.get("severity") or "")
        findings.append({
            "source": source,
            "origin": str(row.get("origin") or "base"),
            # WHICH line, not merely base-or-branch. Two repositories of one
            # project routinely both call a branch `main`, so a branch with no
            # repository named binds to every repository carrying it — and
            # without this the two arrive as one population under one word,
            # which is the defect `origin` exists to prevent, one level down.
            # Raised by the peer session `ai-council-2d`. The scope is carried
            # verbatim rather than parsed back into a repository id: an overlay
            # key is not a path, and every reverse-parse of one eventually reads
            # one segment for another.
            #
            # So it DISTINGUISHES rows and does not IDENTIFY them for a person: a
            # reader sees two overlay keys and cannot tell which is their
            # repository. Whoever renders this will want to fix that, and the fix
            # that suggests itself is the reverse-parse refused above — resolve the
            # repository through the graph instead, never out of the key.
            "origin_scope": str(row.get("origin_scope") or ""),
            "rule_id": row.get("rule_id"),
            "rule_name": row.get("rule_name"),
            "severity": severity,
            "category": row.get("category"),
            "message": row.get("message"),
            # Empty, never None: a reader branches on "has a title", and a JSON
            # null would be a second spelling of the same absence.
            "title": str(row.get("title") or ""),
            "file_path": row.get("file_path"),
            "line": int_or_none(row.get("line")),
        })
        by_source[source] = by_source.get(source, 0) + 1
        by_severity[severity] = by_severity.get(severity, 0) + 1
    return {
        "findings": findings, "total": len(findings),
        "by_source": by_source, "by_severity": by_severity,
        **_branch_note(project_id, scopes),
    }


GET_ANALYSIS_SOURCES_CYPHER = (
    "MATCH (s:AnalysisSource {project_id: $pid}) "
    + project_scope_match("f", "Finding", optional=True)
    + "AND f.source = s.source_id "
    "RETURN s.source_id AS source_id, s.name AS name, s.kind AS kind, "
    "s.edition AS edition, s.url AS url, "
    "s.covered_languages AS covered_languages, count(f) AS finding_count "
    "ORDER BY s.kind, s.source_id"
)


async def get_analysis_sources(
    repo: Neo4jRepository,
    project_id: str,
    connected_external: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Get the external analysis sources registered for a project.

    Returns the ``:AnalysisSource`` nodes already in the graph (native engine +
    any external source that has produced data) UNIONED with
    ``connected_external`` — externals that have a configured connection but
    haven't been pulled for this project yet (``finding_count=0``). The union is
    what lets the start-analysis dialog show a freshly-connected source as an
    opt-in BEFORE its first pull; without it the toggle never appeared and the
    project could never be opted in (chicken-and-egg). Resolve the connected
    list with :func:`list_connected_external_sources`.
    """
    rows = await repo.query(GET_ANALYSIS_SOURCES_CYPHER, pid=project_id)
    sources = [{
        "source_id": row.get("source_id"),
        "name": row.get("name"),
        "kind": row.get("kind"),
        "edition": row.get("edition"),
        "url": row.get("url"),
        # Languages this source actually covers (ADR-040 §6.1) — lets the UI flag
        # uncovered project languages; empty list when not detected.
        "covered_languages": [
            str(lang) for lang in parse_json_list(row.get("covered_languages"))
        ],
        "finding_count": int_or_none(row.get("finding_count")) or 0,
    } for row in rows]

    # Add connected externals not already represented by a graph node, so a
    # never-pulled source is still selectable. finding_count=0 + empty
    # edition/url/covered_languages (those are only known after a pull).
    present = {s["source_id"] for s in sources}
    for conn in connected_external or []:
        source_id = conn.get("source_id")
        if not source_id or source_id in present:
            continue
        sources.append({
            "source_id": source_id,
            "name": conn.get("name") or source_id,
            "kind": "external",
            "edition": "",
            "url": "",
            "covered_languages": [],
            "finding_count": 0,
        })

    return {"sources": sources, "total": len(sources)}


GET_MEASURES_CYPHER = (
    # Project-level external measures only (file_path IS NULL). Per-file leaf
    # measures are excluded — coverage/duplications/ratings are project-wide
    # aggregates computed by the external engine, not naively summable on read.
    # Under ADR-046 each repo scan unit stores its OWN root measures
    # (scan_unit=<repo>), fused below.
    project_scope_match("m", "Measure")
    + "AND m.file_path IS NULL "
    "RETURN m.source AS source, m.metric_key AS metric_key, "
    "m.value AS value, m.unit AS unit, "
    "coalesce(m.scan_unit, '') AS scan_unit, "
    # Which analysis the value comes from, in the source's words (`revision`, `analyzed_at`,
    # absent where the source did not say), and when Council pulled it — the one date even a
    # row written before revisions were recorded carries.
    "m.revision AS revision, m.analyzed_at AS analyzed_at, "
    "toString(m.updated_at) AS pulled_at "
    "ORDER BY m.source, m.metric_key, scan_unit"
)

#: A-E ratings: the WORST repo governs the project (phase 9 source-fused worst-of —
#: numerically the max, since A=1.0 … E=5.0).
_WORST_OF_METRICS = frozenset(
    {"sqale_rating", "reliability_rating", "security_rating"})
#: Additive volumes: honest to sum across repo units.
_SUM_METRICS = frozenset(
    {"ncloc", "complexity", "cognitive_complexity", "sqale_index"})
#: Breakdowns of an additive volume, rendered as `js=13;py=15`. Summed PER KEY,
#: for the same reason their total is summed — and they are the one measure this
#: project pulls that is not a number, so they need their own rule or the generic
#: "non-numeric is unfusable" branch silently deletes them on every multi-repo
#: project. That silence is what the metric exists to end: it answers "which
#: languages did the scanner actually SEE", and on 2026-08-22 the JS/TS analyzer
#: had stopped running on every scan with no surface anywhere showing it.
_DISTRIBUTION_METRICS = frozenset({"ncloc_language_distribution"})


def _format_number(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def _parse_distribution(value: object) -> dict[str, float] | None:
    """`"js=13;py=15"` -> `{"js": 13.0, "py": 15.0}`, or None if it is not one.

    Strict on purpose: a shape we do not recognise must be REFUSED, never
    partially read. Half a breakdown is worse than none, because it looks whole.
    """
    text = str(value).strip()
    if not text:
        return None
    out: dict[str, float] = {}
    for part in text.split(";"):
        key, sep, count = part.partition("=")
        if not sep or not key.strip():
            return None
        try:
            out[key.strip()] = float(count)
        except (TypeError, ValueError):
            return None
    return out or None


def _fuse_distribution(values: list[object]) -> str | None:
    """Sum every unit's breakdown per key. One unreadable unit refuses the whole."""
    total: dict[str, float] = {}
    for value in values:
        parsed = _parse_distribution(value)
        if parsed is None:
            return None
        for key, count in parsed.items():
            total[key] = total.get(key, 0.0) + count
    if not total:
        return None
    # Sorted, so the same data renders identically on every read.
    return ";".join(f"{k}={_format_number(v)}" for k, v in sorted(total.items()))


def _fuse_metric(metric_key: str, values: list[Any]) -> str | None:
    """Fuse one metric's per-unit values into a project value, or None to omit.

    Ratios (coverage, duplicated_lines_density, anything unknown) are computed
    by the external engine over ITS analysis scope and cannot be honestly
    re-derived from per-repo values (phase 2.2.b.1) — a multi-unit ratio is omitted
    rather than reported wrong. Non-numeric values are likewise unfusable.
    """
    if metric_key in _DISTRIBUTION_METRICS:
        fused = _fuse_distribution(values)
        if fused is None:
            logger.warning(
                "Unfusable multi-unit distribution %s: %r", metric_key, values)
        return fused
    try:
        numbers = [float(v) for v in values]
    except (TypeError, ValueError):
        logger.warning(
            "Unfusable multi-unit measure %s: non-numeric values %r",
            metric_key, values)
        return None
    if metric_key in _WORST_OF_METRICS:
        # Keep the engine's own formatting ("5.0", not "5") — pick the row.
        return str(values[numbers.index(max(numbers))])
    if metric_key in _SUM_METRICS:
        return _format_number(sum(numbers))
    return None


async def get_measures(repo: Neo4jRepository, project_id: str) -> dict[str, Any]:
    """Get project-level external measures for a project, grouped by source.

    Multi-repo projects (ADR-046) carry one root-measure row per scan unit;
    they are fused per metric (ratings worst-of, volumes summed, ratios
    omitted). Single-unit rows pass through verbatim.

    ``analyses`` names, per source and scan unit, the analysis the values come from:
    ``revision`` and ``analyzed_at`` as the source reported them (``None`` where it did not)
    and ``pulled_at``, when Council read them. A fused value has no single revision, which is
    why the analyses travel per unit beside it rather than on it.
    """
    rows = await repo.query(GET_MEASURES_CYPHER, pid=project_id)
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = (str(row.get("source") or ""), str(row.get("metric_key") or ""))
        grouped.setdefault(key, []).append(row)

    by_source: dict[str, list[dict[str, Any]]] = {}
    for (source, metric_key), metric_rows in grouped.items():
        if len(metric_rows) == 1:
            # Single reporter → verbatim. Known latent case: in a multi-repo
            # project where only ONE unit reports a ratio (e.g. coverage), that
            # repo's value shows as the project's. Accepted for v1 — SonarQube
            # emits ratios for every scanned unit, so this rarely triggers.
            value = metric_rows[0].get("value")
        else:
            value = _fuse_metric(
                metric_key, [r.get("value") for r in metric_rows])
            if value is None:
                continue
        by_source.setdefault(source, []).append({
            "metric_key": metric_key,
            "value": value,
            "unit": metric_rows[0].get("unit"),
        })
    return {
        "by_source": by_source,
        "total": sum(len(v) for v in by_source.values()),
        "analyses": _analyses_by_source(rows),
    }


def _analyses_by_source(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Per source, one entry per scan unit, sorted by unit — the analysis its measures come from."""
    analyses: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        unit = str(row.get("scan_unit") or "")
        # Every measure of one unit comes from one pull of one analysis; the first row speaks.
        analyses.setdefault(str(row.get("source") or ""), {}).setdefault(unit, {
            "scan_unit": unit,
            "revision": row.get("revision") or None,
            "analyzed_at": row.get("analyzed_at") or None,
            "pulled_at": row.get("pulled_at") or None,
        })
    return {source: [units[name] for name in sorted(units)] for source, units in analyses.items()}


GET_PROBLEM_KINDS_CYPHER = (
    # Unified problem KINDS across native :ArchSmell and external :Finding
    # (source-first, ADR-040). `kind` = smell_type (native) | rule_id (external)
    # | rule (a model's review judgement); querying both labels is robust to the
    # :Finding marker backlog. Source is a property, not a separate list — the
    # caller sees one ranked list.
    #
    # `n.rule` and `n.source_kind` are review-service's vocabulary
    # (`review_service/domain/authored.py`), and both coalesce arms are
    # load-bearing rather than defensive. Measured 2026-09-10 on the overlay of
    # `feat/planted-defects`, with the control that says the emptiness was the
    # predicate's and not the scope's:
    #
    #     candidate :Finding nodes under that scope        3   <- CONTROL
    #     rows, coalesce(smell_type, rule_id)              0
    #     rows, coalesce(smell_type, rule_id, rule)        3, in 2 kinds
    #
    # The `source_kind` arm matters just as much and in the other direction: a
    # model's judgement carries no `source`, so the old default filed it under
    # `ai-council` — the analyzer's name on a sentence the analyzer never wrote.
    project_scope_match("n", None, project="$pids", operator="IN") + "AND (n:ArchSmell OR n:Finding) "
    # A finding marked "not an issue" on its change counts toward no kind (ADR-162).
    "AND " + not_marked_not_an_issue("n") +
    "WITH coalesce(n.smell_type, n.rule_id, n.rule) AS kind, "
    "coalesce(n.source, n.source_kind, 'ai-council') AS source, "
    # Provenance travels IN THE ROW, and the counts are split by it rather than
    # summed. A sum over the base and a branch is a number over two populations,
    # so it is not a number — and the branch half is the only half the reader
    # asked about. Raised by the peer session `ai-council-2d`.
    "CASE WHEN n.project_id = $pid THEN 'base' ELSE 'branch' END AS origin, "
    "n.project_id AS origin_scope, "
    "coalesce(n.category, CASE WHEN n:ArchSmell THEN 'architecture' ELSE 'code_smell' END) AS category, "
    "coalesce(n.rule_name, n.smell_type, n.rule_id, n.rule) AS label, "
    "toLower(coalesce(n.severity, 'medium')) AS sev "
    "WHERE kind IS NOT NULL "
    # `min(label)` rather than `head(collect(label))`: deterministic by
    # construction, with no ORDER BY to keep in step. The trailing ORDER BY of
    # this query sorts the OUTPUT rows and says nothing about what `collect`
    # gathers — a distinction a reader can miss, which is why the aggregate
    # carries the guarantee instead. Latent today (1 025 kinds, none with two
    # labels), and `rule_name` is a vendor string that can change under us.
    "RETURN kind, min(label) AS label, source, category, origin, origin_scope, "
    "count(*) AS total, "
    "sum(CASE sev WHEN 'critical' THEN 1 ELSE 0 END) AS critical, "
    "sum(CASE sev WHEN 'high' THEN 1 ELSE 0 END) AS high, "
    "sum(CASE sev WHEN 'medium' THEN 1 ELSE 0 END) AS medium, "
    "sum(CASE sev WHEN 'low' THEN 1 ELSE 0 END) AS low "
    "ORDER BY critical DESC, high DESC, total DESC"
)



def _scopes(project_id: str, scopes: Sequence[str] | None) -> list[str]:
    """The graph scopes one read spans, base first.

    `None` means the base line alone, which is byte-identical to what every caller
    sent before a branch could be named — so adding the parameter cannot change an
    existing answer. The mapping from a branch to its overlay id lives in
    `servicer._line_scope` and nowhere else (ADR-064); this function only accepts
    the result, so a caller cannot compose a scope of its own on the way past.
    """
    if not scopes:
        return [project_id]
    # Base first and de-duplicated: the base must be present even when a caller
    # passes only an overlay, or a branch read would silently answer about the
    # branch alone while calling itself unified.
    ordered = [project_id, *(s for s in scopes if s != project_id)]
    return list(dict.fromkeys(ordered))


def _branch_note(project_id: str, scopes: Sequence[str] | None) -> dict[str, Any]:
    """What the answer says about the LINE it was asked from.

    Two states end in rows that all read `origin: base`, and they mean opposite
    things to a reader:

        the branch is known and its overlay holds nothing  -> nothing differs there
        the branch is unknown to the graph, base returned   -> nobody looked

    `origin` alone cannot separate them, so the envelope carries the scopes that
    were actually consulted. It travels WITH the rows rather than in a log,
    because a message the render never prints is a third state collapsed into the
    first — the defect `origin` closes one level up. Raised by the peer session
    `ai-council-2d`, whose question was not "is it reported" but "where".
    """
    overlays = [s for s in (scopes or []) if s != project_id]
    return {
        "branch_scopes": overlays,
        # DERIVED from the list above, in this expression and nowhere else, so the
        # two cannot disagree by construction. Two implementations of one question
        # drift, and the drift is invisible because both look right in isolation —
        # the tri-state rule's "one rule per idea, in one place". Pinned by
        # `test_the_two_branch_fields_cannot_disagree`, which is the only thing
        # separating "derived" from "computed the same way twice".
        "branch_scoped": bool(overlays),
    }


async def get_problem_kinds(
    repo: Neo4jRepository, project_id: str, *, scopes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Unified list of problem kinds (native + external), ranked by severity.

    **What a `base` row means when a branch was named, stated here because this
    is where it is read.** The branch overlay is PARTIAL by construction — it
    holds only what differs from the base. That is a KEEP RULE, not a property of
    one overlay: `analysis_worker/branch_overlay.py` runs the whole pipeline on
    the exported tree and the overlay's keep rule then discards most of what it
    computed (measured under D4: `ArchGroup` 717 -> 0, `Measure` 32 957 -> 0,
    8 edge kinds surviving of 29), which is why that rule is one of the three
    things `OVERLAY_RECIPE` declares an overlay's CONTENT to depend on. One
    overlay's numbers, for scale: 5 base files against 1, 63 nodes against 15.
    So `absent from the overlay` carries NO information about the
    branch, and a `base` row means *the branch was not asked about this*, never
    *this is still true on the branch*. A problem the base reported and the
    branch fixed therefore still appears, marked `base`.

    That is the price of merging, and it is the cheaper side of the trade: the
    alternative — showing the overlay alone — hides every analyzer finding the
    moment a branch is named, which is a cut rather than a choice. Named by the
    peer session `ai-council-2d`, who also refused the sum: the counts are split
    by `origin` rather than added, because a total over two populations is not a
    total.
    """
    rows = await repo.query(
        GET_PROBLEM_KINDS_CYPHER, pid=project_id, pids=_scopes(project_id, scopes),
    )
    kinds: list[dict[str, Any]] = []
    by_source: dict[str, int] = {}
    for row in rows:
        source = str(row.get("source") or "ai-council")
        total = int_or_none(row.get("total")) or 0
        kinds.append({
            "kind": row.get("kind"),
            "label": row.get("label"),
            "source": source,
            "category": row.get("category"),
            # Which line this row came from. Never folded into `source`: that
            # says WHO found it, this says WHERE it was found, and one name for
            # two subjects is the defect this column exists to prevent.
            "origin": str(row.get("origin") or "base"),
            # WHICH line, not merely base-or-branch. Two repositories of one
            # project routinely both call a branch `main`, so a branch with no
            # repository named binds to every repository carrying it — and
            # without this the two arrive as one population under one word,
            # which is the defect `origin` exists to prevent, one level down.
            # Raised by the peer session `ai-council-2d`. The scope is carried
            # verbatim rather than parsed back into a repository id: an overlay
            # key is not a path, and every reverse-parse of one eventually reads
            # one segment for another.
            #
            # So it DISTINGUISHES rows and does not IDENTIFY them for a person: a
            # reader sees two overlay keys and cannot tell which is their
            # repository. Whoever renders this will want to fix that, and the fix
            # that suggests itself is the reverse-parse refused above — resolve the
            # repository through the graph instead, never out of the key.
            "origin_scope": str(row.get("origin_scope") or ""),
            "total": total,
            "by_severity": {
                "critical": int_or_none(row.get("critical")) or 0,
                "high": int_or_none(row.get("high")) or 0,
                "medium": int_or_none(row.get("medium")) or 0,
                "low": int_or_none(row.get("low")) or 0,
            },
        })
        by_source[source] = by_source.get(source, 0) + total
    return {
        "kinds": kinds, "total": len(kinds), "by_source": by_source,
        **_branch_note(project_id, scopes),
    }


# --- Risk model (phase 5.3): "how dangerous is this to change?" --------------------
#
# risk = severity × blast-radius. Blast-radius is the number of CodePackages that
# TRANSITIVELY (DEPENDS_ON*1..3) depend on the package the problem lives in — i.e.
# how much breaks if you touch this code. A critical-but-isolated finding (a 1-line
# hardcoded-secret fix in a leaf service) is a quick fix, not a dangerous refactor;
# a complex function in a widely-depended-on core package is. Source-agnostic:
# applies identically to native :ArchSmell and external :Finding.
#
# Blast-radius is computed LIVE from DEPENDS_ON edges — the stored
# afferent_coupling property is not maintained (observed all-zero) so it is not
# trusted here. The enclosing package is resolved via the problem's file_path,
# since findings/smells attach to File/Function/Class (not always linked to a
# package by an edge), but every problem carries a file_path:
#   (CodePackage)-[:CONTAINS]->(:CodeModule)-[:MAPPED_TO]->(:File {path})
_SEVERITY_WEIGHT = {"critical": 4, "high": 3, "medium": 2, "low": 1}
_DEFAULT_SEVERITY_WEIGHT = 2

# A file's total refactor-danger = (blast + 1) × Σ(severity weight of its problems).
# Built from _SEVERITY_WEIGHT so the weighting has a single source of truth, shared
# with the per-problem _risk_score() below.
_w = _SEVERITY_WEIGHT
_RISK_EXPR = (
    f"(blast + 1) * (crit * {_w['critical']} + high * {_w['high']} "
    f"+ medium * {_w['medium']} + low * {_w['low']})"
)

# Resolve the enclosing package and its transitive dependents for a bound `n`. One pattern, as
# before, so the package and the file are found together or not at all; it is written from the
# file and names the file's index, so the start is held rather than chosen: headed
# `(pkg:CodePackage {project_id})`, it started from the file only because the planner chose to.
_BLAST_RESOLVE = (
    "OPTIONAL MATCH (f:File {project_id: $pid, path: n.file_path})"
    "<-[:MAPPED_TO]-(:CodeModule)<-[:CONTAINS]-(pkg:CodePackage) "
    "USING INDEX f:File(project_id, path) "
    "WHERE pkg.project_id = $pid "
    # A TEST file breaks no one when it changes: it keeps its package, not the package's
    # dependents. Java tests share the package name of the code they test, so on Keycloak
    # PicocliTest.java took its package's 812 dependents and ranked fifth among the riskiest
    # targets. The mark is the write path's (`is_test` = "true", a string).
    "OPTIONAL MATCH (dep:CodePackage)-[:DEPENDS_ON*1..3]->(pkg) "
    "WHERE coalesce(toString(f.is_test), 'false') <> 'true' "
)


def _risk_score(severity: str, blast_radius: int) -> int:
    """Refactor-danger score: severity weight × (blast-radius + 1)."""
    weight = _SEVERITY_WEIGHT.get(severity.lower(), _DEFAULT_SEVERITY_WEIGHT)
    return weight * (blast_radius + 1)


GET_PROBLEMS_BY_KIND_CYPHER = (
    project_scope_match("n", None, project="$pids", operator="IN") +
    # `n.rule` is the third arm for the same reason it is one in
    # GET_PROBLEM_KINDS_CYPHER, and it has to be added in BOTH places or the
    # kinds list offers a kind whose problems come back empty — a worse failure
    # than not listing it, because the reader concludes the kind is clean.
    "AND (n:ArchSmell OR n:Finding) AND coalesce(n.smell_type, n.rule_id, n.rule) = $kind "
    # Left out for the same reason as in the kinds list, and it has to be in BOTH:
    # a kind whose count excluded a marked finding and whose list showed it would
    # disagree with itself (ADR-162).
    "AND " + not_marked_not_an_issue("n") +
    "OPTIONAL MATCH (n)-[:DETECTED_IN]->(e) "
    + _BLAST_RESOLVE +
    "WITH n, collect(DISTINCT e.fqn)[..6] AS entities, pkg, count(DISTINCT dep) AS blast "
    # `pkg.fqn` is a TIE-BREAK, not decoration: the three `head(collect(...))`
    # below all read the first row of this order, and Neo4j gives no stable
    # order among equal sort keys. On a tie the package, its blast and its
    # entities would be picked arbitrarily and could differ between two
    # identical reads. Latent today — measured 2026-09-01: 24 557 problems
    # resolve to exactly one package and none to more, so there is nothing to
    # tie — but that is a property of the DATA, not of the schema, which permits
    # a file to map to two packages. Review groups units by this package, so an
    # arbitrary pick would send the model different neighbours on two runs of
    # one diff and move the group anchor inside the unit's fingerprint.
    "ORDER BY blast DESC, pkg.fqn "
    "WITH n, head(collect(entities)) AS entities, head(collect(pkg.fqn)) AS package, "
    "head(collect(blast)) AS blast, "
    "toLower(coalesce(n.severity, 'medium')) AS sev "
    "WITH n, {source: coalesce(n.source, n.source_kind, 'ai-council'), severity: sev, "
    "origin: CASE WHEN n.project_id = $pid THEN 'base' ELSE 'branch' END, "
    "origin_scope: n.project_id, "
    # `judgement` is where a model's finding keeps its text; without this arm the
    # row arrives with a kind, a severity and NOTHING TO READ, which renders as a
    # blank line in the feed rather than as an absence anybody notices.
    "message: coalesce(n.message, n.description, n.judgement), file_path: n.file_path, "
    # A per-FINDING name, never folded into the kind: the kind names the group.
    "title: coalesce(n.title, ''), "
    "line: coalesce(n.line, n.start_line), "
    "rule: coalesce(n.rule_id, n.smell_type, n.rule), entities: entities, "
    "package: package, blast_radius: blast} AS row, "
    "CASE sev WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
    "WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END AS rank "
    # The order is TOTAL: it ends in a key no two problems share. Two problems equal on every
    # earlier key would otherwise swap places between two reads, and a reader paging through
    # would lose one and see the other twice.
    # `toInteger`: an external finding stores its line as TEXT, which would sort 109 before 39.
    "ORDER BY rank, row.blast_radius DESC, row.file_path, toInteger(row.line), row.origin_scope, "
    "n.fqn, elementId(n) "
    # Counted over every problem of the kind and sliced in the SAME statement, so the count and
    # the page come from one snapshot and cannot disagree. The whole set was already materialised
    # for the sort by blast radius; collecting it costs nothing more.
    "WITH collect(row) AS rows "
    "RETURN size(rows) AS total, size([r IN rows WHERE r.origin = 'base']) AS base_total, "
    "rows[$start..$end] AS page"
)

#: The page a caller that names no size gets, and the most one read returns. A page is bounded so
#: one answer stays one answer: 300 rows of this query were 71 757 characters on 2026-11-17.
PROBLEMS_PAGE_DEFAULT = 100
PROBLEMS_PAGE_MAX = 500


@dataclass(frozen=True)
class KindPage:
    """Which kind, and which page of it: `offset` problems in, at most `limit` of them.

    A `limit` of 0 or less takes `PROBLEMS_PAGE_DEFAULT`; one past `PROBLEMS_PAGE_MAX` is held to it,
    and a negative `offset` reads from the start. The answer names the bounds it actually read.
    """

    kind: str
    offset: int = 0
    limit: int = 0

    def bounds(self) -> tuple[int, int]:
        """The offset and page size this page reads."""
        size = PROBLEMS_PAGE_DEFAULT if self.limit <= 0 else min(self.limit, PROBLEMS_PAGE_MAX)
        return max(0, self.offset), size


async def get_problems_by_kind(
    repo: Neo4jRepository, project_id: str, ask: KindPage,
    *, scopes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """One page of the problems of one kind (native or external), unified shape.

    `total` is every problem of the kind on the lines read, not the page's length; `by_origin` splits
    it between the base and the branch. Each problem carries its blast-radius (packages transitively
    depending on its enclosing package) and a risk_score, so the caller can prioritise within a kind.
    """
    offset, limit = ask.bounds()
    rows = await repo.query(
        GET_PROBLEMS_BY_KIND_CYPHER, pid=project_id, kind=ask.kind,
        pids=_scopes(project_id, scopes), start=offset, end=offset + limit,
    )
    # Aggregation over nothing still yields one row; a store that answers no row means the same zero.
    head = rows[0] if rows else {}
    total = int_or_none(head.get("total")) or 0
    base = int_or_none(head.get("base_total")) or 0
    return {
        "kind": ask.kind,
        "problems": [_problem_from_row(row) for row in head.get("page") or []],
        "total": total, "offset": offset, "limit": limit,
        "by_origin": {"base": base, "branch": total - base},
        **_branch_note(project_id, scopes),
    }


def _problem_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """One problem as the feed sends it, from one row of the page."""
    severity = str(row.get("severity") or "medium")
    blast = int_or_none(row.get("blast_radius")) or 0
    return {
        "source": str(row.get("source") or "ai-council"),
        "origin": str(row.get("origin") or "base"),
        # Which line, as the other two feeds already say: the query returned
        # it all along and this row dropped it, so two repositories' branches
        # of one name arrived as one population under one word.
        "origin_scope": str(row.get("origin_scope") or ""),
        "severity": severity,
        "message": row.get("message"),
        "title": str(row.get("title") or ""),
        "file_path": row.get("file_path"),
        "line": int_or_none(row.get("line")),
        "rule": row.get("rule"),
        "entities": [str(e) for e in parse_json_list(row.get("entities")) if e],
        "package": row.get("package"),
        "blast_radius": blast,
        "risk_score": _risk_score(severity, blast),
    }


GET_RISKIEST_PROBLEMS_CYPHER = (
    # Riskiest refactor TARGETS — one ranked list of files (hotspots), each scored
    # by (blast + 1) × Σ severity. Distinct targets (not per-problem rows) so a
    # single hotspot file does not crowd out the next one. Unified across native
    # :ArchSmell and external :Finding — source is metadata.
    # `file_path IS NOT NULL` is not a vocabulary gap and must NOT gain an arm:
    # this list ranks FILES, so a finding with no place has no hotspot to belong
    # to. A model's judgement about the change as a whole ("this MR does two
    # unrelated things") is legitimately absent here and legitimately present in
    # the two lists above — the exclusion is the answer, not a miss.
    project_scope_match("n", None, project="$pids", operator="IN") +
    "AND (n:ArchSmell OR n:Finding) AND n.file_path IS NOT NULL "
    # A marked finding adds nothing to a file's danger (ADR-162).
    "AND " + not_marked_not_an_issue("n")
    + _BLAST_RESOLVE +
    "WITH n, count(DISTINCT dep) AS blast, head(collect(DISTINCT pkg.fqn)) AS package, "
    "toLower(coalesce(n.severity, 'medium')) AS sev "
    "ORDER BY CASE sev WHEN 'critical' THEN 0 WHEN 'high' THEN 1 "
    "WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END "
    "WITH n.file_path AS file, blast, package, count(*) AS problem_count, "
    "sum(CASE sev WHEN 'critical' THEN 1 ELSE 0 END) AS crit, "
    "sum(CASE sev WHEN 'high' THEN 1 ELSE 0 END) AS high, "
    "sum(CASE sev WHEN 'medium' THEN 1 ELSE 0 END) AS medium, "
    "sum(CASE sev WHEN 'low' THEN 1 ELSE 0 END) AS low, "
    "collect({kind: coalesce(n.smell_type, n.rule_id, n.rule), "
    "origin: CASE WHEN n.project_id = $pid THEN 'base' ELSE 'branch' END, "
    "origin_scope: n.project_id, "
    "source: coalesce(n.source, n.source_kind, 'ai-council'), severity: sev, "
    "message: coalesce(n.message, n.description, n.judgement), "
    "title: n.title, "
    "line: coalesce(n.line, n.start_line), "
    "rule: coalesce(n.rule_id, n.smell_type, n.rule)})[..8] AS problems "
    f"RETURN file, package, blast, problem_count, crit, high, medium, low, problems, "
    f"{_RISK_EXPR} AS risk_score "
    "ORDER BY risk_score DESC, problem_count DESC, file "
    "LIMIT $limit"
)


async def get_riskiest_problems(
    repo: Neo4jRepository, project_id: str, limit: int = 15,
    *, scopes: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Riskiest refactor targets (hotspot files), unified across all sources.

    Answers "what is the most dangerous thing to refactor?". Each hotspot is a
    distinct file ranked by (blast-radius + 1) × Σ severity of its problems, with
    its top problems (native + external) nested inline.
    """
    capped = max(1, min(int(limit or 15), 100))
    rows = await repo.query(
        GET_RISKIEST_PROBLEMS_CYPHER, pid=project_id, limit=capped,
        pids=_scopes(project_id, scopes),
    )
    hotspots = []
    for row in rows:
        raw_problems = row.get("problems") or []
        problems = [{
            "kind": p.get("kind"),
            "origin": str(p.get("origin") or "base"),
            "origin_scope": str(p.get("origin_scope") or ""),
            "source": str(p.get("source") or "ai-council"),
            "severity": str(p.get("severity") or "medium"),
            "message": p.get("message"),
            "title": str(p.get("title") or ""),
            "line": int_or_none(p.get("line")),
            "rule": p.get("rule"),
        } for p in raw_problems if isinstance(p, dict)]
        hotspots.append({
            "file_path": row.get("file"),
            "package": row.get("package"),
            "blast_radius": int_or_none(row.get("blast")) or 0,
            "risk_score": int_or_none(row.get("risk_score")) or 0,
            "problem_count": int_or_none(row.get("problem_count")) or 0,
            "by_severity": {
                "critical": int_or_none(row.get("crit")) or 0,
                "high": int_or_none(row.get("high")) or 0,
                "medium": int_or_none(row.get("medium")) or 0,
                "low": int_or_none(row.get("low")) or 0,
            },
            "problems": problems,
        })
    return {
        "hotspots": hotspots, "total": len(hotspots), "limit": capped,
        **_branch_note(project_id, scopes),
    }


def _parse_evidence(val: object) -> dict[str, Any]:
    """Parse the evidence field — string, dict, or None.

    L9 builds evidence as a DICT (`{"judged": 2, "unjudged": 3}`,
    `{"unmeasured": ["modifiability"]}`) and `stringify_properties` serialises it
    to JSON on the way into Neo4j, so what comes back is a JSON string. Wrapping
    that string as `{"raw": …}` without parsing kept every structured key the
    producer emits out of reach of every reader: `evidence.unmeasured` is the
    text that explains WHY a score is absent, and it never arrived anywhere.

    A non-JSON string still falls back to `{"raw": …}` — older rows exist, and
    losing them would be a worse trade than showing them opaquely.
    """
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val:
        try:
            parsed = json.loads(val)
        except (TypeError, ValueError):
            return {"raw": val}
        return parsed if isinstance(parsed, dict) else {"raw": val}
    return {}


def _parse_quality_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert raw quality assessment rows to response dicts."""
    return [
        {
            "attribute": r.get("attribute", ""),
            "sub_attribute": r.get("sub_attribute"),
            # `float_or_none`, never `float_or_zero`: L9 writes `score` as an
            # ABSENCE on a sub-attribute it could not compute (`measurable=false`),
            # so Neo4j returns NULL here and zero-substitution would republish the
            # exact verdict the writers stopped inventing — a perfect 0.0 that
            # reads as "measured, and terrible".
            "score": float_or_none(r.get("score")),
            "evidence": _parse_evidence(r.get("evidence")),
        }
        for r in rows
    ]


def _parse_fitness_rows(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Convert raw fitness function rows to (functions_list, summary_counts).

    A `not_measured` check carries no `current_value` (L9 writes it as an absence), and it reads
    back as `None` — `str()` of it would print the word "None" where a number belongs. A check
    with no status at all is `not_measured` too: defaulting it to "pass" was a pass nobody earned.

    `offenders` are the entities a counting check counted, named by L9 itself. An absent property
    stays `None` — a score check, or a node an older analysis wrote — and is not read as `[]`,
    which is L9's recorded "none".
    """
    functions: list[dict[str, Any]] = []
    summary: dict[str, int] = {"pass": 0, "warning": 0, "fail": 0, "not_measured": 0}
    for row in rows:
        ff_status = str(row.get("ff_status") or "not_measured")
        current = row.get("current_value")
        offenders = row.get("offenders")
        functions.append({
            "name": row.get("name", ""),
            "quality_attribute": row.get("quality_attribute", ""),
            "threshold": str(row.get("threshold", "")),
            "current_value": None if current is None else str(current),
            "status": ff_status,
            "severity": row.get("severity", "medium"),
            "offenders": None if offenders is None else parse_json_list(offenders),
            "offender_kind": row.get("offender_kind"),
        })
        summary[ff_status] = summary.get(ff_status, 0) + 1
    return functions, summary


def _parse_convention_rows(
    rows: list[dict[str, Any]],
) -> dict[str, float | int | None] | None:
    """Each convention score — `None` where nothing was measured — beside the count behind it.

    `float_or_none`, never `float_or_zero`: a NULL here means no package carried a measured score
    (JavaScript cannot state a type), and a 0.0 would print "measured, and none" instead.
    """
    if not rows:
        return None
    vals = rows[0]
    parsed: dict[str, float | int | None] = {}
    for score, count in CONVENTION_SCORES:
        parsed[score] = float_or_none(vals.get(score))
        parsed[count] = int(vals.get(count) or 0)
    return parsed


async def get_quality_scores(
    repo: Neo4jRepository, project_id: str,
) -> dict[str, Any]:
    """Get ISO 25010 quality scores + fitness functions + conventions."""
    q_rows = await repo.query(QUALITY_SCORES_CYPHER, pid=project_id)
    ff_rows = await repo.query(FITNESS_CYPHER, pid=project_id)
    conv_rows = await repo.query(CONVENTIONS_CYPHER, pid=project_id)

    fitness_functions, fitness_summary = _parse_fitness_rows(ff_rows)

    return {
        "quality_scores": _parse_quality_rows(q_rows),
        "fitness_functions": fitness_functions,
        "fitness_summary": fitness_summary,
        "conventions": _parse_convention_rows(conv_rows),
    }


async def get_fitness_functions(
    repo: Neo4jRepository, project_id: str,
) -> list[dict[str, Any]]:
    """Get fitness function evaluations — the same rows, read by the same rule, as the dashboard.

    This built its own copy of each row and kept both defects `_parse_fitness_rows` no longer has:
    `str()` of an absent value printed "None", and a missing status read as "pass".
    """
    functions, _ = _parse_fitness_rows(await repo.query(FITNESS_CYPHER, pid=project_id))
    return functions
