"""The open authz-service refuses no member and counts no seat (ADR-230).

What a build adds before a membership is created is a subclass of
`authz_service.extension.AuthzExtension`; the contract's own methods are the open behaviour.
`main.build_servicer` hands the servicer whatever `load_extension` found. The tests that judge
that wiring stand an extension of their own in for `load_extension`, so they judge it without
depending on which build the test runs in. Creating a company is not the open build's at all
(`test_the_open_build_has_one_company.py`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.authz.v1 import AddCompanyMemberRequest
from authz_service import main
from authz_service.extension import AuthzExtension, Count, Question
from authz_service.models import Company, CompanyMember
from authz_service.servicer import AuthzServiceImpl
from grpclib.const import Status

_MANY = 1_000_000


@pytest.fixture(autouse=True)
def _no_nats(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("authz_service.servicer.publish_permissions_changed", AsyncMock())


def _company() -> Company:
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    return Company(
        id="c-1", name="Acme", slug=None, status="active", created_by=None,
        created_at=moment, updated_at=moment, deleted_at=None,
    )


def _member(**kw: object) -> CompanyMember:
    fields: dict[str, object] = {
        "id": "m-1", "company_id": "c-1", "user_id": "u-1", "is_company_manager": False,
        "status": "active", "created_at": datetime(2026, 1, 1, tzinfo=UTC), "deleted_at": None,
    }
    fields.update(kw)
    return CompanyMember(**fields)


def _repo(*, existing: CompanyMember | None = None) -> MagicMock:
    repo = MagicMock()
    repo.get_company = AsyncMock(return_value=_company())
    repo.get_company_member = AsyncMock(return_value=existing)
    repo.add_company_member = AsyncMock(return_value=_member())
    repo.count_active_company_members = AsyncMock(return_value=_MANY)
    return repo


def _member_request() -> AddCompanyMemberRequest:
    return AddCompanyMemberRequest(company_id="c-1", user_id="u-1")


@pytest.mark.asyncio
async def test_a_member_is_added_and_no_seat_is_counted() -> None:
    repo = _repo()

    await AuthzServiceImpl(repo).add_company_member(_member_request())

    repo.add_company_member.assert_awaited_once()
    repo.get_company_member.assert_not_awaited()
    repo.count_active_company_members.assert_not_awaited()


class _Refuses(AuthzExtension):
    async def admit_member(self, company_id: str, *, is_active_member: Question, active_members: Count) -> None:
        raise grpclib.GRPCError(Status.RESOURCE_EXHAUSTED, "this build refuses members")


@pytest.mark.asyncio
async def test_the_servicer_main_builds_carries_the_extension_the_build_has(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, type]] = []

    def load(package: str, contract: type) -> AuthzExtension:
        asked.append((package, contract))
        return _Refuses()

    monkeypatch.setattr(main, "load_extension", load)
    repo = _repo()

    with pytest.raises(grpclib.GRPCError) as refused:
        await main.build_servicer(repo).add_company_member(_member_request())

    assert refused.value.status == Status.RESOURCE_EXHAUSTED
    assert asked == [("authz_service", AuthzExtension)]
    repo.add_company_member.assert_not_awaited()


class _Records(AuthzExtension):
    def __init__(self) -> None:
        self.seen: dict[str, object] = {}

    async def admit_member(self, company_id: str, *, is_active_member: Question, active_members: Count) -> None:
        self.seen["company"] = company_id
        self.seen["is_active_member"] = await is_active_member()
        self.seen["members"] = await active_members()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("existing", "active"),
    [
        (None, False),
        (_member(), True),
        (_member(deleted_at=datetime(2026, 2, 1, tzinfo=UTC)), False),
        (_member(status="suspended"), False),
    ],
    ids=["not a member", "an active member", "a removed member", "a suspended member"],
)
async def test_the_extension_is_handed_the_real_counts(existing: CompanyMember | None, active: bool) -> None:
    repo = _repo(existing=existing)
    extension = _Records()
    servicer = AuthzServiceImpl(repo, extension=extension)

    await servicer.add_company_member(_member_request())

    assert extension.seen == {"company": "c-1", "is_active_member": active, "members": _MANY}
    repo.get_company_member.assert_awaited_with("c-1", "u-1")
    repo.count_active_company_members.assert_awaited_with("c-1")
