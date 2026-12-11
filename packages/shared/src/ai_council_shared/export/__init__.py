"""Canonical v1.0 export-bundle builder.

This subpackage centralises the serialisation logic that produces the
byte-level canonical JSON described in ``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a``. The same
output is consumed by two independent pipelines:

* Near-realtime APOC-on-mutation backup (workflow ``apoc_export_on_mutation``,
  P0.3 / ADR-023 durability layer 2).
* User-facing export / import (P12.1–P12.2).

Keeping one builder means a single schema guard and a single import pipeline.
``envelope`` is intentionally pure Python (no Neo4j, Temporal, or network
I/O) — it converts already-assembled raw records into canonical bytes.
``queries`` carries the Cypher + record decoders used by both the
orchestrator's APOC activity and the synchronous user-facing handler; it
takes an open graph-service stub so callers stay in charge of channel
lifecycle.
"""

from __future__ import annotations

from ai_council_shared.export.envelope import (
    EXPORTER_NAME,
    FORMAT_VERSION,
    VALID_EXPORTER_MODES,
    AuthorResolver,
    BranchAnchor,
    ExportRepository,
    ExportSource,
    RawConvention,
    RawKnowledgeEntry,
    RawKnowledgeRevision,
    build_export_envelope,
    collect_author_ids,
    source_of_project,
)
from ai_council_shared.export.fields import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    NODE_FIELDS,
    REVISION_FIELDS,
    Kind,
    NodeField,
    Verdict,
    carried,
    carried_properties,
    declared_properties,
    state_properties,
)
from ai_council_shared.export.parser import (
    SUPPORTED_MAJOR_VERSION,
    ImportedAuthor,
    ImportedBranchAnchor,
    ImportedConvention,
    ImportedKnowledgeEntry,
    ImportedRepository,
    ImportedRevision,
    InvalidBundleError,
    ParsedBundle,
    parse_bundle,
)
from ai_council_shared.export.queries import (
    SubgraphExportResult,
    fetch_export_subgraph,
)
from ai_council_shared.export.rekey import (
    rekey_carried_fqns,
    rekey_fqn,
)
from ai_council_shared.export.repositories import (
    TARGET_REACH_SLICE,
    RepositoryMapping,
    TargetReach,
    TranslatedBundle,
    TranslationReport,
    map_repositories,
    readings_to_judge,
    translate_bundle,
)

__all__ = [
    "CONVENTION_FIELDS",
    "EXPORTER_NAME",
    "FORMAT_VERSION",
    "KNOWLEDGE_FIELDS",
    "NODE_FIELDS",
    "REVISION_FIELDS",
    "SUPPORTED_MAJOR_VERSION",
    "TARGET_REACH_SLICE",
    "VALID_EXPORTER_MODES",
    "AuthorResolver",
    "BranchAnchor",
    "ExportRepository",
    "ExportSource",
    "ImportedAuthor",
    "ImportedBranchAnchor",
    "ImportedConvention",
    "ImportedKnowledgeEntry",
    "ImportedRepository",
    "ImportedRevision",
    "InvalidBundleError",
    "Kind",
    "NodeField",
    "ParsedBundle",
    "RawConvention",
    "RawKnowledgeEntry",
    "RawKnowledgeRevision",
    "RepositoryMapping",
    "SubgraphExportResult",
    "TargetReach",
    "TranslatedBundle",
    "TranslationReport",
    "Verdict",
    "build_export_envelope",
    "carried",
    "carried_properties",
    "collect_author_ids",
    "declared_properties",
    "fetch_export_subgraph",
    "map_repositories",
    "parse_bundle",
    "readings_to_judge",
    "rekey_carried_fqns",
    "rekey_fqn",
    "source_of_project",
    "state_properties",
    "translate_bundle",
]
