from __future__ import annotations

import enum
from datetime import datetime
from uuid import uuid4

from ai_council_shared.forge_providers import LOCAL_PROVIDER, auth_method_check_sql
from ai_council_shared.forge_providers import provider_check_sql as forge_provider_check
from ai_council_shared.ticket_providers import provider_check_sql
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
)


class Base(DeclarativeBase):
    """Base class for all models."""

    type_annotation_map = {
        dict: JSONB,
    }


class AnalysisStatus(enum.Enum):
    """Analysis job statuses."""

    PENDING = "pending"
    PARSING = "parsing"
    ANALYZING = "analyzing"
    STORING = "storing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


#: A repository is on a forge or on disk (ADR-213: the forges are one list).
_PROJECT_PROVIDER_CHECK = forge_provider_check(extra=(LOCAL_PROVIDER,))


class Project(Base):
    """Project for analysis.

    After migration 008 (T2.1, ADR-024/ADR-025) projects are identified by
    their ``canonical_url`` rather than a local filesystem ``repository_url``.
    Legacy rows retain ``provider='local'`` with a synthesised
    ``local://<id>`` canonical URL; new forge-origin rows carry the forge's
    repository URL and ``provider_project_id``.

    ADR-046 (multi-repo, migration 033): repository identity moves to the
    ``repositories`` child table (0..N per project). The scalar repo columns
    below (``repository_url``, ``default_branch``, ``provider``,
    ``provider_project_id``, ``canonical_url``, ``last_polled_sha``,
    ``local_clone_path``, ``last_batch_sha``) are DEPRECATED: during the
    transition they mirror the project's first repository so not-yet-migrated
    readers keep working; they are dropped in roadmap task M8.1. New code
    must read/write ``repositories``.
    """

    __tablename__ = "projects"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled to the default
    # company in phase 1.4. Cross-service ref by value to ``companies.id`` (no FK).
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    languages: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    settings: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # ADR-046 (M8.1.b): the repo-identity columns (repository_url,
    # provider, provider_project_id, canonical_url, default_branch,
    # last_polled_sha) were DROPPED in migration 036 — identity lives on
    # the ``repositories`` rows and the wire fields are derived from the
    # first repository at proto-conversion time.

    # Council-side clone path (migration 014 / T2.5.a, ADR-024). NULL until
    # the orchestrator's ``clone_or_pull_repo`` activity (T2.5.c) clones the
    # project's main branch locally. ``provider='local'`` rows keep this NULL
    # and continue to use ``repository_url`` as the on-host filesystem path.
    local_clone_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    # Nightly batch dedup watermark (migration 022 / T11.3.b, ADR-027). NULL =
    # "never batched" → the nightly sweep never skips (first run is a full run);
    # stamped with the analysed head SHA + timestamp ONLY on a successful batch
    # run. The sweep skips a project when ``last_polled_sha == last_batch_sha``.
    # ``last_batch_at`` also feeds the T11.4 "Metrics as of X" UI banner.
    last_batch_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_batch_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # Merge-request watching (migration 057, review plan Step 6). ONE column
    # carrying two facts that cannot disagree: NULL means nobody asked for this
    # project's merge requests to be reviewed, and a timestamp means somebody
    # did — AT that moment.
    #
    # **The timestamp is the watermark, and that is the whole reason it is not a
    # boolean.** Enabling on a repository with a hundred open merge requests
    # must not queue a hundred reviews; the sweep considers only requests opened
    # after this instant. A boolean plus a separate watermark would be two
    # fields that can disagree — "watching since a moment nobody enabled it" —
    # and there is no honest value to write into the second when the first is
    # flipped by hand.
    #
    # **A COLUMN rather than a key in `settings` (ADR-035), unlike
    # `analysis_sources`.** That precedent is right for config read per project
    # while analysing one; this is read by a LISTING across every project on
    # every sweep fire, which is the shape `last_polled_sha` already established.
    # A JSONB predicate would work and would not index.
    mr_watch_enabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

    # A deletion or clear asked for and not finished (ADR-180, migration 070). The
    # orchestrator's purge workflow does the work; these say to everyone else that the
    # project is going away, and — in ``purge_error`` — which step ran out, for a person to
    # read and retry. ``purge_kind`` NULL means no purge; its moment is set with it (CHECK).
    purge_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    purge_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    purge_requested_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    purge_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # What the last finished clear deleted and kept (``ProjectClearOutcome``'s fields, with
    # ``finished_at`` as ISO-8601). NULL: never cleared — not a clear that removed nothing.
    last_clear: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Relationships
    # ADR-041: a project always has an owner (the creating user) — required at
    # the create_project chokepoint + DB NOT NULL (migration 030). ``ondelete``
    # is intentionally left at NO ACTION: under soft-delete-only (phase 10.2 descope)
    # users are never hard-deleted, so the FK never blocks.
    owner_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id"),
        nullable=False,
    )
    owner: Mapped[User] = relationship(back_populates="projects")
    analysis_jobs: Mapped[list[AnalysisJob]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )
    repositories: Mapped[list[Repository]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="Repository.created_at",
    )


class Repository(Base):
    """Git repository belonging to a project (ADR-046, migration 033).

    A project contains 0..N repositories. ``name`` doubles as the on-disk
    directory name under the project root (``/clones/<project_id>/<name>``,
    VM task dirs) and is IMMUTABLE after creation — renaming would re-key
    every path-bearing FQN; the supported flow is remove + add.

    ``canonical_url`` is globally unique: one repository cannot belong to
    two projects (accepted ADR-046 limitation, mirrors the legacy
    ``projects.canonical_url`` constraint it supersedes).
    """

    __tablename__ = "repositories"

    __table_args__ = (
        CheckConstraint(
            _PROJECT_PROVIDER_CHECK,
            name="ck_repositories_provider",
        ),
        UniqueConstraint("canonical_url", name="uq_repositories_canonical_url"),
        UniqueConstraint("project_id", "name", name="uq_repositories_project_name"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Directory name under the project root; filesystem-safe slug
    # (see ``repo_slug.slugify_repo_name``). Immutable after creation.
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Human-written "what is this repo" — feeds the generated multi-repo
    # intro files (CLAUDE.md/AGENTS.md/GEMINI.md) for the worker and bridge.
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    provider: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'local'"),
    )
    canonical_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    provider_repo_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    default_branch: Mapped[str] = mapped_column(String(255), default="main")
    # provider='local' only: path under the projects mount the repo symlink
    # points at (host live tree, keeps hook-driven incremental reanalysis).
    local_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    # Per-repo watermarks (supersede the project-level ones, ADR-046 §3.5).
    last_polled_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_batch_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    # Commit-poll backoff (migration 063). A repository the forge refuses —
    # deleted, renamed, access revoked — used to be asked at the sweep's own
    # cadence forever: 288 refusals a day for one repository, measured on
    # production 2026-09-14. Swallowing the refusal stays deliberate; these
    # columns are what the swallow now leaves behind.
    #
    # Reset by ANY successful poll, including one that finds no new commits:
    # the question is "can we reach it", not "did anything change".
    poll_consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0"),
    )
    # When the sweep may ask again. NULL = now, which is what every pre-063 row
    # reads as and what a success writes. Derived from the counter by
    # ``state_service.poll_backoff.next_poll_delay``.
    poll_next_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # The forge's own words, for the project's repository settings. Without it
    # the only surface naming the cause is an orchestrator log line no operator
    # has.
    poll_last_error: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("''"),
    )

    project: Mapped[Project] = relationship(back_populates="repositories")


class ProjectFriendship(Base):
    """Symmetric "friendly projects" link between two projects (migration 037).

    Friendship is an UNORDERED pair: if A is friendly with B then B is friendly
    with A. That symmetry is structural rather than maintained by two mirrored
    rows — a single row stores the pair under the canonical ordering
    ``project_a_id < project_b_id`` (``ck_project_friendships_ordered``), so
    the two directions cannot drift and the composite primary key doubles as
    the duplicate guard.

    Both sides cascade on project delete. Cross-company friendships are
    rejected at the servicer (the tenancy check has no place in the schema:
    ``projects.company_id`` is nullable and carries no FK).
    """

    __tablename__ = "project_friendships"

    __table_args__ = (
        CheckConstraint(
            "project_a_id < project_b_id",
            name="ck_project_friendships_ordered",
        ),
        Index("ix_project_friendships_b", "project_b_id"),
    )

    project_a_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    project_b_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class AnalysisJob(Base):
    """Project analysis job."""

    __tablename__ = "analysis_jobs"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        # ``ondelete="CASCADE"``: a hard-deleted project (admin Danger Zone)
        # must not leave orphan analysis_jobs that block the parent's
        # ``DELETE FROM projects``. The DB-level cascade fires regardless
        # of whether the deleter goes through the ORM or a raw DELETE.
        # Migration 016 backfills this on existing databases.
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[AnalysisStatus] = mapped_column(
        Enum(AnalysisStatus),
        default=AnalysisStatus.PENDING,
    )
    current_layer: Mapped[str | None] = mapped_column(String(50), nullable=True)
    progress_percent: Mapped[int | None] = mapped_column(default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # ADR-046 (M3.2, migration 034): ``{repo_name: head_sha}`` snapshot of
    # every repository head as analysed by this job. NULL for legacy jobs
    # and zero-repo projects.
    repo_heads: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Migration 076 (ADR-203): ``{repo_name: {sha, subject, committed_at}}`` — the commit each
    # repository stood on as the run STARTED, written by its "parsing" update. NULL: a job older
    # than the column, or a run that stopped before its clone — "commit not recorded".
    commits: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Migration 073: what the run tells its reader that is NOT a failure — a JSON array of
    # strings. Never decides the job's status; that is `error_message`'s job alone. NULL for
    # jobs written before the column existed, read as "no notices".
    notices: Mapped[list | None] = mapped_column(JSONB, nullable=True)

    # Job metadata
    commit_sha: Mapped[str | None] = mapped_column(String(40), nullable=True)
    layers_config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    result_summary: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    # Temporal workflow ID for tracking
    workflow_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    # Relationships
    project: Mapped[Project] = relationship(back_populates="analysis_jobs")


class User(Base):
    """System user."""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="user")
    is_active: Mapped[bool] = mapped_column(default=True)
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Relationships
    projects: Mapped[list[Project]] = relationship(back_populates="owner")
    api_keys: Mapped[list[APIKey]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )


class APIKey(Base):
    """API key for authentication."""

    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(8), nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True)
    # ADR-041 phase 4.3: the company (tenant) this key is scoped to. NULL for legacy
    # keys minted before tenant binding (→ no tenant context, admin bypass only).
    company_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False), nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Relationships
    user: Mapped[User] = relationship(back_populates="api_keys")


class AuditLog(Base):
    """Durability audit log for convention/knowledge/draft mutations (ADR-023).

    Every mutation performed by graph-service emits a row here via the
    ``RecordAudit`` gRPC RPC. Postgres WAL then protects the history
    independently of Neo4j — this is the third pillar of the durability
    strategy, complementing nightly backups and APOC export-on-mutation.
    """

    __tablename__ = "audit_log"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        Index("ix_audit_entity", "entity_type", "entity_id"),
        Index("ix_audit_project_at", "project_id", "at"),
        Index("ix_audit_actor_at", "actor_id", "at"),
        Index("ix_audit_at", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(512), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_before: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    payload_after: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


_FORGE_PROVIDER_CHECK = forge_provider_check()
# ``forge_installation`` holds GitHub App installations only. Its CHECK predates the forge
# list and still admits ``gitlab``; no forge connected any other way writes a row there,
# so it is NOT derived from the list — widening it would admit rows nothing can mean.
_FORGE_INSTALLATION_PROVIDER_CHECK = "provider IN ('gitlab', 'github')"
# Superset for the shared OAuth token / state nonce tables: forge providers
# plus document-source providers (Google Drive). ``user_oauth_token`` and
# ``oauth_state`` are reused by BOTH the forge flow and the docsource flow, so
# their provider CHECK must admit every provider that mints an OAuth token.
_OAUTH_PROVIDER_CHECK = forge_provider_check(extra=("google_drive",))
# How the row's user connects (ADR-213): the set is ``CREDENTIAL_AUTH_METHODS``, and an
# ``oauth_app`` row must hold its application whole. Migration 078 writes both.
_FORGE_AUTH_METHOD_CHECK = auth_method_check_sql()
_FORGE_APPLICATION_IS_WHOLE = (
    "auth_method <> 'oauth_app' OR (client_id IS NOT NULL AND client_secret_enc IS NOT NULL)"
)
# Document-source OAuth-app credential providers (docsource_credential table).
_DOCSOURCE_PROVIDER_VALUES = "('google_drive')"


class UserOAuthToken(Base):
    """OAuth tokens per user per forge provider (ADR-024).

    Composite PK ``(user_id, provider)`` matches the natural refresh pattern:
    an OAuth refresh is a single row-level locked UPDATE rather than a fetch +
    replace.  Token columns store ciphertext bytes — the DB never sees the
    plaintext token; encryption is an application-layer concern in the
    forge-service (planned T1.2+).
    """

    __tablename__ = "user_oauth_token"
    forge_binding: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        CheckConstraint(
            _OAUTH_PROVIDER_CHECK,
            name="ck_user_oauth_token_provider",
        ),
    )

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    access_token_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    refresh_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    scopes: Mapped[list[str]] = mapped_column(
        ARRAY(String),
        nullable=False,
        server_default=text("'{}'::text[]"),
    )
    # The account the forge says this token belongs to, when it was asked (migration 078):
    # Bitbucket Data Center names it in ``X-AUSERNAME``, and git pushes under it.
    account_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The login a PASTED token is presented with, when the forge wants one (migration 080):
    # Bitbucket Cloud signs an API token with the Atlassian account email. ``None`` for every
    # token presented alone — OAuth, a Data Center HTTP access token.
    token_login: Mapped[str | None] = mapped_column(String(320), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class ForgeCredential(Base):
    """How one user connects one forge: their own OAuth application, or a token they pasted.

    ``auth_method`` says which (ADR-213, migration 078). For ``oauth_app`` the row holds the
    application — its public ``client_id`` and the Fernet-encrypted ``client_secret_enc``; for
    ``personal_token`` it holds only the instance, and the token itself lives in
    :class:`UserOAuthToken` beside it like any token the forge issued.

    Each user registers their OWN forge OAuth application; Council stores its
    public ``client_id`` and the Fernet-encrypted ``client_secret_enc``. Keyed
    on the same composite PK ``(user_id, provider)`` as :class:`UserOAuthToken`
    so an application and the token it issued are inseparable — rotating the app
    (this row) is what forces a reconnect (the token row).

    ``base_url`` — the instance that ISSUED the application — lives here too,
    because a GitLab OAuth app exists inside one instance and its ``client_id``
    means nothing on another: they are one unit. It used to be a single
    deployment-wide ``system_config`` row, which had two consequences worth
    remembering. An admin editing that one field silently invalidated every
    user's application, discovered only at their next authorize. And nothing
    could check that an application actually belonged to the configured
    instance, because the pairing was not representable. Migration 044 moved
    the value in and dropped the global key (ADR-041 multi-instance).

    Required for ``provider='gitlab'``; NULL for ``'github'``, whose App
    installation model stays deployment-level in ``system_config``.
    """

    __tablename__ = "forge_credential"
    forge_revision: Mapped[str] = mapped_column(UUID(as_uuid=False), server_default=func.gen_random_uuid())

    # Company tenancy (ADR-041) — nullable, mirrors ``user_oauth_token``.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        CheckConstraint(
            _FORGE_PROVIDER_CHECK,
            name="ck_forge_credential_provider",
        ),
        CheckConstraint(_FORGE_AUTH_METHOD_CHECK, name="ck_forge_credential_auth_method"),
        CheckConstraint(
            _FORGE_APPLICATION_IS_WHOLE, name="ck_forge_credential_application_is_whole",
        ),
    )

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    auth_method: Mapped[str] = mapped_column(String(32), nullable=False, server_default="oauth_app")
    client_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    client_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # Not a secret — it is the address of a forge, printed in every authorize
    # URL — so it is stored in the clear and shown back to its owner.
    base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class DocSourceCredential(Base):
    """Per-user Google document-source OAuth-application credentials (ADR-055).

    The document-source analogue of :class:`ForgeCredential`: each user
    registers their OWN Google OAuth application (``client_id`` public +
    ``client_secret_enc`` Fernet). Keyed on the same composite PK
    ``(user_id, provider)`` (provider = "google_drive") as the reused
    :class:`UserOAuthToken`, so the app and the token it issued stay
    inseparable — rotating this row forces a reconnect. Encryption uses the
    same ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` set as ``forge_credential`` /
    ``system_config`` (the shared ``SystemConfigCipher``).
    """

    __tablename__ = "docsource_credential"

    # Company tenancy (ADR-041) — nullable, mirrors ``forge_credential``.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        CheckConstraint(
            f"provider IN {_DOCSOURCE_PROVIDER_VALUES}",
            name="ck_docsource_credential_provider",
        ),
    )

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(255), nullable=False)
    client_secret_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class ProjectDocumentSource(Base):
    """A Google Drive folder bound to a project (ADR-055).

    A project owner binds one or more Drive folders to a project; each binding
    is a durable row with its own ``owner_id`` (whose Google token the
    background poll runs under) and its own poll state. Distinct from the JSONB
    analysis-source opt-in — document sources are first-class rows because each
    has an owner and independent polling status.
    """

    __tablename__ = "project_document_source"

    __table_args__ = (
        CheckConstraint(
            f"provider IN {_DOCSOURCE_PROVIDER_VALUES}",
            name="ck_project_document_source_provider",
        ),
        Index("ix_project_document_source_project_id", "project_id"),
        Index("ix_project_document_source_enabled", "enabled"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    folder_id: Mapped[str] = mapped_column(String(255), nullable=False)
    folder_name: Mapped[str] = mapped_column(String(512), nullable=False, server_default="")
    # Whose Google token the background poll runs under. SET NULL on owner
    # deletion (the sweep then skips the binding until an owner is reassigned).
    owner_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true"),
    )
    last_polled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    last_poll_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="",
    )
    last_poll_error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )


class ProjectMrReviewWatermark(Base):
    """Which head of which merge request a review has already been dispatched for.

    **What it does NOT record: that the sweep looked and found nothing.** That is a
    fact about a sweep RUN, not about a merge request, and storing it here would
    invent rows for MRs that do not exist. Keeping the two apart is the shape
    `branch_sync_run` had to separate after 196 of ~200 of its error rows turned
    out to be "this project has no repositories" rather than a failed pass.

    The `last_polled_sha` of the MR sweep (step 6). `head_sha` is the comparison
    key rather than `updated_at` because an MR moves for reasons a review does not
    care about — a title, a label, a comment — and the head is the only value that
    answers "is there different code to judge". It arrives in the forge's LIST
    response, so the comparison costs no extra call.

    A row is written AFTER the review is dispatched, never before: a crash between
    the two then re-dispatches on the next tick (wasteful, self-correcting) instead
    of leaving the head reviewed-in-the-record and unreviewed in fact.
    """

    __tablename__ = "project_mr_review_watermark"

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    repo_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    #: The forge's own id for the merge request. `number` is display; this pair
    #: survives a rename or a transfer.
    provider_mr_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    reviewed_head_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    review_run_id: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="",
    )
    dispatched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


#: How a review request ended (ADR-184); ``None`` is an OPEN request.
REVIEW_REQUEST_DISPATCHED = "dispatched"
REVIEW_REQUEST_REFUSED = "refused"
REVIEW_REQUEST_EXPIRED = "expired"
REVIEW_REQUEST_CLOSURES = (
    REVIEW_REQUEST_DISPATCHED, REVIEW_REQUEST_REFUSED, REVIEW_REQUEST_EXPIRED,
)


class ReviewRequest(Base):
    """A person's request to review one line, kept until a run starts (ADR-184).

    **What it does NOT do: start anything.** It is the record the MR sweep serves — the sweep asks
    review-service for the run and settles the row with the answer. A press that started a run at
    once closes it at once; one that could not (the line is not analysed yet) leaves it open.

    One OPEN request per line (partial unique index on the line where ``closed_at IS NULL``): a
    second press refreshes it, a press after it closed opens a new row. Closed rows stay as the
    record; the page shows the last one for a day.
    """

    __tablename__ = "review_request"
    __table_args__ = (
        CheckConstraint(
            "closed_because IS NULL OR closed_because IN ('dispatched', 'refused', 'expired')",
            name="ck_review_request_closed_because",
        ),
        CheckConstraint(
            "(closed_at IS NULL) = (closed_because IS NULL)",
            name="ck_review_request_closed_together",
        ),
        Index(
            "ux_review_request_open_line", "project_id", "repo_id", "branch",
            unique=True, postgresql_where=text("closed_at IS NULL"),
        ),
        Index(
            "ix_review_request_open_oldest", "requested_at",
            postgresql_where=text("closed_at IS NULL"),
        ),
        Index("ix_review_request_line_closed", "project_id", "repo_id", "branch", "closed_at"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("projects.id", ondelete="CASCADE"), nullable=False,
    )
    repo_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False,
    )
    branch: Mapped[str] = mapped_column(String(512), nullable=False)
    #: Who pressed. No foreign key: a user deactivated since does not unmake the ask.
    requested_by: Mapped[str] = mapped_column(String(64), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: How many times the sweep asked review-service for it.
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_answer: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    last_reason: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    last_tried_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_because: Mapped[str | None] = mapped_column(String(16), nullable=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")


class ProjectArchive(Base):
    """The knowledge and conventions of a deleted project, as its export bundle (ADR-180).

    **What it does NOT hold:** the analysis. A re-analysis rebuilds that from the code; what
    nothing can rebuild is what people and agents wrote, and that is what this keeps. Review
    verdicts, options and tickets are not in the export bundle (ADR-023) and are not here.

    No foreign key on ``project_id``: the row it names is deleted right after the archive is
    written (a deletion), or never existed (an orphan the sweep found). ``reason`` says which.
    """

    __tablename__ = "project_archives"

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(UUID(as_uuid=False), nullable=False)
    project_name: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    archived_by: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    reason: Mapped[str] = mapped_column(String(16), nullable=False)
    archived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    bundle: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    #: Stored beside the bundle so a listing can show the size without loading the bytes.
    bundle_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    knowledge_entries: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    conventions: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class OrphanSweep(Base):
    """The orphan-data sweep's last look (ADR-180, migration 070): one row, replaced each time.

    **What it does NOT hold: history, or a decision.** It is the report a person reads before
    purging anything; the purge re-checks every condition at the moment it is asked for, so a
    report that has aged cannot delete what has since come back to life.
    """

    __tablename__ = "orphan_sweep"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    swept_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failure: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    scopes_seen: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    live_projects: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    orphans: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")


class VectorReconcile(Base):
    """One pass of the vector index reconcile (ADR-191, migration 074).

    **What it does NOT hold: a history.** A pass writes its row and removes every row that is
    neither the latest pass nor the latest that removed something — the two System Health reads:
    whether the reconcile runs and how its last pass ended, and what it last cleaned. Without the
    second, an hour after 38 orphans went the page would say "0 removed" and nobody could learn
    that anything had ever been cleaned.
    """

    __tablename__ = "vector_reconcile"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failure: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Points removed across every collection — what "the latest pass that removed something" asks.
    removed: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    collections: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")


class ProjectMrSweep(Base):
    """The MR sweep's last look at one project (ADR-147, migration 066).

    **What it does NOT hold: history.** Each look replaces the row; a past tick lives
    only in Temporal. The question this answers — "is merge-request review working
    here now" — needs the latest look, and a journal row per tick would be ~288 rows a
    day per watched project for it.

    ``interval_seconds`` is the sweep's OWN statement of how often it looks, so the
    reader can tell a quiet project from a sweep that stopped without assuming a
    cadence; 0 means the sweep did not say. ``failure`` is why the pass over this
    project stopped before it looked at everything, empty when it finished — a
    project with no repositories is a look that finished, not a failure.
    """

    __tablename__ = "project_mr_sweep"

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    swept_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    interval_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    failure: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class ProjectMrSweepRepository(Base):
    """What the last look that reached a repository could do with it (ADR-147).

    ``state`` is a lower-cased ``MrSweepRepositoryState`` name — ``read``,
    ``unreadable``, ``no_forge`` — converted through the proto enum on both the write
    and the read, so no second copy of the vocabulary lives here.

    ``open_merge_requests`` is NULL unless the forge was read: "could not ask" and
    "has no forge" have no count, and a 0 there would read as "asked, none open".
    """

    __tablename__ = "project_mr_sweep_repository"

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    repo_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    cause: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    open_merge_requests: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capped: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ProjectMrSweepMergeRequest(Base):
    """One open merge request of a READ repository, and what the last look did (ADR-147).

    ``outcome`` is a lower-cased ``MrSweepOutcome`` name, converted through the proto
    enum like ``ProjectMrSweepRepository.state``.

    **Not the watermark.** Whether a review was ever dispatched, for which head and
    under which run, is ``ProjectMrReviewWatermark``'s answer; the reader joins the two
    rather than copying it here, so the two cannot disagree about a dispatch.
    """

    __tablename__ = "project_mr_sweep_merge_request"

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    repo_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        primary_key=True,
    )
    provider_mr_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    title: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    source_branch: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    head_sha: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    web_url: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    cause: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DocumentSourceFile(Base):
    """Per-document fingerprint watermark for a bound folder (ADR-055).

    The ``last_polled_sha`` equivalent for documents: the last-seen content
    fingerprint plus ingest status. Composite PK ``(source_id, file_id)`` — one
    row per document per binding. Change detection compares the current Drive
    fingerprint against ``fingerprint`` here.
    """

    __tablename__ = "document_source_file"

    __table_args__ = (
        Index("ix_document_source_file_source_id", "source_id"),
    )

    source_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("project_document_source.id", ondelete="CASCADE"),
        primary_key=True,
    )
    file_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    name: Mapped[str] = mapped_column(String(512), nullable=False, server_default="")
    modified_time: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # "pending" | "ingested" | "failed" | "stale" (source doc deleted/unshared).
    ingest_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending",
    )
    ingest_error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    last_ingested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


class DocumentIngestRun(Base):
    """One append-only ingest-journal row (ADR-055), surfaced in the UI.

    Records the outcome of feeding one document through the ingest agent: how
    many knowledge entries it wrote, or the error if it failed/was skipped.
    """

    __tablename__ = "document_ingest_run"

    __table_args__ = (
        Index("ix_document_ingest_run_source_id", "source_id"),
        Index("ix_document_ingest_run_started_at", "started_at"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4()),
    )
    source_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("project_document_source.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_id: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    file_name: Mapped[str] = mapped_column(String(512), nullable=False, server_default="")
    # "ingested" | "failed" | "skipped"
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    entries_written: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Did the run that produced this row need a second pass to report a usable summary?
    # NULLABLE on purpose: a row written before this column existed has no measurement, and
    # NULL says that. ``False`` would claim "measured, no correction needed" for the whole
    # history — the fabricated fact migration 007 declined to write for ``result_fingerprint``.
    corrected: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Passes the run cost. The price beside the signal; a count alone cannot tell a working
    #: self-correction from a broken one, since both read 2.
    #: Tools the agent reached for and did not get (ADR-055). Empty is the ordinary
    #: case; a name here says an unattended job wanted a capability its allowlist does
    #: not grant, and the admin System Health page reads it across both journals.
    #:
    #: NULLABLE, exactly like ``corrected`` next to it. NULL means the run predates the
    #: measurement; ``[]`` means the runner looked and nothing was refused. Collapsing
    #: those into one empty list is what made the admin panel claim, on its first live
    #: load, that 104 unmeasured historical runs had all been given what they asked for.
    refused_tools: Mapped[list[str] | None] = mapped_column(
        ARRAY(String), nullable=True,
    )
    attempts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )




class TicketCredential(Base):
    """Per-user ticket-system credentials (ADR-056, ADR-173).

    The ticketing analogue of :class:`DocSourceCredential`, but a tracker is read
    with a per-user secret rather than an OAuth application: each user pastes their
    OWN key — a Redmine API key, a GitHub personal access token, a Jira API token —
    Fernet-encrypted into ``api_key_enc``, plus the ``base_url`` of the tracker's API
    and, where the tracker asks for one, the ``account`` it signs in as. Keyed on the
    composite PK ``(user_id, provider)``; the providers are
    ``ai_council_shared.ticket_providers``. Encryption uses the same
    ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` set as ``forge_credential`` /
    ``docsource_credential`` (the shared ``SystemConfigCipher``). Unlike the
    OAuth model there is no reused token table — the key IS the credential.
    """

    __tablename__ = "ticket_credential"

    # Company tenancy (ADR-041) — nullable, mirrors ``docsource_credential``.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        # The provider set is the shared list, not a copy of it (ADR-173); the
        # migration that writes it to the database is compared against the same
        # list by tests/unit/test_shared/test_ticket_providers_are_one_list.py.
        CheckConstraint(provider_check_sql(), name="ck_ticket_credential_provider"),
    )

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    api_key_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    base_url: Mapped[str] = mapped_column(String(512), nullable=False, server_default="")
    # Who the secret signs in as, for a tracker that asks for it beside the secret — the
    # Atlassian account's email for Jira Cloud (migration 077). "" for the rest. Not a secret.
    account: Mapped[str] = mapped_column(String(320), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class ProjectTicketSource(Base):
    """A tracker project bound to an AI Council project (ADR-056, ADR-173).

    Ticketing analogue of :class:`ProjectDocumentSource`. A project owner binds
    one or more tracker projects — a Redmine project, a GitHub repository's
    issues; each binding is a durable row with its own ``owner_id`` (whose key
    the background poll runs under) and its own poll state. ``sync_cursor`` is
    the ISO-8601 ``updated_on`` watermark driving the incremental ``since``
    filter on the next poll pass; ``import_since`` is the oldest ``updated_on``
    the binding imports at all (ADR-174).

    What a binding cannot be: a second ID SPACE in one project. Every reader finds
    a ticket by ``(project, external_id)``, so a project reads its tickets from one
    Redmine server (any number of its projects) or one GitHub repository — two
    repositories both have an issue #1. ``StateRepository.add_project_ticket_source``
    refuses such a binding; see ``ai_council_shared.ticket_providers.id_space``.
    """

    __tablename__ = "project_ticket_source"

    __table_args__ = (
        CheckConstraint(provider_check_sql(), name="ck_project_ticket_source_provider"),
        Index("ix_project_ticket_source_project_id", "project_id"),
        Index("ix_project_ticket_source_enabled", "enabled"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    # The tracker's API address (the binding's own copy — a poll runs against
    # this, independent of the credential's base_url).
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    # The tracker's project: a Redmine project key or numeric id, a GitHub
    # ``owner/repo`` — the docsource ``folder_id`` analog.
    project_identifier: Mapped[str] = mapped_column(String(255), nullable=False)
    # Whose tracker key the background poll runs under. SET NULL on owner
    # deletion (the sweep then skips the binding until an owner is reassigned).
    owner_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true"),
    )
    # ISO-8601 ``updated_on`` watermark for the incremental ``since`` filter.
    sync_cursor: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="",
    )
    # The oldest ``updated_on`` this binding imports (ADR-174). NULL is the whole
    # history — a statement, not an unknown: it is what every binding made before
    # the horizon existed imported, and what a person picks as "all history".
    # A poll starts from ``max(sync_cursor, import_since)``; moving the horizon
    # EARLIER than the cursor rewinds the cursor (the older tickets are fetched),
    # moving it later removes nothing already imported.
    import_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # ``{status_id: "open"|"awaiting_acceptance"|"done"|"rejected"}`` — what this
    # installation's tracker statuses MEAN (ADR-112). Keyed by numeric status id so a
    # rename in the tracker cannot unmap a status the operator already classified.
    # ``{}`` is the honest default rather than NULL: there is nothing to measure here,
    # so "the operator has classified nothing" is a complete statement, and every
    # ticket under it falls back to the tracker's own ``is_closed`` bit — marked as
    # the tracker's answer, never as this installation's.
    status_mapping: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb"),
    )
    last_polled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    last_poll_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="",
    )
    last_poll_error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # The reading the last poll read the tracker with (ADR-173). NULL until a poll says, and
    # until then the count of records waiting to be read again is unknown — not zero.
    reading_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )


class TicketRecord(Base):
    """Per-ticket fingerprint watermark for a bound tracker project (ADR-056).

    Ticketing analogue of :class:`DocumentSourceFile`: the last-seen content
    fingerprint plus distill status for one issue. Composite PK
    ``(source_id, external_id)`` — one row per issue per binding. Change
    detection compares the current ticket fingerprint against ``fingerprint``.

    A binding can hold hundreds of thousands of these (keycloak/keycloak alone had
    20 544 issues on 2026-09-28), so a sweep reads them by SLICE, never whole
    (ADR-174): the ids of one listing page, the oldest pending, the recently
    distilled. The two indexes below serve the last two.
    """

    __tablename__ = "ticket_record"

    __table_args__ = (
        Index("ix_ticket_record_source_id", "source_id"),
        # "The oldest N pending of this binding" — the re-arm's slice.
        Index(
            "ix_ticket_record_source_status_updated",
            "source_id", "distill_status", "updated_on",
        ),
        # "Distilled since T" — the reconcile window.
        Index(
            "ix_ticket_record_source_distilled_at",
            "source_id", "last_distilled_at",
        ),
        # "The oldest N an older reading wrote" — the re-read slice (ADR-173).
        Index(
            "ix_ticket_record_source_reading_updated",
            "source_id", "reading_version", "updated_on",
        ),
    )

    source_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("project_ticket_source.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # The tracker's id for the issue (a Redmine issue id, a GitHub issue number) —
    # the docsource ``file_id`` analog.
    external_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    # ticket_content_hash — change detection watermark.
    fingerprint: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    subject: Mapped[str] = mapped_column(String(512), nullable=False, server_default="")
    updated_on: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # "pending" | "distilled" | "failed" | "stale" (ticket deleted/unshared).
    distill_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending",
    )
    distill_error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # FQN of the distilled knowledge entry.
    knowledge_fqn: Mapped[str] = mapped_column(
        String(512), nullable=False, server_default="",
    )
    # FQN of the ``:Ticket`` graph node.
    graph_fqn: Mapped[str] = mapped_column(
        String(512), nullable=False, server_default="",
    )
    last_distilled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # Which reading of the tracker produced ``fingerprint`` — the ticketing adapter's
    # ``reading_version`` (ADR-173). The sweep reads again the records below the version the
    # adapter reads with now; every row written before 071 is each provider's first, 0.
    reading_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )


class TicketIngestRun(Base):
    """One append-only ticket-distill-journal row (ADR-056), surfaced in the UI.

    Ticketing analogue of :class:`DocumentIngestRun`. Records the outcome of
    distilling one Redmine issue: how many knowledge entries it wrote, or the
    error if it failed/was skipped.
    """

    __tablename__ = "ticket_ingest_run"

    __table_args__ = (
        Index("ix_ticket_ingest_run_source_id", "source_id"),
        Index("ix_ticket_ingest_run_started_at", "started_at"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4()),
    )
    source_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("project_ticket_source.id", ondelete="CASCADE"),
        nullable=False,
    )
    external_id: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    ticket_subject: Mapped[str] = mapped_column(
        String(512), nullable=False, server_default="",
    )
    # "distilled" | "failed" | "skipped"
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    entries_written: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    error: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Did the run that produced this row need a second pass to report a usable summary?
    # NULLABLE on purpose: a row written before this column existed has no measurement, and
    # NULL says that. ``False`` would claim "measured, no correction needed" for the whole
    # history — the fabricated fact migration 007 declined to write for ``result_fingerprint``.
    corrected: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Passes the run cost. The price beside the signal; a count alone cannot tell a working
    #: self-correction from a broken one, since both read 2.
    #: Tools the agent reached for and did not get (ADR-055). Empty is the ordinary
    #: case; a name here says an unattended job wanted a capability its allowlist does
    #: not grant, and the admin System Health page reads it across both journals.
    #:
    #: NULLABLE, exactly like ``corrected`` next to it. NULL means the run predates the
    #: measurement; ``[]`` means the runner looked and nothing was refused. Collapsing
    #: those into one empty list is what made the admin panel claim, on its first live
    #: load, that 104 unmeasured historical runs had all been given what they asked for.
    refused_tools: Mapped[list[str] | None] = mapped_column(
        ARRAY(String), nullable=True,
    )
    attempts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


class AgentImpedimentReport(Base):
    """An agent's own account of something it could not do (migration 059).

    ## What this is NOT

    It is not the counterpart of `refused_tools` on the ingest journals, and the
    difference decides how a reader must weigh the two. `refused_tools` is an
    OBSERVATION the runner makes about the agent — it names a tool that was
    reached for and withheld, and it cannot say why the agent wanted it or what it
    did next. A row here is a SENTENCE THE AGENT WROTE. It can be wrong, it can be
    self-serving, and it exists only where an agent chose to write it; what it can
    do, which observation cannot, is carry the reason and the workaround.

    Both feed one admin surface and stay distinguishable there on purpose: an
    operator who cannot tell "the runner saw a refusal" from "the agent says it was
    stuck" will trust the wrong one.

    ## Why the columns are NOT NULL here and NULLABLE on the journals

    The journals needed NULL to separate "nobody looked" from "looked, saw
    nothing", because a panel divides by the rows that could have answered. This
    table has no unmeasured population: a row exists because an agent wrote it, so
    an empty string means the agent left a field blank — a fact about the report,
    not about whether anyone measured.
    """

    __tablename__ = "agent_impediment_report"

    __table_args__ = (
        Index("ix_agent_impediment_report_reported_at", "reported_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4()),
    )
    reported_by: Mapped[str] = mapped_column(
        String(255), nullable=False, server_default="",
    )
    #: Deliberately NOT a foreign key. A report whose project could not be resolved
    #: is the most valuable kind — the agent could not reach what it needed — and an
    #: FK would reject exactly that row.
    project_id: Mapped[str] = mapped_column(
        String(36), nullable=False, server_default="",
    )
    subject: Mapped[str] = mapped_column(
        String(512), nullable=False, server_default="",
    )
    could_not: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    worked_around: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    would_unblock: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
    )


class ForgeInstallation(Base):
    """GitHub App installation records (ADR-024).

    GitLab deployments usually leave this table empty.  Each row is a
    distinct app-installation granted by a user to Council; ``repos`` holds
    the provider's pre-resolved repository list so that the UI does not need
    an extra round-trip to show the picker.
    """

    __tablename__ = "forge_installation"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        CheckConstraint(
            _FORGE_INSTALLATION_PROVIDER_CHECK,
            name="ck_forge_installation_provider",
        ),
        UniqueConstraint(
            "provider",
            "installation_id",
            name="uq_forge_installation_provider_install",
        ),
        Index("ix_forge_installation_user_id", "user_id"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    installation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    repos: Mapped[list] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class OAuthState(Base):
    """PKCE + CSRF state nonce for OAuth callback correlation (ADR-024).

    Created at ``/auth/forge/{provider}/start`` and consumed at the callback.
    ``consumed_at`` non-null protects against replay; a janitor purges by
    ``created_at`` to keep the table bounded.  ``pkce_verifier`` is nullable
    because GitHub App flow does not use PKCE.
    """

    __tablename__ = "oauth_state"
    __table_args__ = (
        CheckConstraint(
            _OAUTH_PROVIDER_CHECK,
            name="ck_oauth_state_provider",
        ),
        Index("ix_oauth_state_created_at", "created_at"),
    )

    state: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    pkce_verifier: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class ForgePushCredentialCache(Base):
    """Short-lived git-push credentials issued to VM agents (ADR-024).

    Composite PK ``(user_id, repo_id)`` — at most one live credential per
    user+repo at any time.  ``short_token_enc`` is ciphertext produced by
    forge-service; a janitor prunes rows by ``expires_at``.
    """

    __tablename__ = "forge_push_credential_cache"
    __table_args__ = (
        Index("ix_forge_push_credential_expires_at", "expires_at"),
    )

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    repo_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    short_token_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


_VM_ENROLLMENT_STATUS_VALUES = "('pending', 'online', 'offline', 'revoked')"


class DeveloperVM(Base):
    """Developer-owned VM enrolled via ``Settings → Developer VMs`` (T3.2, ADR-025).

    Tracks the lifecycle of the ``council-agent`` daemon on each VM:
    ``pending`` (token issued, agent not yet reported in) → ``online`` →
    ``offline`` → ``revoked`` (terminal; re-add creates a new row). The
    ``metadata`` JSONB column is a catch-all for install-script-reported
    fields so schema churn on the agent side doesn't require a migration.
    """

    __tablename__ = "developer_vm"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    # The companies whose members run tasks on the machine without a grant on it
    # (RN-D21, migration 083) — ``vm_company_storage``.
    shared_company_ids: Mapped[list[str]] = mapped_column(
        ARRAY(UUID(as_uuid=False)), nullable=False, server_default=text("'{}'"), default=list,
    )

    __table_args__ = (
        CheckConstraint(
            f"enrollment_status IN {_VM_ENROLLMENT_STATUS_VALUES}",
            name="ck_developer_vm_enrollment_status",
        ),
        Index("ix_developer_vm_user_id", "user_id"),
        Index("ix_developer_vm_last_seen_at", "last_seen_at"),
        # T10.4.c.0 — reverse-lookup ``which VM has this host?`` for ops
        # debugging + bulk-route migration queries.
        Index("ix_developer_vm_vm_host", "vm_host"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    enrollment_status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'pending'"),
    )
    first_connected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # ``metadata`` is reserved by SQLAlchemy's Declarative base, so the
    # Python attribute is ``vm_metadata`` — the column on the wire is
    # still named ``metadata`` per the roadmap schema.
    vm_metadata: Mapped[dict] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    # T10.4.c.0 — operator-managed network address for P10 Dev server
    # preview reverse-proxy.  Caddy on Council forwards
    # ``<task-id>.preview.<domain>:<port>`` to ``<vm_host>:<port>``.
    # NULL until operator populates (via VMs settings page in UI, install
    # script auto-detect in heartbeat — both deferred to T10.4.followup-b).
    # T10.4.c.2 orchestrator activity surfaces a clean "VM has no host
    # configured" error when start_dev_server is called on a VM with
    # vm_host=NULL.  Either a hostname (``vm-laptop.lan``) or IP literal
    # (``192.168.1.50``, ``[::1]``) — VARCHAR(255) accommodates both per
    # RFC 1035 §2.3.4 + IPv6 max 45 chars.
    vm_host: Mapped[str | None] = mapped_column(
        String(255), nullable=True,
    )
    # T-VMU — remote toolkit update tracking.  ``installed_bundle_id`` is
    # the content-derived bundle id the agent reports on every AgentHello
    # (sha256 over the wheel set); it's the EXACT identity compared with
    # the latest manifest to drive the UI "update available" badge.
    # NULL until the first agent handshake after this feature ships.  The
    # ``update_*`` columns track an in-flight / most-recent remote update
    # so the VMs UI can show a truthful status instead of a forever
    # spinner.  All nullable — existing rows backfill to NULL → UI shows
    # "unknown" until the agent reconnects.  No CHECK constraint on
    # ``update_status`` (mirrors the ``metadata`` churn philosophy — the
    # set of statuses is owned by the orchestrator workflow, not the DB).
    installed_bundle_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
    )
    agent_version: Mapped[str | None] = mapped_column(
        String(128), nullable=True,
    )
    update_status: Mapped[str | None] = mapped_column(
        String(32), nullable=True,
    )
    update_error: Mapped[str | None] = mapped_column(
        Text, nullable=True,
    )
    requested_bundle_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True,
    )
    toolkit_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    # --- Host resources, latest reading (migration 045) -------------------
    #
    # Flattened onto the VM row rather than read from the sample history,
    # because the VM LIST needs them and a list must not fan out into a
    # per-row query over a time series.
    #
    # All nullable, and ``resources_at`` is the discriminator: NULL means this
    # VM has never reported a reading (an agent predating 2026-08-10 resource
    # telemetry), which is a different fact from "0 %" and must never render as
    # one. A zero in the OTHER columns beside a non-NULL ``resources_at`` is a
    # genuine measurement — an idle box really does report 0 % CPU.
    cpu_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    mem_used_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    mem_total_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    disk_used_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    disk_total_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    resources_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class VMResourceSample(Base):
    """One host reading, kept for an hour at one a minute (migration 046).

    The latest reading lives on ``DeveloperVM``; this is the shape of the last
    hour, which is what says whether a full disk was sudden or a trend. Bounded
    small on purpose — a ~10 s heartbeat would otherwise write 8640 rows per VM
    per day. Both the one-a-minute throttle and the one-hour prune ride the
    write in ``VmHeartbeatStorage.update_developer_vm_last_seen``, so retention
    cannot silently stop running and there is no second component to deploy.
    """

    __tablename__ = "vm_resource_sample"
    __table_args__ = (
        Index("ix_vm_resource_sample_vm_time", "vm_id", "sampled_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    vm_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("developer_vm.id", ondelete="CASCADE"),
        nullable=False,
    )
    sampled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    # Nullable like their counterparts on DeveloperVM: a reporting VM can still
    # fail to read one metric, and NULL says "unknown" where 0 would invent a
    # measurement.
    cpu_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    mem_used_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    mem_total_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    disk_used_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    disk_total_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class VMAgentToken(Base):
    """JWT issuance ledger for agent tokens (T3.2, ADR-025).

    Revocation flips ``revoked_at`` — rows are never DELETEd so the audit
    trail survives. The UUID ``token_jti`` is the PK so revocation lookups
    are O(1). A janitor sweep can prune by ``expires_at`` for cleanup of
    long-expired rows (scheduled elsewhere).
    """

    __tablename__ = "vm_agent_token"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        Index("ix_vm_agent_token_vm_id", "vm_id"),
        Index("ix_vm_agent_token_user_id", "user_id"),
        Index("ix_vm_agent_token_expires_at", "expires_at"),
    )

    token_jti: Mapped[str] = mapped_column(String(128), primary_key=True)
    vm_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("developer_vm.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    scopes: Mapped[list[str]] = mapped_column(
        ARRAY(String),
        nullable=False,
        server_default=text("'{}'::text[]"),
    )
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


_TASK_STATUS_VALUES = (
    "('created', 'analyzing', 'active', 'submitted', "
    "'completed', 'abandoned', 'archived', 'deleted')"
)


class Task(Base):
    """Workspace per-task row (T4.1, ADR-025).

    One row per developer-scoped unit of work — a physically isolated git
    clone on a developer VM plus the AI-agent session attached to it. The
    ``status`` vocabulary extends ADR-025's canonical state machine with
    ``submitted`` for the post-push / pre-merge phase (P8.5, T1.9).
    """

    __tablename__ = "task"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        CheckConstraint(
            f"status IN {_TASK_STATUS_VALUES}",
            name="ck_task_status",
        ),
        # Mirrors migration 012's ``ck_task_mr_state`` — the vocabulary is
        # the four ``ForgeMRState`` values from forge.proto minus the
        # UNSPECIFIED zero. NULL is allowed (task pre-submission).
        CheckConstraint(
            "mr_state IS NULL OR mr_state IN ("
            "'open', 'merged', 'closed', 'locked'"
            ")",
            name="ck_task_mr_state",
        ),
        Index("ix_task_user_id", "user_id"),
        Index("ix_task_project_id", "project_id"),
        Index("ix_task_vm_id", "vm_id"),
        # Backs the ``task_mr_poll`` sweep (T1.9) and status-filtered scans.
        Index("ix_task_status", "status"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Nullable: a task can exist before its VM is selected/attached, or
    # outlive the VM row if the VM was hard-deleted (defensive — normally
    # VMs are revoked, not deleted).
    vm_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("developer_vm.id", ondelete="SET NULL"),
        nullable=True,
    )
    branch: Mapped[str] = mapped_column(String(255), nullable=False)
    # SHA of the branch tip at clone time. NULL until CloneRepo completes
    # (length 64 fits SHA-1 hex today and SHA-256 tomorrow).
    base_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Absolute path on the VM where the task clone lives, e.g.
    # ``/var/lib/council-agent/dev/task-<uuid>``. NULL until CloneRepo.
    stand_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    # AM-12.1: the agent's working note — "where am I, mid-task". Bounded by
    # `ai_council_shared.task_note`, not by the column type: a database-level cut would
    # truncate the agent's work silently, and the refusal has to explain itself instead.
    working_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Its age. AM-12.2 mixes the note into every session of the task, and a reader deciding
    # whether to trust "where we left off" needs to know how old it is.
    working_note_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'created'"),
    )
    backend_config: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    # --- MR tracking (migration 012, T1.9.a, ADR-024) ---
    # All NULL-able: a task is pre-submission for most of its life. P8.5
    # populates the first four after a successful ``ForgeAdapter.create_mr``;
    # the ``task_mr_poll`` sweep (T1.9.b) refreshes ``mr_state`` and stamps
    # ``mr_last_polled_at`` on every cycle.
    mr_provider_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mr_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    mr_web_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    mr_target_branch: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mr_last_polled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # --- Workspace chat session (P6.5, T6.10.e, migration 015) ---
    # Runner-side session id reported by the first ``session_started``
    # event of a workspace ``RunPrompt`` op.  Subsequent prompts carry
    # this verbatim so the runner resumes (claude ``--resume``, codex
    # thread continuation, gemini session re-attach).  NULL until the
    # first prompt completes; cleared back to NULL on re-clone (T2.6).
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # --- Mentor session for the mentor/worker dual-session flow (migration 026) ---
    # Runner-side session id for the MENTOR session, independent of
    # ``session_id`` (the worker). Each resumes separately. NULL until the
    # first mentor turn; cleared on re-clone.
    mentor_session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)

    # --- User-editable name (migration 017) ---
    # Optional human-readable label for the task; lets operators tell
    # several tasks on the same branch apart. NULL = never named — UI
    # renders "Untitled task" and falls back to project · branch in
    # lists / tabs / sidebar.
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)

    # --- Abandon / failure reason (migration 018) ---
    # Workflow-captured explanation for terminal failure states
    # (typically ``abandoned``). NULL for healthy tasks. Populated by
    # ``UpdateTaskState`` on the abandon path so the UI can render
    # "abandoned: bundle build: unknown branch 'main'" instead of a
    # silent terminal status.
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # ADR-046 (M5.1): per-repo working state of a multi-repo task —
    # ``{repo_name: {"base_commit": sha, "base_branch": name}}``. NULL for
    # legacy single-repo tasks.
    repo_state: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ChatMessage(Base):
    """Persistent workspace chat row (migration 019).

    One row per discrete chat event: the user's prompt, an aggregated
    segment of the assistant's text response, a tool call/result, a
    permission/question event with its resolution, the per-turn
    ``turn_complete`` summary, or a stream-side error/warning.

    ``user_id`` and ``project_id`` are denormalised from ``task`` so the
    list query can scope by ``(task_id, user_id)`` without a join — and
    so cross-task per-user analytics later don't need to climb back to
    ``task``. The CASCADE on ``task.id`` keeps the table self-cleaning
    when a task is deleted.

    ``seq`` is per-task monotonic, assigned inside the append transaction
    via ``SELECT ... FOR UPDATE`` on the parent task row to serialise
    concurrent writers from api-gateway (user prompt) and council-agent
    (assistant events). ``turn_seq`` orders events within one
    ``prompt_request_id`` (0 = the user prompt; 1+ = the assistant's
    events for that turn) — used by the UI to dedupe hydrated rows
    against live WS events that share the same key but lack ``id``.
    """

    __tablename__ = "chat_messages"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        # Drives the ordered transcript read and keeps `seq` gapless per task.
        Index("ix_chat_messages_task_seq", "task_id", "seq", unique=True),
        # Powers per-turn lookups when the UI dedupes a live event against
        # an already-hydrated row, and backs the (task_id, prompt_request_id,
        # kind, turn_seq) idempotency LOOKUP in `append_chat_message`.
        #
        # That idempotency is application-level only: unlike
        # `conversation_messages` (migration 031) this table has NO partial
        # unique index behind it. The check is serialised by the
        # `SELECT ... FOR UPDATE` on the parent task row, which is what makes
        # it correct today — a comment here used to claim the index existed,
        # which would have let a reviewer assume a guarantee the database does
        # not make. Adding it means collapsing duplicates on live data first.
        Index(
            "ix_chat_messages_task_turn",
            "task_id", "prompt_request_id", "turn_seq",
        ),
        # For future cross-task per-user analytics; cheap because user_id
        # is already in row.
        Index("ix_chat_messages_user_id", "user_id"),
        # Backs the DELTA read (``since_change_seq``): the poll every open
        # chat runs once a second. Without it that poll degrades to a scan
        # of the task's whole transcript — the very cost the delta exists
        # to remove.
        Index("ix_chat_messages_task_change_seq", "task_id", "change_seq"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    task_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("task.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Runner session id at the time of the row (NULL before the first
    # ``session_started`` event of the task).
    session_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Groups all events of one chat turn. NULL only for stray system
    # rows (rare — pre-loop errors).
    prompt_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # One of: user, assistant, system, tool. Documented vocabulary —
    # not enforced by a CHECK because new kinds may be added without a
    # migration.
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    # See ChatMessage proto docs for the closed kind vocabulary.
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # Human-readable text. NULL except for ``user_message`` /
    # ``assistant_text``.
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Structured payload (tool name + args + result, cost/model/tokens
    # for ``turn_complete``, etc.). NULL for plain-text rows.
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # JSON list[str] of VM paths attached to a ``user_message``. NULL
    # for everything else.
    attachments: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Per-task monotonic REVISION counter (migration 052), allocated under
    # the same ``SELECT ... FOR UPDATE`` on the parent task row that
    # serialises ``seq``. Bumped on insert AND on every in-place edit.
    #
    # ``seq`` cannot do this job. A turn's terminal row is REWRITTEN in
    # place when a better-informed producer supersedes it (see
    # ``append_chat_message``) — its kind/content/payload change, and it may
    # move to a new ``seq`` entirely. A client polling "give me everything
    # after seq N" would never learn about the edit, and would see the moved
    # row as a second copy of one it already had. Polling on ``change_seq``
    # and merging by ``id`` is correct for both.
    change_seq: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    # Per-turn ordering — tens of events per turn at most, so int32 is
    # plenty.  Type matches the proto field width on the wire.
    turn_seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class Conversation(Base):
    """Persistent AI-chat conversation (migration 025).

    A free-standing dialogue about a project — distinct from workspace
    ``ChatMessage`` rows, which hang off a ``Task``. Owned by ``user_id``,
    scoped to ``project_id``, so conversations are listed per user, resumed,
    and shared/forked between users.

    Context continuation is owned by us: the full transcript is replayed
    into each new prompt (no dependency on a Claude ``--resume`` session
    file), which is what makes a forked copy portable across users.

    ``is_snapshot`` rows are frozen read-only copies minted for link-sharing;
    ``public_token`` is set only on those and backs the unauthenticated
    read-only view. ``forked_from_*`` records provenance for every copy
    (email-share, link-snapshot, link-import); both are NULL on originals.
    """

    __tablename__ = "conversations"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        # Drives the per-user, per-project history list (newest-updated first).
        Index(
            "ix_conversations_user_project_updated",
            "user_id", "project_id", "updated_at",
        ),
        # Backs the public-token read path. UNIQUE because a token maps to
        # exactly one snapshot; NULL on every non-snapshot row (Postgres
        # treats NULLs as distinct, so the unique index does not collide).
        Index("ix_conversations_public_token", "public_token", unique=True),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(
        String(200),
        nullable=False,
        server_default=text("'New chat'"),
    )
    # True only for frozen read-only link-share snapshots.
    is_snapshot: Mapped[bool] = mapped_column(
        nullable=False,
        server_default=text("false"),
        default=False,
    )
    # Unguessable public-view key; set ONLY on snapshots, NULL otherwise.
    public_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Provenance: the conversation this one was forked from. SET NULL so
    # deleting the source doesn't cascade into its forks — they stand alone.
    forked_from_conversation_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
    )
    # The user who shared this copy (for the "shared by" badge). Plain UUID,
    # not an FK — a deleted sharer just leaves the badge unresolved rather
    # than forcing a self-cascade; the gateway tolerates a missing lookup.
    forked_from_user_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ConversationMessage(Base):
    """One persisted entry of an AI-chat conversation (migration 025).

    Mirrors the workspace ``ChatMessage`` shape but parented to a
    ``Conversation``. ``user_id`` / ``project_id`` are denormalised from the
    parent so the list query scopes by ``(conversation_id, user_id)`` without
    a join; CASCADE on ``conversation_id`` keeps the table self-cleaning when
    a conversation is deleted (or forked-source SET NULL never reaches here).

    ``seq`` is per-conversation monotonic, assigned inside the append
    transaction via ``SELECT ... FOR UPDATE`` on the parent conversation row.
    ``turn_seq`` orders events within one ``prompt_request_id`` (0 = the user
    prompt; 1+ = the assistant's events for that turn).
    """

    __tablename__ = "conversation_messages"

    # Company tenancy (ADR-041, phase 1.2) — nullable now; backfilled in phase 1.4.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        Index(
            "ix_conversation_messages_conv_seq",
            "conversation_id", "seq", unique=True,
        ),
        Index("ix_conversation_messages_conv", "conversation_id"),
        # Idempotency for at-least-once persistence (migration 031): a retried
        # row (same kind at the same turn position) collapses to one. Partial —
        # only rows carrying a prompt_request_id are constrained.
        Index(
            "uq_conversation_messages_idempotency",
            "conversation_id", "prompt_request_id", "kind", "turn_seq",
            unique=True,
            postgresql_where=text("prompt_request_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
    )
    conversation_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Groups all events of one chat turn. NULL only for stray system rows.
    prompt_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # One of: user, assistant, system. Documented vocabulary, not CHECK-enforced.
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    # See ConversationMessage proto docs for the closed kind vocabulary.
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # Human-readable text. NULL except for user_message / assistant_text.
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Structured payload (tool name + args + result, cost/model for
    # turn_complete). NULL for plain-text rows.
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # JSON list of attachment descriptors on user_message rows. NULL otherwise.
    attachments: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    turn_seq: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ConversationArtifact(Base):
    """A file the read-only AI-chat agent produced for the user (migration 032).

    When the analyst chat writes an article / analysis / report to its per-user
    scratch directory, the bridge harvests it and stores the bytes HERE — the
    scratch dir is ephemeral working space, this row is the durable source the
    owner-authenticated download streams from. Bound to a ``Conversation``
    (CASCADE) so it self-cleans when the chat is deleted; there is no separate
    GC. ``(conversation_id, sha256)`` is unique so re-publishing byte-identical
    content collapses to one row instead of duplicating the blob.

    There is deliberately NO public token (unlike ``Conversation.public_token``):
    the only read path is owner-authenticated download via the api-gateway.
    """

    __tablename__ = "conversation_artifacts"

    # Company tenancy (ADR-041) — denormalised from the parent conversation.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)

    __table_args__ = (
        Index("ix_conversation_artifacts_conv", "conversation_id"),
        # Dedup re-published identical content per conversation.
        Index(
            "uq_conversation_artifacts_conv_sha",
            "conversation_id", "sha256",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    conversation_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Denormalised from the parent conversation for ownership-scoped queries.
    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    # The assistant turn's per-conversation ``seq`` this artifact was attached
    # to (provenance / future per-message listing). 0 when not linked.
    message_seq: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        server_default=text("0"),
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Hex SHA-256 of ``content``.
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class SystemConfig(Base):
    """Runtime-editable Council configuration (T1.11.a, ADR-024 / P1.11).

    Fernet-encrypted operator credentials (GitLab OAuth App, GitHub App)
    that previously had to be deployed via env vars.  The Fernet key list
    is shared with ``user_oauth_token`` ciphertext via
    ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS`` — one deployment secret covers
    both surfaces.  Application-level allowlist
    (``system_config_rpcs.SUPPORTED_SYSTEM_CONFIG_KEYS``) gates which keys may be
    written; the column width here is a defence-in-depth safety net.
    """

    __tablename__ = "system_config"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    updated_by: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )


# Status vocabulary mirrors T10.4.a ``DevServerStatus`` proto enum minus
# ``NOT_FOUND`` (that's a transient agent-side reply, never persisted).
_DEV_SERVER_STATUS_VALUES = "('starting', 'running', 'stopped', 'crashed')"


class DevServer(Base):
    """P10 dev-server preview registry (T10.4.b, ADR-025).

    Durable Council-side mirror of the council-agent's in-memory
    ``DevServerRegistry`` (T10.4.a).  One row per (task → live or
    recently-terminated dev server); ``task_id`` PK enforces the
    "at most one dev server per task" invariant the agent already
    polices in its registry.

    T10.4.c orchestrator activity is the writer:
      * ``RegisterDevServer`` on Start dispatch → status="starting"
      * After bind-verification window → status="running"
      * On Stop → ``UnregisterDevServer`` deletes the row (clean) or
        flips ``status='stopped'`` if we want to keep a history row
        (open question for T10.4.c).  Current default: hard delete.
      * On reconciliation NOT_FOUND from agent → status="crashed"

    The agent's registry remains the runtime authority ("is the
    subprocess actually alive right now?"); this table is the
    "what dev servers SHOULD be running, last known status" view.

    No ``preview_url`` column — composed at-read-time in api-gateway
    / UI from ``AI_COUNCIL_PREVIEW_DOMAIN`` env + task_id.  Storing
    derived data would create stale-row risk on operator domain
    change for zero read-side benefit (the env var is known
    everywhere the URL is used).
    """

    __tablename__ = "dev_server"
    __table_args__ = (
        CheckConstraint(
            f"status IN {_DEV_SERVER_STATUS_VALUES}",
            name="ck_dev_server_status",
        ),
        # Privileged ports forbidden — council-agent runs unprivileged
        # and would fail to bind <1024 anyway.  Defence-in-depth so a
        # hand-edited row + future agent bug both surface as a CHECK
        # violation rather than a confusing 502 on the preview URL.
        CheckConstraint(
            "port BETWEEN 1024 AND 65535",
            name="ck_dev_server_port",
        ),
        # Backs the T10.4.c reconciliation sweep ("find rows still in
        # ``starting``/``running`` to poll GetStatus against").
        Index("ix_dev_server_status", "status"),
        # Backs the per-VM listing surface (shutdown sweep when a VM
        # is revoked, or UI's "dev servers on this VM").
        Index("ix_dev_server_vm_id", "vm_id"),
    )

    task_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("task.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # ON DELETE CASCADE: a hard-deleted VM definitionally has no live
    # processes.  Symmetric with the agent-side model (registry dies
    # when the agent process dies).  Different from ``task.vm_id``
    # ON DELETE SET NULL — that nullability supports a task outliving
    # its VM, but a dev_server row outliving its VM is meaningless.
    vm_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("developer_vm.id", ondelete="CASCADE"),
        nullable=False,
    )
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    # Agent-side PID — fits in Integer (Linux PID max 2^22 default,
    # extendable to 2^31 via sysctl, still within Integer's signed
    # 2^31 range).  Diagnostic only: callers do not operate on it
    # (Stop targets by task_id, GetStatus reads from agent registry).
    pid: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'starting'"),
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    # Populated only when status in ('stopped', 'crashed').
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Agent-side subprocess exit reason OR activity-side failure
    # description (e.g. "agent reconnected without registry row" for
    # reconciliation NOT_FOUND).  Surfaced in the UI's Dev Server tab.
    error_message: Mapped[str | None] = mapped_column(
        String(1024),
        nullable=True,
    )
    # Model B (sysbox) preview only. The task container's IP on the VM (the
    # relay forwards ``port`` → ``container_host:<entrypoint_port>``). NULL in
    # host mode. Diagnostic — Caddy still dials ``vm_host:port``.
    container_host: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    # Model B only. JSON array of discovered web entry points echoed from the
    # agent's StartDevServerResponse ([{service, port, name, path, primary}]).
    # Opaque text here; api-gateway parses it into the UI's service map. NULL in
    # host mode.
    entrypoints: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


_DEPLOYMENT_SECRET_KINDS = "('file', 'variable')"


class ProjectDeploymentSecret(Base):
    """A file or variable a project needs to RUN, that its repository lacks.

    The storage half of "hand the worker what a new teammate gets on day one".
    A gitignored ``.env``, a licence key, a certificate: things every developer
    receives out of band and that an agent in a fresh stand otherwise has no way
    to obtain — which is exactly why it starts reverse-engineering the
    environment instead of verifying its work.

    Encrypted with the shared ``SystemConfigCipher`` (Fernet, key list from
    ``AI_COUNCIL_TOKEN_ENCRYPTION_KEYS``) like ``system_config`` and
    ``forge_credential``.

    ``target_path`` is empty when nobody has established where a file belongs
    yet. Such an item is staged OUTSIDE the worktree and the agent writes the
    real path back once a run has proved it — a guess that was never executed is
    not allowed to become durable configuration.

    The deployment MANIFEST is not stored here: it is prose, not a secret, and
    lives in ``projects.settings``.
    """

    __tablename__ = "project_deployment_secret"

    __table_args__ = (
        CheckConstraint(
            f"kind IN {_DEPLOYMENT_SECRET_KINDS}",
            name="ck_project_deployment_secret_kind",
        ),
    )

    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        primary_key=True,
    )
    # 'file' → materialised at ``target_path``; 'variable' → exported into the
    # worker's environment under ``name``.
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    # Variable: the environment variable name. File: a stable human label, also
    # used as the staging filename while ``target_path`` is unknown.
    name: Mapped[str] = mapped_column(String(255), primary_key=True)
    target_path: Mapped[str] = mapped_column(
        String(1024), nullable=False, default="", server_default="",
    )
    # What this is and how the project uses it. The agent's main input when it
    # has to infer where an unplaced file belongs — a bare filename usually is
    # not enough.
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default="",
    )
    value_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class KnowledgeSeedRun(Base):
    """One append-only row per (repository, seed attempt) — AM-11.3, audit AF-3.

    Sibling of :class:`TicketIngestRun` and :class:`DocumentIngestRun`, and it does double
    duty on purpose:

    * the **sweep** reads it to decide what still owes a seed, so "have I done this yet"
      lives in the one place whose whole subject that question is;
    * the **UI** reads it to answer "did the seed run, and did it cover everything?" —
      ``history_truncated`` was built so a truncated sweep could not read as a complete one,
      which is worth nothing while there is nowhere to read it.

    Append-only: a second attempt writes a second row rather than overwriting the first, so a
    repository that failed, was retried and then succeeded keeps its whole story. That is
    also what lets the eligibility query distinguish "never attempted" from "failed at 04:00
    and should not be hammered again at 05:00".
    """

    __tablename__ = "knowledge_seed_run"

    __table_args__ = (
        CheckConstraint(
            "status IN ('succeeded', 'failed')",
            name="ck_knowledge_seed_run_status",
        ),
        Index("ix_knowledge_seed_run_project_id", "project_id"),
        # The eligibility query asks "latest row for this repository", and the sweep asks it
        # for every forge repository on every fire.
        Index("ix_knowledge_seed_run_repo_started", "repository_id", "started_at"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    repository_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("repositories.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    provider_repo_id: Mapped[str] = mapped_column(
        String(255), nullable=False, server_default="",
    )
    # "succeeded" | "failed"
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Drafts this run wrote.
    captured: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    #: Units of work whose draft slot was already taken. Separate from ``captured`` because a
    #: count that reads the same on a re-run as on the first run cannot be told apart from
    #: the feature working — the defect this seed already shipped once.
    already_captured: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    #: Merge requests that failed individually; the sweep continues past them.
    failed_units: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    #: Did the cap cut this run's history short? NULL means the run never enumerated the
    #: history, so nobody can say — the third state, and the reason this is a nullable
    #: BOOLEAN rather than a count. Until 2026-08-27 the column was ``skipped_over_cap
    #: INTEGER NOT NULL DEFAULT 0``, which could only ever hold 0 or 1 (the seed asks the
    #: forge for ``cap + 1``) while its name promised a quantity: `huge-crm` journalled 1
    #: against 5 705 merges left outside the window, and a run that never reached the forge
    #: journalled 0 — "nothing was left out" — about a listing it never received. Audit
    #: AF-71; project MUST `a-metric-that-cannot-be-computed-says-so-and-never-reports-zero`.
    history_truncated: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    #: Why nothing was captured, when nothing was. A forge outage and an empty history must
    #: not read the same to whoever decides whether to re-run.
    reason: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    #: "sweep" for the automatic pass, otherwise the id of the user who asked.
    triggered_by: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="sweep",
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


class BranchSyncRun(Base):
    """One append-only row per branch sweep of one project — audit AF-204.

    Sibling of :class:`KnowledgeSeedRun`, and it exists because the sweep stopped waiting for
    its children.

    ``BranchOverlaySweepWorkflow`` used to await each project's ``SyncBranchesWorkflow``, not
    out of caution but because it needed the RESULT: ``overlays_deferred`` and
    ``overlays_dormant`` are what the per-fire budget held back, and five overlays rebuilt out
    of ninety must not read as "five branches lag". Measured on the live stand, that wait let
    one project with 777 branches occupy the whole hour, and the schedule's ``SKIP`` policy
    dropped the next fire outright — every other project's freshness waiting on the slowest.
    The sweep now starts each project and walks away, and those numbers land here instead of
    inside a return value nobody collects.

    ``trigger`` is kept because three different things start a sweep — the schedule, an
    analysis, and a person on the branches screen. A single latest-state column would let a
    human's click read as system freshness, which is exactly the question the screen answers.
    """

    __tablename__ = "branch_sync_run"

    __table_args__ = (
        # "The latest pass for this project" — what the branches screen asks.
        Index("ix_branch_sync_run_project_started", "project_id", "started_at"),
        # "Which passes failed across the install" — what the admin journal asks (AF-340).
        # The composite above cannot lead with ``started_at``, so an install-wide page would
        # sort the whole table; at ~650 new rows a day that grows into the read.
        Index("ix_branch_sync_run_started_at", "started_at"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4()),
    )
    project_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: "sweep" for the scheduled pass, "analysis" for the one an analysis asks for, otherwise
    #: the id of the user who pressed the button.
    trigger: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="sweep",
    )
    repos_synced: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    branches_upserted: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    edges_written: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    marked_deleted: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    #: Overlays this pass ORDERED rebuilt — the size of the stale set it decided to act on.
    #: A rebuild that failed is in ``errors`` and is NOT subtracted here, deliberately: a
    #: broken pass must not read as a small one (audit AF-256).
    overlays_ordered: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    #: Of those, how many rebuilds actually finished. ``ordered - rebuilt`` is what did not
    #: happen, for every reason at once — a failure named in ``errors``, a branch that vanished
    #: between plan and export, or a plan the planner dropped.
    overlays_rebuilt: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    #: Stale, inside the activity window, and cut by the per-sweep budget — the next pass
    #: takes them.
    overlays_deferred: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    #: The pass had nothing to sweep — the project holds no repositories (audit AF-255).
    #: NOT an error: nothing went wrong, there was simply nothing to do. Said out loud
    #: because a row of zeroes with an empty ``errors`` is otherwise indistinguishable from
    #: a clean sweep of a tidy project.
    nothing_to_sweep: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false",
    )
    #: Stale but beyond the activity window and unasked-for, so deliberately left alone.
    overlays_dormant: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    #: Stale, but the branch is merged or was never seen in a clone: not work, never ordered.
    #: 0 on rows written before migration 061 means "not measured then", not "none excluded".
    overlays_inactive: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    #: Branches the inference budget did not reach, and whether every repository was written.
    #: Neither is an error: a pass that did two thirds of a large repository succeeded at two
    #: thirds of it, and the numbers are how that is told apart from an hourly failure.
    #: 0/true on rows written before migration 062 means "not measured then".
    branches_pending: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0",
    )
    converged: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true"),
    )
    #: ADR-167, migration 067. Anchors re-admitted onto their branch's current incarnation
    #: because git proved their commit is on the line; stale anchors the pass could not decide;
    #: branches NOT marked deleted because the mirror could not vouch they were gone; and
    #: content-merge checks the pass left undecided (ADR-168), whose squash edges wait.
    #: NULLABLE on purpose: NULL is "this pass did not measure it" (every row before 067, and a
    #: pass that failed before the step ran). A 0 would claim "checked, nothing to report".
    anchors_readmitted: Mapped[int | None] = mapped_column(Integer, nullable=True)
    anchors_undecided: Mapped[int | None] = mapped_column(Integer, nullable=True)
    deletions_deferred: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_merges_unchecked: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Repositories the graph refused to write, one line each with its reason. Named rather
    #: than counted: a refusal means the graph protected itself from an empty report.
    refused: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default="[]",
    )
    #: Per-repository and per-branch failures, one line each.
    errors: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )

# `hook_machines` lives in its own module (HK-7.50): this file stands past its size limit, and a
# file past the limit does not grow. Imported here so `models.HookMachine` and the metadata every
# repository and migration reads stay whole.
from state_service.hook_machine_model import HookMachine  # noqa: E402, F401
