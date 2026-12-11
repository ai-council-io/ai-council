"""Refuse a query parameter no route declares, instead of ignoring it.

## What this does NOT do

It judges NAMES, never values: a declared parameter carrying nonsense is FastAPI's own
validation problem and still answers 422. It says nothing about headers, cookies or the body.
And it cannot help a caller who spells a parameter correctly and means something else.

## Why it exists

FastAPI ignores undeclared query parameters. That is a framework DEFAULT — written at no call
site, so no sweep over the routes can find it, and the convention about runtime defaults says
this is exactly the class an enumeration cannot see.

Measured live 2026-09-10 by a peer session against `GET /api/v1/projects/{id}/knowledge`:

    ?word=run-id           -> total 1384   the WHOLE base
    ?search=run-id         -> total 1384
    ?content_match=run-id  -> total 1384
    ?name_match=run-id     -> 0            <- the real parameter, and the control

Three invented filter names, three unfiltered result sets. "My filter matched everything" and
"my filter does not exist and was silently dropped" are the same response, and the second is
the one that reads like success. The reader who found it was hunting for defects and still
took three attempts; only the coincidence of 1384 with the unfiltered total gave it away.

## Why a global dependency, not a middleware

Routing has already happened when dependencies run, so `scope["route"]` names the matched
route and its declared parameters can be read off it. A middleware runs BEFORE routing and
would have to re-implement matching — and `app.routes` loses three quarters of the routes
behind `_IncludedRouter` wrappers (measured: 65 of 259), so a hand-rolled match would be
wrong in a way that reads as "no unknown parameters anywhere".

`enforce_uuid_path_params` is the precedent: same list, same shape, same reason.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import HTTPException, status
from pydantic import BaseModel
from starlette.requests import HTTPConnection

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastapi._compat import ModelField
    from fastapi.dependencies.models import Dependant

def allow_unknown_query_params() -> None:
    """Opt a route OUT of the guard below. A no-op that exists to be found.

    Declared as a dependency rather than kept in a list somewhere else, so it travels with the
    route it exempts and is greppable from either end.

    There is exactly ONE legitimate reason to use it: the route is the landing point of a
    redirect from a SERVER WE DO NOT CONTROL, so its query string is set by that server and
    grows when they add to it. Measured on the two that exist here — Google sends `scope`,
    `authuser`, `prompt` and `hd` beside `code`/`state`, and GitHub App setup adds
    `setup_action`. Refusing those would break the connect flow AND answer a browser-followed
    redirect with JSON, which both callbacks' own docstrings forbid in the same breath
    ("EVERY exit is a 302 into the UI — never raw JSON").

    Anything else — an internal caller sending a name nobody declares — is the defect this
    module exists to surface, and must not be silenced here.
    """


#: A WebSocket handshake is a GET with a query string too, and refusing one with an HTTP 400
#: is not something a WebSocket client can read. Those are left alone deliberately rather than
#: forgotten — an undeclared parameter there is the same defect with no channel to report it.
_HTTP = "http"


def _declared(dependant: Dependant, seen: set[int] | None = None) -> set[str]:
    """Every query-parameter name this route can read, its sub-dependencies included.

    Walks the dependency tree because a route's parameters are not all on the route: pagination
    and filters routinely arrive through a shared `Depends`, and reading only the top level
    would refuse a parameter the route genuinely accepts — a false rejection, which is worse
    than the silence being fixed because it breaks working callers.
    """
    seen = seen if seen is not None else set()
    if id(dependant) in seen:
        return set()
    seen.add(id(dependant))
    names = _query_names(dependant.query_params)
    for sub in dependant.dependencies:
        names |= _declared(sub, seen)
    return names


def _query_names(params: Sequence[ModelField]) -> set[str]:
    """The names FastAPI reads from the query string for these parameters.

    When the ONLY query parameter is a pydantic model (`Annotated[Model, Query()]`, FastAPI 0.115+),
    FastAPI reads the model's fields, and the parameter's own name never appears in a request — the
    rule of `fastapi.dependencies.utils._get_flat_fields_from_params`, restated here rather than
    imported because that helper is private. Otherwise each parameter is read by its alias.
    `test_every_name_a_real_route_reads_is_one_the_guard_declares` holds this against FastAPI's own
    reader on every real route.
    """
    if len(params) == 1:
        model = params[0].field_info.annotation
        if isinstance(model, type) and issubclass(model, BaseModel):
            return {field.alias or name for name, field in model.model_fields.items()}
    return {p.alias for p in params if p.alias}


def _exempt(dependant: Dependant, seen: set[int] | None = None) -> bool:
    """True when the route declares `allow_unknown_query_params` anywhere in its tree."""
    seen = seen if seen is not None else set()
    if id(dependant) in seen:
        return False
    seen.add(id(dependant))
    if dependant.call is allow_unknown_query_params:
        return True
    return any(_exempt(sub, seen) for sub in dependant.dependencies)


def reject_unknown_query_params(conn: HTTPConnection) -> None:
    """Global dependency: 400 when the request carries a parameter the route cannot read."""
    if conn.scope.get("type") != _HTTP:
        return
    route = conn.scope.get("route")
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        # No route, or one carrying no dependant — a mounted sub-application, the docs, a
        # static file. Nothing to compare against, so nothing is claimed: refusing here would
        # judge routes this guard cannot read.
        return
    if _exempt(dependant):
        return
    unknown = sorted(set(conn.query_params.keys()) - _declared(dependant))
    if not unknown:
        return
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=(
            "unknown query parameter(s): "
            + ", ".join(unknown)
            + ". This endpoint ignores nothing silently: a name it does not declare is "
            "refused rather than dropped, because a dropped filter returns the whole "
            "collection and reads like a successful broad query."
        ),
    )


__all__ = ["allow_unknown_query_params", "reject_unknown_query_params"]
