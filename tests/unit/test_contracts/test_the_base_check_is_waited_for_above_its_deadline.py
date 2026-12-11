"""The pre-commit review's base check is waited for longer than it may legitimately run.

`POST .../repos/{repo_id}/review-bases` WAITS — unlike the review runs, which dispatch
and are polled (`test_no_review_road_claims_a_proxy_allowance_it_does_not_need.py`). It
answers "which of these commits can Council's review clone see", and answering may fetch
and deepen that clone, so its ceiling is a budget of its own:

    fetch                    REVIEW_MATERIAL_TIMEOUT_SECONDS          300 s
    orchestrator's wait      resolve_bases_wait_seconds()             360 s
    gateway's gRPC deadline  deadline_for_budget(that)                390 s
    mcp-server's client      BASES_READ_TIMEOUT_SECONDS               one rung more
    nginx, scoped location   proxy_read_timeout                       above the gateway

Every layer must outlive the one inside it, or the outer one answers first with its own
words instead of the reason the inner one composed. Measured 2026-09-22: a connect to
the forge took 134 s, the check answered correctly at 141 s — and both outer layers had
given up at 60 s, nginx with "API gateway is starting up".

Both outer values are DERIVED here: the client's from executing its own method, the
proxy's from the location that actually matches the route's path. Numbers are not
restated, so moving the fetch budget moves every expectation with it.

## What this does NOT see

It reads the proxy config in the CHECKOUT, not inside the running `ui` container: an
image built before an edit serves the old file while this stays green. And it says
nothing about a caller outside this repository.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.grpc_client import deadline_for_budget
from ai_council_shared.review_material import resolve_bases_wait_seconds

_CONF = Path(__file__).resolve().parents[3] / "ui" / "nginx-server-common.conf"

#: A path the route serves, in the shape a caller sends it.
_BASES_PATH = "/api/v1/projects/p-1/repos/r-1/review-bases"

_LOCATION = re.compile(r"^\s*location\s+~\s+(\S+)\s*\{", re.MULTILINE)
_READ_TIMEOUT = re.compile(r"proxy_read_timeout\s+(\d+)s;")


def _gateway_deadline() -> float:
    deadline = deadline_for_budget(resolve_bases_wait_seconds())
    assert deadline is not None
    return deadline


def _block_after(text: str, start: int) -> str:
    """The body of the `{ ... }` block opening at or after *start*, braces balanced."""
    depth = 0
    for index in range(text.index("{", start), len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[start:index]
    msg = "unbalanced braces in the proxy config"
    raise AssertionError(msg)


def test_the_proxy_holds_the_check_longer_than_the_gateway_does() -> None:
    text = _CONF.read_text(encoding="utf-8")
    serving = [
        match for match in _LOCATION.finditer(text)
        if re.search(match.group(1), _BASES_PATH)
    ]
    assert len(serving) == 1, (
        f"{len(serving)} regex locations serve {_BASES_PATH}; exactly one must, or the "
        f"generic /api/ timeout decides how long the base check may take"
    )
    block = _block_after(text, serving[0].start())
    timeouts = _READ_TIMEOUT.findall(block)
    assert timeouts, "the base check's location sets no proxy_read_timeout of its own"

    assert float(timeouts[0]) > _gateway_deadline(), (
        f"nginx gives the base check {timeouts[0]} s and the gateway may take "
        f"{_gateway_deadline():.0f} s: a healthy answer would reach a caller nginx has "
        f"already answered for"
    )


@pytest.mark.asyncio
async def test_the_mcp_client_waits_longer_than_the_gateway_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Read off the method's own request, not off a constant it might not use."""
    from mcp_server.gateway_client import AsyncHTTPClient

    seen: dict[str, Any] = {}

    class _Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {"resolvable": []}

    async def _capture(_self: object, method: str, path: str, **kwargs: Any) -> _Response:  # noqa: ANN401
        seen.update(kwargs, method=method, path=path)
        return _Response()

    monkeypatch.setattr(AsyncHTTPClient, "_request", _capture)

    await AsyncHTTPClient(base_url="http://gateway.test").resolve_review_bases(
        "p-1", "r-1", wanted=["abc"],
    )

    assert seen["path"].endswith("/review-bases")
    timeout = seen.get("timeout")
    assert timeout is not None, (
        "the base check rides the client's generic timeout, which is shorter than the "
        "check may legitimately take"
    )
    assert float(timeout) > _gateway_deadline(), (
        f"mcp-server gives up at {timeout} s and the gateway may answer at "
        f"{_gateway_deadline():.0f} s"
    )
