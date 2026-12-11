"""Say out loud when `response_model` drops a key the handler returned.

Audit AF-117. `response_model` is a FILTER: pydantic keeps the fields the model
declares and discards the rest, with no error, no warning and no failing test.
This hop has eaten four fields in this repository — `deleted_at`, `deleted`,
`branches` (which crossed four services and died three separate times), and
`has_more`, which made `list_knowledge(limit=2)` print "2 of 6" with no way for
the agent to ask for the rest.

## Why a runtime declaration rather than a static gate

Measured: 127 routes carry a `response_model`; 69 of them are annotated to return
something that constrains nothing (`dict[str, Any]` and friends), so the filter
is free to remove anything. Two independent static sweeps of that population both
returned "no losses" — and both were blind in the same place: **96 of 127 routes
do not build their result as a dict literal**. They spread, assemble, or delegate
to a helper, and no reader of the source can say what keys come out.

So the population that matters is not readable statically at all. What CAN see it
is the value itself, at the moment it exists. This walks the finished router — no
list of routes, no decorator to remember — and wraps every handler that has a
response model, comparing the keys it actually returned against the keys the model
declares.

## What it does NOT do

It does not change the response. Filtering stays exactly as it was, because
`response_model` is also the boundary that keeps internal fields off the wire, and
turning that off wholesale would trade a silent loss for a silent leak. This makes
the loss VISIBLE; deciding whether a given key should cross is still a person's
job, and the log line is what tells them the decision exists.

It also cannot see a key the handler never produced on the requests that happened.
Absence of a warning is not proof of fidelity — it is the absence of an observed
drop, which is a different sentence.

## The observation registry, and why the log alone was not a reader

Until 2026-09-01 the warning above was the whole mechanism, and it went to a
container log with no consumer: no Prometheus rule, no panel, no UI. Measured by
a second session — three references to this module in the entire tree, all of
them its own import and startup line.

That made the mechanism unable to distinguish the two sentences its own docstring
separates. Silence meant either "no route dropped a key" or "nobody has read the
log", and those render identically. `admin-observability-lives-in-the-council-ui`
makes that a defect rather than a deployment choice.

So every inspection is now COUNTED, not just the failures, and the counts are
readable at `GET /api/v1/admin/response-fidelity`. A route with `observed == 0`
reports "not measurable" rather than "clean" — the distinction is the entire
reason the registry exists, and it is why the numerator is not enough on its own.

### What the registry does NOT know — read this before trusting a zero

* **The counters are per-process and start empty.** A restart erases them, so a
  small `observed` means the process is young, never that traffic is light.
* **They cover only routes that were CALLED.** A watched route nobody has hit
  reports `observed = 0`, which is "unmeasured", not "faithful".
* **Only async handlers with a `response_model` are watched at all** — the same
  population the wrapper covers, for the same reasons given above.
* **Each replica counts its own.** With more than one api-gateway process, a
  reader sees the share of traffic that reached the process answering them.
* **Only a `dict` result can be compared.** A handler returning a pydantic model
  hands back an object and records nothing, however much traffic it takes.
  Measured 2026-09-01: 127 wrapped, **67 return a dict, 60 return a model** — so
  `routes_watched` is NOT the coverage denominator, and `observable_route_count`
  exists to keep the two apart.
* **A `list[Item]` response_model IS watched, element by element (closed 2026-09-01).**
  `_declared_names` reads `model_fields`, which a `list[Item]` does not have, so
  such a route used to be skipped before it was ever wrapped — yet **`list[Item]`
  filters keys on EVERY element**, so it could eat a field exactly like the scalar
  case and nothing here would say so. `_element_declared_names` unwraps the element
  model and the wrapper compares the UNION of element keys against it. Measured
  2026-09-01: population 128 before, 130 after — exactly two routes,
  `/projects/{id}/fitness` and `/projects/{id}/patterns`, and no others.

  **An EMPTY list is not recorded**, deliberately: there is nothing to compare, and
  counting it would put a response carrying no evidence into the denominator — the
  same inversion `observable_route_count` exists to prevent one level up. The cost
  is named: a route that only ever returns `[]` stays `unmeasured` forever, which
  is the honest reading rather than a clean one.

  That cost is PAID, not hypothetical, and on half of what this change closed.
  Verified against the running container on 2026-09-01, after the two routes were
  called: `/fitness` appears with `declared_fields=6` — the ELEMENT model's count,
  which only this path can produce — and `/patterns` does not appear at all,
  because it answers `[]` on every project on this install:

      for p in <every project id>; do
        curl -s -H "Authorization: Bearer $T" .../projects/$p/patterns | jq length
      done            # 20 of 20 -> 0

  So of the two routes this closed, one reports and one is structurally
  unobservable here until a pattern is detected. `observed == 0` on `/patterns` is
  therefore the correct answer and not a regression — but anyone reading a clean
  panel should know that this route cannot make it dirty.

  `/projects/{id}/conventions/project-scope` looks like a third and is NOT one:
  it declares no `response_model`, FastAPI infers `list[dict[str, Any]]` from its
  return annotation, and `dict[str, Any]` declares no fields — so nothing filters
  and nothing can be dropped. Outside this detector's remit by construction rather
  than missed by it. A route that declares nothing has a different problem (no
  contract for its reader at all); see `acde2ebcfedc4baba4b71b4fb14af2d8`.

## The population is 239, not 127 — FastAPI INFERS a response_model

Worth knowing before anyone reconciles this module against a source sweep, because
two instruments met here and agreed on a number over different members:

```
routes with a response_model AT RUNTIME       239   <- includes inferred
  of those, carrying model_fields (wrapped)   127
routes DECLARING response_model= in source    127   <- an AST sweep sees these
```

The two 127s are a coincidence, and the sets differ by two in each direction: two
DECLARED routes are `list[Item]` and therefore not wrapped, while two WRAPPED
routes declare nothing and were inferred from a `-> Model` return annotation
(`/admin/system-health` and `/admin/response-fidelity` — this panel's own route).
A decorator sweep cannot see an inferred model; this walk cannot see a declaration
that never reached the app. Neither is wrong, and neither total means what a
reader assumes without the population beside it.

These are stated here rather than in a report because the report is read once and
this file is read by whoever next trusts the number.
"""

from __future__ import annotations

import functools
import inspect
import logging
import threading
import typing
from collections.abc import Callable, Iterator
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI
from fastapi.routing import APIRoute

logger = logging.getLogger(__name__)

_MARKER = "_response_fidelity_declared"


@dataclass
class RouteFidelity:
    """What has actually been seen for one watched route.

    `observed` is the DENOMINATOR and it is not optional: `dropped_responses = 0`
    is a fact only when `observed > 0`. Over an empty denominator the honest
    answer is "not measurable", which the reader renders as an em dash — never as
    a zero, which would be the healthiest-looking cell on the page for precisely
    the routes nothing is known about.
    """

    path: str
    declared_fields: int
    observed: int = 0
    dropped_responses: int = 0
    dropped_keys: set[str] = field(default_factory=set)
    #: Of this route's `_DELIBERATE_DROPS`, the ones actually seen. Kept apart
    #: from `dropped_keys` rather than folded into it: the decision stays
    #: readable, and an entry that is never seen is visibly stale instead of
    #: silently protecting nothing.
    deliberate_keys: set[str] = field(default_factory=set)


#: Keys a route drops ON PURPOSE, keyed by route path.
#:
#: An entry here is a DECISION, and the comment beside it IS the decision. The
#: detector cannot tell a deliberate omission from an oversight — both are a key
#: the handler returned and the model did not declare — and conflating them costs
#: in both directions: a permanent, correct omission warns on every request, and a
#: signal that fires forever for something nobody will act on is one somebody
#: turns off; meanwhile the panel prints the route as DROPPING beside the routes
#: that really are losing a field, so no reader can tell which row is a defect.
#:
#: What this must not become is a way to quiet a route. Two things hold it: a key
#: the model DOES declare may not be listed (`test_a_key_the_model_declares_may_
#: not_be_called_a_deliberate_drop` derives that from the real schemas), and a
#: listed key is still reported — as `deliberate_keys`, so the decision is visible
#: where the route is read and a stale entry shows up as one that is never seen.
_DELIBERATE_DROPS: dict[str, frozenset[str]] = {
    # graph-service returns the anchor's location twice: at the top level and
    # again inside `entity`. Only the nested copy is part of this route's
    # contract — `EntityContextResponse.entity` carries `file_path`,
    # `start_line` and `end_line`, and every consumer (the UI's Code Browser,
    # MCP `explore_entity`) reads them there. The top-level copy is the
    # HANDLER's own input: it is the fallback the snippet reader falls back to
    # when the nested one is absent, so it is genuinely produced and genuinely
    # not forwarded. Forwarding it as well would ship one fact under two names
    # and invite the next reader to pick the wrong one.
    "/api/v1/projects/{project_id}/entity-context/{fqn:path}": frozenset(
        {"file_path", "start_line", "end_line"},
    ),
}


#: Keyed by route path. Guarded by a lock because handlers run concurrently on one
#: event loop and `dropped_keys` is a mutable set; the counters themselves are
#: cheap enough that a single lock costs nothing measurable next to a gRPC hop.
_OBSERVATIONS: dict[str, RouteFidelity] = {}
_LOCK = threading.Lock()


def _record(
    path: str,
    declared: set[str],
    dropped: list[str],
    deliberate: AbstractSet[str] = frozenset(),  # noqa: B008 — frozenset is immutable
) -> None:
    """Record one inspection.

    `deliberate` defaults to empty so a caller that has nothing settled — the
    tests that drive this helper directly — need not say so. Forgetting it at a
    REAL site is not what the default hides: both are in `_wrap`, and dropping
    either one reddens `TestADropOnPurpose` by name (verified by mutation).
    """
    with _LOCK:
        entry = _OBSERVATIONS.get(path)
        if entry is None:
            entry = RouteFidelity(path=path, declared_fields=len(declared))
            _OBSERVATIONS[path] = entry
        entry.observed += 1
        entry.deliberate_keys.update(deliberate)
        if dropped:
            entry.dropped_responses += 1
            entry.dropped_keys.update(dropped)


def fidelity_observations() -> list[RouteFidelity]:
    """A snapshot of what has been observed, worst first then by path.

    Copies the mutable set so a reader cannot mutate the registry by accident.
    """
    with _LOCK:
        return sorted(
            (
                RouteFidelity(
                    path=e.path,
                    declared_fields=e.declared_fields,
                    observed=e.observed,
                    dropped_responses=e.dropped_responses,
                    dropped_keys=set(e.dropped_keys),
                    deliberate_keys=set(e.deliberate_keys),
                )
                for e in _OBSERVATIONS.values()
            ),
            key=lambda e: (-e.dropped_responses, e.path),
        )


def reset_fidelity_observations() -> None:
    """Drop every observation. For tests — the registry is process-global."""
    with _LOCK:
        _OBSERVATIONS.clear()


def observable_route_count(app: FastAPI) -> int:
    """How many watched routes could EVER report a drop.

    The wrapper can only compare keys when the handler returns a ``dict`` — a
    handler returning a pydantic model hands back an object, `isinstance(result,
    dict)` is False, and nothing is recorded no matter how much traffic it takes.
    Such a route is watched and unwatchable at once.

    Measured 2026-09-01 on the real app: **127 wrapped, 67 returning a dict, 60
    returning a model**. So `routes_watched` alone is the wrong denominator for
    "how much of the surface can this panel speak for" — it counts 60 routes that
    cannot answer the question. Reporting it as the whole population would be the
    same defect the panel exists to expose, one layer up: a rate whose denominator
    includes rows that could never contribute.

    This reads the ANNOTATION, which is a strong proxy and not a proof: a handler
    annotated `-> SomeModel` could in principle return a dict at runtime. It errs
    toward calling a route unobservable, so the observable count is a FLOOR.
    """
    observable = 0
    for route in _api_routes(app):
        if (
            _declared_names(route.response_model) is None
            and _element_declared_names(route.response_model) is None
        ):
            continue
        call = route.dependant.call
        if call is None or not inspect.iscoroutinefunction(call):
            continue
        # `route.dependant.call` is untouched by the wrapping (only `route.endpoint`
        # is replaced), so the original annotations are readable either way.
        try:
            annotation = typing.get_type_hints(call).get("return")
        except Exception:  # noqa: BLE001 — a forward ref we cannot resolve is not fatal here
            continue
        origin = typing.get_origin(annotation)
        if annotation is dict or origin is dict:
            observable += 1
        elif _element_declared_names(route.response_model) is not None and (
            annotation in (list, object) or origin in (list, tuple, set, frozenset)
        ):
            # A list route hands back a sequence, not a dict. `-> object` counts here
            # because both live list routes are annotated that way; the heuristic still
            # errs toward "cannot report", so the count stays a FLOOR.
            observable += 1
    return observable


def _api_routes(node: object, seen: set[int] | None = None) -> Iterator[APIRoute]:
    """Every `APIRoute` reachable from the app, however the router nests them.

    FastAPI 0.141 stopped flattening `include_router` into the app's route list:
    an included router now appears as a `_IncludedRouter` holding the original
    router under `original_router`. Reading `app.routes` alone therefore finds the
    docs endpoints and nothing else — which is exactly what the first version of
    this walk did, reporting zero routes patched while looking healthy. So the
    walk recurses through BOTH `routes` and `original_router`, and is written
    against attributes rather than that class by name: the nesting is an internal
    detail and will move again.
    """
    seen = seen if seen is not None else set()
    if id(node) in seen:
        return
    seen.add(id(node))
    for route in getattr(node, "routes", None) or []:
        if isinstance(route, APIRoute):
            yield route
        else:
            yield from _api_routes(route, seen)
    inner = getattr(node, "original_router", None)
    if inner is not None:
        yield from _api_routes(inner, seen)


def _declared_names(model: object) -> set[str] | None:
    fields = getattr(model, "model_fields", None)
    if fields is None:
        return None
    names = set(fields)
    names |= {
        alias for field in fields.values()
        if (alias := getattr(field, "alias", None)) is not None
    }
    return names


def _element_declared_names(model: object) -> set[str] | None:
    """The fields a `list[Item]` declares on EVERY element, or None if it declares none.

    `_declared_names` reads `model_fields`, which a `list[...]` does not have, so such
    a route used to be skipped before it was ever wrapped — while `list[Item]` filters
    keys on each element and can eat a producer's field exactly like the scalar case.
    Two live routes sat in that hole (`/projects/{id}/patterns`, `/projects/{id}/fitness`).

    **`list[dict[str, Any]]` returns None deliberately.** A bare dict declares no fields,
    so nothing filters and nothing can be lost: it is outside the remit BY CONSTRUCTION,
    and counting it would put a row in the denominator that can never contribute — the
    inversion this module exists to expose.
    """
    if typing.get_origin(model) not in (list, tuple, set, frozenset):
        return None
    args = typing.get_args(model)
    if not args:
        return None
    return _declared_names(args[0])


def _wrap(
    call: Callable[..., Any], declared: set[str], path: str, *, per_element: bool = False,
) -> Callable[..., Any]:
    # Read at CALL time, not bound here: the map is module-level and a test that
    # declares a drop after the route is wrapped must still be answered by it.
    # `functools.wraps` here is LOAD-BEARING, not decoration. FastAPI derives a
    # route's parameters from its endpoint's signature, and `inspect.signature`
    # follows the `__wrapped__` that `wraps` sets. Without it the wrapper's own
    # `*args, **kwargs` is read as two REQUIRED QUERY PARAMETERS and every request
    # to the route comes back 422 — measured, not feared.
    #
    # An explicit `wrapped.__signature__ = inspect.signature(call)` stood here too.
    # It was removed after mutation testing showed the pair concealed each other:
    # deleting either one alone left every test green, so whichever a later reader
    # deleted as "redundant" would have looked safe. One mechanism, and a test that
    # goes red when it goes.
    @functools.wraps(call)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 — a route's own types
        result = await call(*args, **kwargs)
        if per_element:
            # A list route drops the SAME key on every element, so the union over
            # elements is the answer; an empty list observes nothing to compare and
            # must not be recorded as a clean response — that would put a row in the
            # denominator that carried no evidence.
            rows = [row for row in result or () if isinstance(row, dict)]
            if rows:
                seen: set[str] = set()
                for row in rows:
                    seen |= set(row)
                on_purpose = seen & _DELIBERATE_DROPS.get(path, frozenset())
                dropped = sorted(seen - declared - on_purpose)
                _record(path, declared, dropped, on_purpose)
                if dropped:
                    logger.warning(
                        "response_model on %s drops element keys the handler "
                        "returned: %s (each element declares %s)",
                        path, dropped, sorted(declared),
                    )
            return result
        if isinstance(result, dict):
            on_purpose = set(result) & _DELIBERATE_DROPS.get(path, frozenset())
            dropped = sorted(set(result) - declared - on_purpose)
            # Recorded on EVERY inspection, not only on a drop. Counting failures
            # alone is what made the log unreadable: with no denominator, "no
            # warnings" and "no requests" produce the same silence.
            _record(path, declared, dropped, on_purpose)
            if dropped:
                logger.warning(
                    "response_model on %s drops keys the handler returned: %s "
                    "(the model declares %s)",
                    path, dropped, sorted(declared),
                )
        return result

    # FastAPI derives a route's parameters from the endpoint's SIGNATURE. Without
    # carrying the original one across, `*args, **kwargs` is read as two required
    # query parameters and every request to the route 422s — measured, not feared.
    return wrapped


def declare_response_model_drops(app: FastAPI) -> int:
    """Wrap every route that has a response model. Returns how many are WATCHED.

    Not how many this call wrapped — that is a different question, and answering
    it here put a truthful 0 under a name that asks something else. The caller
    stores this as `app.state.response_fidelity_routes` and the panel prints it
    as **watched**, so the number has to describe the app, not the call.

    The two diverge because the `router` objects are module-level singletons: a
    second app is built from the SAME route objects, already marked, so this call
    wraps nothing and used to report 0 — "the detector is not installed", which
    is exactly the inversion this module exists to report, one level up.

    Idempotent: a route already wrapped is skipped, because those shared routers
    mean wrapping twice would report each drop twice. That skip is preserved —
    only what gets COUNTED changed.

    Only `async` handlers are wrapped. A sync handler runs in a threadpool and its
    return value passes through a different path; none of this gateway's routes
    with a response model are sync, and wrapping one would change how it is
    scheduled — a real behaviour change for a diagnostic.
    """
    for route in _api_routes(app):
        if getattr(route, _MARKER, False):
            continue
        declared = _declared_names(route.response_model)
        per_element = False
        if declared is None:
            declared = _element_declared_names(route.response_model)
            per_element = declared is not None
        if declared is None:
            continue
        call = route.dependant.call
        if call is None or not inspect.iscoroutinefunction(call):
            continue
        wrapper = _wrap(call, declared, route.path, per_element=per_element)
        # `route.endpoint` ALONE, and that is measured rather than reasoned about.
        # The obvious pair — `route.dependant.call = wrapper` and rebuilding
        # `route.app` — turned out to change nothing on FastAPI 0.141, which
        # resolves a route's handler from its endpoint when the request arrives
        # (the same lazy resolution that makes an app-level `route_class` fail to
        # reach included routers). Writing all three would have been three
        # mechanisms for one job, each concealing the absence of the others.
        #
        # What this rests on, named so a version bump has something to re-check:
        # replacing `endpoint` after registration must still be what the router
        # serves. `test_a_dropped_key_is_named_in_the_log` fails the moment it is
        # not.
        route.endpoint = wrapper
        setattr(route, _MARKER, True)
    # Counted from the MARKER, not from the loop. A count of what this call did
    # is a different number, and nothing reads it: the only caller stores this
    # under `routes_watched`.
    return sum(1 for route in _api_routes(app) if getattr(route, _MARKER, False))
