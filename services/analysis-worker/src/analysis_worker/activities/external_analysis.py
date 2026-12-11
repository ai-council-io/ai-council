"""Activities: resolve + pull a project's external analysis (pull-first, ADR-040).

Source-first and vendor-neutral at the orchestrator boundary:

* :func:`get_enabled_external_sources` resolves which external sources to run for
  a project — the intersection of the deployment's globally-connectable sources
  (``settings.analysis_sources``) and the project's per-project opt-in
  (ADR-035 ``settings.analysis_sources`` section). The projectKey resolves
  override → project name → project id.
* :func:`run_external_analysis` pulls one already-computed external analysis over
  REST, normalizes it to vendor-neutral Finding/Measure, and stores it
  source-scoped (idempotent). No scanner is invoked — scanning is an optional
  separate service. When the source is not configured/enabled it returns
  ``skipped`` and makes no external call (optionality invariant).

Which sources exist, and how each is pulled, is the build's
:class:`~analysis_worker.external_source_table.SourceTable`, handed in by the caller:
adding an analyzer is one row there, with no change to the orchestrator or the
storage path. :class:`ExternalAnalysisActivities` holds the table for the worker.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

from ai_council_plugins.providers import Finding, Measure
from ai_council_plugins.providers.connection_store import usable_configs
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    Project,
    StateServiceStub,
)
from ai_council_shared.analysis_contract import (
    ExternalAnalysisInput,
    ExternalSourceSelectionInput,
)
from ai_council_shared.file_discovery import SmellIgnoreSet
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from analysis_worker.config import SourceConfig, settings
from analysis_worker.connection_store import read_source_connections
from analysis_worker.contract import require_contract
from analysis_worker.external_findings import store_external_findings
from analysis_worker.external_source_table import ScanPlan, ScanRequest, SourceTable
from analysis_worker.external_sources import (
    ProjectSourceSetting,
    SelectionScanPlanner,
    coerce_project_key,
    parse_project_source_settings,
    select_external_sources,
)
from analysis_worker.project_settings import fetch_smell_exclusions

logger = logging.getLogger(__name__)

#: Whatever the project's path exclusions can be applied to: both vendor-neutral
#: records carry an optional ``file_path``, and both are excluded by the same
#: rule (see :func:`apply_path_exclusions`).
_PathScoped = TypeVar("_PathScoped", Finding, Measure)


async def _fetch_runtime_sources(sources: SourceTable) -> list[SourceConfig]:
    """UI-configured external-source connections from state-service ``system_config``.

    One ``analysis_source.{source_id}`` key per source of the build's table, holding
    the Fernet-encrypted connection JSON (ADR-040 phase 4). Generic over providers.

    Raises :class:`ConnectionStoreUnavailableError` when a row could not be READ.
    It used to ``continue`` past any error, so a restarting state-service or an
    undecryptable row read exactly like "not configured": the pipeline skipped the
    source and reported a clean run. A malformed row is still skipped (with a
    warning) — it exists, but there is no usable connection in it.
    """
    return usable_configs(await read_source_connections(sources.source_ids()))


async def resolve_analysis_sources(sources: SourceTable) -> list[SourceConfig]:
    """Effective external-source connections: UI/``system_config`` first, env fallback.

    The runtime (UI-managed) connection is the source of truth; the
    ``AI_COUNCIL_ANALYSIS_SOURCES`` env var remains an ops fallback for
    headless/CI deployments.
    """
    runtime = await _fetch_runtime_sources(sources)
    return runtime if runtime else list(settings.analysis_sources)


async def _find_source(source_id: str, sources: SourceTable) -> SourceConfig | None:
    return next(
        (s for s in await resolve_analysis_sources(sources) if s.source_id == source_id),
        None,
    )


async def _fetch_project(project_id: str) -> Project | None:
    """Read a project from state-service (name + settings); None on failure."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.get_project(GetProjectRequest(id=project_id))
        return resp.project if resp.project else None
    except Exception:
        logger.warning("Failed to read project %s from state-service", project_id)
        return None
    finally:
        await close_channel_safely(channel)


def scan_unit_roots(project_path: str, repo_dirs: list[str] | None) -> list[Path]:
    """The trees a scan actually reads — the same bases the exclusions resolve against.

    A single-repo project scans its checkout root. An ADR-046 multi-repo project
    scans each repo SEPARATELY (one scan unit per repo, rooted at
    ``<project_root>/<repo>``), so an exclusion like ``tests/reference/**`` is
    relative to the REPO, not to the project root that merely contains it.
    Matching it against the project root would prepend the repo name to every path
    and quietly match nothing.
    """
    root = Path(project_path)
    return [root / d for d in repo_dirs] if repo_dirs else [root]


def apply_path_exclusions(
    items: list[_PathScoped],
    patterns: tuple[str, ...],
    scan_unit: str,
) -> list[_PathScoped]:
    """Drop the findings/measures the project excludes by path (ADR-035).

    The pull side of the same setting L8 applies to native smells. A pull-only
    connection (an instance somebody else scans) has no ``scan_exclusions`` to
    lean on, so this is the only place the operator's choice can be honoured
    for it.

    Applies to MEASURES as well as findings, and for the same reason: an
    excluded path is excluded from the product, not merely from its issue list
    — per-file metrics for vendored code the operator disowned would still
    surface it in the quality views, and it is the bulk of the work. On
    2026-07-24 a project excluding two vendor trees still pulled and wrote
    per-file measures for ~13.5k files, which is what actually blew the pull's
    time budget; 96% of its findings were suppressed after the same pull.
    PROJECT-level measures have no ``file_path`` and are never dropped: they
    come from the source's root component (phase 2.2.b.1), so excluding them would
    leave the project with no aggregate metrics at all.

    ``file_path`` values here are already ``<repo>/<rel>`` (the caller applied
    the unit prefix), while the operator wrote the pattern repo-relative —
    hence the scan unit as an extra matching base. An item with no file at all
    is never excluded: there is no path to judge it by.
    """
    ignore = SmellIgnoreSet.from_patterns(
        patterns, bases=[scan_unit] if scan_unit else [])
    if ignore is None:
        return items
    return [
        item for item in items
        if not (item.file_path and ignore.match_file(item.file_path))
    ]


async def get_enabled_external_sources(
    job: ExternalSourceSelectionInput, sources: SourceTable,
) -> list[dict[str, str]]:
    """Resolve which external sources to run for a project (source-first §6.2).

    Returns ``[{"source_id", "project_key", "scan", ...}]`` for sources that are BOTH
    globally connectable and per-project enabled. Empty list when no external source
    is selected (optionality: the orchestrator then does nothing extra).

    A source whose connection asks to scan the code itself (``scan_self``) is planned
    by its own row (``ExternalSource.plan_scan``), told the project's languages and the
    scan-unit trees that exist here — ``job.project_path`` (the cloned tree) and, for an
    ADR-046 multi-repo project, ``job.repo_dirs`` (see :func:`scan_unit_roots`). A
    tree that is not readable is not passed: a row may only read "nothing there" from a
    tree it was given.
    """
    project = await _fetch_project(job.project_id)
    languages = tuple(project.languages) if project else ()
    roots = tuple(
        root for root in scan_unit_roots(job.project_path, job.repo_dirs) if root.is_dir()
    ) if job.project_path else ()
    return select_external_sources(
        global_sources=await resolve_analysis_sources(sources),
        per_project=parse_project_source_settings(project.settings_json if project else ""),
        project_name=project.name if project else "",
        project_id=job.project_id,
        plan_scan=_scan_planner(sources, languages, roots),
    )


def _scan_planner(
    sources: SourceTable, languages: tuple[str, ...], roots: tuple[Path, ...],
) -> SelectionScanPlanner:
    """The plan of each selected source that scans, asked of its own row."""

    def plan(source: SourceConfig, toggle: ProjectSourceSetting) -> ScanPlan | None:
        if not source.scan_self:
            return None
        row = sources.get(source.source_id)
        if row is None or row.plan_scan is None:
            logger.warning(
                "External source %s is connected as one AI Council scans itself, but this "
                "build cannot scan for it; its findings are pulled only", source.source_id)
            return None
        return row.plan_scan(ScanRequest(
            languages=languages, roots=roots,
            build_command=toggle.build_command, scan_exclusions=toggle.scan_exclusions))

    return plan


async def run_external_analysis(job: ExternalAnalysisInput, sources: SourceTable) -> dict[str, object]:
    """Pull + normalize + store a project's analysis from one external source.

    ``job.path_prefix`` (ADR-046, M3.3): repository-name prefix applied to every
    finding/measure ``file_path`` so external paths (repo-relative on the
    scanner side) match the multi-repo graph paths
    (``<repo>/<relative_path>``). Empty for legacy single-root projects. It
    doubles as the scan-unit id for the store's unit-scoped replace.
    ``job.known_units`` names every unit of the current run so the store can prune
    units that no longer exist (a removed repo, the legacy unit-less scheme);
    defaults to just this unit, which for a legacy call reproduces the
    original full-source replace.

    Findings AND per-file measures under the project's excluded paths are
    dropped before the store (see :func:`apply_path_exclusions`); the source's
    project-level measures always survive.
    """
    project_id, source_id, path_prefix = job.project_id, job.source_id, job.path_prefix
    source = await _find_source(source_id, sources)
    if source is None or not (source.enabled and source.url and source.token):
        logger.info("external source %s not configured/enabled; skipping", source_id)
        return {"source_id": source_id, "skipped": True, "findings": 0, "measures": 0}

    row = sources.get(source_id)
    if row is None:
        raise ValueError(
            f"external source {source_id!r} is configured but is not part of this build of AI Council")

    key = job.project_key or await _resolve_project_key(project_id)
    provider = row.provider(
        url=source.url, token=source.token, edition=source.edition, enabled=source.enabled)
    findings, measures, covered_languages = await row.pull(source, key)
    findings, measures = await _kept_in_scope(
        project_id, source_id, _prefixed(findings, path_prefix), _prefixed(measures, path_prefix), path_prefix)

    source_info = replace(provider.source_info(), covered_languages=covered_languages)
    nodes, edges = await store_external_findings(
        project_id, source_info, findings, measures,
        scan_unit=path_prefix,
        known_units=job.known_units if job.known_units is not None else [path_prefix])
    logger.info(
        "external pull for %s (source=%s, key=%s): %d findings, %d measures "
        "-> %d nodes, %d edges",
        project_id, source_id, key, len(findings), len(measures), nodes, edges,
    )
    return {
        "source_id": source_id,
        "skipped": False,
        "project_id": project_id,
        "project_key": key,
        "findings": len(findings),
        "measures": len(measures),
        "nodes": nodes,
        "edges": edges,
    }


def _prefixed(items: list[_PathScoped], path_prefix: str) -> list[_PathScoped]:
    """``items`` with their file paths under the repository's directory (ADR-046)."""
    if not path_prefix:
        return items
    return [replace(i, file_path=f"{path_prefix}/{i.file_path}") if i.file_path else i for i in items]


async def _kept_in_scope(
    project_id: str, source_id: str, findings: list[Finding], measures: list[Measure], path_prefix: str,
) -> tuple[list[Finding], list[Measure]]:
    """The findings and measures left after the project's path exclusions, saying what was dropped."""
    exclusions = await fetch_smell_exclusions(project_id)
    kept_findings = apply_path_exclusions(findings, exclusions, path_prefix)
    kept_measures = apply_path_exclusions(measures, exclusions, path_prefix)
    if len(kept_findings) < len(findings) or len(kept_measures) < len(measures):
        logger.info(
            "external pull for %s (source=%s): %d of %d finding(s) and %d of "
            "%d measure(s) suppressed by the project's path exclusions",
            project_id, source_id,
            len(findings) - len(kept_findings), len(findings),
            len(measures) - len(kept_measures), len(measures),
        )
    return kept_findings, kept_measures


async def _resolve_project_key(project_id: str) -> str:
    """Fallback projectKey when none is passed: project name, else the id.

    Coerced to be analyzer-valid (the project name can contain '/' etc., illegal
    in a SonarQube key). In the normal flow ``project_key`` arrives already
    coerced from ``select_external_sources``; this only covers a direct call.
    """
    project = await _fetch_project(project_id)
    return coerce_project_key((project.name if project else "") or project_id)


# ---------------------------------------------------------------------------
# Wire adapters. The orchestrator schedules these BY NAME across a task-queue
# boundary, so their arguments travel as one versioned object
# (``ai_council_shared.analysis_contract``) rather than a positional list whose
# length is a wire format nobody declared — audit AF-205. The object also holds
# the build's source table, which ``main`` builds once.
# ---------------------------------------------------------------------------


class ExternalAnalysisActivities:
    """The external-analysis activities of one worker, bound to the build's source table."""

    def __init__(self, sources: SourceTable) -> None:
        self._sources = sources

    @activity.defn(name="get_enabled_external_sources")
    async def get_enabled_external_sources(self, job: ExternalSourceSelectionInput) -> list[dict[str, str]]:
        require_contract(job.contract_version, activity="get_enabled_external_sources")
        return await get_enabled_external_sources(job, self._sources)

    @activity.defn(name="run_external_analysis")
    async def run_external_analysis(self, job: ExternalAnalysisInput) -> dict[str, object]:
        require_contract(job.contract_version, activity="run_external_analysis")
        return await run_external_analysis(job, self._sources)
