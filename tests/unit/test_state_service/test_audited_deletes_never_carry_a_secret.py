"""The audited deletes must record the removal and never carry the secret.

Six stores hold a credential or a secret. Each one's delete is audited so an
investigation can answer "when, by whom, through which path" — the three questions
that had no answer when the operator's GitLab credential vanished twice in two days
(2026-08-22..23). An audit row that carried the secret would trade one leak for
another: `audit_log` is read by operators and shipped in backups, and Fernet
ciphertext in a backup is still the secret.

The forbidden set is derived from the MODEL, never from a list written here. A list
of "fields that must not leak" is written by the same person who chose the payload,
so it forgets whatever the payload forgot. `LargeBinary` columns ARE the encrypted
ones by construction (see `forge-tables-schema-decisions-t1-1`: ciphertext is BYTEA
precisely to stay opaque), so the schema itself names what may not appear — and a
secret column added next month is covered before anyone remembers this file.

These tests execute the real `StateRepository` methods against a fake session, so
the real redaction callables run over real model instances. A mock repository would
prove only that the mock returns what it was told to.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import LargeBinary, select
from state_service.models import (
    AuditLog,
    DocSourceCredential,
    ForgeCredential,
    ForgeInstallation,
    ProjectDeploymentSecret,
    TicketCredential,
    UserOAuthToken,
)
from state_service.repository import StateRepository

# A value no legitimate payload field could ever hold. If it turns up in the
# serialised audit row, a secret crossed the boundary.
SENTINEL = b"\x00SECRET-MUST-NOT-APPEAR-IN-AUDIT\xff"


class _FakeResult:
    def __init__(self, row: object | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> object | None:
        return self._row


class _FakeSession:
    """Records what the repository did instead of touching a database."""

    def __init__(self, row: object | None) -> None:
        self._row = row
        self.added: list[object] = []
        self.deleted: list[object] = []
        self.commits = 0

    async def execute(self, _stmt: object) -> _FakeResult:
        return _FakeResult(self._row)

    async def delete(self, row: object) -> None:
        self.deleted.append(row)

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.commits += 1

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


def _repo_over(row: object | None) -> tuple[StateRepository, _FakeSession]:
    session = _FakeSession(row)
    repo = StateRepository(lambda: session)  # type: ignore[arg-type]
    return repo, session


def _now() -> datetime:
    return datetime(2026, 8, 24, 8, 41, 24, tzinfo=UTC)


def _encrypted_columns(model: type) -> set[str]:
    """The columns the SCHEMA says hold ciphertext — derived, never listed."""
    return {
        c.name
        for c in model.__table__.columns  # type: ignore[attr-defined]
        if isinstance(c.type, LargeBinary)
    }


# Each case: the model, a row carrying SENTINEL in every encrypted column, the
# repository call, and the entity_type the audit row must carry.
def _oauth_token_row() -> UserOAuthToken:
    return UserOAuthToken(
        user_id="u-1", provider="gitlab",
        access_token_enc=SENTINEL, refresh_token_enc=SENTINEL,
        expires_at=_now(), scopes=["read_api", "write_repository"],
        created_at=_now(), updated_at=_now(),
    )


def _docsource_row() -> DocSourceCredential:
    return DocSourceCredential(
        user_id="u-1", provider="google", client_id="client-abc",
        client_secret_enc=SENTINEL, created_at=_now(), updated_at=_now(),
    )


def _ticket_row() -> TicketCredential:
    return TicketCredential(
        user_id="u-1", provider="redmine", api_key_enc=SENTINEL,
        base_url="https://redmine.example", created_at=_now(), updated_at=_now(),
    )


def _installation_row() -> ForgeInstallation:
    return ForgeInstallation(
        id="i-1", user_id="u-1", provider="github", installation_id="12345",
        repos=["a/b", "c/d"], created_at=_now(),
    )


def _deployment_secret_row() -> ProjectDeploymentSecret:
    return ProjectDeploymentSecret(
        project_id="p-1", kind="file", name=".env",
        target_path="/srv/app/.env", description="runtime env",
        value_enc=SENTINEL, created_at=_now(), updated_at=_now(),
    )


def _forge_credential_row() -> ForgeCredential:
    return ForgeCredential(
        user_id="u-1", provider="gitlab", client_id="cid",
        client_secret_enc=SENTINEL, base_url="https://gl.example",
        created_at=_now(), updated_at=_now(),
    )


CASES: list[tuple[str, type, Any, Any, str]] = [
    (
        "user_oauth_token", UserOAuthToken, _oauth_token_row,
        lambda r: r.delete_user_oauth_token("u-1", "gitlab"), "u-1:gitlab",
    ),
    (
        "docsource_credential", DocSourceCredential, _docsource_row,
        lambda r: r.delete_docsource_credential("u-1", "google"), "u-1:google",
    ),
    (
        "ticket_credential", TicketCredential, _ticket_row,
        lambda r: r.delete_ticket_credential("u-1", "redmine"), "u-1:redmine",
    ),
    (
        "forge_installation", ForgeInstallation, _installation_row,
        lambda r: r.delete_forge_installation("github", "12345"), "github:12345",
    ),
    (
        "deployment_secret", ProjectDeploymentSecret, _deployment_secret_row,
        lambda r: r.delete_project_deployment_secret(
            project_id="p-1", kind="file", name=".env",
        ),
        "p-1:file:.env",
    ),
    (
        "forge_credential", ForgeCredential, _forge_credential_row,
        lambda r: r.delete_forge_credential("u-1", "gitlab"), "u-1:gitlab",
    ),
]

IDS = [c[0] for c in CASES]


def _audit_row(session: _FakeSession) -> AuditLog:
    rows = [a for a in session.added if isinstance(a, AuditLog)]
    assert len(rows) == 1, f"expected exactly one audit row, got {len(rows)}"
    return rows[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("entity_type", "model", "make_row", "call", "entity_id"), CASES, ids=IDS)
class TestAnAuditedDeleteRecordsTheRemoval:
    async def test_a_delete_that_removed_something_is_recorded(
        self, entity_type: str, model: type, make_row: Any, call: Any, entity_id: str,
    ) -> None:
        repo, session = _repo_over(make_row())

        assert await call(repo) is True

        row = _audit_row(session)
        assert row.entity_type == entity_type
        assert row.entity_id == entity_id
        assert row.action == "delete"
        assert row.payload_after is None
        assert row.payload_before, "an audit row with no before-state records nothing"

    async def test_the_row_and_its_record_land_in_one_commit(
        self, entity_type: str, model: type, make_row: Any, call: Any, entity_id: str,
    ) -> None:
        repo, session = _repo_over(make_row())
        await call(repo)

        # Two commits would mean the deletion could survive without its record.
        assert session.commits == 1
        assert len(session.deleted) == 1

    async def test_a_delete_that_removed_nothing_is_not_an_event(
        self, entity_type: str, model: type, make_row: Any, call: Any, entity_id: str,
    ) -> None:
        repo, session = _repo_over(None)

        assert await call(repo) is False
        assert session.added == []
        assert session.deleted == []
        assert session.commits == 0

    async def test_no_encrypted_column_reaches_the_payload(
        self, entity_type: str, model: type, make_row: Any, call: Any, entity_id: str,
    ) -> None:
        seeded = make_row()
        encrypted = _encrypted_columns(model)
        for name in encrypted:
            assert getattr(seeded, name) == SENTINEL, (
                f"{model.__name__}.{name} is an encrypted column the schema declares, "
                f"but this test did not seed it — the check would pass vacuously"
            )

        repo, session = _repo_over(seeded)
        await call(repo)

        serialised = json.dumps(_audit_row(session).payload_before, default=repr)
        # `default=repr` above exists so a leaked `bytes` value still SHOWS UP as text
        # rather than raising; whether the payload is storable at all is asserted
        # separately below, where a strict dump has no escape hatch.
        assert "SECRET-MUST-NOT-APPEAR" not in serialised, (
            f"{entity_type} audit payload carried ciphertext: {serialised}"
        )
        for name in encrypted:
            assert name not in serialised, (
                f"{entity_type} payload names the encrypted column {name!r}"
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(("entity_type", "model", "make_row", "call", "entity_id"), CASES, ids=IDS)
class TestThePayloadCanActuallyBeStored:
    async def test_the_payload_is_storable_as_jsonb(
        self, entity_type: str, model: type, make_row: Any, call: Any, entity_id: str,
    ) -> None:
        """`payload_before` is a JSONB column, so a value json cannot encode is not a
        cosmetic flaw — the INSERT fails and a delete that would have worked returns an
        error to the user. A `datetime` or a `bytes` in the payload does exactly this,
        and neither is caught by reading the code.
        """
        repo, session = _repo_over(make_row())
        await call(repo)

        # Strict: no `default=` to paper over a type the driver cannot encode.
        json.dumps(_audit_row(session).payload_before)


@pytest.mark.asyncio
class TestAProjectScopedDeleteIsFoundByAProjectQuery:
    async def test_the_deployment_secret_audit_carries_its_project(self) -> None:
        """`list_audit_entries` filters by `project_id`, so an audit row without one is
        invisible to the only query that would look for it — the project's own history.
        """
        repo, session = _repo_over(_deployment_secret_row())
        await repo.delete_project_deployment_secret(
            project_id="p-1", kind="file", name=".env",
        )

        assert _audit_row(session).project_id == "p-1"

    async def test_a_user_scoped_delete_does_not_invent_a_project(self) -> None:
        repo, session = _repo_over(_ticket_row())
        await repo.delete_ticket_credential("u-1", "redmine")

        assert _audit_row(session).project_id is None


@pytest.mark.asyncio
class TestRedactionRunsBeforeTheDeleteOnPurpose:
    """The order in `_delete_audited` is a fuse, and nothing else guards it.

    `before = redact(row)` stands ABOVE `await session.delete(row)`. A redaction that
    raises — a column renamed, a `None` where an object was expected, a typo in a field
    name — therefore STOPS the delete instead of performing it with no record. Swap the
    two lines and the happy path is identical, every other test in this file still
    passes, and the failure mode becomes exactly the one this whole change exists to
    prevent: the row is gone and nothing says it ever existed.

    Found by ai-council-0d, who verified this file by execution and supplied an input
    I had not named.
    """

    async def test_a_redaction_that_raises_leaves_the_row_alone(self) -> None:
        session = _FakeSession(_ticket_row())
        repo = StateRepository(lambda: session)  # type: ignore[arg-type]

        def _explode(_row: object) -> dict[str, object]:
            raise RuntimeError("a column this payload names no longer exists")

        with pytest.raises(RuntimeError):
            await repo._delete_audited(  # noqa: SLF001 - the ordering is the subject
                stmt=select(TicketCredential).where(TicketCredential.user_id == "u-1"),
                entity_type="ticket_credential",
                entity_id="u-1:redmine",
                actor_id="u-1",
                redact=_explode,
            )

        assert session.deleted == [], "the row was removed despite having no record"
        assert session.added == []
        assert session.commits == 0


class TestTheGateItselfCannotPassVacuously:
    """A check that reads nothing passes everything. These pin the instrument."""

    def test_the_schema_really_does_declare_encrypted_columns(self) -> None:
        with_secrets = [
            model.__name__ for _t, model, _m, _c, _e in CASES if _encrypted_columns(model)
        ]
        # Five of the six hold ciphertext; forge_installation holds only bindings.
        # If this drops to zero the derivation broke and every leak check is empty.
        assert len(with_secrets) == 5, with_secrets

    def test_a_payload_that_did_carry_the_secret_would_be_caught(self) -> None:
        leaked = json.dumps({"client_secret_enc": repr(SENTINEL)}, default=repr)
        assert "SECRET-MUST-NOT-APPEAR" in leaked

    def test_every_case_targets_a_distinct_store(self) -> None:
        assert len({c[0] for c in CASES}) == len(CASES)
