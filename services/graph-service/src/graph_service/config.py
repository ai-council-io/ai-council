from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Configuration for graph-service."""

    service_name: str = "graph-service"
    grpc_port: int = 50052
    http_port: int = 8002

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "password"
    neo4j_database: str = "neo4j"

    # Connection pool parameters
    neo4j_max_connection_pool_size: int = 50
    neo4j_connection_timeout: float = 30.0

    # ADR-061 B2.5: narrow knowledge reads to what the reader's branch can see.
    #
    # ONE switch rather than a flag threaded through every caller. Branch
    # visibility is a product-level policy, not a per-caller preference, and the
    # phase invariant — a rule applied to some readers and not others lies
    # selectively — is far easier to hold with a single lever than by
    # remembering to flip N call sites together. It is also instantly
    # reversible, which matters for the one change in this phase that alters
    # what users see.
    #
    # ON by default. What makes that safe is not optimism but two fallbacks in
    # ``visibility.read_scope``, and they are pinned by tests:
    #
    # * a project with no branch graph at all is NOT filtered — nothing has been
    #   swept, so filtering would empty the knowledge base of every deployment
    #   that has not run an analysis since this shipped;
    # * the first authoritative sweep populates the branch graph AND binds every
    #   pre-existing entry to each repository's default branch (§14), so by the
    #   time filtering begins there is nothing left that no branch owns.
    #
    # A reader whose branch cannot be placed gets the base layer, which is what
    # a reader without branches saw before the phase.
    #
    # Set it to false to switch the whole model off for a deployment; that is
    # what one lever is for, and it stays instantly reversible. It also governs
    # writes: a write by an existing knowledge entry is refused when the writer's
    # line cannot see that entry, and a store by title searches only what that line
    # sees (`graph_service.writer_line`).
    branch_scoped_reads: bool = True

    # --- Branch overlay refresh (AF-63/AF-66) -------------------------------
    #
    # An overlay recompute is a full analysis of a branch tree on the first pass,
    # so an automatic refresh needs a bound or it becomes a storm. Measured on
    # this install before the bound existed: 1 947 branches, 19 overlays — an
    # unfiltered sweep would have ordered ~1 900 full analyses on its first fire,
    # most of them for branches of a mirrored repository nobody has opened in
    # years.
    #
    # Both bounds are REPORTED in the sweep's answer (``overlays_dormant`` /
    # ``overlays_deferred``), never applied silently.
    #
    # A branch outside the window is still recomputed the moment somebody asks
    # about it: a read that finds the overlay lagging marks demand, and demand
    # jumps the queue. Recency is only the proxy for "somebody cares"; the read
    # is the evidence.
    branch_overlay_active_days: int = 30
    #: Per REPOSITORY, per sweep — the branch sweep runs once per repository, so this
    #: bound applies once per call and a project with three repositories may take three
    #: times this in one fire. Said in the units the code actually uses: "per project"
    #: would be a claim the RPC cannot make, because it is never told about the others.
    #: A backlog drains across fires instead of arriving as one storm. 0 = no cap.
    branch_overlay_max_per_sweep: int = 5

    # --- Edge history retention (AF-61, ADR-063 point 6) --------------------
    #
    # Closed versions older than this are deleted; OPEN versions are never
    # touched, whatever their age. 0 = keep everything.
    #
    # 400 days covers "how did this look a year ago" with room to spare, which is
    # the longest question `architecture_as_of` is built to answer. The cost is
    # measured, not guessed: this install closed 78 versions in 4 days (~20/day)
    # against 8 676 live architectural edges, so an unbounded history reaches the
    # size of the live graph in about a year and keeps going, while a 400-day
    # window holds it at roughly 1x — the review threshold the audit itself named.
    #
    # The horizon is DERIVED from this setting (`now - retention`), never stored,
    # so what was trimmed and what the answer claims cannot drift apart. Asking
    # about a moment behind the horizon answers `before_retention` with the date,
    # rather than a partial slice that looks complete.
    edge_history_retention_days: int = 400

    # Audit log (ADR-023, P0.1) — mutations on conventions/knowledge/drafts
    # are mirrored to state-service.audit_log. Disable for tests that don't
    # need Postgres, or when state-service is unavailable at dev time.
    audit_log_enabled: bool = True
    state_service_host: str = "state-service:50054"

    # How long a reader is not handed again a knowledge entry it was shown whole
    # (``AI_COUNCIL_KNOWLEDGE_REDELIVERY_WINDOW_MINUTES``). Measured 2026-08-27 in one
    # session: nine entries anchored on `docs/` arrived six or seven times, at 40-60 KB
    # a delivery, because the only dedup keyed on the DIRECTORY and so re-sent the whole
    # set every time the gap exceeded two minutes.
    #
    # Default ON: a capability behind a switch nobody turns on is not shipped, and this
    # has no other producer. 0 disables the filter entirely and restores the previous
    # behaviour; there is no third state.
    #
    # Applied to what the READER's hook says it showed whole in the reader's current window of
    # context (`held`, KC-0.1) — per agent by construction, since each agent's hook keeps its
    # own. Until KC-0.1 this service asked telemetry-service instead, which is why it no longer
    # carries a telemetry address. The window is short enough that an entry corrected now
    # reaches a long-running session inside it.
    #
    # A reader may name their own window (ADR-157): the context-delivery setting
    # `knowledge_redelivery_minutes` (ADR-149), sent by the hook and forwarded by the gateway.
    # This value is what a reader who names none gets.
    knowledge_redelivery_window_minutes: int = 20

    # ADR-054: knowledge bodies are validated on write by the diagram-validator
    # sidecar, which runs the same mermaid the UI renders with. Empty disables
    # validation — bodies are then stored and stamped ``unvalidated``, never
    # silently passed off as clean. Empty is the default so unit tests and a
    # bare dev stack need no sidecar.
    diagram_validator_url: str = ""
    diagram_validator_timeout: float = 10.0

    # ADR-048: seed the universal default conventions into every project.
    # On startup graph-service backfills all existing projects (idempotent
    # ON CREATE upsert, runs in the background so it never delays readiness),
    # and then every minute seeds a project whose create-time seed never arrived
    # (amendment 2026-10-15). The switch stops that seeding and the content-hash
    # pass that prepares it (`main._backfill_default_conventions`); what the start
    # completes and repairs in stored records runs either way
    # (`main._background_start_work`). Disable for tests / envs where
    # graph-service must not ask state-service for the projects. Audit rows go
    # to state-service under `audit_log_enabled`, a switch of its own.
    seed_default_conventions_on_startup: bool = True

    # APOC on-mutation export trigger (ADR-023 layer 2, P0.3.f).
    # When enabled, graph-service signal-with-starts
    # ``ApocExportDebouncerWorkflow`` on every successful convention /
    # knowledge mutation. Default is off so a fresh dev stack does not
    # pile up orphan workflows against a Temporal cluster that may or may
    # not have the orchestrator worker running.
    apoc_export_enabled: bool = False
    temporal_host: str = "temporal:7233"
    temporal_namespace: str = "ai-council"
    apoc_export_task_queue: str = "ai-council-orchestrator"
    # Stamped into ``exporter.version`` in every exported bundle.
    apoc_export_exporter_version: str = "0.1.0"


settings = Settings()
