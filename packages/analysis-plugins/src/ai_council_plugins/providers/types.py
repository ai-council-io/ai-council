"""Source-first analysis data types (ADR-040).

Vendor-neutral contracts shared by every analysis provider — native or external.
A finding/measure carries its ``source`` so the graph can hold results from
multiple analyzers side by side. These mirror the ``:AnalysisSource`` /
``:Finding`` / ``:Measure`` nodes in ``knowledge/note/1149a495468347efa78da9a106d06e8a`` (Requirements &
Quality Layer). The source is *data*, never baked into a per-vendor type.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TypeVar

# `as Severity` is the explicit re-export form (PEP 484): a plain
# `Severity = Severity` further down is an ASSIGNMENT, and pyright then refuses
# the name in a type expression (`reportInvalidTypeForm`) — which is exactly how
# this shipped red for eleven minutes.
from ai_council_shared.severity import Severity as Severity

#: A record that names the analysis it came from: a `Finding` or a `Measure`.
_Record = TypeVar("_Record", "Finding", "Measure")


class SourceKind(StrEnum):
    """Whether a source is AI Council's own engine or a third-party analyzer."""

    NATIVE = "native"
    EXTERNAL = "external"


# The scale itself lives in `ai_council_shared.severity` and is re-exported at the
# import above, so every existing importer keeps its import: review findings share
# a feed with analyzer findings, and two vocabularies for one idea drift invisibly
# because each looks right on its own.


class FindingCategory(StrEnum):
    """Normalized finding category."""

    BUG = "bug"
    VULNERABILITY = "vulnerability"
    CODE_SMELL = "code_smell"
    SECURITY_HOTSPOT = "security_hotspot"


@dataclass(frozen=True)
class SourceInfo:
    """Identity + metadata of an analysis source (maps to ``:AnalysisSource``)."""

    source_id: str
    name: str
    kind: SourceKind
    version: str | None = None
    edition: str | None = None
    url: str | None = None
    #: AI Council language names this source actually covers, detected at run
    #: time (ADR-040 §6.1) — empty means "not detected / covers everything it
    #: parsed" (native). The UI uses it to honestly flag uncovered project
    #: languages instead of showing an empty result.
    covered_languages: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnalysedRevision:
    """Which code a source's findings and measures describe — in the source's own words.

    Read from the source's record of its LAST analysis, not from the commit Council asked it to
    scan: when a scan fails and the pull reads the analysis before it, the older revision is the
    true one. ``None`` is "the source does not say" (a scan with no SCM data, a record that could
    not be read) and is never written as an empty string, which a comparison would read as a
    revision that differs from every commit.
    """

    #: Commit the analysis was taken at.
    revision: str | None = None
    #: When the source ran that analysis, as the source reports it (ISO-8601).
    analyzed_at: str | None = None

    def stamp(self, records: Sequence[_Record]) -> list[_Record]:
        """The records, each naming this analysis as the one it came from."""
        return [replace(record, analysed=self) for record in records]


@dataclass(frozen=True)
class Finding:
    """A normalized finding from any source (maps to ``:Finding``).

    ``severity``/``category`` are normalized onto AI Council's scale; the
    provider's original values are preserved in ``raw_severity``/``raw_type`` so
    nothing is lost. ``component_key`` is the source-native locator (e.g. a
    SonarQube component key) used to resolve the code node by FQN.

    ``source_key`` is the SOURCE's own stable identifier for this finding
    (SonarQube's ``issue.key``), and it is what the graph FQN is built from. A
    source that tracks its issues across scans already solved the hard half of
    identity — matching a finding to the same finding after the code moved —
    and carrying its answer is strictly better than re-deriving one. Providers
    that have no such id leave it ``None``; ``external_findings`` then falls
    back to a digest of what the finding IS. Never a batch position: that was
    the defect this field exists to remove.
    """

    source: str
    rule_id: str
    severity: Severity
    category: FindingCategory
    message: str
    rule_name: str | None = None
    file_path: str | None = None
    line: int | None = None
    component_key: str | None = None
    hash: str | None = None
    effort: str | None = None
    raw_severity: str | None = None
    raw_type: str | None = None
    source_key: str | None = None
    #: The analysis this finding came from; unknown until the source's record is read.
    analysed: AnalysedRevision = field(default_factory=AnalysedRevision)


@dataclass(frozen=True)
class Measure:
    """A metric from any source (maps to ``:Measure``)."""

    source: str
    metric_key: str
    value: str
    unit: str | None = None
    component_key: str | None = None
    file_path: str | None = None
    #: The analysis this value came from; unknown until the source's record is read.
    analysed: AnalysedRevision = field(default_factory=AnalysedRevision)


@dataclass(frozen=True)
class ProviderResult:
    """Everything one provider produced for one project run."""

    source: SourceInfo
    findings: tuple[Finding, ...] = ()
    measures: tuple[Measure, ...] = ()
