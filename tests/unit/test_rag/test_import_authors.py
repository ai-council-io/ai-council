"""Tests for rag_service.import_authors (T12.2.b).

Pin the author-resolution chain for bundle import per export-format
§7 step 2:
  «For each `authors[].email` look the user up in the target Council through
   GetUserByEmail.  Found → its UUID is used.  Not found →
   a read-only placeholder user is created with the email from the bundle.»

Tests cover:
  * Found-path: existing user's UUID surfaces.
  * Not-found-path: placeholder created via CreateUser, UUID surfaces.
  * Blank-email authors: skipped (cannot resolve).
  * ALREADY_EXISTS race on placeholder create: re-fetches user (other
    importer landed first), no double-fail.
  * Transport failure on GetUserByEmail: surfaces typed exception.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import (
    CreateUserResponse,
    GetUserByEmailResponse,
    UserInfo,
)
from ai_council_shared.export import ImportedAuthor
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.import_authors import (
    PLACEHOLDER_ROLE,
    AuthorResolution,
    AuthorResolutionError,
    resolve_authors_to_uuids,
)

# ---------------------------------------------------------------------------
# Stub factory helpers
# ---------------------------------------------------------------------------


def _user_info(uid: str, email: str) -> UserInfo:
    return UserInfo(id=uid, email=email, name=email, is_active=True, role="user")


def _make_stub(
    *,
    existing_users: dict[str, str] | None = None,
    placeholder_uid: str = "placeholder-uid",
    create_user_error: Exception | None = None,
    get_user_error: Exception | None = None,
) -> tuple[Any, MagicMock]:
    """Build (factory, stub) — `existing_users` maps email→uuid for
    found-path; emails not in the map raise NOT_FOUND."""
    stub = MagicMock()

    async def _get_user_by_email(req):  # type: ignore[no-untyped-def]
        if get_user_error is not None:
            raise get_user_error
        if existing_users and req.email in existing_users:
            return GetUserByEmailResponse(
                found=True,
                user=_user_info(existing_users[req.email], req.email),
            )
        return GetUserByEmailResponse(found=False)

    stub.get_user_by_email = AsyncMock(side_effect=_get_user_by_email)

    async def _create_user(req):  # type: ignore[no-untyped-def]
        if create_user_error is not None:
            raise create_user_error
        return CreateUserResponse(
            user=_user_info(placeholder_uid, req.email),
        )

    stub.create_user = AsyncMock(side_effect=_create_user)
    channel = MagicMock()
    channel.close = MagicMock()
    return lambda: (stub, channel), stub


# ---------------------------------------------------------------------------
# Happy-path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestFoundPath:
    async def test_existing_user_email_resolves_to_uuid(self) -> None:
        factory, stub = _make_stub(
            existing_users={"alice@example.com": "uid-alice"},
        )
        result = await resolve_authors_to_uuids(
            [ImportedAuthor(id="src-uid-1", email="alice@example.com")],
            state_stub_factory=factory,
        )
        assert isinstance(result, AuthorResolution)
        assert result.email_to_uuid == {"alice@example.com": "uid-alice"}
        assert result.placeholders_created == 0
        assert result.blank_emails_skipped == 0
        stub.create_user.assert_not_awaited()

    async def test_multiple_emails_resolved_via_single_channel(self) -> None:
        factory, stub = _make_stub(
            existing_users={
                "alice@example.com": "uid-alice",
                "bob@example.com": "uid-bob",
            },
        )
        result = await resolve_authors_to_uuids(
            [
                ImportedAuthor(id="src-uid-1", email="alice@example.com"),
                ImportedAuthor(id="src-uid-2", email="bob@example.com"),
            ],
            state_stub_factory=factory,
        )
        assert result.email_to_uuid == {
            "alice@example.com": "uid-alice",
            "bob@example.com": "uid-bob",
        }
        assert stub.get_user_by_email.await_count == 2


@pytest.mark.asyncio
class TestPlaceholderCreation:
    async def test_unknown_email_creates_placeholder(self) -> None:
        factory, stub = _make_stub(existing_users={})
        result = await resolve_authors_to_uuids(
            [ImportedAuthor(id="src-uid-1", email="newcomer@example.com")],
            state_stub_factory=factory,
        )
        assert result.email_to_uuid == {"newcomer@example.com": "placeholder-uid"}
        assert result.placeholders_created == 1
        # CreateUser called with the imported-placeholder role.
        stub.create_user.assert_awaited_once()
        call_args = stub.create_user.call_args
        req = call_args.args[0]
        assert req.email == "newcomer@example.com"
        assert req.role == PLACEHOLDER_ROLE
        # Password must clear the state-service MIN_PASSWORD_LENGTH bar
        # (8+ chars in current schema; we generate ~43-byte token).
        assert len(req.password) >= 32
        # Name defaults to the email for traceability.
        assert req.name == "newcomer@example.com"

    async def test_each_placeholder_gets_independent_password(self) -> None:
        """Two placeholders in one call must NOT share a password —
        token must be generated per-call, not module-cached."""
        factory, stub = _make_stub(existing_users={})
        await resolve_authors_to_uuids(
            [
                ImportedAuthor(id="src-uid-1", email="a@example.com"),
                ImportedAuthor(id="src-uid-2", email="b@example.com"),
            ],
            state_stub_factory=factory,
        )
        passwords = [call.args[0].password for call in stub.create_user.call_args_list]
        assert len(passwords) == 2
        assert passwords[0] != passwords[1]

    async def test_already_exists_race_falls_back_to_lookup(self) -> None:
        """Two importers landing simultaneously: first creates the
        placeholder, the second one's CreateUser races with
        ALREADY_EXISTS.  We must re-fetch the user (now present) and
        succeed rather than failing the whole import."""
        attempts = {"create": 0, "get": 0}

        stub = MagicMock()

        async def _get_user_by_email(req):  # type: ignore[no-untyped-def]
            attempts["get"] += 1
            if attempts["get"] == 1:
                # First lookup before our create attempt: not present.
                return GetUserByEmailResponse(found=False)
            # Post-race re-fetch: the other importer's create landed.
            return GetUserByEmailResponse(
                found=True,
                user=_user_info("race-winner-uid", req.email),
            )

        async def _create_user(_req):  # type: ignore[no-untyped-def]
            attempts["create"] += 1
            raise GRPCError(GRPCStatus.ALREADY_EXISTS, "email registered")

        stub.get_user_by_email = AsyncMock(side_effect=_get_user_by_email)
        stub.create_user = AsyncMock(side_effect=_create_user)
        channel = MagicMock()

        result = await resolve_authors_to_uuids(
            [ImportedAuthor(id="src-uid-1", email="raced@example.com")],
            state_stub_factory=lambda: (stub, channel),
        )
        # The race-winner UUID surfaces; we count this as «existing user»
        # not «placeholder I created».
        assert result.email_to_uuid == {"raced@example.com": "race-winner-uid"}
        assert result.placeholders_created == 0


# ---------------------------------------------------------------------------
# Blank-email + transport failure
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestEdgeCases:
    async def test_blank_email_authors_skipped(self) -> None:
        """Spec §7 step 2: «the author arrives as `{id, email: ""}`».
        Blank email cannot be resolved — skip, increment counter for
        operator visibility."""
        factory, stub = _make_stub(existing_users={})
        result = await resolve_authors_to_uuids(
            [
                ImportedAuthor(id="src-uid-1", email=""),
                ImportedAuthor(id="src-uid-2", email="real@example.com"),
            ],
            state_stub_factory=factory,
        )
        # Only the real email gets resolved.
        assert "real@example.com" in result.email_to_uuid
        assert "" not in result.email_to_uuid
        assert result.blank_emails_skipped == 1

    async def test_empty_authors_list_returns_empty_resolution(self) -> None:
        factory, _ = _make_stub(existing_users={})
        result = await resolve_authors_to_uuids(
            [], state_stub_factory=factory,
        )
        assert result.email_to_uuid == {}
        assert result.placeholders_created == 0
        assert result.blank_emails_skipped == 0

    async def test_duplicate_emails_resolved_once(self) -> None:
        """Two authors with the same email (e.g. cross-bundle merge):
        only ONE GetUserByEmail call per unique email."""
        factory, stub = _make_stub(
            existing_users={"shared@example.com": "uid-x"},
        )
        result = await resolve_authors_to_uuids(
            [
                ImportedAuthor(id="src-uid-1", email="shared@example.com"),
                ImportedAuthor(id="src-uid-2", email="shared@example.com"),
            ],
            state_stub_factory=factory,
        )
        assert result.email_to_uuid == {"shared@example.com": "uid-x"}
        assert stub.get_user_by_email.await_count == 1

    async def test_transport_failure_on_get_user_raises_typed(self) -> None:
        factory, _ = _make_stub(
            get_user_error=GRPCError(GRPCStatus.UNAVAILABLE, "state-down"),
        )
        with pytest.raises(AuthorResolutionError):
            await resolve_authors_to_uuids(
                [ImportedAuthor(id="src-uid-1", email="alice@example.com")],
                state_stub_factory=factory,
            )

    async def test_transport_failure_on_create_user_raises_typed(self) -> None:
        factory, _ = _make_stub(
            existing_users={},
            create_user_error=GRPCError(GRPCStatus.INTERNAL, "create-down"),
        )
        with pytest.raises(AuthorResolutionError):
            await resolve_authors_to_uuids(
                [ImportedAuthor(id="src-uid-1", email="newcomer@example.com")],
                state_stub_factory=factory,
            )


# ---------------------------------------------------------------------------
# Self-review pins (T12.2.b closing)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSelfReviewPins:
    async def test_state_inconsistent_after_already_exists_race(self) -> None:
        """Pre-pin gap: the `not refetch.found` branch in the race
        handler had no test coverage.  State-service should never
        report ALREADY_EXISTS then immediately not-found on re-fetch,
        but if it does we MUST surface a typed inconsistency error
        rather than returning a phantom UUID."""
        stub = MagicMock()

        async def _get_user_by_email(_req):  # type: ignore[no-untyped-def]
            # Always returns not_found — first lookup AND post-race
            # re-fetch.  Simulates the impossible state.
            return GetUserByEmailResponse(found=False)

        async def _create_user(_req):  # type: ignore[no-untyped-def]
            raise GRPCError(GRPCStatus.ALREADY_EXISTS, "ghost")

        stub.get_user_by_email = AsyncMock(side_effect=_get_user_by_email)
        stub.create_user = AsyncMock(side_effect=_create_user)
        channel = MagicMock()

        with pytest.raises(AuthorResolutionError, match="state inconsistent"):
            await resolve_authors_to_uuids(
                [ImportedAuthor(id="src-uid-1", email="ghost@example.com")],
                state_stub_factory=lambda: (stub, channel),
            )

    async def test_whitespace_only_email_treated_as_blank(self) -> None:
        """Defensive: hand-edited / malformed bundles might have
        whitespace-only emails.  `.strip()` ensures these don't hit
        GetUserByEmail with a space-padded string (which would
        cause spurious placeholder creation)."""
        factory, stub = _make_stub(existing_users={})
        result = await resolve_authors_to_uuids(
            [
                ImportedAuthor(id="src-uid-1", email="   "),
                ImportedAuthor(id="src-uid-2", email="\t\n"),
            ],
            state_stub_factory=factory,
        )
        assert result.email_to_uuid == {}
        assert result.blank_emails_skipped == 2
        # No spurious lookups / creates triggered.
        stub.get_user_by_email.assert_not_awaited()
        stub.create_user.assert_not_awaited()
