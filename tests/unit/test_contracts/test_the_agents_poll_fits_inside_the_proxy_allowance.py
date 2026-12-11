"""The last layer that can still cut a review off from its answer.

`knowledge/decision/0ab54535fad24b74b3cf6b7914cd1f19` moved every review road onto
dispatch-and-poll so that no layer carrying the answer on the request's own
connection could cap a run. That removed three walls — the gateway's, the HTTP
client's, and a scoped nginx location — and it left one standing, further out
than any of them: **the agent's tool call itself.**

A tool call reaches this server through `location = /mcp`, which nginx holds open
for `proxy_read_timeout` and then cuts. The review poller runs INSIDE that call.
So the poller's ceiling is an application cap sitting behind a proxy limit, and
the project's `proxy-limits-must-sit-above-application-caps` rule applies to it
exactly: the proxy must be the LONGER of the two, or the application's careful
error path becomes dead code.

It was not. `review_run_budget_seconds` has no upper bound — it grows with the
diff — so from eight groups up the poller asked to wait 3900s where the proxy
would hold 3600s. The transport won, and the agent got a connection error in
place of the sentence `_not_completed` had ready: "STILL RUNNING — call this tool
again with the same patch", which works because a run is addressed by the CONTENT
of the change and an identical call re-attaches rather than paying twice.

Found by the peer session `ai-council-2d`, measuring from timeouts and proxy
config rather than from the route annotations this author had used — an axis that
could see what the author's instrument could not, because `/mcp` is not an
api-gateway route at all.

**Blind spot, stated here because this is where it is read**: this gate reads the
config in the CHECKOUT, not inside the running `ui` container. An image built
before a change to either side is not covered by it — only a rebuild is. The same
limit is named on `review_poll_ceiling_seconds`.
"""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest
from ai_council_shared.agent_budgets import (
    MCP_REQUEST_ALLOWANCE_SECONDS,
    review_poll_ceiling_seconds,
    review_run_budget_seconds,
)

_CONF = Path(__file__).resolve().parents[3] / "ui" / "nginx-server-common.conf"

#: Group counts the assertions run over. Deliberately spans BOTH sides of the
#: crossing the defect lived at (7 passes, 8 did not) and goes far past it: a
#: cap that held only near the boundary would still lose a large review.
_SIZES = (0, 1, 7, 8, 9, 20, 100, 1000)


def _mcp_read_timeout() -> int:
    """The allowance nginx actually grants `location = /mcp`, read from the file.

    Parsed rather than restated: a number copied into this test would be written
    by whoever changed the config and forgot this file, which is the same person.
    """
    text = _CONF.read_text(encoding="utf-8")
    start = text.index("location = /mcp {")
    block = text[start : text.index("\n}", start)]
    found = re.search(r"^\s*proxy_read_timeout\s+(\d+)s;", block, re.MULTILINE)
    assert found is not None, (
        "`location = /mcp` declares no proxy_read_timeout, so this gate cannot "
        "say what the transport allows. Either the block moved or the directive "
        "was dropped — and without it nginx applies its own default, which no "
        "application cap here was chosen against."
    )
    return int(found.group(1))


def test_the_proxy_block_is_readable_at_all() -> None:
    """The control, and without it every assertion below passes vacuously.

    A parser that found nothing would make `_mcp_read_timeout` raise — but a
    parser that found the WRONG block would return some other location's timeout
    and the comparisons would still look sane. So this asserts the value is the
    one a reader can see in the file, and that the file is the one carrying MCP.
    """
    assert _CONF.is_file(), f"{_CONF} is missing; the sweep has nothing to read"
    text = _CONF.read_text(encoding="utf-8")
    assert "location = /mcp {" in text, (
        "no `location = /mcp` in the proxy config — the MCP endpoint is not "
        "proxied here any more, and this gate is measuring a road that moved"
    )
    assert _mcp_read_timeout() > 0


def test_the_application_constant_matches_the_proxy_it_names() -> None:
    """Two sides of one number, and neither may move without the other.

    `MCP_REQUEST_ALLOWANCE_SECONDS` is not a budget anybody chose — it is a copy
    of somebody else's ceiling, and a copy that can drift is worse than no copy,
    because the poller would compute a cap against a limit that no longer exists.
    """
    assert _mcp_read_timeout() == MCP_REQUEST_ALLOWANCE_SECONDS, (
        f"the code believes the MCP proxy allows "
        f"{MCP_REQUEST_ALLOWANCE_SECONDS}s and the config grants "
        f"{_mcp_read_timeout()}s. Whichever moved, the poller is now sizing its "
        f"ceiling against a number that is not the one being enforced."
    )


@pytest.mark.parametrize("groups", _SIZES)
def test_the_poll_always_gives_up_before_the_proxy_does(groups: int) -> None:
    """The property: the proxy limit sits strictly ABOVE the application cap.

    Strictly, and with room — a poller that expired at the exact allowance would
    still be rendering its reply when the connection was cut, which is the same
    loss with a smaller window.
    """
    ceiling = review_poll_ceiling_seconds(groups)
    allowance = _mcp_read_timeout()

    assert ceiling < allowance, (
        f"over {groups} groups the poller waits {ceiling}s inside one tool call "
        f"while the proxy holds it for only {allowance}s. The transport cuts "
        f"first, so the agent gets a connection error instead of the tool's own "
        f"'STILL RUNNING — call again with the same patch'."
    )


@pytest.mark.parametrize("groups", _SIZES)
def test_the_poll_leaves_room_for_the_base_check_it_follows(groups: int) -> None:
    """The pre-commit review checks its base BEFORE it polls, inside the same call.

    That check may wait `BASES_READ_TIMEOUT_SECONDS` (measured 2026-09-22: 141 s on a
    slow forge), and the proxy counts the whole call. A poll sized as if the call had
    just begun would, on a large review, outlive the proxy by exactly that much.
    """
    from mcp_server.gateway_review import BASES_READ_TIMEOUT_SECONDS

    spent = float(BASES_READ_TIMEOUT_SECONDS or 0)
    assert spent > 0, "the base check carries no read timeout of its own"
    ceiling = review_poll_ceiling_seconds(groups, spent_seconds=spent)

    assert spent + ceiling < _mcp_read_timeout(), (
        f"a call that spent {spent:.0f}s on its base check then polls {ceiling:.0f}s "
        f"more, past the proxy's {_mcp_read_timeout()}s"
    )
    assert review_poll_ceiling_seconds(groups, spent_seconds=10 * spent) == 0.0, (
        "a call with nothing left must poll zero times, never a negative ceiling"
    )


def test_the_cap_is_not_vacuous() -> None:
    """The control that keeps the whole file honest.

    If the run budget never exceeded the allowance, `review_poll_ceiling_seconds`
    would be `min(x, larger)` — an identity — and every assertion above would
    pass over a cap that has never once bound anything. This asserts the raw
    budget really does outgrow the transport, so the `min` is load-bearing.

    It also pins the DIRECTION of the defect: the budget grows without bound and
    the allowance is a constant, so this can only ever get worse with diff size.
    """
    over = [n for n in _SIZES if review_run_budget_seconds(n) >= _mcp_read_timeout()]
    assert over, (
        "no group count in this sample makes the raw run budget reach the proxy "
        "allowance, so the cap under test never engages and these assertions "
        "prove nothing. Either the budget shrank or the allowance grew — in "
        "both cases this gate needs re-deriving, not deleting."
    )
    # And below the crossing the cap must NOT bite: a ceiling clamped for small
    # reviews would abandon healthy runs early, which is the opposite failure.
    assert review_poll_ceiling_seconds(1) == review_run_budget_seconds(1), (
        "a one-group review is being capped, so the cap is shortening runs that "
        "fit comfortably inside the transport rather than only those that do not"
    )


def test_the_wall_this_cap_exists_for_still_exists() -> None:
    """The cap's BASIS, not its arithmetic — and a basis can expire silently.

    `proxy_read_timeout` bounds the gap between two successive reads from the
    upstream, NOT the duration of a request. So the 3600s wall exists only while
    our MCP transport stays silent for the length of a tool call. It does today:
    the keepalive ping lives only in `_streamable_http_modern`, which serves
    protocol 2026-07-28 and by construction has no session ids, while ours issues
    one and is therefore on the legacy transport, which has no periodic emitter.

    That is a property of an INSTALLED LIBRARY, and nothing about a `uv lock`
    that gave the legacy path a keepalive would fail — the whole justification
    lives in a docstring, and a docstring does not go red. So it is asserted
    here: on the day the ping appears, this fails saying the basis expired rather
    than that something broke, and whoever reads it should reconsider the cap
    instead of deleting this test.

    Raised by the peer session `ai-council-2d`, who first retracted their own
    finding on the directive's true meaning and then re-established it — two true
    facts that pointed opposite ways until both were held at once.

    **What it does NOT cover, and WHICH WAY it errs** — both, because a reader
    meeting a red here has to know whether to believe it:

    * It reads the library in the CHECKOUT, not inside the running container —
      the same limit `test_the_proxy_holds_the_review_it_advertises` carried for
      the nginx config. **The direction is safe**: `uv lock` changes the checkout
      BEFORE any image is rebuilt, so this goes red while the deployed wall is
      still standing. That yields a false alarm for the window between lock and
      rebuild, and never a window where the wall is gone and the gate is quiet.
      A red here means "re-derive the cap", not "production is broken now".
    * It cannot see which protocol version a deployment negotiates at RUNTIME.
      That is a live fact, unavailable in-process, so a stand moved to the
      session-less modern transport keeps this green while its wall is already
      gone. This is the direction that errs toward silence, and the only cure is
      asking a running server — which a unit test may not do.

    Both limits named by `ai-council-2d`, who pointed out that the first one had
    a direction I had not stated and that stating it is what makes a red
    actionable.
    """
    from mcp.server import _streamable_http_modern, streamable_http

    def _emitters(module: object) -> int:
        source = inspect.getsource(module)  # type: ignore[arg-type]
        return len(re.findall(r"_SSE_PING_INTERVAL|move_on_after", source))

    control = _emitters(_streamable_http_modern)
    assert control > 0, (
        "the modern transport has no periodic emitter either, so this detector "
        "cannot tell a silent transport from a chatty one and the assertion "
        "below would pass over anything. Fix the detector before trusting it."
    )

    legacy = _emitters(streamable_http)
    assert legacy == 0, (
        f"the legacy MCP transport now has {legacy} periodic emitter(s). If it "
        f"pings while a tool runs, nginx's read timeout is reset on every ping "
        f"and the 3600s wall that `review_poll_ceiling_seconds` exists to stay "
        f"under is GONE — at which point the cap only costs (a constant ceiling "
        f"for every review over seven files) and buys nothing. Re-derive the "
        f"cap; do not simply delete this assertion."
    )


def test_the_poller_reads_the_capped_ceiling_and_not_the_raw_budget() -> None:
    """Derived from the module, because the cap is worth nothing unused.

    Every assertion above is about a FUNCTION. If the tool went on calling
    `review_run_budget_seconds` directly, all of them would stay green while the
    live poll kept overrunning the proxy. So this reads what the caller actually
    passes, and requires BOTH roads to pass the capped one.
    """
    from mcp_server.tools import local_review

    source = inspect.getsource(local_review)

    capped = source.count("ceiling_seconds=review_poll_ceiling_seconds(")
    assert capped >= 2, (
        f"only {capped} poll site(s) derive a ceiling from "
        f"review_poll_ceiling_seconds; both review roads must, or the one that "
        f"does not still overruns the proxy on a large diff"
    )
    assert "ceiling_seconds=review_run_budget_seconds(" not in source, (
        "a poll site still takes the UNCAPPED run budget as its ceiling — that "
        "is the exact expression this gate exists to keep out of the poller"
    )
