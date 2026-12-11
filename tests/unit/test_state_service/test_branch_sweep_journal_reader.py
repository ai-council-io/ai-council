"""The install-wide branch-sweep journal reader (audit AF-340).

Three properties, and each of them is the reason the RPC exists rather than a widened
``GetLastBranchSyncRun``:

* an unscoped read is REFUSED and never reaches the repository — the refusal is the whole
  point of ``TenantScope`` (ADR-065), and asserting only the raise would pass on a handler
  that refuses after already querying;
* the project NAME travels, because an install-wide list of UUIDs answers nothing;
* ``examined`` travels beside ``total``, because with ``only_failed`` an install where
  nothing is broken and an install nobody has ever swept both answer with an empty list.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import TenantScope
from ai_council_proto.ai_council.state.v1 import ListBranchSyncRunsRequest
from state_service.models import BranchSyncRun
from state_service.servicer import StateServiceImpl

_NOW = datetime(2026, 8, 27, 9, 0, tzinfo=UTC)


def _row(*, project_id: str = "p-1", errors: list[str] | None = None) -> BranchSyncRun:
    return BranchSyncRun(
        id="run-1",
        project_id=project_id,
        trigger="sweep",
        repos_synced=1,
        branches_upserted=4,
        edges_written=4,
        marked_deleted=0,
        overlays_ordered=3,
        overlays_rebuilt=2,
        overlays_deferred=1,
        overlays_dormant=0,
        overlays_inactive=0,
        nothing_to_sweep=False,
        # Every column, because this model has no Python-side defaults: the server defaults
        # fill rows the DATABASE writes, and a row constructed here is validated before it
        # ever reaches one. A field added to the model therefore lands as a validation error
        # in tests that never mention it — which is how these two arrived.
        branches_pending=0,
        converged=True,
        refused=[],
        errors=errors if errors is not None else [],
        started_at=_NOW,
        finished_at=_NOW,
    )


def _impl(**repo_kwargs: object) -> tuple[StateServiceImpl, AsyncMock]:
    repo = AsyncMock()
    repo.list_branch_sync_runs = AsyncMock(**repo_kwargs)
    return StateServiceImpl(repo), repo


@pytest.mark.asyncio
async def test_an_unscoped_request_is_refused_before_the_repository_is_touched() -> None:
    impl, repo = _impl(return_value=([], 0, 0))

    with pytest.raises(grpclib.GRPCError) as exc:
        await impl.list_branch_sync_runs(ListBranchSyncRunsRequest())

    assert exc.value.status is grpclib.Status.INVALID_ARGUMENT
    # The assertion that matters: refusing AFTER the query would still raise, and would
    # still have read every tenant's rows on the way.
    repo.list_branch_sync_runs.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_company_becomes_a_where_clause() -> None:
    impl, repo = _impl(return_value=([(_row(), "council")], 1, 1))

    resp = await impl.list_branch_sync_runs(
        ListBranchSyncRunsRequest(scope=TenantScope(company_id="co-1"), limit=10),
    )

    assert repo.list_branch_sync_runs.await_args.kwargs["company_id"] == "co-1"
    assert [i.project_name for i in resp.items] == ["council"]
    assert resp.items[0].run.id == "run-1"


@pytest.mark.asyncio
async def test_an_explicit_cross_tenant_pass_lifts_the_where_clause() -> None:
    impl, repo = _impl(return_value=([], 0, 0))

    await impl.list_branch_sync_runs(
        ListBranchSyncRunsRequest(scope=TenantScope(all_companies=True)),
    )

    # ``None`` means "no WHERE clause" and is reachable only through all_companies.
    assert repo.list_branch_sync_runs.await_args.kwargs["company_id"] is None


@pytest.mark.asyncio
async def test_an_empty_failed_page_still_carries_its_denominator() -> None:
    """The case the whole ``examined`` field exists for.

    Zero failures out of 3552 sweeps and zero failures out of nothing ever swept produce the
    same empty list. Only the second number tells the reader which one they are looking at.
    """
    impl, _ = _impl(return_value=([], 0, 3552))

    resp = await impl.list_branch_sync_runs(
        ListBranchSyncRunsRequest(
            scope=TenantScope(company_id="co-1"), only_failed=True,
        ),
    )

    assert resp.total == 0
    assert resp.examined == 3552


@pytest.mark.asyncio
async def test_a_never_swept_install_says_zero_of_zero() -> None:
    """The control for the case above — the two must not answer identically."""
    impl, _ = _impl(return_value=([], 0, 0))

    resp = await impl.list_branch_sync_runs(
        ListBranchSyncRunsRequest(
            scope=TenantScope(company_id="co-1"), only_failed=True,
        ),
    )

    assert (resp.total, resp.examined) == (0, 0)


@pytest.mark.asyncio
async def test_the_page_arguments_reach_the_repository_verbatim() -> None:
    impl, repo = _impl(return_value=([], 0, 0))

    await impl.list_branch_sync_runs(
        ListBranchSyncRunsRequest(
            scope=TenantScope(company_id="co-1"),
            project_id="p-9",
            only_failed=True,
            limit=25,
            offset=50,
        ),
    )

    kwargs = repo.list_branch_sync_runs.await_args.kwargs
    assert kwargs["project_id"] == "p-9"
    assert kwargs["only_failed"] is True
    assert kwargs["limit"] == 25
    assert kwargs["offset"] == 50
