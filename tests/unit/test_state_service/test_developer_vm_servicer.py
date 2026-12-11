"""Unit tests for the DeveloperVM CRUD servicer (T3.3.a, ADR-025)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    BeginToolkitUpdateRequest,
    CreateDeveloperVmRequest,
    DeleteDeveloperVmRequest,
    GetDeveloperVmRequest,
    IssueDeveloperVmTokenRequest,
    ListDeveloperVMsRequest,
    RecordAgentVersionRequest,
    RecordToolkitUpdateResultRequest,
    RevokeDeveloperVmRequest,
    SetDeveloperVmHostRequest,
    UpdateDeveloperVmLastSeenRequest,
    VmAgentTokenState,
)
from state_service.models import DeveloperVM
from state_service.servicer import StateServiceImpl
from state_service.vm_token_storage import VmTokenIssue


def _vm_row(
    *,
    id_: str = "vm-1",
    user_id: str = "user-1",
    name: str = "laptop",
    enrollment_status: str = "pending",
    revoked_at: datetime | None = None,
    company_id: str | None = None,
) -> DeveloperVM:
    now = datetime.now(UTC)
    return DeveloperVM(
        id=id_,
        user_id=user_id,
        name=name,
        enrollment_status=enrollment_status,
        first_connected_at=None,
        last_seen_at=None,
        revoked_at=revoked_at,
        vm_metadata={},
        created_at=now,
        company_id=company_id,
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    fixed_expires = datetime.now(UTC) + timedelta(days=7)
    repo.create_developer_vm_with_token = AsyncMock(
        return_value=(_vm_row(), "jti-abc", fixed_expires),
    )
    repo.list_developer_vms = AsyncMock(return_value=[])
    repo.revoke_developer_vm = AsyncMock(return_value=(True, 1))
    repo.delete_developer_vm = AsyncMock(return_value=(True, True, 2))
    repo.get_developer_vm = AsyncMock(return_value=_vm_row())
    repo.update_developer_vm_last_seen = AsyncMock(
        return_value=_vm_row(enrollment_status="online"),
    )
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


def _future_epoch(days: int = 7) -> int:
    return int((datetime.now(UTC) + timedelta(days=days)).timestamp())


@pytest.mark.asyncio
class TestCreateDeveloperVM:
    async def test_happy_path_returns_vm_and_jti(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.create_developer_vm(
            CreateDeveloperVmRequest(
                user_id="user-1",
                name="laptop",
                scopes=["exec", "dev_server"],
                expires_at=_future_epoch(),
            ),
        )
        assert resp.vm.id == "vm-1"
        assert resp.token_jti == "jti-abc"
        # Canonicalised scopes: sorted + deduplicated.
        assert resp.scopes == ["dev_server", "exec"]
        repo_mock.create_developer_vm_with_token.assert_awaited_once()

    async def test_company_id_stamped_and_exposed(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """ADR-041 phase 7.2: the request's company is passed to the repo and the
        created VM exposes it on the proto so the agent token can be scoped."""
        repo_mock.create_developer_vm_with_token = AsyncMock(
            return_value=(_vm_row(company_id="co-9"), "jti", datetime.now(UTC)),
        )
        resp = await servicer.create_developer_vm(
            CreateDeveloperVmRequest(
                user_id="user-1", name="laptop", scopes=["exec"],
                expires_at=_future_epoch(), company_id="co-9",
            ),
        )
        assert resp.vm.company_id == "co-9"
        assert repo_mock.create_developer_vm_with_token.await_args.kwargs["company_id"] == "co-9"

    async def test_empty_company_id_maps_to_none(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.create_developer_vm(
            CreateDeveloperVmRequest(
                user_id="user-1", name="laptop", scopes=["exec"],
                expires_at=_future_epoch(),
            ),
        )
        assert repo_mock.create_developer_vm_with_token.await_args.kwargs["company_id"] is None

    async def test_canonicalises_scopes_sorted_and_deduped(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.create_developer_vm(
            CreateDeveloperVmRequest(
                user_id="user-1",
                name="laptop",
                scopes=["exec", "exec", "  dev_server  ", "analysis"],
                expires_at=_future_epoch(),
            ),
        )
        kwargs = repo_mock.create_developer_vm_with_token.await_args.kwargs
        assert kwargs["scopes"] == ["analysis", "dev_server", "exec"]

    async def test_rejects_missing_user_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_developer_vm(
                CreateDeveloperVmRequest(
                    user_id="",
                    name="laptop",
                    scopes=["exec"],
                    expires_at=_future_epoch(),
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_empty_name(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_developer_vm(
                CreateDeveloperVmRequest(
                    user_id="u-1", name="   ", scopes=["exec"],
                    expires_at=_future_epoch(),
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_empty_scopes(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_developer_vm(
                CreateDeveloperVmRequest(
                    user_id="u-1", name="laptop", scopes=[],
                    expires_at=_future_epoch(),
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_all_whitespace_scopes(
        self, servicer: StateServiceImpl,
    ) -> None:
        # ``scopes=["   "]`` → after canonicalisation produces empty set.
        # The sanity check must fire, otherwise the repo would be called
        # with an empty-scope INSERT that the DB would still accept.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_developer_vm(
                CreateDeveloperVmRequest(
                    user_id="u-1", name="laptop", scopes=["   ", ""],
                    expires_at=_future_epoch(),
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_non_positive_expires_at(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_developer_vm(
                CreateDeveloperVmRequest(
                    user_id="u-1", name="laptop", scopes=["exec"],
                    expires_at=0,
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_past_expires_at(
        self, servicer: StateServiceImpl,
    ) -> None:
        past = int((datetime.now(UTC) - timedelta(days=1)).timestamp())
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_developer_vm(
                CreateDeveloperVmRequest(
                    user_id="u-1", name="laptop", scopes=["exec"],
                    expires_at=past,
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestListDeveloperVMs:
    async def test_returns_vms_for_user(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.list_developer_vms.return_value = [
            _vm_row(id_="vm-1", name="laptop"),
            _vm_row(id_="vm-2", name="desktop"),
        ]
        resp = await servicer.list_developer_v_ms(
            ListDeveloperVMsRequest(user_id="user-1"),
        )
        assert [v.id for v in resp.vms] == ["vm-1", "vm-2"]
        repo_mock.list_developer_vms.assert_awaited_once_with(
            user_id="user-1", company_id=None,
        )

    async def test_rejects_empty_user_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.list_developer_v_ms(
                ListDeveloperVMsRequest(user_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestRevokeDeveloperVM:
    async def test_happy_path_reports_token_count(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.revoke_developer_vm.return_value = (True, 3)
        resp = await servicer.revoke_developer_vm(
            RevokeDeveloperVmRequest(vm_id="vm-1", user_id="user-1"),
        )
        assert resp.tokens_revoked == 3

    async def test_missing_vm_raises_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Repo returns (False, 0) for both "doesn't exist" and
        # "belongs to another user" — the servicer collapses both into
        # NOT_FOUND so enumeration cannot leak other users' VM ids.
        repo_mock.revoke_developer_vm.return_value = (False, 0)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.revoke_developer_vm(
                RevokeDeveloperVmRequest(vm_id="gone", user_id="user-1"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_rejects_empty_vm_id(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.revoke_developer_vm(
                RevokeDeveloperVmRequest(vm_id="", user_id="user-1"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_empty_user_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.revoke_developer_vm(
                RevokeDeveloperVmRequest(vm_id="vm-1", user_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestDeleteDeveloperVM:
    """T-VM-purge — operator permanently removes an already-revoked VM."""

    async def test_happy_path_reports_token_count(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_developer_vm.return_value = (True, True, 4)
        resp = await servicer.delete_developer_vm(
            DeleteDeveloperVmRequest(vm_id="vm-1", user_id="user-1"),
        )
        assert resp.tokens_deleted == 4
        repo_mock.delete_developer_vm.assert_awaited_once_with("vm-1", "user-1")

    async def test_missing_vm_raises_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # (existed=False) collapses "missing" and "not-yours" into
        # NOT_FOUND — same enumeration-safety contract as revoke.
        repo_mock.delete_developer_vm.return_value = (False, False, 0)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.delete_developer_vm(
                DeleteDeveloperVmRequest(vm_id="gone", user_id="user-1"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_active_vm_raises_failed_precondition(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # The VM exists but is not revoked — refuse to purge a live
        # record out from under a connected agent.
        repo_mock.delete_developer_vm.return_value = (True, False, 0)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.delete_developer_vm(
                DeleteDeveloperVmRequest(vm_id="vm-1", user_id="user-1"),
            )
        assert exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "revoked" in (exc_info.value.message or "")

    async def test_rejects_empty_vm_id(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.delete_developer_vm(
                DeleteDeveloperVmRequest(vm_id="", user_id="user-1"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_empty_user_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.delete_developer_vm(
                DeleteDeveloperVmRequest(vm_id="vm-1", user_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestGetDeveloperVM:
    """New in T3.6.b — agent-gateway uses this to verify vm_id claim."""

    async def test_happy_path_returns_vm(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_developer_vm.return_value = _vm_row(
            id_="vm-99", enrollment_status="online",
        )
        resp = await servicer.get_developer_vm(
            GetDeveloperVmRequest(vm_id="vm-99"),
        )
        assert resp.vm.id == "vm-99"
        assert resp.vm.enrollment_status == "online"

    async def test_missing_vm_raises_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_developer_vm.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_developer_vm(
                GetDeveloperVmRequest(vm_id="unknown"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_rejects_empty_vm_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_developer_vm(
                GetDeveloperVmRequest(vm_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestUpdateDeveloperVMLastSeen:
    """Heartbeat path — agent-gateway calls this on every AgentHeartbeat."""

    async def test_happy_path_returns_updated_row(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Repo returned the VM already flipped to online.
        repo_mock.update_developer_vm_last_seen.return_value = _vm_row(
            id_="vm-1", enrollment_status="online",
        )
        resp = await servicer.update_developer_vm_last_seen(
            UpdateDeveloperVmLastSeenRequest(vm_id="vm-1"),
        )
        assert resp.vm.id == "vm-1"
        assert resp.vm.enrollment_status == "online"

    async def test_missing_vm_raises_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.update_developer_vm_last_seen.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_developer_vm_last_seen(
                UpdateDeveloperVmLastSeenRequest(vm_id="unknown"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_rejects_empty_vm_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_developer_vm_last_seen(
                UpdateDeveloperVmLastSeenRequest(vm_id=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestSetDeveloperVMHost:
    """T10.4.c.0 — operator-managed network address for P10 Dev server preview."""

    async def test_happy_path_returns_vm_with_host(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        updated = _vm_row(id_="vm-1", enrollment_status="online")
        updated.vm_host = "192.168.1.50"
        repo_mock.set_developer_vm_host = AsyncMock(return_value=updated)
        resp = await servicer.set_developer_vm_host(
            SetDeveloperVmHostRequest(vm_id="vm-1", vm_host="192.168.1.50"),
        )
        assert resp.vm.id == "vm-1"
        assert resp.vm.vm_host == "192.168.1.50"
        repo_mock.set_developer_vm_host.assert_awaited_once_with(
            "vm-1", "192.168.1.50", if_empty=False, actor_id=None,
        )

    async def test_empty_vm_host_clears_column(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Empty string → operator clears the column (VM lost connectivity).
        Stored as NULL — proto wire surface is empty string."""
        cleared = _vm_row(id_="vm-1", enrollment_status="online")
        cleared.vm_host = None
        repo_mock.set_developer_vm_host = AsyncMock(return_value=cleared)
        resp = await servicer.set_developer_vm_host(
            SetDeveloperVmHostRequest(vm_id="vm-1", vm_host=""),
        )
        assert resp.vm.vm_host == ""
        # Repo called with None (DB NULL), not empty string.
        repo_mock.set_developer_vm_host.assert_awaited_once_with(
            "vm-1", None, if_empty=False, actor_id=None,
        )

    async def test_whitespace_stripped(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Operator paste with leading/trailing whitespace must normalise."""
        updated = _vm_row(id_="vm-1")
        updated.vm_host = "vm-laptop.lan"
        repo_mock.set_developer_vm_host = AsyncMock(return_value=updated)
        await servicer.set_developer_vm_host(
            SetDeveloperVmHostRequest(vm_id="vm-1", vm_host="  vm-laptop.lan  "),
        )
        repo_mock.set_developer_vm_host.assert_awaited_once_with(
            "vm-1", "vm-laptop.lan", if_empty=False, actor_id=None,
        )

    async def test_if_empty_true_passes_through_to_repo(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """T10.4.followup-b.2 — agent heartbeat forwarder calls with
        ``if_empty=True`` so its self-report doesn't clobber operator
        override.  Servicer must thread the flag through unchanged."""
        updated = _vm_row(id_="vm-1")
        updated.vm_host = "192.168.1.50"
        repo_mock.set_developer_vm_host = AsyncMock(return_value=updated)
        await servicer.set_developer_vm_host(
            SetDeveloperVmHostRequest(
                vm_id="vm-1", vm_host="192.168.1.50", if_empty=True,
            ),
        )
        repo_mock.set_developer_vm_host.assert_awaited_once_with(
            "vm-1", "192.168.1.50", if_empty=True, actor_id=None,
        )

    async def test_if_empty_with_empty_vm_host_is_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """``if_empty=True`` + empty vm_host is a no-op shape: the guard
        exists to skip overwrites, not to clear.  Reject so misuse
        surfaces early instead of silently no-opping."""
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_developer_vm_host(
                SetDeveloperVmHostRequest(
                    vm_id="vm-1", vm_host="", if_empty=True,
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "if_empty" in (exc_info.value.message or "")
        # Repo MUST NOT have been called — fail-fast at servicer layer.
        repo_mock.set_developer_vm_host.assert_not_called()

    async def test_actor_id_passes_through_to_repo(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """T10.4.followup-c — operator UI populates ``actor_id`` from
        the session; servicer threads it to the repo so the audit
        trail attributes the change to a real user."""
        updated = _vm_row(id_="vm-1")
        updated.vm_host = "192.168.1.50"
        repo_mock.set_developer_vm_host = AsyncMock(return_value=updated)
        await servicer.set_developer_vm_host(
            SetDeveloperVmHostRequest(
                vm_id="vm-1", vm_host="192.168.1.50",
                actor_id="user-42",
            ),
        )
        repo_mock.set_developer_vm_host.assert_awaited_once_with(
            "vm-1", "192.168.1.50",
            if_empty=False, actor_id="user-42",
        )

    async def test_empty_actor_id_collapses_to_none(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """T10.4.followup-c precedence: empty actor_id (agent-gateway
        heartbeat forwarder shape) collapses to None at the servicer
        boundary so the repo's ``actor_id is not None`` gate skips
        the audit round-trip.  Wire-level empty string MUST NOT be
        confused with "real actor named ''"; the audit log is
        operator-only."""
        updated = _vm_row(id_="vm-1")
        updated.vm_host = "192.168.1.50"
        repo_mock.set_developer_vm_host = AsyncMock(return_value=updated)
        await servicer.set_developer_vm_host(
            SetDeveloperVmHostRequest(
                vm_id="vm-1", vm_host="192.168.1.50",
                actor_id="",  # explicit empty wire value
            ),
        )
        repo_mock.set_developer_vm_host.assert_awaited_once_with(
            "vm-1", "192.168.1.50",
            if_empty=False, actor_id=None,  # None, not ""
        )

    async def test_oversized_actor_id_rejected_at_servicer(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """T10.4.followup-c post-review: AuditLog.actor_id column is
        String(64); reject longer values at the servicer so a
        malformed caller surfaces as clean INVALID_ARGUMENT instead
        of a mid-transaction Postgres "value too long" error after
        the audit-SELECT has already run."""
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_developer_vm_host(
                SetDeveloperVmHostRequest(
                    vm_id="vm-1", vm_host="1.2.3.4",
                    actor_id="x" * 65,
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "actor_id" in (exc_info.value.message or "")
        assert "64" in (exc_info.value.message or "")
        # Repo MUST NOT have been called — fail-fast at servicer layer.
        repo_mock.set_developer_vm_host.assert_not_called()


@pytest.mark.asyncio
class TestRecordAgentVersion:
    """T-VMU — agent-gateway persists the toolkit version on every hello."""

    async def test_happy_path_threads_fields_to_repo(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        updated = _vm_row(id_="vm-1", enrollment_status="online")
        updated.installed_bundle_id = "babc123def456"
        updated.agent_version = "v0.4.1 (babc123def456)"
        repo_mock.record_agent_version = AsyncMock(return_value=updated)
        resp = await servicer.record_agent_version(
            RecordAgentVersionRequest(
                vm_id="vm-1",
                installed_bundle_id="babc123def456",
                agent_version="v0.4.1 (babc123def456)",
            ),
        )
        assert resp.vm.installed_bundle_id == "babc123def456"
        repo_mock.record_agent_version.assert_awaited_once_with(
            "vm-1",
            installed_bundle_id="babc123def456",
            agent_version="v0.4.1 (babc123def456)",
            last_update_status="",
            last_update_error="",
            last_update_bundle_id="",
        )

    async def test_terminal_echo_threaded(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """A rolled-back echo is passed through so the repo can surface it."""
        updated = _vm_row(id_="vm-1", enrollment_status="online")
        updated.installed_bundle_id = "bprevious00000"
        updated.update_status = "rolled_back"
        repo_mock.record_agent_version = AsyncMock(return_value=updated)
        await servicer.record_agent_version(
            RecordAgentVersionRequest(
                vm_id="vm-1",
                installed_bundle_id="bprevious00000",
                agent_version="prev",
                last_update_status="rolled_back",
                last_update_error="stream did not open",
                last_update_bundle_id="bnew1234567890",
            ),
        )
        repo_mock.record_agent_version.assert_awaited_once_with(
            "vm-1",
            installed_bundle_id="bprevious00000",
            agent_version="prev",
            last_update_status="rolled_back",
            last_update_error="stream did not open",
            last_update_bundle_id="bnew1234567890",
        )

    async def test_missing_vm_raises_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.record_agent_version = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.record_agent_version(
                RecordAgentVersionRequest(vm_id="ghost", installed_bundle_id="b1"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_rejects_empty_vm_id(self, servicer: StateServiceImpl) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.record_agent_version(
                RecordAgentVersionRequest(vm_id="", installed_bundle_id="b1"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestBeginToolkitUpdate:
    """T-VMU — workflow marks a VM update in flight, audited by actor."""

    async def test_happy_path_threads_actor(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        updated = _vm_row(id_="vm-1", enrollment_status="online")
        updated.update_status = "updating"
        updated.requested_bundle_id = "bnew1234567890"
        repo_mock.begin_toolkit_update = AsyncMock(return_value=updated)
        resp = await servicer.begin_toolkit_update(
            BeginToolkitUpdateRequest(
                vm_id="vm-1", target_bundle_id="bnew1234567890", actor_id="user-42",
            ),
        )
        assert resp.vm.update_status == "updating"
        repo_mock.begin_toolkit_update.assert_awaited_once_with(
            "vm-1", "bnew1234567890", actor_id="user-42",
        )

    async def test_empty_actor_collapses_to_none(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        updated = _vm_row(id_="vm-1")
        updated.update_status = "updating"
        repo_mock.begin_toolkit_update = AsyncMock(return_value=updated)
        await servicer.begin_toolkit_update(
            BeginToolkitUpdateRequest(vm_id="vm-1", target_bundle_id="b1", actor_id=""),
        )
        repo_mock.begin_toolkit_update.assert_awaited_once_with(
            "vm-1", "b1", actor_id=None,
        )

    async def test_oversized_actor_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.begin_toolkit_update(
                BeginToolkitUpdateRequest(
                    vm_id="vm-1", target_bundle_id="b1", actor_id="x" * 65,
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_vm_raises_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.begin_toolkit_update = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.begin_toolkit_update(
                BeginToolkitUpdateRequest(vm_id="ghost", target_bundle_id="b1"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestRecordToolkitUpdateResult:
    """T-VMU — workflow writes the terminal update outcome."""

    async def test_happy_path_success_sets_installed(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        updated = _vm_row(id_="vm-1", enrollment_status="online")
        updated.update_status = "succeeded"
        updated.installed_bundle_id = "bnew1234567890"
        repo_mock.record_toolkit_update_result = AsyncMock(return_value=updated)
        resp = await servicer.record_toolkit_update_result(
            RecordToolkitUpdateResultRequest(
                vm_id="vm-1", status="succeeded",
                bundle_id="bnew1234567890", actor_id="system",
            ),
        )
        assert resp.vm.update_status == "succeeded"
        assert resp.vm.installed_bundle_id == "bnew1234567890"
        repo_mock.record_toolkit_update_result.assert_awaited_once_with(
            "vm-1", "succeeded",
            bundle_id="bnew1234567890", error="", actor_id="system",
        )

    async def test_rejects_empty_status(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.record_toolkit_update_result(
                RecordToolkitUpdateResultRequest(vm_id="vm-1", status=""),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_empty_vm_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.record_toolkit_update_result(
                RecordToolkitUpdateResultRequest(vm_id="", status="failed"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_missing_vm_raises_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.record_toolkit_update_result = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.record_toolkit_update_result(
                RecordToolkitUpdateResultRequest(vm_id="ghost", status="failed"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestSetDeveloperVMHostValidation:
    """T10.4.c.0 — ``vm_host`` validation (continuation of
    TestSetDeveloperVMHost; relocated below the T-VMU toolkit classes)."""

    async def test_missing_vm_id_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_developer_vm_host(
                SetDeveloperVmHostRequest(vm_host="192.168.1.50"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "vm_id is required" in (exc_info.value.message or "")

    async def test_oversized_vm_host_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_developer_vm_host(
                SetDeveloperVmHostRequest(vm_id="vm-1", vm_host="a" * 256),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "≤255 chars" in (exc_info.value.message or "")

    @pytest.mark.parametrize(
        "bad_host",
        [
            "http://vm-laptop.lan",
            "https://192.168.1.50",
            "tcp://10.0.0.5:3000",
            "ssh://dev1.example.com",
        ],
    )
    async def test_scheme_prefix_rejected(
        self, servicer: StateServiceImpl, bad_host: str,
    ) -> None:
        """Operator passes a bare host — Caddy upstream composes
        ``<vm_host>:<port>`` so a scheme prefix would silently produce
        broken upstreams.  Reject up-front with a clear message."""
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_developer_vm_host(
                SetDeveloperVmHostRequest(vm_id="vm-1", vm_host=bad_host),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "bare host" in (exc_info.value.message or "")

    async def test_missing_vm_raises_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Caller (admin UI / install-script) targeting an unknown vm_id
        gets NOT_FOUND, not an obscure SQL error."""
        repo_mock.set_developer_vm_host = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_developer_vm_host(
                SetDeveloperVmHostRequest(vm_id="unknown", vm_host="1.2.3.4"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    # T10.4.c.0 post-review — port-suffix paste-trap defence.  Operator
    # mistakes vm_host field as "address:port"; Caddy upstream would
    # silently compose ``host:operator-port:caddy-port`` and break the
    # proxy.  Reject up-front with a clear message.

    @pytest.mark.parametrize(
        "bad_host",
        [
            "192.168.1.50:3000",     # IPv4 + port suffix
            "vm-laptop.lan:8080",    # hostname + port suffix
            "::1",                   # bare IPv6 (must be bracketed)
            "2001:db8::1",           # bare IPv6 (must be bracketed)
            "[::1]:3000",            # bracketed IPv6 BUT with port suffix
            "[2001:db8::1]:8080",    # bracketed IPv6 BUT with port suffix
        ],
    )
    async def test_port_suffix_or_bare_ipv6_rejected(
        self, servicer: StateServiceImpl, bad_host: str,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_developer_vm_host(
                SetDeveloperVmHostRequest(vm_id="vm-1", vm_host=bad_host),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        # Error mentions port + bracketed-IPv6 hint so the operator
        # understands BOTH classes of paste mistake.
        msg = exc_info.value.message or ""
        assert "port suffix" in msg
        assert "bracketed" in msg

    @pytest.mark.parametrize(
        "good_host",
        [
            "192.168.1.50",          # IPv4
            "vm-laptop.lan",         # hostname
            "dev1.preview.example.com",  # FQDN
            "[::1]",                 # bracketed IPv6 loopback
            "[2001:db8::1]",         # bracketed IPv6 literal
            "[fe80::1%eth0]",        # bracketed IPv6 with zone id
        ],
    )
    async def test_valid_host_shapes_accepted(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        good_host: str,
    ) -> None:
        """Companion test to ``test_port_suffix_or_bare_ipv6_rejected`` —
        pin the shapes that MUST pass so a stricter rule shipped in
        the future breaks the test, not real operators."""
        updated = _vm_row(id_="vm-1")
        updated.vm_host = good_host
        repo_mock.set_developer_vm_host = AsyncMock(return_value=updated)
        resp = await servicer.set_developer_vm_host(
            SetDeveloperVmHostRequest(vm_id="vm-1", vm_host=good_host),
        )
        assert resp.vm.vm_host == good_host


@pytest.mark.asyncio
class TestPlacement:
    """Where an agent runs (RN-5.2): a person's machine, or the local agent the installation registers
    on the Council server itself. Stored in ``vm_metadata`` at creation; nothing else writes it.
    """

    async def test_the_council_host_placement_reaches_the_ledger(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.create_developer_vm(
            CreateDeveloperVmRequest(
                user_id="user-1", name="council", scopes=["exec"],
                expires_at=_future_epoch(), placement="council_host",
            ),
        )
        kwargs = repo_mock.create_developer_vm_with_token.await_args.kwargs
        assert kwargs["placement"] == "council_host"

    async def test_no_placement_is_a_developer_machine(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.create_developer_vm(
            CreateDeveloperVmRequest(
                user_id="user-1", name="laptop", scopes=["exec"], expires_at=_future_epoch(),
            ),
        )
        assert repo_mock.create_developer_vm_with_token.await_args.kwargs["placement"] == "vm"

    async def test_an_unknown_placement_is_refused_before_the_ledger(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.create_developer_vm(
                CreateDeveloperVmRequest(
                    user_id="user-1", name="x", scopes=["exec"],
                    expires_at=_future_epoch(), placement="cloud",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "placement" in (exc.value.message or "")
        repo_mock.create_developer_vm_with_token.assert_not_awaited()

    async def test_the_stored_placement_is_read_back_onto_the_wire(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        row = _vm_row()
        row.vm_metadata = {"placement": "council_host"}
        repo_mock.get_developer_vm = AsyncMock(return_value=row)

        resp = await servicer.get_developer_vm(GetDeveloperVmRequest(vm_id="vm-1"))

        assert resp.vm.placement == "council_host"

    async def test_a_row_from_before_the_field_reads_as_a_developer_machine(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.get_developer_vm(GetDeveloperVmRequest(vm_id="vm-1"))

        assert resp.vm.placement == "vm"


_VM_UUID = "6f1c3c1e-2b8f-4e43-9a51-0d1d3a7d4b11"
_USER_UUID = "0b7f2a4e-91d3-4c55-8e2a-5a0e9f1c2d33"


@pytest.mark.asyncio
class TestIssueDeveloperVMToken:
    """A fresh token for the SAME machine (RN-5.2): tasks hold ``vm_id``, so renewing by
    replacing the machine would strand them.
    """

    async def test_a_new_token_keeps_the_machine(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        expires = datetime.now(UTC) + timedelta(days=365)
        repo_mock.issue_developer_vm_token = AsyncMock(return_value=VmTokenIssue(
            vm=_vm_row(enrollment_status="online"), token_jti="jti-new",
            scopes=("dev_server", "exec"), tokens_retired=1,
        ))

        resp = await servicer.issue_developer_vm_token(IssueDeveloperVmTokenRequest(
            vm_id=_VM_UUID, user_id=_USER_UUID, expires_at=int(expires.timestamp()),
        ))

        assert resp.vm.id == "vm-1"
        assert resp.token_jti == "jti-new"
        assert resp.scopes == ["dev_server", "exec"]
        assert resp.tokens_retired == 1
        assert resp.expires_at == int(expires.timestamp())

    @pytest.mark.parametrize(("outcome", "status"), [
        ("missing", grpclib.const.Status.NOT_FOUND),
        ("revoked", grpclib.const.Status.FAILED_PRECONDITION),
        ("no_grants", grpclib.const.Status.FAILED_PRECONDITION),
    ])
    async def test_a_refusal_is_a_status(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
        outcome: str, status: grpclib.const.Status,
    ) -> None:
        repo_mock.issue_developer_vm_token = AsyncMock(return_value=outcome)

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.issue_developer_vm_token(IssueDeveloperVmTokenRequest(
                vm_id=_VM_UUID, user_id=_USER_UUID, expires_at=_future_epoch(),
            ))

        assert exc.value.status == status
        assert exc.value.message

    @pytest.mark.parametrize("bad", [
        {"vm_id": "", "user_id": _USER_UUID},
        {"vm_id": _VM_UUID, "user_id": ""},
        # Not a UUID: Postgres would refuse it as a DBAPIError, i.e. a 500 to the caller.
        {"vm_id": "no-such-vm", "user_id": _USER_UUID},
        {"vm_id": _VM_UUID, "user_id": _USER_UUID, "expires_at": 0},
        {"vm_id": _VM_UUID, "user_id": _USER_UUID, "expires_at": 1},  # long past
    ])
    async def test_a_malformed_request_never_reaches_the_ledger(
        self, servicer: StateServiceImpl, repo_mock: MagicMock, bad: dict,
    ) -> None:
        repo_mock.issue_developer_vm_token = AsyncMock()

        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.issue_developer_vm_token(
                IssueDeveloperVmTokenRequest(**{"expires_at": _future_epoch(), **bad}),
            )

        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.issue_developer_vm_token.assert_not_awaited()


@pytest.mark.asyncio
class TestTheTokenAnAgentAuthenticatesWith:
    """RN-5.2: a VM's token can be replaced while the VM lives, so whoever authenticates an agent
    asks about the token too, not only the VM."""

    @pytest.mark.parametrize(("ledger", "wire"), [
        ("live", VmAgentTokenState.LIVE),
        ("revoked", VmAgentTokenState.REVOKED),
        ("unknown", VmAgentTokenState.UNKNOWN),
    ])
    async def test_the_ledger_answers_for_the_named_token(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
        ledger: str, wire: VmAgentTokenState,
    ) -> None:
        repo_mock.vm_agent_token_state = AsyncMock(return_value=ledger)

        resp = await servicer.get_developer_vm(
            GetDeveloperVmRequest(vm_id="vm-1", token_jti="jti-abc"),
        )

        assert resp.token_state == wire
        repo_mock.vm_agent_token_state.assert_awaited_once_with("vm-1", "jti-abc")

    async def test_a_plain_read_asks_nothing_about_tokens(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.vm_agent_token_state = AsyncMock()

        resp = await servicer.get_developer_vm(GetDeveloperVmRequest(vm_id="vm-1"))

        assert resp.token_state == VmAgentTokenState.UNSPECIFIED
        repo_mock.vm_agent_token_state.assert_not_awaited()


_COMPANY_A = "0a0a0a0a-0000-4000-8000-00000000000a"
_COMPANY_B = "0b0b0b0b-0000-4000-8000-00000000000b"
_MACHINE = "1c1c1c1c-0000-4000-8000-00000000001c"


@pytest.mark.asyncio
class TestAMachineIsOpenToCompanies:
    """RN-D21: a machine is open to a set of companies, whose members run tasks on it without a
    grant. Where the set starts is the repository's (``tests/integration/test_state_postgres.py``,
    ``TestAMachineIsOpenToCompaniesPostgres``); this is the RPC that changes it."""

    async def test_a_machine_is_opened_to_the_companies_chosen_once_each(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        from ai_council_proto.ai_council.state.v1 import SetDeveloperVmCompaniesRequest

        opened = _vm_row(id_=_MACHINE)
        opened.shared_company_ids = [_COMPANY_A, _COMPANY_B]
        repo_mock.set_developer_vm_companies = AsyncMock(return_value=opened)

        resp = await servicer.set_developer_vm_companies(SetDeveloperVmCompaniesRequest(
            vm_id=_MACHINE, company_ids=[_COMPANY_B, _COMPANY_A, _COMPANY_A], actor_id="admin-1",
        ))

        repo_mock.set_developer_vm_companies.assert_awaited_once_with(
            vm_id=_MACHINE, company_ids=[_COMPANY_A, _COMPANY_B], actor_id="admin-1",
        )
        assert resp.vm.shared_company_ids == [_COMPANY_A, _COMPANY_B]

    async def test_a_company_that_is_not_an_id_is_refused_before_the_write(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        from ai_council_proto.ai_council.state.v1 import SetDeveloperVmCompaniesRequest

        repo_mock.set_developer_vm_companies = AsyncMock()
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.set_developer_vm_companies(SetDeveloperVmCompaniesRequest(
                vm_id=_MACHINE, company_ids=["Default Company"], actor_id="admin-1",
            ))

        assert exc.value.status is grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.set_developer_vm_companies.assert_not_awaited()

    async def test_a_machine_that_is_not_there_is_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        from ai_council_proto.ai_council.state.v1 import SetDeveloperVmCompaniesRequest

        repo_mock.set_developer_vm_companies = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.set_developer_vm_companies(SetDeveloperVmCompaniesRequest(
                vm_id=_MACHINE, company_ids=[_COMPANY_A], actor_id="admin-1",
            ))

        assert exc.value.status is grpclib.const.Status.NOT_FOUND

    async def test_the_wire_carries_the_companies_a_machine_is_open_to(self) -> None:
        from state_service.developer_vm_wire import vm_to_proto

        row = _vm_row(id_=_MACHINE)
        row.shared_company_ids = [_COMPANY_A]

        assert vm_to_proto(row).shared_company_ids == [_COMPANY_A]
