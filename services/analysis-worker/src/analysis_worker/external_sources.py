"""Per-project external-source selection (source-first, ADR-040 §6.2).

The layered selection model:

* **global** — ``settings.analysis_sources`` registers which external engines are
  *available* in this deployment (URL + token + ``enabled``).
* **per-project** — a project's ADR-035 ``settings`` JSONB carries an
  ``analysis_sources`` section that *enables* a subset of the available engines
  and optionally overrides their projectKey. External sources are **opt-in**: a
  source the project has not explicitly enabled is never run (native is always
  on and is not represented here).
* **per-run** — the UI picks a subset of the enabled set (a later phase).

Whether and how a selected source scans the code is its row's (``ExternalSource.plan_scan``);
selection only carries the plan to the orchestrator.

Both helpers are pure (no gRPC / pydantic-settings I/O) so the gating logic is
unit-testable; the activity wires state-service + ``settings.analysis_sources``
into them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass

# Connection model + connection parser are shared (ADR-040 §6.7) so scan-service
# uses the same implementation; re-exported for existing import sites.
from ai_council_plugins.providers import (
    SourceConfig,
    parse_source_connection,
    system_config_key,
)

from analysis_worker.external_source_table import ScanPlan

__all__ = [
    "ANALYSIS_SOURCES_SETTINGS_KEY",
    "ProjectSourceSetting",
    "SourceConfig",
    "coerce_project_key",
    "parse_project_source_settings",
    "SelectionScanPlanner",
    "parse_source_connection",
    "select_external_sources",
    "system_config_key",
]

# SonarQube (and most analyzers) accept project keys of [A-Za-z0-9:._-] with at
# least one non-digit. AI Council project names routinely contain '/' (forge
# ``owner/repo``) and other characters the scanner rejects ("not a valid project
# key") and the read API then 404s on. Coerce a DERIVED key into a valid one.
_INVALID_KEY_CHARS = re.compile(r"[^A-Za-z0-9:._-]+")


def coerce_project_key(raw: str) -> str:
    """Coerce an arbitrary identifier into a valid external-analyzer project key.

    ``/`` (the forge ``owner/repo`` separator) maps to ``__`` so the result has a
    direct, reversible correspondence to the project name — a single ``_`` in the
    name stays ``_``, only a slash becomes ``__`` (e.g. ``odoo/northwind`` <->
    ``odoo__northwind``). Any OTHER illegal character collapses to a single ``_``.
    Guarantees at least one non-digit (SonarQube rejects all-digit keys).
    Deterministic, so the scan (push) and pull (read) sides — both fed this same
    value by :func:`select_external_sources` — always agree on the key.
    """
    key = (raw or "").replace("/", "__")
    key = _INVALID_KEY_CHARS.sub("_", key).strip("_") or "project"
    if key.isdigit():
        key = f"p_{key}"
    return key[:400]

#: Top-level key of the per-project source section inside ``Project.settings``
#: (ADR-035 feature-namespaced settings). Written via ``UpdateProjectSettings``.
ANALYSIS_SOURCES_SETTINGS_KEY = "analysis_sources"


@dataclass(frozen=True)
class ProjectSourceSetting:
    """A project's per-source toggle + optional projectKey / build / exclusion overrides."""

    enabled: bool = False
    project_key: str = ""
    #: Per-project build command for a source that builds the code before scanning it
    #: (ADR-040 §6.7); empty → the source's own default. Passed to the source's scan plan.
    build_command: str = ""
    #: Per-project scan exclusions — comma/newline-separated globs the scan must
    #: ignore (reference fixtures, vendored trees, generated code). Passed to the
    #: source's scan plan and to its scan.
    scan_exclusions: str = ""


def parse_project_source_settings(
    settings_json: str,
) -> dict[str, ProjectSourceSetting]:
    """Parse the ``analysis_sources`` section of a project's settings JSON.

    Shape::

        {"analysis_sources": {"<source_id>": {"enabled": bool, "project_key": str}}}

    Tolerant of malformed input: project settings are user-editable, so a typo or
    a non-object section must yield ``{}`` / skip the bad entry rather than crash
    the analysis pipeline.
    """
    if not settings_json:
        return {}
    try:
        data = json.loads(settings_json)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    section = data.get(ANALYSIS_SOURCES_SETTINGS_KEY)
    if not isinstance(section, dict):
        return {}
    result: dict[str, ProjectSourceSetting] = {}
    for source_id, raw in section.items():
        if not isinstance(raw, dict):
            continue
        result[str(source_id)] = ProjectSourceSetting(
            enabled=bool(raw.get("enabled", False)),
            project_key=str(raw.get("project_key") or ""),
            build_command=str(raw.get("build_command") or ""),
            scan_exclusions=str(raw.get("scan_exclusions") or ""),
        )
    return result


#: Plans the scan of one selected source, or answers ``None`` when it is pulled only.
SelectionScanPlanner = Callable[[SourceConfig, ProjectSourceSetting], ScanPlan | None]


def _pull_only(source: SourceConfig, toggle: ProjectSourceSetting) -> ScanPlan | None:
    del source, toggle
    return None


def select_external_sources(
    *,
    global_sources: list[SourceConfig],
    per_project: dict[str, ProjectSourceSetting],
    project_name: str,
    project_id: str,
    plan_scan: SelectionScanPlanner = _pull_only,
) -> list[dict[str, str]]:
    """Resolve the external sources to run for a project (global ∩ per-project).

    A source is selected only when it is BOTH globally connectable (``enabled`` +
    ``url`` + ``token``) AND explicitly enabled in the project's settings. The
    projectKey resolves to the explicit override (trusted as-is) else a
    coerced-valid key derived from the project name / id. Returns a list of
    ``{"source_id", "project_key", "scan", "language", "build_command",
    "scan_exclusions"}`` dicts (JSON-serializable across the Temporal activity
    boundary), plus ``"scan_route"`` when the source scans.

    ``scan`` is ``"true"`` only when ``plan_scan`` answers a plan for the source:
    the orchestrator then runs the scan on the plan's route (``scan_route``, a JSON
    object) before the pull. How a source scans — where its worker is, what it
    builds — is the source's own (its row's ``plan_scan``); this function only
    carries the answer. ``"false"`` keeps the source pull-only.
    """
    selections: list[dict[str, str]] = []
    for source in global_sources:
        if not (source.enabled and source.url and source.token):
            continue  # not globally connectable
        toggle = per_project.get(source.source_id)
        if toggle is None or not toggle.enabled:
            continue  # opt-in: per-project must explicitly enable
        # Explicit override is trusted verbatim (the operator knows the exact
        # analyzer key); a derived key is coerced to be analyzer-valid (forge
        # names like ``owner/repo`` are illegal SonarQube keys).
        key = toggle.project_key or coerce_project_key(project_name or project_id)
        plan = plan_scan(source, toggle)
        selection = {
            "source_id": source.source_id,
            "project_key": key,
            "scan": "true" if plan is not None else "false",
            "language": plan.language if plan is not None else "",
            "build_command": toggle.build_command,
            "scan_exclusions": toggle.scan_exclusions,
        }
        if plan is not None:
            selection["scan_route"] = json.dumps(dict(plan.route), sort_keys=True)
        selections.append(selection)
    return selections
