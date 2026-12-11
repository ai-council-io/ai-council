"""Council-side dispatch helper for forge-service ``CreateMR`` (T8.4).

Mirror of :mod:`fetch_branch_protection` for the workspace «Create MR»
click.  Single-shot ``ForgeServiceStub.create_mr`` call, returns a small
:class:`CreateMrResult` dataclass on success, folds gRPC + transport
failures into a single :class:`CreateMrDispatchError` so the upstream
glue (``create_mr_for_task``) has one thing to catch.

Why a separate dispatcher per op (not a generic ``ForgeServiceStub``
wrapper): each caller gets a typed return (``CreateMrResult`` not raw
``ForgeMergeRequest``) and a per-op exception type the servicer can map
to a per-op gRPC status.  ~30 LOC envelope duplication is the price;
the alternative leaks proto details into every upstream handler.

Channel hygiene: production factory opens a short-lived
``create_stub(ForgeServiceStub, settings.forge_service_host)`` for the single RPC and
closes it with ``close_channel_safely`` in ``finally`` — same pattern as
:mod:`fetch_branch_protection`.  No pooling: «Create MR» is a one-click
low-frequency action.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ai_council_proto.ai_council.forge.v1 import (
    CreateMrRequest,
    CreateMrResponse,
    ForgeMrState,
    ForgeServiceStub,
)
from ai_council_shared.forge_providers import forge_names
from ai_council_shared.grpc_client import (
    one_shot_call,
)
from grpclib import GRPCError

from rag_service.config import settings

logger = logging.getLogger(__name__)


# Map ForgeMrState enum → canonical lowercase string used by
# ``Task.mr_state`` (matches state-service ``SetTaskMR`` vocabulary).
# Kept here rather than in ``ai_council_shared`` because no other call
# site needs the round-trip today; if a second consumer appears, lift.
_STATE_TO_STRING: dict[ForgeMrState, str] = {
    ForgeMrState.OPEN: "open",
    ForgeMrState.MERGED: "merged",
    ForgeMrState.CLOSED: "closed",
    ForgeMrState.LOCKED: "locked",
}


@dataclass(frozen=True)
class CreateMrResult:
    """Successful forge-side MR creation.

    Frozen because there's no good reason to mutate a freshly-created
    MR record in-process.  Mirrors :class:`PushResult` /
    :class:`CommitResult` shape conventions so audit_log row builders
    can use the same `(*, ...)` keyword pattern across all three ops.
    """

    provider_mr_id: str
    number: int
    web_url: str
    mr_state: str
    source_branch: str
    target_branch: str


class CreateMrDispatchError(RuntimeError):
    """Raised when the forge-service ``CreateMR`` call fails.

    Covers grpclib status errors (FAILED_PRECONDITION on user-not-
    connected; UNAVAILABLE on transport blip; INVALID_ARGUMENT on
    forge-side validation reject; INTERNAL on bug) and any other
    transport-level exception.

    The rag-service ``CreateMRForTask`` servicer (T8.4) catches this
    and maps to ``UNAVAILABLE`` so api-gateway returns 503 — the
    operator clicks retry once the forge or transport stabilises.
    """


class _SupportsCreateMr(Protocol):
    """Subset of ``ForgeServiceStub`` we depend on.

    Tests inject lightweight stubs implementing only this method.
    Same Protocol pattern as the other rag-service helpers — duplicated
    rather than lifted into a shared module so each helper keeps its
    own narrow import surface.
    """

    async def create_mr(self, request: CreateMrRequest) -> CreateMrResponse: ...


ForgeStubFactory = Callable[[], _SupportsCreateMr]


async def dispatch_create_mr(  # noqa: PLR0913 — forge contract is wide
    *,
    user_id: str,
    provider: str,
    provider_repo_id: str,
    source_branch: str,
    target_branch: str,
    title: str,
    description: str,
    forge_stub_factory: ForgeStubFactory | None = None,
) -> CreateMrResult:
    """Open a merge / pull request via forge-service.

    Args:
        user_id: Council session user — forge-service uses this to
            resolve which OAuth token / installation to call the forge
            with.
        provider: ``"gitlab"`` or ``"github"``.  Forge-service rejects
            unknowns at the seam.
        provider_repo_id: Forge-side repo id (numeric on GitLab,
            ``owner/name`` on GitHub).
        source_branch: Branch to be merged in (matches the task's
            working branch).
        target_branch: Branch the MR should merge into (typically
            ``main`` / ``develop``).
        title: MR title.  Operator-edited.
        description: MR body.  Empty string allowed (no body).
        forge_stub_factory: Override for the ForgeServiceStub source.
            Defaults to a one-shot channel via :class:`_OneShotForgeStub`.

    Returns:
        :class:`CreateMrResult` with the forge-assigned id + URL +
        state.

    Raises:
        CreateMrDispatchError: forge-service unreachable, returned an
            error status, or the transport raised.
        ValueError: any of ``user_id``, ``provider``,
            ``provider_repo_id``, ``source_branch``, ``target_branch``,
            ``title`` is empty.  ``description`` is optional.
            Fail-fast — a malformed request never reaches forge-service.
    """
    if not user_id:
        msg = "user_id is required"
        raise ValueError(msg)
    if not provider:
        msg = f"provider is required ({forge_names()})"
        raise ValueError(msg)
    if not provider_repo_id:
        msg = "provider_repo_id is required"
        raise ValueError(msg)
    if not source_branch:
        msg = "source_branch is required"
        raise ValueError(msg)
    if not target_branch:
        msg = "target_branch is required"
        raise ValueError(msg)
    if not title:
        msg = "title is required"
        raise ValueError(msg)

    factory = forge_stub_factory or _default_forge_stub_factory
    stub = factory()
    try:
        response = await stub.create_mr(
            CreateMrRequest(
                user_id=user_id,
                provider=provider,
                provider_repo_id=provider_repo_id,
                source_branch=source_branch,
                target_branch=target_branch,
                title=title,
                description=description,
            ),
        )
    except GRPCError as exc:
        status_name = exc.status.name if exc.status is not None else "UNKNOWN"
        msg = (
            f"forge-service CreateMR failed ({status_name}): "
            f"{exc.message or exc}"
        )
        raise CreateMrDispatchError(msg) from exc
    except Exception as exc:  # noqa: BLE001 — translate everything to one type
        msg = f"forge-service CreateMR raised: {exc}"
        raise CreateMrDispatchError(msg) from exc

    mr = response.mr
    # `mr.diff_refs` is deliberately NOT projected here. This result becomes the
    # task's MR link — identity and state, the six fields below — and the
    # triplet is only ever needed to place a comment on a diff line, which the
    # publication path fetches fresh via GetMRState. Carrying it through here
    # would also carry it STALE: the shas move on every push to the source
    # branch, and a task row is not re-read when that happens.
    return CreateMrResult(
        provider_mr_id=mr.provider_mr_id,
        number=mr.number,
        web_url=mr.web_url,
        # A freshly-created MR is always open; UNSPECIFIED on the wire
        # would be a forge contract violation, so coerce to "open"
        # rather than emit an empty string downstream.
        mr_state=_STATE_TO_STRING.get(mr.state, "open"),
        source_branch=mr.source_branch,
        target_branch=mr.target_branch,
    )


def _default_forge_stub_factory() -> _SupportsCreateMr:
    """Production stub source — short-lived channel per single RPC."""
    return _OneShotForgeStub()


class _OneShotForgeStub:
    """T31 locals-only pattern — channel + stub never on self.

    Mirror of ``fetch_branch_protection._OneShotForgeStub``.  Channel
    open/close hygiene goes through the shared ``create_channel`` helper
    (ADR-022) — direct ``Channel(...)`` construction is forbidden in
    production code.
    """

    async def create_mr(self, request: CreateMrRequest) -> CreateMrResponse:
        return await one_shot_call(
            ForgeServiceStub,
            settings.forge_service_host,
            lambda stub: stub.create_mr(request),
        )
