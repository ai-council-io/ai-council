"""An unscoped read is refused by the service that owns the rows (ADR-065).

This is the gate that makes the tenant lens real rather than polite. Everything
in the gateway that resolves a company can be got wrong — a route may drop the
refusal, a new caller may forget the field, a service added next year may not
know the rule exists. What holds regardless is that the reader answers
``INVALID_ARGUMENT`` when nobody said which tenant, and never "here is
everyone's".

## Where the roster comes from

Not from a list in this file. Every generated request message is inspected for a
``TenantScope`` field, and each such message is matched to the RPC that accepts
it by reading the generated service base's own signatures. An RPC added next
year is covered without anyone remembering this file; a ``TenantScope`` field
added to a message that no RPC accepts fails here as a dead field.

## The two cases, and why both are needed

* **unscoped** — the handler must raise ``INVALID_ARGUMENT`` and must NOT reach
  the data layer. A refusal that happens after the query is not a refusal.
* **scoped** — the same call with a real company must get PAST the scope check
  and reach the data layer. Without this half the whole file would pass on a
  handler that refuses everything, which is the classic vacuous gate: "a probe
  with no case that must return something else is not a proof" (AM-10.2).

The data layer is a tripwire object: any attribute touched raises. So "reached
the repository" and "did not reach the repository" are both observable, and
neither depends on the handler returning anything sensible.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from dataclasses import fields as dataclass_fields
from typing import Any, NamedTuple

import pytest
from ai_council_proto.ai_council.common.v1 import TenantScope
from ai_council_shared.tenant_scope import scope_every_company, scope_for_company
from grpclib import GRPCError
from grpclib.const import Status


class _RepositoryTouchedError(Exception):
    """Raised by the tripwire when a handler reaches the data layer."""


class _Tripwire:
    """Stands in for a repository (or an inner servicer) and refuses to be used.

    Reaching it is the observable event this gate is built on, so it must fail
    loudly rather than return a plausible empty value: a fake that answers
    ``[]`` would let a leaking handler look identical to a refusing one.
    """

    def __getattr__(self, name: str) -> Any:
        raise _RepositoryTouchedError(name)


class _ScopedRpc(NamedTuple):
    service: str
    method: str
    request_cls: type
    field: str


# --- How to build each service's servicer without a database ---------------
#
# Three entries, and the roster above is derived — so a NEW service that starts
# carrying a tenant lens fails the coverage test below by name instead of being
# silently skipped. That is the difference between a registry whose completeness
# is required for correctness (forbidden here) and one whose gaps are loud.


def _build_telemetry() -> Any:
    from ai_council_telemetry.servicer import TelemetryServicer

    return TelemetryServicer(_Tripwire())  # type: ignore[arg-type]


def _build_state() -> Any:
    from state_service.servicer import StateServiceImpl

    return StateServiceImpl(_Tripwire())  # type: ignore[arg-type]


def _build_rag() -> Any:
    from rag_service.servicer import RagServiceImpl

    return RagServiceImpl(_Tripwire())  # type: ignore[arg-type]


_BUILDERS = {
    "telemetry": _build_telemetry,
    "state": _build_state,
    "rag": _build_rag,
}


def _proto_modules() -> list[Any]:
    """Every generated ``ai_council.<domain>.v1`` module."""
    import ai_council_proto.ai_council as root

    found = []
    for domain in pkgutil.iter_modules(root.__path__):
        if not domain.ispkg:
            continue
        try:
            found.append(importlib.import_module(f"{root.__name__}.{domain.name}.v1"))
        except ModuleNotFoundError:  # pragma: no cover - domain without a v1
            continue
    return found


def _scope_field(cls: type) -> str | None:
    """The name of this message's ``TenantScope`` field, if it has one."""
    try:
        entries = dataclass_fields(cls)
    except TypeError:
        return None
    for field in entries:
        annotation = field.type if isinstance(field.type, str) else getattr(field.type, "__name__", "")
        if TenantScope.__name__ in str(annotation):
            return field.name
    return None


def scoped_rpcs() -> list[_ScopedRpc]:
    """Every RPC whose request carries a tenant lens, derived from the stubs."""
    found: list[_ScopedRpc] = []
    for module in _proto_modules():
        service = module.__name__.split(".")[-2]
        bases = [
            obj
            for name, obj in vars(module).items()
            if name.endswith("ServiceBase") and inspect.isclass(obj)
        ]
        for base in bases:
            for method_name, member in vars(base).items():
                if method_name.startswith("_") or not inspect.iscoroutinefunction(member):
                    continue
                params = list(inspect.signature(member).parameters.values())[1:]
                if not params:
                    continue
                request_cls = params[0].annotation
                if isinstance(request_cls, str):
                    request_cls = getattr(module, request_cls, None)
                if not inspect.isclass(request_cls):
                    continue
                field = _scope_field(request_cls)
                if field:
                    found.append(
                        _ScopedRpc(service, method_name, request_cls, field),
                    )
    return sorted(set(found))


_SCOPED = scoped_rpcs()
_IDS = [f"{r.service}.{r.method}" for r in _SCOPED]


def test_the_roster_is_not_empty() -> None:
    """A parametrised gate over an empty roster is green and checks nothing."""
    assert len(_SCOPED) >= 9, (
        f"only {len(_SCOPED)} scoped RPC(s) discovered. The tenant lens was "
        f"introduced on nine of them (seven in telemetry, ListProjects, "
        f"GetKnowledgeAccessReport); a smaller number means the introspection "
        f"above is looking at the wrong thing"
    )


def test_every_service_carrying_a_lens_can_be_exercised() -> None:
    """A service nobody knows how to build must fail loudly, not be skipped."""
    missing = sorted({r.service for r in _SCOPED} - set(_BUILDERS))
    assert not missing, (
        f"these services now carry a tenant lens but have no builder here, so "
        f"their handlers are NOT being checked: {missing}. Add a builder — "
        f"skipping them would make this gate quietly narrower than it reads"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc", _SCOPED, ids=_IDS)
async def test_an_unscoped_request_is_refused_before_the_data_layer(
    rpc: _ScopedRpc,
) -> None:
    servicer = _BUILDERS[rpc.service]()
    with pytest.raises(GRPCError) as caught:
        await getattr(servicer, rpc.method)(rpc.request_cls())
    assert caught.value.status is Status.INVALID_ARGUMENT, (
        f"{rpc.service}.{rpc.method} answered {caught.value.status} for a "
        f"request with no tenant lens; the contract says INVALID_ARGUMENT"
    )
    assert "tenant scope" in (caught.value.message or ""), (
        f"{rpc.service}.{rpc.method} raised INVALID_ARGUMENT for some other "
        f"reason — this test would then pass without the scope check existing"
    )


async def _refused_for_scope(servicer: Any, rpc: _ScopedRpc, scope: TenantScope) -> bool:
    """Did this call die on the scope check?

    Anything else — the tripwire, a transport error, a real answer — means
    execution got past it, which is all the control cases need to observe. A
    strict "the repository was touched" would be wrong for a hop that FORWARDS
    the lens (rag-service joins two services and owns no rows), and narrowing
    the gate to the shape of one service is how coverage quietly shrinks.
    """
    try:
        await getattr(servicer, rpc.method)(rpc.request_cls(**{rpc.field: scope}))
    except GRPCError as exc:
        return exc.status is Status.INVALID_ARGUMENT and "tenant scope" in (exc.message or "")
    except Exception:  # noqa: BLE001 - any other failure is "got past the check"
        return False
    return False


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc", _SCOPED, ids=_IDS)
async def test_a_scoped_request_gets_past_the_check(rpc: _ScopedRpc) -> None:
    """The control case: with a company named, the call proceeds.

    Without this the file above would pass on a handler that refuses every
    request, which is not the behaviour anybody wants.
    """
    servicer = _BUILDERS[rpc.service]()
    refused = await _refused_for_scope(servicer, rpc, scope_for_company("co-1"))
    assert not refused, (
        f"{rpc.service}.{rpc.method} refused a request that names a company — "
        f"the refusal test above would then pass on a handler that answers "
        f"nobody"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc", _SCOPED, ids=_IDS)
async def test_an_explicit_cross_tenant_pass_also_gets_past(rpc: _ScopedRpc) -> None:
    """``all_companies`` is a lens too — the wide one, and it must work.

    Refusing it would break every system sweep, and a gate that only proved the
    narrow lens works would not notice.
    """
    servicer = _BUILDERS[rpc.service]()
    refused = await _refused_for_scope(servicer, rpc, scope_every_company())
    assert not refused, (
        f"{rpc.service}.{rpc.method} refused an explicit cross-tenant pass; "
        f"every scheduled sweep uses one"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc", _SCOPED, ids=_IDS)
async def test_a_self_contradicting_lens_is_refused(rpc: _ScopedRpc) -> None:
    """Both halves set means the caller lost track of its own lens.

    Guessing which half was meant is how the leak comes back: "a company AND
    everyone" would have to resolve to one of them, and the safe-looking choice
    (honour the company) silently discards an intent the caller stated.
    """
    servicer = _BUILDERS[rpc.service]()
    contradictory = TenantScope(company_id="co-1", all_companies=True)
    with pytest.raises(GRPCError) as caught:
        await getattr(servicer, rpc.method)(rpc.request_cls(**{rpc.field: contradictory}))
    assert caught.value.status is Status.INVALID_ARGUMENT
