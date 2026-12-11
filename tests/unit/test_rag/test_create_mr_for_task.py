"""Tests for ``create_mr_for_task`` glue (T8.4).

Sequential 3-step orchestration:
  1. ``dispatch_create_mr`` → forge-service ``CreateMR`` (mandatory)
  2. ``state.set_task_mr`` (best-effort — failure logs, doesn't block)
  3. ``state.update_task`` status="submitted" (best-effort)
Plus a best-effort ``record_mr_audit`` row alongside.

Invariant under test: once the forge call succeeds the operator sees a
success response REGARDLESS of state-service health.  The MR exists on
the forge; ``task_mr_poll`` will eventually catch up if SetTaskMR
failed.  This is the "post-write degradation" path called out in the
proto comment.
"""
from __future__ import annotations

from typing import Any

import pytest
from rag_service.create_mr_for_task import (
    MRAlreadyExistsError,
    create_mr_for_task,
)
from rag_service.dispatch_create_mr import (
    CreateMrDispatchError,
    CreateMrResult,
)


class _StubDispatcher:
    """Pluggable replacement for :func:`dispatch_create_mr`."""

    def __init__(
        self,
        *,
        result: CreateMrResult | None = None,
        raises: BaseException | None = None,
    ) -> None:
        self._result = result or CreateMrResult(
            provider_mr_id="42",
            number=42,
            web_url="https://gitlab.example.com/x/y/-/merge_requests/42",
            mr_state="open",
            source_branch="feat-foo",
            target_branch="main",
        )
        self._raises = raises
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> CreateMrResult:
        self.calls.append(kwargs)
        if self._raises is not None:
            raise self._raises
        return self._result


class _StubSetTaskMr:
    def __init__(self, *, raises: BaseException | None = None) -> None:
        self._raises = raises
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)
        if self._raises is not None:
            raise self._raises


class _StubUpdateTaskStatus:
    def __init__(self, *, raises: BaseException | None = None) -> None:
        self._raises = raises
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)
        if self._raises is not None:
            raise self._raises


class _StubAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)


class _StubSignalMrCreated:
    """Pluggable replacement for the orchestrator signal helper (T8.5)."""

    def __init__(self, *, raises: BaseException | None = None) -> None:
        self._raises = raises
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)
        if self._raises is not None:
            raise self._raises


class _StubGetTaskMrFields:
    """Pluggable replacement for the step-0 GetTask pre-check (T8.5.followup-b).

    Default: returns ``("", "")`` — i.e., task has no MR yet, so the
    glue proceeds to the forge dispatch.  Set ``provider_id`` non-empty
    to drive the short-circuit branch; set ``raises`` to simulate a
    state-service failure.
    """

    def __init__(
        self,
        *,
        provider_id: str = "",
        web_url: str = "",
        raises: BaseException | None = None,
    ) -> None:
        self._provider_id = provider_id
        self._web_url = web_url
        self._raises = raises
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> tuple[str, str]:
        self.calls.append(kwargs)
        if self._raises is not None:
            raise self._raises
        return (self._provider_id, self._web_url)


# Annotated as ``dict[str, Any]`` so ``**_BASE_KWARGS`` unpacking does
# not collide with the function's non-str kwargs (``signal_mr_created``,
# ``dispatch``, etc.) under pyright's strict re-check on signature
# changes.  Values are all strings in practice.
_BASE_KWARGS: dict[str, Any] = {
    "user_id": "u-1",
    "project_id": "p-1",
    "task_id": "t-1",
    "provider": "github",
    "provider_repo_id": "acme/alpha",
    "source_branch": "feat-foo",
    "target_branch": "main",
    "title": "feat: foo",
    "description": "body",
}


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_happy_path_returns_result_and_calls_each_step() -> None:
    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr()
    update_status = _StubUpdateTaskStatus()
    audit = _StubAudit()
    get_task_mr_fields = _StubGetTaskMrFields()
    signal_mr_created = _StubSignalMrCreated()

    result = await create_mr_for_task(
        **_BASE_KWARGS,
        dispatch=dispatcher,
        set_task_mr=set_task_mr,
        update_task_status=update_status,
        record_audit=audit,
        signal_mr_created=signal_mr_created,
        get_task_mr_fields=get_task_mr_fields,
    )

    # 1. forge call
    assert len(dispatcher.calls) == 1
    forge_kw = dispatcher.calls[0]
    assert forge_kw["user_id"] == "u-1"
    assert forge_kw["provider"] == "github"
    assert forge_kw["provider_repo_id"] == "acme/alpha"
    assert forge_kw["source_branch"] == "feat-foo"
    assert forge_kw["target_branch"] == "main"
    assert forge_kw["title"] == "feat: foo"
    assert forge_kw["description"] == "body"

    # 2. SetTaskMR — fields stamped on the task row
    assert len(set_task_mr.calls) == 1
    sm_kw = set_task_mr.calls[0]
    assert sm_kw["task_id"] == "t-1"
    assert sm_kw["mr_provider_id"] == "42"
    assert sm_kw["mr_state"] == "open"
    assert sm_kw["mr_web_url"].startswith("https://")
    assert sm_kw["mr_target_branch"] == "main"

    # 3. status flip to submitted
    assert len(update_status.calls) == 1
    us_kw = update_status.calls[0]
    assert us_kw["task_id"] == "t-1"
    assert us_kw["status"] == "submitted"

    # 4. audit row
    assert len(audit.calls) == 1
    a_kw = audit.calls[0]
    assert a_kw["user_id"] == "u-1"
    assert a_kw["project_id"] == "p-1"
    assert a_kw["task_id"] == "t-1"
    assert a_kw["action"] == "created"
    extra = a_kw["payload_extra"]
    assert extra["provider_mr_id"] == "42"
    assert extra["title"] == "feat: foo"
    assert extra["target_branch"] == "main"
    assert "web_url" in extra

    # Returned shape preserved
    assert result.provider_mr_id == "42"
    assert result.number == 42
    assert result.mr_state == "open"


# ---------------------------------------------------------------------------
# Forge failure: typed error propagates, NO state writes, NO audit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_forge_failure_propagates_and_skips_state_writes() -> None:
    dispatcher = _StubDispatcher(raises=CreateMrDispatchError("forge offline"))
    set_task_mr = _StubSetTaskMr()
    update_status = _StubUpdateTaskStatus()
    audit = _StubAudit()
    get_task_mr_fields = _StubGetTaskMrFields()
    signal_mr_created = _StubSignalMrCreated()

    with pytest.raises(CreateMrDispatchError) as excinfo:
        await create_mr_for_task(
            **_BASE_KWARGS,
            dispatch=dispatcher,
            set_task_mr=set_task_mr,
            update_task_status=update_status,
            record_audit=audit,
            signal_mr_created=signal_mr_created,
            get_task_mr_fields=get_task_mr_fields,
        )

    assert "forge offline" in str(excinfo.value)
    # Forge failure means MR does NOT exist — must not stamp the row,
    # must not flip status, must not log a "created" audit row, and
    # must not fire the workflow signal (T8.5: signal is conditional
    # on a real MR existing on the forge).
    assert set_task_mr.calls == []
    assert update_status.calls == []
    assert audit.calls == []
    assert signal_mr_created.calls == []


# ---------------------------------------------------------------------------
# Post-forge state degradation: success returned regardless
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_task_mr_failure_does_not_block_success() -> None:
    """SetTaskMR failure leaves the task row un-stamped; the sweep
    eventually catches up via ``task_mr_poll``.  Operator still sees
    success — the MR exists on the forge and they can navigate via
    the URL."""
    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr(raises=RuntimeError("state offline"))
    update_status = _StubUpdateTaskStatus()
    audit = _StubAudit()
    get_task_mr_fields = _StubGetTaskMrFields()
    signal_mr_created = _StubSignalMrCreated()

    result = await create_mr_for_task(
        **_BASE_KWARGS,
        dispatch=dispatcher,
        set_task_mr=set_task_mr,
        update_task_status=update_status,
        record_audit=audit,
        signal_mr_created=signal_mr_created,
        get_task_mr_fields=get_task_mr_fields,
    )

    assert result.provider_mr_id == "42"
    # SetTaskMR was attempted
    assert len(set_task_mr.calls) == 1
    # And the subsequent steps still ran — degradation is per-step,
    # not a circuit-break for the whole post-forge tail.
    assert len(update_status.calls) == 1
    assert len(audit.calls) == 1
    # Signal still fires — the workflow needs to advance even when
    # state-service is degraded.
    assert len(signal_mr_created.calls) == 1


@pytest.mark.asyncio
async def test_update_status_failure_does_not_block_success() -> None:
    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr()
    update_status = _StubUpdateTaskStatus(raises=RuntimeError("state offline"))
    audit = _StubAudit()
    get_task_mr_fields = _StubGetTaskMrFields()
    signal_mr_created = _StubSignalMrCreated()

    result = await create_mr_for_task(
        **_BASE_KWARGS,
        dispatch=dispatcher,
        set_task_mr=set_task_mr,
        update_task_status=update_status,
        record_audit=audit,
        signal_mr_created=signal_mr_created,
        get_task_mr_fields=get_task_mr_fields,
    )

    assert result.provider_mr_id == "42"
    # Audit still fires even though status flip failed.
    assert len(audit.calls) == 1
    # Signal still fires.
    assert len(signal_mr_created.calls) == 1


@pytest.mark.asyncio
async def test_audit_failure_swallowed_by_writer_contract() -> None:
    """The writer is best-effort by its own contract — it never
    raises.  Glue forwards any payload the writer accepts.  This test
    pins behaviour by handing in a writer that DOES raise (a contract
    violation): the glue must catch it, not propagate."""

    class _RaisingAudit:
        async def __call__(self, **_kwargs: Any) -> None:
            raise RuntimeError("audit broken")

    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr()
    update_status = _StubUpdateTaskStatus()
    signal_mr_created = _StubSignalMrCreated()
    get_task_mr_fields = _StubGetTaskMrFields()

    # Must not raise.
    result = await create_mr_for_task(
        **_BASE_KWARGS,
        dispatch=dispatcher,
        set_task_mr=set_task_mr,
        update_task_status=update_status,
        record_audit=_RaisingAudit(),
        signal_mr_created=signal_mr_created,
        get_task_mr_fields=get_task_mr_fields,
    )
    assert result.provider_mr_id == "42"
    # Audit raised, signal must still fire (independent step).
    assert len(signal_mr_created.calls) == 1


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_missing_task_id_raises_value_error() -> None:
    """Glue's local validation covers fields the dispatcher doesn't
    see.  ``task_id`` and ``project_id`` are not threaded into
    ``dispatch_create_mr``, so this is the only place they get checked
    before the post-forge state writes attempt."""
    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr()
    update_status = _StubUpdateTaskStatus()
    audit = _StubAudit()
    # No get_task_mr_fields stub — glue's local validation aborts before
    # step 0, so the pre-check never runs.
    bad = {**_BASE_KWARGS, "task_id": ""}

    with pytest.raises(ValueError):
        await create_mr_for_task(
            **bad,
            dispatch=dispatcher,
            set_task_mr=set_task_mr,
            update_task_status=update_status,
            record_audit=audit,
        )
    # Fail-fast — never call the forge.
    assert dispatcher.calls == []


@pytest.mark.asyncio
async def test_missing_project_id_raises_value_error() -> None:
    dispatcher = _StubDispatcher()
    bad = {**_BASE_KWARGS, "project_id": ""}
    with pytest.raises(ValueError):
        await create_mr_for_task(
            **bad,
            dispatch=dispatcher,
            set_task_mr=_StubSetTaskMr(),
            update_task_status=_StubUpdateTaskStatus(),
            record_audit=_StubAudit(),
        )
    assert dispatcher.calls == []


@pytest.mark.asyncio
async def test_dispatcher_validation_propagates() -> None:
    """A ValueError out of the dispatcher (empty user_id / provider /
    etc.) propagates verbatim — it's the same exception type the
    servicer maps to INVALID_ARGUMENT, so no need to re-wrap."""

    async def _validating_dispatch(**_kwargs: Any) -> CreateMrResult:
        msg = "user_id is required"
        raise ValueError(msg)

    bad = {**_BASE_KWARGS, "user_id": ""}
    with pytest.raises(ValueError):
        await create_mr_for_task(
            **bad,
            dispatch=_validating_dispatch,
            set_task_mr=_StubSetTaskMr(),
            update_task_status=_StubUpdateTaskStatus(),
            record_audit=_StubAudit(),
            get_task_mr_fields=_StubGetTaskMrFields(),
        )


# ---------------------------------------------------------------------------
# Step 5: signal_mr_created (T8.5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_signal_mr_created_called_with_task_id() -> None:
    """T8.5 step 5: glue fires the orchestrator signal so the workflow
    advances ``active → submitted``. The persisted ``status='submitted''``
    from step 3 alone is not enough — the workflow's own state machine
    waits on the ``mr_created`` flag in step 3 before it can observe
    the subsequent ``mr_merged`` signal from ``task_mr_poll``."""
    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr()
    update_status = _StubUpdateTaskStatus()
    audit = _StubAudit()
    get_task_mr_fields = _StubGetTaskMrFields()
    signal_mr_created = _StubSignalMrCreated()

    await create_mr_for_task(
        **_BASE_KWARGS,
        dispatch=dispatcher,
        set_task_mr=set_task_mr,
        update_task_status=update_status,
        record_audit=audit,
        signal_mr_created=signal_mr_created,
        get_task_mr_fields=get_task_mr_fields,
    )

    assert len(signal_mr_created.calls) == 1
    assert signal_mr_created.calls[0] == {"task_id": "t-1"}


@pytest.mark.asyncio
async def test_signal_failure_does_not_block_success() -> None:
    """T8.5 step 5 is best-effort. Orchestrator outage / terminated
    workflow / NAT mishap must NOT bubble up — the MR exists on the
    forge and the persisted task row is correct; the operator should
    see success regardless of workflow-signal delivery."""
    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr()
    update_status = _StubUpdateTaskStatus()
    audit = _StubAudit()
    get_task_mr_fields = _StubGetTaskMrFields()
    signal_mr_created = _StubSignalMrCreated(
        raises=RuntimeError("orchestrator unreachable"),
    )

    result = await create_mr_for_task(
        **_BASE_KWARGS,
        dispatch=dispatcher,
        set_task_mr=set_task_mr,
        update_task_status=update_status,
        record_audit=audit,
        signal_mr_created=signal_mr_created,
        get_task_mr_fields=get_task_mr_fields,
    )

    assert result.provider_mr_id == "42"
    # Signal was attempted; the prior steps still ran fully.
    assert len(signal_mr_created.calls) == 1
    assert len(audit.calls) == 1


# ---------------------------------------------------------------------------
# Step 0: GetTask idempotency pre-check (T8.5.followup-b)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idempotency_short_circuit_on_existing_mr() -> None:
    """T8.5.followup-b: a double-click on "Create MR" — or a retry from
    a future MCP/CLI client — must NOT fire a duplicate forge ``CreateMR``.
    Step 0 reads the task row; if ``mr_provider_id`` is non-empty, raise
    ``MRAlreadyExistsError`` BEFORE the dispatch step, carrying the
    existing MR's identity for the caller's "view MR" affordance."""
    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr()
    update_status = _StubUpdateTaskStatus()
    audit = _StubAudit()
    signal_mr_created = _StubSignalMrCreated()
    get_task_mr_fields = _StubGetTaskMrFields(
        provider_id="42",
        web_url="https://gitlab.example.com/x/y/-/merge_requests/42",
    )

    with pytest.raises(MRAlreadyExistsError) as excinfo:
        await create_mr_for_task(
            **_BASE_KWARGS,
            dispatch=dispatcher,
            set_task_mr=set_task_mr,
            update_task_status=update_status,
            record_audit=audit,
            signal_mr_created=signal_mr_created,
            get_task_mr_fields=get_task_mr_fields,
        )

    # Exception carries existing MR identity for the UI to render
    # "view MR" without an extra fetch.
    assert excinfo.value.task_id == "t-1"
    assert excinfo.value.provider_mr_id == "42"
    assert excinfo.value.mr_web_url.endswith("/merge_requests/42")
    # str() embeds the URL — servicer forwards the message into the
    # gRPC ALREADY_EXISTS detail.
    assert "MR !42" in str(excinfo.value)
    assert "/merge_requests/42" in str(excinfo.value)

    # Pre-check fired exactly once with the right task_id.
    assert len(get_task_mr_fields.calls) == 1
    assert get_task_mr_fields.calls[0] == {"task_id": "t-1", "repo_name": ""}

    # Critical invariant: NOTHING downstream of step 0 ran.
    assert dispatcher.calls == []
    assert set_task_mr.calls == []
    assert update_status.calls == []
    assert audit.calls == []
    assert signal_mr_created.calls == []


@pytest.mark.asyncio
async def test_idempotency_short_circuit_with_empty_web_url() -> None:
    """Defensive path: a task row could carry an mr_provider_id without
    a stored mr_web_url (e.g. a sweep wrote the provider id before the
    URL stamping landed). Short-circuit still fires — the operator can
    still navigate via the forge directly using the id."""
    dispatcher = _StubDispatcher()
    get_task_mr_fields = _StubGetTaskMrFields(provider_id="7", web_url="")

    with pytest.raises(MRAlreadyExistsError) as excinfo:
        await create_mr_for_task(
            **_BASE_KWARGS,
            dispatch=dispatcher,
            set_task_mr=_StubSetTaskMr(),
            update_task_status=_StubUpdateTaskStatus(),
            record_audit=_StubAudit(),
            signal_mr_created=_StubSignalMrCreated(),
            get_task_mr_fields=get_task_mr_fields,
        )

    assert excinfo.value.provider_mr_id == "7"
    assert excinfo.value.mr_web_url == ""
    assert "no url stored" in str(excinfo.value)
    assert dispatcher.calls == []


@pytest.mark.asyncio
async def test_step_zero_get_task_failure_propagates_no_dispatch() -> None:
    """State-service down → step 0 propagates the gRPC error. The forge
    call must NOT proceed when we cannot prove the task row is in the
    "no MR yet" state. Servicer maps the propagated error to the
    appropriate gRPC status (NOT_FOUND, UNAVAILABLE, etc.)."""
    dispatcher = _StubDispatcher()
    set_task_mr = _StubSetTaskMr()
    get_task_mr_fields = _StubGetTaskMrFields(
        raises=RuntimeError("state-service unavailable"),
    )

    with pytest.raises(RuntimeError, match="state-service unavailable"):
        await create_mr_for_task(
            **_BASE_KWARGS,
            dispatch=dispatcher,
            set_task_mr=set_task_mr,
            update_task_status=_StubUpdateTaskStatus(),
            record_audit=_StubAudit(),
            signal_mr_created=_StubSignalMrCreated(),
            get_task_mr_fields=get_task_mr_fields,
        )

    # Fail-loud on step 0 — no forge call attempted.
    assert dispatcher.calls == []
    assert set_task_mr.calls == []
