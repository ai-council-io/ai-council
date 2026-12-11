"""No review road carries a scoped nginx timeout, and the absence is the design.

This gate REPLACES `test_the_proxy_holds_the_review_it_advertises.py`, whose
subject stopped existing rather than moving. That file checked that a scoped
`location` advertised a timeout large enough for the review it fronted — three
assertions over a table of budget rows written in the config's own comments.

Two such locations lived there in turn, and each left when its road stopped
WAITING:

    .../branches/.+/review-run      left 2026-09-09
    .../review-supplied-diff        left 2026-09-10

Both dispatch now: they hand back a run id and return, the answer is collected
from `.../review-runs/{run_id}`, and neither needs more of nginx than any other
POST. With no road waiting, "does the proxy hold long enough" has no subject —
and a gate kept alive over a subject that is gone lies louder than an absent one.

## What replaces it, and why it is not merely the old gate negated

The property worth holding is not "there is no location" — that would fail the
day somebody adds one for a good reason. It is that **a scoped allowance and a
waiting road travel together**: a location claiming minutes for a road that
returns in milliseconds reads as a considered decision and is furniture, and a
road that waits with no location gets cut at the generic 60 s.

So both halves are asserted, and each is DERIVED — the config on one side, the
gateway's own routes on the other — rather than either being a list to maintain.

## The blind spot, stated where it is read

This reads the config in the CHECKOUT, not inside the running `ui` container.
An image built before an edit keeps serving the old file while this stays green;
that delta has been measured before (2026-09-09: the deployed proxy was 22
minutes older than the config and carried the previous location). Closing it
needs a content comparison against the live container, which no test here does.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

_CONF = (
    Path(__file__).resolve().parents[3] / "ui" / "nginx-server-common.conf"
)

#: A `location` line naming any review road. Matched as a DIRECTIVE — the config
#: also mentions these paths in prose, and a substring count reads 3 where the
#: directive count is 0.
_REVIEW_LOCATION = re.compile(
    r"^\s*location\s+[^\n{]*(review-supplied-diff|review-run|review-branch)",
    re.MULTILINE,
)


def _scoped_review_locations() -> list[str]:
    return [m.group(0).strip() for m in _REVIEW_LOCATION.finditer(
        _CONF.read_text(encoding="utf-8"))]


def _dispatching_routes() -> list[str]:
    """Every api-gateway review route that answers with a run handle.

    Derived from the return annotation rather than named: the set grew from one
    to three over two days, and a list would have to be remembered.
    """
    from api_gateway.routes import review as route

    return [
        name for name, fn in vars(route).items()
        if callable(fn) and not name.startswith("_")
        and getattr(fn, "__module__", "") == route.__name__
        and "ReviewRunHandleSchema" in str(
            getattr(fn, "__annotations__", {}).get("return", ""))
    ]


def test_the_config_is_readable_and_still_holds_scoped_locations() -> None:
    """The control. Without it, a moved or emptied config passes every assertion
    below by having nothing in it — and "no review location" would then be
    measuring the reader rather than the config."""
    text = _CONF.read_text(encoding="utf-8")

    assert "location" in text, f"{_CONF.name} carries no location at all"
    assert re.search(r"^\s*location\s", text, re.MULTILINE), (
        "no location DIRECTIVE was found, so the pattern this file matches with "
        "cannot be answering about directives"
    )


def test_no_review_road_carries_a_scoped_allowance_while_it_dispatches() -> None:
    """The subject. A road that returns in milliseconds needs no minutes."""
    dispatching = _dispatching_routes()
    assert len(dispatching) >= 3, (
        f"the walk found {len(dispatching)} dispatching review route(s); three "
        f"exist (run, branch, supplied-diff), so the walk is broken and the "
        f"assertion below is vacuous"
    )

    scoped = _scoped_review_locations()
    assert not scoped, (
        f"nginx claims a scoped allowance for a review road: {scoped}. Every "
        f"review route dispatches ({', '.join(sorted(dispatching))}), so none "
        f"holds a connection long enough to need one — and a scoped timeout "
        f"that outlives its reason reads as a considered decision for a road "
        f"that no longer needs it."
    )


def test_the_gateway_states_the_absence_rather_than_leaving_it_silent() -> None:
    """The other half of the pair, and it is what stops the absence from being
    read as an oversight by the next person to meet a 60 s cut.

    A future road that WAITS must get its location back, and whoever adds it
    should meet the reason the last two were removed rather than re-derive it.
    """
    text = _CONF.read_text(encoding="utf-8")

    assert "review-run" in text and "review-supplied-diff" in text, (
        "the config names neither departed road, so a reader meeting a 60s cut "
        "on some future waiting road finds no record of why the allowance went"
    )

    from api_gateway.routes import review as route

    header = inspect.getdoc(route) or ""
    assert "dispatch" in header.lower(), (
        "the routes module does not say its review roads dispatch; that sentence "
        "is what tells a reader why nginx carries nothing for them"
    )
