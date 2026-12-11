"""An external analysis source written by the tests, for the open mechanism of the source table (ADR-230).

The open build runs no external source (`external_source_table.OPEN_SOURCES`); a build's extension
adds them. The table, the pull activity, the connection routes and the health probe are tested on
this stand-in, which records what each road asked it. SonarQube, the paid build's source, is tested
with its own row in the paid build.
"""

from __future__ import annotations

from pathlib import Path

import httpx
from ai_council_plugins.providers import Finding, Remedy, RemedyResult, ServerStatus
from ai_council_plugins.providers.base import AnalysisProvider
from ai_council_plugins.providers.connection import SourceConfig
from ai_council_plugins.providers.types import FindingCategory, ProviderResult, Severity, SourceKind
from analysis_worker.external_source_table import ExternalSource

STAND_IN = "paidscan"
STAND_IN_URL = "http://paidscan:7000"


class StandInProvider(AnalysisProvider):
    source_id = STAND_IN
    name = "Paid Scan"
    kind = SourceKind.EXTERNAL

    def __init__(self, **_: object) -> None:
        pass

    def is_enabled(self) -> bool:
        return True

    async def run(self, project_id: str, project_path: Path) -> ProviderResult:
        raise NotImplementedError


class StandInSource:
    """What the stand-in source was asked, by road."""

    def __init__(self) -> None:
        self.pulled: list[tuple[str, str]] = []
        self.probed: list[tuple[str, str | None]] = []
        self.repaired: list[str] = []

    async def pull(self, source: SourceConfig, project_key: str) -> tuple[list[Finding], list, tuple[str, ...]]:
        self.pulled.append((source.source_id, project_key))
        finding = Finding(
            source=STAND_IN, rule_id="paid:1", severity=Severity.HIGH,
            category=FindingCategory.BUG, message="m", file_path="a.py")
        return [finding], [], ("python",)

    async def probe(self, url: str, *, http: httpx.AsyncClient, token: str | None = None) -> ServerStatus:
        del http
        self.probed.append((url, token))
        if self.repaired:
            return ServerStatus(status="UP", operational=True)
        return ServerStatus(status="PARKED", operational=False, message="parked",
                            remedy=Remedy(id="unpark", label="Unpark", description="d", irreversible=False))

    async def unpark(self, url: str, *, http: httpx.AsyncClient) -> RemedyResult:
        del http
        self.repaired.append(url)
        return RemedyResult(remedy_id="unpark", applied=True, detail="unparked")

    def source(self) -> ExternalSource:
        return ExternalSource(
            source_id=STAND_IN, provider=StandInProvider, pull=self.pull, probe=self.probe,
            remedies={"unpark": self.unpark}, bundled_url=STAND_IN_URL)
