"""The only sanctioned way to build and read a ``TenantScope`` (ADR-065).

Hand-written, and it lives in ``ai_council_shared`` since 2026-08-26. It used to sit
inside ``packages/proto-gen`` — a GENERATED package — on the stated grounds that
``ai_council_shared`` imported no proto anywhere and four bundles depend on shared
without betterproto. AF-87 measured that premise and found it false: ``export/queries.py``
had been importing proto at module level, undeclared, and the four lean bundles stayed
lean only because none of them imports that submodule.

So the property was never held by the placement. It is held now by a DECLARATION —
``ai-council-shared[proto]`` — which a consumer of this module must name, and which
``tests/unit/test_shared/test_proto_free_bundles_stay_proto_free.py`` enforces from both
sides of the seam. Living in a generated package bought nothing and cost a real fragility:
hand-written code survived ``scripts/gen-proto.sh`` only because that script happens to
wipe the ``ai_council/`` subtree rather than the package — a property of one line of a
shell script, not of the package it lived in.

## Why the type exists at all

Until this, a tenant filter travelled as a bare ``string company_id`` whose empty
value meant "no filter — every company". That is the fail-open default in its
purest form: the value you get when you *lose* the variable (proto3's default, the
result of ``x or ""``, a field nobody set) was also the value that means "show me
everyone's data". Three readers applied it as ``if company_id:``; two system
callers never set it at all and silently read every tenant. Every guard above that
contract was compensation for it.

``TenantScope`` splits the two meanings apart, and once they are distinguishable
the reader can refuse:

* ``company_id`` — read this one company;
* ``all_companies`` — a deliberate cross-tenant pass, which somebody had to *say*;
* neither — a caller bug, and the server answers ``INVALID_ARGUMENT``.

## Why refusing is loud, not empty

An empty result would be the inversion this project keeps hunting (AM-1.6.b): a
failure handed to the reader as a fact — "this company has nothing" — when the
truth is "you never told me which company". A gateway that cannot resolve a tenant
already returns an empty list *without calling*, so an unscoped request arriving
here can only be a bug, and a bug deserves a noise.

## Why the helpers, rather than reading the fields

``scope_every_company()`` is the single producer of the cross-tenant lens, so
"who may span tenants" is one greppable call site instead of a value anybody can
type. ``company_filter()`` is the only place that turns a scope into the
repository's ``str | None``, so ``None`` — "no WHERE clause" — is reachable only
by way of an explicit ``all_companies``.
"""

from __future__ import annotations

from ai_council_proto.ai_council.common.v1 import TenantScope
from grpclib import GRPCError
from grpclib.const import Status

__all__ = [
    "TenantScope",
    "company_filter",
    "require_scope",
    "scope_every_company",
    "scope_for_company",
]

_MISSING = (
    "tenant scope missing: the request states neither a company nor an "
    "explicit all_companies pass, and an unscoped read is refused rather "
    "than answered with every tenant's rows (ADR-065)"
)


def scope_for_company(company_id: str) -> TenantScope:
    """Read exactly one company.

    An empty ``company_id`` raises instead of quietly producing a scope that
    means nothing: at the call site the caller has either resolved a company or
    has to refuse, and "" is neither.
    """
    if not company_id:
        raise ValueError(
            "scope_for_company() needs a company id; a caller that cannot "
            "resolve one must refuse rather than send an empty scope",
        )
    return TenantScope(company_id=company_id)


def scope_every_company() -> TenantScope:
    """Read across every tenant — deliberately, and said out loud.

    The one producer of the cross-tenant lens. Legitimate for a system sweep that
    has no tenant (project polling, backfill, weekly reports) and for a platform
    admin who explicitly asked to span companies. Never a default, and never the
    fallback for "I could not work out the company".
    """
    return TenantScope(all_companies=True)


def company_filter(scope: TenantScope | None) -> str | None:
    """The repository filter for ``scope``: a company id, or ``None`` for all.

    ``None`` means "no WHERE clause" and is reachable ONLY through an explicit
    ``all_companies`` — that is the whole point of the type.

    Raises ``GRPCError(INVALID_ARGUMENT)`` when the scope says neither thing, and
    when it says both: a caller contradicting itself has lost track of its own
    lens, and guessing which half it meant is how the leak comes back.
    """
    company_id = scope.company_id if scope else ""
    all_companies = bool(scope.all_companies) if scope else False

    if company_id and all_companies:
        raise GRPCError(
            Status.INVALID_ARGUMENT,
            "tenant scope sets both company_id and all_companies; the caller "
            "must state one lens",
        )
    if all_companies:
        return None
    if company_id:
        return company_id
    raise GRPCError(Status.INVALID_ARGUMENT, _MISSING)


def require_scope(scope: TenantScope | None) -> TenantScope:
    """Validate a lens this hop FORWARDS instead of applying.

    A composing service (rag-service joins telemetry counts to graph titles)
    passes the scope on rather than turning it into a WHERE clause. Forwarding an
    unscoped request would still be refused — one hop later, by the service that
    does apply it — but the error would name the wrong boundary and the refusal
    would cost a network round trip. Refuse here, where the caller is.
    """
    if scope is None:
        raise GRPCError(Status.INVALID_ARGUMENT, _MISSING)
    company_filter(scope)
    return scope
