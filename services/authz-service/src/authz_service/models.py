from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for authz-service ORM models (``ai_council_authz`` DB).

    ``roles`` / ``user_roles`` / ``permissions`` land in phase 2.1;
    ``company_members`` in phase 1.1.b.
    """


class Company(Base):
    """A company-tenant (ADR-041).

    Owns its own projects / VMs / settings; data never crosses company
    boundaries. ``status`` follows a small state machine — ``active`` →
    ``suspended`` (reversible) and ``active``/``suspended`` → ``deleted``
    (soft-delete via ``SoftDeleteCompany``, stamps ``deleted_at``). Hard-delete
    with cross-store cascade is a separate explicit operation (phase 10.2).
    """

    __tablename__ = "companies"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'suspended', 'deleted')",
            name="ck_companies_status",
        ),
        UniqueConstraint("slug", name="uq_companies_slug"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Optional human-readable identifier. NULL (not empty string) when unset, so
    # the UNIQUE constraint permits many companies without a slug.
    slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'active'"),
    )
    # UUID of the platform admin who created the company (cross-service ref by
    # value to ``users.id`` in state-service — no cross-DB FK).
    created_by: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    # ADR-041 phase 8.2: filesystem root prefix (relative to /projects) this company's
    # members may browse for "Create Project from disk". NULL = no disk access
    # (forge-only tenant); platform admins browse everything regardless.
    disk_root: Mapped[str | None] = mapped_column(String(1024), nullable=True)


class CompanyMember(Base):
    """Membership of a user in a company (M:N user↔company, ADR-041).

    A user may belong to several companies; within each they are a plain member
    or a Company Manager (``is_company_manager``). ``status`` is ``active`` /
    ``suspended``; ``deleted_at`` marks a soft-removed membership (re-adding the
    same (company, user) reactivates the existing row rather than inserting a
    duplicate — see ``AuthzRepository.add_company_member``). ``user_id`` is a
    cross-service reference by value to ``users.id`` in state-service.
    """

    __tablename__ = "company_members"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'suspended')",
            name="ck_company_members_status",
        ),
        UniqueConstraint(
            "company_id", "user_id", name="uq_company_members_company_user",
        ),
        Index("ix_company_members_user_id", "user_id"),
        Index("ix_company_members_company_id", "company_id"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    company_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(UUID(as_uuid=False), nullable=False)
    is_company_manager: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        server_default=text("'active'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class Role(Base):
    """A company-scoped, named role (ADR-041, phase 2.1 / phase 6.2).

    Roles belong to a company; permissions hang off them and users are assigned
    to them via ``user_roles``. ``is_system`` marks built-in roles that the UI
    should not let a manager delete.

    ``project_id`` ties a role to a single project (ADR-041 phase 6.2): its grants
    auto-scope to that project, so holders can see and work on exactly that
    project. ``''`` (empty, the default) marks a *global* role — company-wide,
    project-agnostic — like the seeded "Full Access". It is NOT NULL DEFAULT ''
    (not nullable) for the same reason ``permissions.scope_id`` is: Postgres
    treats NULLs as distinct in a UNIQUE constraint, which would let two global
    roles share a name; the empty-string sentinel keeps
    ``(company_id, project_id, name)`` uniqueness sound. ``project_id`` is a
    cross-service reference by value to a project in state-service (no FK).
    """

    __tablename__ = "roles"
    __table_args__ = (
        UniqueConstraint(
            "company_id", "project_id", "name", name="uq_roles_company_project_name",
        ),
        Index("ix_roles_company_id", "company_id"),
        Index("ix_roles_company_project", "company_id", "project_id"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    company_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("companies.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Project this role is tied to; '' = global (company-wide) role.
    project_id: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("''"),
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(
        String(1024), nullable=False, server_default=text("''"),
    )
    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class UserRole(Base):
    """Assignment of a user to a role (ADR-041, phase 2.1)."""

    __tablename__ = "user_roles"
    __table_args__ = (
        UniqueConstraint("role_id", "user_id", name="uq_user_roles_role_user"),
        Index("ix_user_roles_user_id", "user_id"),
        Index("ix_user_roles_role_id", "role_id"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    role_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("roles.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[str] = mapped_column(UUID(as_uuid=False), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )


class Permission(Base):
    """A single tri-state grant on a role (ADR-041, phase 2.1).

    ``effect`` is 1 (allow) or 0 (deny); the third state (undefined) is simply
    the absence of a row. The resource is addressed by
    ``(resource_type, scope_id, feature)``:

    * ``resource_type`` — ``project_feature`` | ``settings`` | ``vm`` |
      ``project_create`` (extensible).
    * ``scope_id`` — project_id / vm_id; ``'*'`` is the wildcard "all projects";
      ``''`` means "not applicable" (e.g. settings).
    * ``feature`` — the sub-feature (``knowledge``, ``user_management``,
      ``disk`` …); ``''`` when the resource has none (e.g. a vm grant).

    ``scope_id`` and ``feature`` are NOT NULL DEFAULT '' (not nullable): Postgres
    treats NULLs as distinct in a UNIQUE constraint, which would break the
    per-(role, resource, action) uniqueness — empty string keeps it sound. This
    refines ADR-041 §3.2 (which sketched them as nullable).
    """

    __tablename__ = "permissions"
    __table_args__ = (
        UniqueConstraint(
            "role_id", "resource_type", "scope_id", "feature", "action",
            name="uq_permissions_role_resource_action",
        ),
        CheckConstraint("effect IN (0, 1)", name="ck_permissions_effect"),
        Index("ix_permissions_role_id", "role_id"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    role_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("roles.id", ondelete="CASCADE"),
        nullable=False,
    )
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_id: Mapped[str] = mapped_column(
        String(255), nullable=False, server_default=text("''"),
    )
    feature: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("''"),
    )
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    # 1 = allow, 0 = deny (undefined = no row).
    effect: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )


class AuthzAudit(Base):
    """Append-only audit log of authorization mutations (ADR-041 §3.2, phase 10.1).

    One row per change to a company / membership / role / permission / role
    assignment, plus a sample of denied permission checks. ``before`` / ``after``
    capture the operative state as JSON; ``kind`` is a dotted action label (e.g.
    ``company.create``, ``permission.set``, ``permission.denied``); ``target`` is
    the affected entity id or resource key. ``actor_user_id`` is best-effort —
    only mutations whose request carries the actor populate it until phase 10.1.b
    threads it through every request. The table is append-only (no FK so an audit
    row outlives a hard-deleted entity).
    """

    __tablename__ = "authz_audit"
    __table_args__ = (
        Index("ix_authz_audit_company_id", "company_id"),
        Index("ix_authz_audit_created_at", "created_at"),
        Index("ix_authz_audit_kind", "kind"),
    )

    id: Mapped[str] = mapped_column(
        UUID(as_uuid=False),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    actor_user_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    target: Mapped[str] = mapped_column(
        String(255), nullable=False, server_default=text("''"),
    )
    before: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
