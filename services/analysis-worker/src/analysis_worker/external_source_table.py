"""The external analysis sources one build of analysis-worker runs (ADR-040, ADR-230).

For each source, everything analysis-worker needs to reach it: how to describe it
(``provider``), how to pull its analysis, how to ask whether it works, which repairs it
offers, the address this stack ships it on, and — for a source that analyses a copy of the
code itself — how that scan is planned (``plan_scan``). ``main.main`` builds ONE table — the open
sources plus the ones the build's extension adds (:func:`table_with`) — and hands that same
object to the pull activities, the connection routes and the health probe; none of them
names a source.

What it does not do: an extension cannot replace an open source or name one twice —
:func:`table_with` refuses, and the service does not start. The shared provider factory of
``ai_council_plugins`` is not this table: scan-service still reads that one.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from ai_council_plugins.providers import Finding, Measure, RemedyResult, ServerStatus
from ai_council_plugins.providers.base import AnalysisProvider
from ai_council_plugins.providers.connection import SourceConfig
from ai_council_shared.extensions import ExtensionContractError

#: (findings, measures, covered languages). Each finding and measure names the analysis it
#: came from (`Finding.analysed`, `Measure.analysed`).
PullResult = tuple[list[Finding], list[Measure], tuple[str, ...]]
Puller = Callable[[SourceConfig, str], Awaitable[PullResult]]
Probe = Callable[..., Awaitable[ServerStatus]]
RemedyRunner = Callable[..., Awaitable[RemedyResult]]


@dataclass(frozen=True, slots=True)
class ScanRequest:
    """What a source is told when it plans its own scan of one project.

    ``roots`` are the project's scan-unit trees that exist on this worker; empty means the tree
    was not available, so nothing about its contents is known. ``build_command`` and
    ``scan_exclusions`` are the project's settings for this source.
    """

    languages: tuple[str, ...]
    roots: tuple[Path, ...] = ()
    build_command: str = ""
    scan_exclusions: str = ""


@dataclass(frozen=True, slots=True)
class ScanPlan:
    """A source's plan for scanning one project, carried by its selection to the orchestrator.

    ``route`` is the JSON object the orchestrator reads as its scan route
    (``orchestrator_service.workflows.source_scan``): where the scan goes and what to say about its
    worker. ``language`` is passed through to the scan worker untouched.
    """

    route: Mapping[str, object]
    language: str = ""


ScanPlanner = Callable[[ScanRequest], ScanPlan]


@dataclass(frozen=True, slots=True)
class ExternalSource:
    """One external analyzer, as analysis-worker reaches it.

    ``provider`` is called with the connection's ``url``, ``token``, ``edition`` and
    ``enabled`` and answers ``source_info()``. ``probe`` is the scanner's own pre-flight:
    the same call answers the connection test, the pull's pre-flight and the health loop.
    ``remedies`` maps a remedy id the probe may offer to the coroutine that runs it.
    ``bundled_url`` is where this stack ships the source; empty when it does not.
    ``plan_scan`` plans the scan of a source that analyses a copy of the code itself; ``None``
    means this build cannot scan for it, so a connection asking for a scan is pulled only.
    ``unpolled_queues`` maps each Temporal queue the source's work is dispatched to (named as the
    code names it, dashed) to the sentence telling an operator what to do when nobody polls it —
    read by the ``JobNotPickedUp`` alert through ``ai_council_job_pickup_remedy``.
    """

    source_id: str
    provider: Callable[..., AnalysisProvider]
    pull: Puller
    probe: Probe
    remedies: Mapping[str, RemedyRunner] = field(default_factory=dict)
    bundled_url: str = ""
    plan_scan: ScanPlanner | None = None
    unpolled_queues: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SourceTable:
    """The sources of one build, by id, in the order they were joined."""

    by_id: Mapping[str, ExternalSource]

    def source_ids(self) -> tuple[str, ...]:
        """Every source this build runs — the stored connections it reads."""
        return tuple(self.by_id)

    def get(self, source_id: str) -> ExternalSource | None:
        return self.by_id.get(source_id)

    def bundled(self) -> dict[str, str]:
        """source_id -> address, for every source this stack ships."""
        return {s.source_id: s.bundled_url for s in self.by_id.values() if s.bundled_url}

    def probes(self) -> dict[str, Probe]:
        return {s.source_id: s.probe for s in self.by_id.values()}

    def unpolled_queues(self) -> dict[str, str]:
        """queue -> what to do when nobody polls it, for every queue a source of this build names."""
        return {queue: text for s in self.by_id.values() for queue, text in s.unpolled_queues.items()}


#: The external sources of the open build: none. The table, its routes and its probe stay open as
#: the place a build's extension plugs a source in (ADR-230; SonarQube is the paid build's).
OPEN_SOURCES: tuple[ExternalSource, ...] = ()


def table_with(open_sources: Iterable[ExternalSource], added: Iterable[ExternalSource]) -> SourceTable:
    """The open sources followed by an extension's; a source or a queue named twice is refused."""
    by_id: dict[str, ExternalSource] = {s.source_id: s for s in open_sources}
    for source in added:
        if source.source_id in by_id:
            raise ExtensionContractError(
                f"the analysis-worker extension adds the external source {source.source_id!r}, "
                "which this build already runs; an extension may only add sources")
        _refuse_a_queue_named_twice(by_id.values(), source)
        by_id[source.source_id] = source
    return SourceTable(by_id=MappingProxyType(by_id))


def _refuse_a_queue_named_twice(joined: Iterable[ExternalSource], source: ExternalSource) -> None:
    """Two sentences for one queue would leave the alert to print whichever it read first."""
    for other in joined:
        for queue in set(other.unpolled_queues) & set(source.unpolled_queues):
            raise ExtensionContractError(
                f"the external sources {other.source_id!r} and {source.source_id!r} both say what "
                f"to do about the queue {queue!r}; one queue has one owner")
