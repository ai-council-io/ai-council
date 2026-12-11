"""SQLAlchemy 2.0 models for the ``telemetry`` logical database.

Raw, partitioned-by-month evidence:

- ``mcp_tool_call``: per-invocation raw trail of MCP tool calls, partitioned
  by month on ``started_at``. Composite primary key ``(id, started_at)`` is
  required by PostgreSQL for partitioned tables.
- ``client_hook_event``: append-only stream of client-side hook events
  (Read/Edit/session boundaries/user_prompt_length), also partitioned.

Session state:

- ``agent_session``: one row per agent session, updated on start/heartbeat/end.
- ``session_outcome``: post-hoc measurement for closed sessions with edits,
  populated by the orchestrator ``EvaluateSessionOutcomesWorkflow``.
- ``session_link``: which MCP transport session belongs to which client session.

Aggregates that must OUTLIVE the partitions they were computed from — none of
them partitioned, which is the whole point:

- ``knowledge_access_daily`` (+ the ``knowledge_access_day`` ledger): how often each
  entry was delivered, per day and per tenant (AM-2.3).
- ``search_quality_daily`` / ``search_followup_daily``: the follow-up rate and the
  denominator it must be read against (AM-4.1).

Both aggregates are RECONCILED per day rather than accumulated behind a cursor, so
re-running either is a no-op by construction (ADR-066).

Partitioning is declared via ``postgresql_partition_by`` so CREATE TABLE
emits ``PARTITION BY RANGE (...)`` and migrations can attach concrete
partitions (see Alembic revision 001_initial_schema).

Foreign keys to ``projects`` / ``users`` are intentionally absent — telemetry
is a separate bounded context (ADR-021) and does not own those entities.
``project_id`` / ``user_id`` are soft references validated by callers.
"""
from __future__ import annotations

from datetime import date, datetime

from ai_council_shared.hook_events import HookEvent, payload_keys_for
from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    Computed,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    and_,
    func,
    text,
)
from sqlalchemy import event as sa_event
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
)


class Base(DeclarativeBase):
    """Declarative base for all telemetry models."""

    type_annotation_map = {
        dict: JSONB,
    }


class McpToolCall(Base):
    """Per-call MCP tool invocation event (partitioned by month)."""

    __tablename__ = "mcp_tool_call"

    # Company tenancy (ADR-041, phase 1.3) — nullable soft ref to companies.id (no FK,
    # like project_id/user_id). Stamped on ingest in phase 7.4; read_path then filters
    # by it to close the MCP Live cross-company leak.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        Index(
            "ix_mcp_tool_call_session_started",
            "session_id",
            "started_at",
        ),
        Index(
            "ix_mcp_tool_call_project_tool_started",
            "project_id",
            "tool_name",
            "started_at",
        ),
        Index(
            "ix_mcp_tool_call_user_started",
            "user_id",
            "started_at",
        ),
        Index(
            "ix_mcp_tool_call_tool_failures",
            "tool_name",
            "success",
            postgresql_where=text("success = false"),
        ),
        # The dedup key the retrying dispatcher needs (AF-94). Carries the partition
        # key because a unique index on a partitioned table must.
        Index("ux_mcp_tool_call_event_id", "event_id", "started_at", unique=True),
        {"postgresql_partition_by": "RANGE (started_at)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, autoincrement=True, primary_key=True)
    # started_at is part of the composite PK — required by partitioning.
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        primary_key=True,
        nullable=False,
    )
    # Idempotency key stamped by the producer when the event was QUEUED (AF-94), so a
    # batch re-sent after a timeout that had really committed inserts nothing. Unique
    # together with `started_at` — a unique index on a partitioned table must carry the
    # partition key. NULL on rows from a producer that predates the field.
    event_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    # The other time axis, and which one `started_at` holds (AF-93). NULL on rows
    # written before the service recorded either — see `ai_council_telemetry.clock`
    # for why they are not backfilled.
    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    clock_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    session_id: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    user_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    client_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    args_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    args_fingerprint: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # What the call DELIVERED, as opposed to what it was asked for (AM-2.1).
    # NULL on rows written before the column existed — those results genuinely
    # were never measured, and NULL says so where `{}` would claim "measured,
    # found empty".
    result_fingerprint: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Which entries this call delivered, each as `<pid>::<kind>/<type>/h<digest>`
    # (AM-2.2). Never a repository path and never a branch name — see
    # `ai_council_shared.telemetry.identifiers` for why both are refused outright
    # rather than hashed. This is the source AM-2.3 rolls up into `knowledge_access`.
    delivered_knowledge: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    feature_flags: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    mcp_profile: Mapped[str | None] = mapped_column(Text, nullable=True)
    active_modes: Mapped[list[str] | None] = mapped_column(
        ARRAY(Text),
        nullable=True,
    )
    # Who named the session (`X-AI-Council-Session-Source`), `absent` when no bridge sent it, NULL
    # on rows written before migration 024. Splits an unattributed call into its causes.
    session_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The kind of run the spawner declared (interactive / chat / task / job / smoke / unknown);
    # NULL when nothing was declared or the row predates migration 024.
    run_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)


#: The tool calls a knowledge-delivery reconcile reads, expressed ONCE.
#:
#: Three readers share it and must not drift apart: the day fingerprint that decides
#: WHETHER to reconcile, the query that then recomputes the day, and the partial index
#: below that lets both of them avoid a heap scan. It lives here rather than beside its
#: queries in the repository because the index needs it at class-definition time, and a
#: second copy is how an index quietly stops matching — with no error, and no test that
#: would say so.
#:
#: ``IS NOT NULL`` would not do: since migration 010 every tool call carries at least
#: ``[]``, so a fingerprint built on it would move on ordinary traffic rather than on
#: deliveries.
TOOL_DELIVERS_KNOWLEDGE = and_(
    func.jsonb_typeof(McpToolCall.delivered_knowledge) == "array",
    McpToolCall.delivered_knowledge != text("'[]'::jsonb"),
)

#: What keeps the reconcile's cost proportional to DELIVERIES rather than to traffic
#: (AF-92).
#:
#: The reconcile fires every 15 minutes and fingerprints the whole 400-day horizon, so
#: without this it is a sequential scan of every partition in the horizon, 96 times a
#: day, growing with total traffic rather than with the rows it wants. Measured
#: 2026-08-26 on a scratch copy of the largest live partition (21 836 rows, 11 436 of
#: them delivering, 9 880 kB):
#:
#:     seq scan (today)               1234 blocks   82.5 ms
#:     this index, index-only scan       1 block    38.3 ms   Heap Fetches: 0
#:     control — index present, forbidden 1234 blocks 80.8 ms
#:
#: The control is what makes the middle row attributable to the index rather than to a
#: warm cache: forbidding the index returns the plan to the BEFORE numbers exactly.
#:
#: The index is 368 kB against a 9 880 kB heap, because it covers only delivering rows.
#: Freshly inserted rows are not yet all-visible, so they cost heap fetches until
#: autovacuum runs — measured, 1 200 un-vacuumed rows cost 1 284 heap fetches and the
#: plan stayed an index-only scan. That bound is the RECENT TAIL, not the corpus, which
#: is the whole point: the old scan grew without limit, this one does not.
#:
#: ``started_at`` leads because the reconcile groups by its UTC day and bounds by it;
#: ``id`` follows because the fingerprint sums it, and carrying both is what makes the
#: scan index-only. The day expression itself is deliberately NOT indexed: ``AT TIME
#: ZONE`` is STABLE rather than IMMUTABLE, so PostgreSQL refuses it in an index.
Index(
    "ix_mcp_tool_call_delivers_started",
    McpToolCall.started_at,
    McpToolCall.id,
    postgresql_where=TOOL_DELIVERS_KNOWLEDGE,
)


class AgentSession(Base):
    """One row per agent session, updated on start/heartbeat/end."""

    __tablename__ = "agent_session"

    # Company tenancy (ADR-041, phase 1.3) — nullable soft ref to companies.id (no FK).
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        Index("ix_agent_session_user_started", "user_id", "started_at"),
        Index("ix_agent_session_project_started", "project_id", "started_at"),
    )

    session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    project_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    user_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    user_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    client_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    git_head_start: Mapped[str | None] = mapped_column(Text, nullable=True)
    git_status_start: Mapped[list[str] | None] = mapped_column(
        ARRAY(Text),
        nullable=True,
    )
    git_head_end: Mapped[str | None] = mapped_column(Text, nullable=True)
    git_status_end: Mapped[list[str] | None] = mapped_column(
        ARRAY(Text),
        nullable=True,
    )
    feature_flags_snapshot: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    outcome: Mapped[SessionOutcome | None] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        uselist=False,
    )


class SessionOutcome(Base):
    """Post-hoc measurement of a closed session's effect on the codebase."""

    __tablename__ = "session_outcome"

    session_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("agent_session.session_id", ondelete="CASCADE"),
        primary_key=True,
    )
    smells_before: Mapped[int | None] = mapped_column(Integer, nullable=True)
    smells_after: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Generated column: smells_after - smells_before, STORED
    smells_introduced: Mapped[int | None] = mapped_column(
        Integer,
        Computed("smells_after - smells_before", persisted=True),
        nullable=True,
    )
    smells_introduced_fqns: Mapped[list[str] | None] = mapped_column(
        ARRAY(Text),
        nullable=True,
    )
    smells_resolved_fqns: Mapped[list[str] | None] = mapped_column(
        ARRAY(Text),
        nullable=True,
    )
    conventions_violated_must: Mapped[int | None] = mapped_column(Integer, nullable=True)
    conventions_violated_should: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )
    violations_detail: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    knowledge_entries_created: Mapped[int | None] = mapped_column(Integer, nullable=True)
    conventions_created: Mapped[int | None] = mapped_column(Integer, nullable=True)
    files_touched_again_24h: Mapped[list[str] | None] = mapped_column(
        ARRAY(Text),
        nullable=True,
    )
    # Nullable is load-bearing, not defensive: NULL is "the rate was not measured", and it
    # must stay distinguishable from 0.0, which is the healthiest value the rate can take.
    rework_rate: Mapped[float | None] = mapped_column(Double, nullable=True)
    # How many files the rate was computed over. Stored beside the rate so a reader holding
    # only this row can tell "edited 20 files, none came back" from "no file was seen" —
    # ask ai_council_shared.rework.is_measurable rather than re-deciding here.
    rework_denominator: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_mcp_calls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unique_tools_used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pre_edit_check_performed: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
    )
    reflection_tools_used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reanalysis_duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    session: Mapped[AgentSession] = relationship(back_populates="outcome")


class ClientHookEvent(Base):
    """Client-side hook event; see `ai_council_shared.hook_events` for the vocabulary.

    Partitioned by month on ``occurred_at``. Payload is JSONB with PII-safe fields
    only, and which ones those are is a property of the event type, declared once on
    `HookEvent` — see ``_reject_unregistered_hook_event`` below for what enforces it
    on writes that never pass through ingest.
    """

    __tablename__ = "client_hook_event"

    # Company tenancy (ADR-041, phase 1.3) — nullable soft ref to companies.id (no FK).
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        Index(
            "ix_client_hook_event_session_occurred",
            "session_id",
            "occurred_at",
        ),
        Index(
            "ix_client_hook_event_user_occurred",
            "user_id",
            "occurred_at",
        ),
        {"postgresql_partition_by": "RANGE (occurred_at)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, autoincrement=True, primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        primary_key=True,
        nullable=False,
    )
    # The other time axis, and which one `occurred_at` holds (AF-93). Until the
    # installed hook learned to send its own clock this column was ALWAYS the
    # gateway's receipt time while being read as the client's — see
    # `ai_council_telemetry.clock`.
    received_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    clock_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    session_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


def assert_hook_payload_allowed(
    event_type: str,
    payload: dict[str, object] | None,
) -> None:
    """Refuse a payload key the vocabulary has not declared PII-safe.

    Callable, not only a listener, and that is the answer to AF-115. The guard is
    attached to ``before_insert``, which fires for ``session.add(...)`` and not for a
    Core ``insert()`` or ``bulk_insert_mappings``. Until now that limit was held by a
    gate keeping those shapes out of the tree — a prohibition, not an impossibility,
    so the first batch writer would have had to break the gate to exist.

    There is no batch writer for this table today and none is needed: the ingest RPC
    carries one event per call by contract, and the only other writer is the GDPR
    cascade's single audit row. If that changes, the batch path calls THIS function and
    the gate (``tests/unit/test_hook_event_contract``) recognises the file as guarded
    instead of refusing it. The rule then applies to every writer rather than to the
    ones that happen to use the ORM.
    """
    allowed = payload_keys_for(event_type)
    if allowed is None:
        raise ValueError(
            f"client_hook_event.event_type {event_type!r} is not declared in "
            "ai_council_shared.hook_events.HookEvent — an undeclared type has no "
            "payload allowlist, so nothing would check what this row carries",
        )
    extra = sorted(set(payload or {}) - allowed)
    if extra:
        raise ValueError(
            f"client_hook_event payload keys {extra} are not allowlisted for "
            f"{event_type!r} (allowed: {sorted(allowed)}). Declare them on "
            f"{HookEvent.__name__} if they are PII-safe, or do not send them.",
        )


@sa_event.listens_for(ClientHookEvent, "before_insert")
def _reject_unregistered_hook_event(
    _mapper: object,
    _connection: object,
    target: ClientHookEvent,
) -> None:
    """The PII allowlist applies to OUR writers too, not just to ingest (AF-25).

    ``IngestHandler._filter_hook_payload`` guards the RPC path, but it is not the
    only writer: the GDPR cascade appends its own audit row straight through the ORM
    and never saw that filter. Its keys happen to be allowlisted today; nothing
    required them to be, so the guard that stops a client from smuggling a file path
    into the table did not apply to the code most likely to have one at hand.

    The reaction is deliberately the OPPOSITE of ingest's, because the trust boundary
    is: a client's unknown key is input and gets dropped (it must not be able to fail
    an ingest), while ours is a bug and gets refused. A GDPR cascade that cannot write
    a legal audit row must not quietly finish either.

    This fires on the ORM flush path, which is where both writers live. A Core
    ``insert()`` bypasses it, so the rule itself lives in
    :func:`assert_hook_payload_allowed` where any future batch writer can call it, and
    ``tests/unit/test_hook_event_contract`` refuses an unguarded bypass (AF-115).
    """
    assert_hook_payload_allowed(str(target.event_type), target.payload)


#: What a knowledge-access pass reads: the server's record of what it SENT, and the
#: client's report of what it then SHOWED (Lever 4). Both, in one predicate, because
#: they are one question — "what happened to this day's knowledge deliveries" — and two
#: predicates over one table are two things that drift while both look right.
#:
#: The day fingerprint is computed from this, so a day whose only change is a late
#: render report is due for recomputation. Widening it re-fingerprints every day inside
#: the horizon once, which recomputes them from raw and writes back what they already
#: held: the cost is one sweep, and the alternative — a second fingerprint pair for
#: renders — would let a change in one kind hide a change in the other only if the two
#: were ever compared apart, which nothing does.
HOOK_DELIVERS_OR_RENDERS = ClientHookEvent.event_type.in_(
    (HookEvent.KNOWLEDGE_DELIVERED, HookEvent.KNOWLEDGE_RENDERED),
)

# `HOOK_DELIVERS_KNOWLEDGE` — the delivery half alone — used to stand here and was
# deleted when the render report gave the pass a second event type to read. It had no
# reader left, and a predicate with no reader is exactly the AF-26 shape this file
# already carries a scar from: a constant whose docstring claimed the rollup read it
# while the rollup read a different one. The names come from the shared vocabulary, so
# the delivery half is one expression away for anyone who needs it back.

#: The sibling of :data:`ix_mcp_tool_call_delivers_started`, and the sharper case of the
#: two: measured 2026-08-26, only 3 623 of 48 181 live rows deliver knowledge (7.5%), so
#: the horizon scan reads thirteen rows to find one. Same shape and same reason — the
#: measurement and the reasoning live on that index.
#:
#: Its predicate is the WIDE one deliberately. A partial index whose predicate is
#: narrower than the query's simply stops being used — silently, with the planner
#: falling back to reading every partition in the horizon, which is exactly the cost
#: AF-92 measured. Migration 022 rebuilds it for the same reason.
Index(
    "ix_client_hook_event_delivers_occurred",
    ClientHookEvent.occurred_at,
    ClientHookEvent.id,
    postgresql_where=HOOK_DELIVERS_OR_RENDERS,
)


class KnowledgeAccessDaily(Base):
    """How often each knowledge entry was delivered, per day and per tenant (AM-2.3).

    Exists because `mcp_tool_call` is month-partitioned and retention will drop old
    partitions, taking the evidence with it. Per roadmap §0.1.1 this holds ONLY what
    cannot be recomputed afterwards. The entry's type, its bindings and its
    `linked_count` all live in the graph and are read from there at score time, so
    this is not a mirror of a live source (the distinction that got
    `agent_session.edited_files` deleted).

    ## Why the grain is a day

    The first version kept one lifetime counter per entry behind a cursor over
    `mcp_tool_call.id`, and that cursor is what AF-16 found broken. A lifetime
    counter cannot be PARTIALLY frozen — it cannot say "this part of me is still
    recomputable, that part is not" — which is exactly why it needed a cursor at
    all. A day can, so the cursor is gone and each day is simply recomputed from
    whatever raw rows still exist (ADR-066).

    ## Why the two sources get their own columns

    Deliveries reach an agent through an MCP tool answer and through the Read hook
    (AM-2.3.c). The cursor version added them together before writing, so "which
    channel actually delivers knowledge" was unanswerable. The lifetime view is
    `SUM(tool_count + hook_count)`.

    `fqn` is the safe identifier from AM-2.2: `<pid>::knowledge/<type>/h<digest>`.
    No path, no branch, no title.
    """

    __tablename__ = "knowledge_access_daily"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    # Denormalised on purpose: the read path filters by tenant (ADR-041 phase 7.4) and
    # the project→company mapping lives in another service's database, so it cannot
    # be joined here. Nullable (rows predating tenancy stamping), and a nullable
    # column cannot be part of a PRIMARY KEY — hence the surrogate id plus the
    # NULLS NOT DISTINCT unique index in migration 014.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    fqn: Mapped[str] = mapped_column(Text, nullable=False)
    tool_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hook_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: How the CLIENT says it rendered those hook deliveries, per tier — the four
    #: together partition one report (`knowledge_rendered`, Lever 4).
    #:
    #: `hook_count` above stays the SERVER's record of what it sent, and these never
    #: add into it: the residual `hook_count - (the four)` is what they exist to
    #: expose. Measured before they did: of 1 429 delivery/render pairs, 819 were
    #: confirmed shown, **314 were proven ghosts (21 %)** and 296 could not be
    #: established — the delivery event fires when api-gateway BUILDS the response, so
    #: a formatter crash and a whole body in front of an agent record identically.
    #:
    #: Zero here is not "shown nothing". Four zeros against a positive `hook_count`
    #: mean NO REPORT ARRIVED, which is the state of every install whose hooks predate
    #: the report — so the reader renders that as unreported rather than as a rate
    #: (`a-metric-that-cannot-be-computed-says-so-and-never-reports-zero`). The columns
    #: are NOT NULL because at the ROW level absent and zero really are the same fact;
    #: the tri-state lives one layer up, where the residual is computed.
    #:
    #: Client-reported by construction, and an UPPER BOUND on what an agent held: a
    #: client that renders text and then evicts it near its transcript limit has
    #: already written the report. Named here because this is where the number is read.
    shown_whole: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    shown_quoted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    shown_named: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    not_shown: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    #: Of `hook_count`, how much went to a session that reported NOTHING on this day.
    #:
    #: The four tiers above answer "what did the client do with it". This answers the
    #: question underneath: was there a client saying anything at all? The tenant-wide
    #: reporting watermark cannot — once ONE session reports, every other session's
    #: deliveries become "reportable" and land in the residual a reader is told means a
    #: report went missing. Measured live 2026-09-09 over days at or after the
    #: watermark: 443 of 921 deliveries on 2026-09-08 came from sessions that said
    #: nothing that day, and 0 of 689 on 2026-09-09 — the zero being the control that
    #: this is not a constant.
    #:
    #: Written by the fold, which is the only place session identity exists: the
    #: aggregate is keyed by (company, fqn, day) and carries no session, so this can
    #: never be recomputed from the row. NOT NULL with a zero default for the same
    #: reason as the tiers — at row level absent and zero are the same fact, and the
    #: tri-state lives one layer up where the residual is computed.
    silent_client_hook_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0,
    )
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Reads that raw events can no longer account for, captured once when this table
    #: replaced the cursor-driven one. Excluded from every reconcile by an explicit
    #: predicate rather than by arithmetic — a row protected only by being older than
    #: the horizon would vanish the first time that expression was rewritten — and part
    #: of the unique key, because the residue is dated to the entry's last read and so
    #: routinely shares a day with a rebuildable row.
    carryover: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class KnowledgeAccessDay(Base):
    """What one day's raw events looked like when it was last reconciled (AM-2.3).

    A day is recomputed when its raw fingerprint stops matching the one recorded
    here. `(rows, sum of ids)` per source, because the count alone misses a
    delete-plus-insert and `max(id)` alone misses a late COMMIT of a lower id — the
    very race the old settle window existed for.

    Separate from `knowledge_access_daily` because the grain differs, and because a
    day whose delivering rows yielded no identifiers must still leave a trace. Without
    one it would look un-reconciled forever and be recomputed on every pass — the same
    trap `search_quality_daily` documents as "barren days are immortal".
    """

    __tablename__ = "knowledge_access_day"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    tool_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tool_id_sum: Mapped[int] = mapped_column(Numeric(38, 0), nullable=False, default=0)
    hook_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hook_id_sum: Mapped[int] = mapped_column(Numeric(38, 0), nullable=False, default=0)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    #: When this day was last recomputed from raw and found to AGREE (AF-116). The
    #: fingerprint above is computed from raw rows, so it cannot see the aggregate
    #: drift away from them; this is what the rotating audit slice orders itself by.
    #: NULL means never audited, and sorts first.
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    #: Why this day can no longer be recomputed, or NULL while it still can (AF-89).
    #: Stamped by the sweep on every pass so the read path can tell a reader which
    #: part of the aggregate is frozen — the sweep always knew, and only said so in a
    #: log line nobody reads.
    frozen_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class SearchQualityDay(Base):
    """The same ledger for the search-quality aggregate (AF-90).

    Its sweep used to take "today and yesterday" plus any day with no aggregate row —
    a guess about how late an event can be, which is exactly the guess that cost the
    sibling aggregate AF-15/AF-16. A row arriving today with a `started_at` from last
    week was invisible to it forever.

    One source, not two: unlike `knowledge_access_day` this aggregate reads only
    `mcp_tool_call`. The fingerprint counts the day's rows from AGENT clients without
    filtering by tool, because the reconcile reads them unfiltered on purpose — a
    non-query call between two searches breaks their adjacency, so it is part of the
    input even though it can never be a pair itself.
    """

    __tablename__ = "search_quality_day"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    tool_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tool_id_sum: Mapped[int] = mapped_column(Numeric(38, 0), nullable=False, default=0)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    frozen_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class TelemetryPartitionArchive(Base):
    """One row per partition retention removed, written with the DROP (AF-95).

    The partition CATALOGUE cannot answer the question the freeze rule needs, and
    that is the whole reason this table exists: `ensure_monthly_partitions` recreates
    the previous month on every startup, so a partition dropped by retention comes
    back empty and looks exactly like a live month with no traffic. ADR-066 border 1
    had to freeze every vanished day for want of that distinction.

    A journal answers "did WE remove it", which no amount of looking at `pg_class`
    can. It also stops `ensure_monthly_partitions` resurrecting what retention took.
    """

    __tablename__ = "telemetry_partition_archive"

    __table_args__ = (
        UniqueConstraint(
            "parent_table", "partition_name", name="uq_partition_archive_name",
        ),
        Index("ix_partition_archive_month", "month"),
    )

    id: Mapped[int] = mapped_column(BigInteger, autoincrement=True, primary_key=True)
    parent_table: Mapped[str] = mapped_column(Text, nullable=False)
    partition_name: Mapped[str] = mapped_column(Text, nullable=False)
    #: First day of the month the partition covered.
    month: Mapped[date] = mapped_column(Date, nullable=False)
    archived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    rows_dropped: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0",
    )


class DataDeletionAudit(Base):
    """One row per erasure: who was deleted, by whom, and how much went (AF-114).

    Its own table, not a `client_hook_event`. The cascade used to file this as a hook
    event under `session_id = "gdpr-delete-<uuid>"` — a session nobody ever ran, which
    joined every session-scoped read, carried a deliberately NULL `user_id` so it
    could not be joined to anything anyway, and put the deleted user's UUID into a
    TEXT key minted by the cascade that was purging that very UUID.

    And it must outlive telemetry retention. `client_hook_event` is month-partitioned
    and is precisely what a retention pass drops; a legal record of an erasure
    disappearing on a schedule is the failure nobody notices until they need it.
    """

    __tablename__ = "data_deletion_audit"

    __table_args__ = (Index("ix_data_deletion_audit_target", "target_user_id"),)

    id: Mapped[int] = mapped_column(BigInteger, autoincrement=True, primary_key=True)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    target_user_id: Mapped[str] = mapped_column(UUID(as_uuid=False), nullable=False)
    requested_by_user_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False), nullable=True,
    )
    deleted_tool_calls: Mapped[int] = mapped_column(Integer, nullable=False)
    deleted_sessions: Mapped[int] = mapped_column(Integer, nullable=False)
    deleted_outcomes: Mapped[int] = mapped_column(Integer, nullable=False)
    deleted_hook_events: Mapped[int] = mapped_column(Integer, nullable=False)


class IngestGap(Base):
    """Events a producer had to throw away, so a count can be read with its coverage.

    Rows here describe absences, which is why they are their own table rather than a
    column: the events they talk about do not exist, and hanging a marker off whichever
    event arrived next would attribute the loss to an unrelated call — and lose it
    entirely when the gap is the last thing a producer manages to report (AF-94).

    Not partitioned. `mcp_tool_call` is, because it is bulk evidence retention will
    drop; this is a handful of rows a year saying that evidence is incomplete, and it
    has to outlive the partitions it describes.

    `first_at` / `last_at` are the EVENT times of the lost events, not the moment the
    producer gave up: the question a reader has is whether a gap overlaps the window
    they are looking at.
    """

    __tablename__ = "ingest_gap"

    id: Mapped[int] = mapped_column(BigInteger, autoincrement=True, primary_key=True)
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    source: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    event_count: Mapped[int] = mapped_column(Integer, nullable=False)
    first_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    last_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (Index("ix_ingest_gap_last_at", "last_at", "company_id"),)


class SessionLink(Base):
    """Which MCP transport session belongs to which client (hook) session.

    One Claude Code session produces two unrelated ``agent_session`` rows — the hooks file
    events under Claude Code's own session id, the MCP transport under its ``mcp-session-id`` —
    and measured across the whole install they share ZERO ids. Without this table no query can
    put a session's tool calls beside the files it edited.

    Established by co-observation: both channels record the same discrete MCP tool call, so a
    narrow window over ``(tool_name, project)`` identifies the pair. Only an UNAMBIGUOUS match is
    written; two concurrent sessions calling the same tool in the same window leave no link,
    because a wrong link would attribute one agent's edits to another.

    No foreign keys: the link is often observed before either ``agent_session`` row exists, and
    it is true evidence either way.
    """

    __tablename__ = "session_link"

    client_session_id: Mapped[str] = mapped_column(Text, primary_key=True)
    mcp_session_id: Mapped[str] = mapped_column(Text, nullable=False)
    #: The tool call that proved it — kept so a suspect link can be explained, not just dropped.
    evidence_tool: Mapped[str] = mapped_column(Text, nullable=False)
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index("ix_session_link_mcp_session_id", "mcp_session_id"),
    )


class SearchQualityDaily(Base):
    """Per day, per tool: how many searches the follow-up rate could be read over.

    The denominator, stored rather than derived, for the same reason
    :class:`KnowledgeAccess` exists — `mcp_tool_call` is month-partitioned, and a
    numerator that outlives its denominator is unreadable. "12 follow-ups" is alarming
    out of twenty and unremarkable out of nine hundred.

    ``unmeasurable_searches`` is the coverage gap, not a rounding error: a call with no
    `result_fingerprint` cannot be judged empty or useful, so it belongs to neither half
    of the rate. Reporting it is what lets a reader tell a quiet metric from a blind one.

    The three counters partition the day's searches exactly. That is not tidiness: the
    rollup decides which days still need computing by asking whether they have rows, so
    a bucket that swallows searches silently would make barren-looking days immortal.
    """

    __tablename__ = "search_quality_daily"

    id: Mapped[int] = mapped_column(BigInteger, autoincrement=True, primary_key=True)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    # Denormalised for the same reason as on `knowledge_access`: the read path filters
    # by tenant and the project→company mapping lives in another service's database.
    # Nullable because rows predating tenancy stamping have no company — those are
    # admin-only, exactly as elsewhere. A nullable column cannot be part of a PRIMARY
    # KEY, hence the surrogate id plus the NULLS NOT DISTINCT unique index below.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    #: eligible / empty / unmeasurable partition every query-tool search of the day.
    eligible_searches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    empty_searches: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    unmeasurable_searches: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0,
    )
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )

    __table_args__ = (
        Index(
            "uq_search_quality_daily",
            "day",
            "company_id",
            "tool_name",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_search_quality_daily_day", "day", "company_id"),
    )


class SearchFollowupDaily(Base):
    """Per day: the follow-up pairs, as a first-tool x second-tool matrix.

    A single per-tool total would have concealed the shape of the live data — 216 of
    296 measurable pairs were `list_knowledge -> list_knowledge`. Keeping the second
    tool means a reader can see that concentration and judge it, instead of the metric
    quietly deciding on their behalf by excluding the cell.

    The three ``disjoint_*`` columns are one tri-state, not two booleans and a spare:
    overlap is unknowable for tools that record no identifiers (AM-2.2), and folding
    unknown into false would report a measurement nobody made.
    """

    __tablename__ = "search_followup_daily"

    id: Mapped[int] = mapped_column(BigInteger, autoincrement=True, primary_key=True)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    first_tool: Mapped[str] = mapped_column(Text, nullable=False)
    second_tool: Mapped[str] = mapped_column(Text, nullable=False)
    followups: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    disjoint_true: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    disjoint_false: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    disjoint_unknown: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )

    __table_args__ = (
        Index(
            "uq_search_followup_daily",
            "day",
            "company_id",
            "first_tool",
            "second_tool",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_search_followup_daily_day", "day", "company_id"),
    )
