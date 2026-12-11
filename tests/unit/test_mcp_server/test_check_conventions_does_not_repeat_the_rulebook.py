"""CD-3: `check_conventions_before_editing` does not repeat the project's rulebook unless asked to.

The project-wide rules reach a Claude Code session through its hooks: the delivery hook hands
the whole rulebook over before the first Read, Bash, Edit, MultiEdit or Write of every context
window, compactions included. The check returned them again on every call — 35–38 thousand
characters each, ten calls a run on keycloak-bench (`knowledge/note/572982348c904182ac21d13f6d6f807c`).
`brief_me_on` has left them out since it carried entity rules only; the check now does the same,
says in one line how many it left out and how to get them, and returns them when a caller without
the hooks asks with `include_project_rules=True`.

The server cannot know whether a window holds the rulebook: compactions are seen only on the
client. So the omission is the default rather than a judgement about the window, and it is safe
for a session with the hooks by construction — no edit runs before the rulebook has arrived.

Two things the server CAN know, added 2026-11-10 (`knowledge/note/a7ee52db0c754fa29eb3ab7cf75a9b54`):
a person whose Context delivery limits switch the rulebook off gets no rulebook from any hook, so
the check returns the rules itself; and a rulebook that does not fit says how many it left out,
so the line may not claim the window holds the whole book — it says when to ask again instead.
The limits are read from the gateway's own response model, the tools from the installer's table.

WHAT TURNS THESE RED: project rules repeated by default; left out without the count; the
parameter not returning them; rules bound to the named paths left out with them; a rulebook
switched off and the rules still left out; a line claiming the whole rulebook, or naming calls the
hook does not deliver before; an unreadable limit failing the check.
"""

from __future__ import annotations

import logging
import re
from types import SimpleNamespace
from typing import Any

import pytest
from api_gateway.routes.profile import router as profile_router
from api_gateway.schemas.users import ContextDeliveryLimits
from fastapi.routing import APIRoute
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools import enforcement
from mcp_server.writer_line import ReaderLine

from tests.unit.test_hooks.test_hook_discipline import _registrations

PROJECT_BODY = "PROJECT-WIDE-BODY every change ships with a test seen red"
PATH_BODY = "PATH-BOUND-BODY a hook script is changed on a copy"
LINE = re.compile(r'<project_rules_not_repeated count="(\d+)">([^<]+)</project_rules_not_repeated>')


def _conv(name: str, body: str, severity: str = "must") -> dict[str, Any]:
    return {"name": name, "severity": severity, "description": body, "fqn": f"convention/{name}"}


def _limits(**set_: int) -> dict[str, Any]:
    """What `GET /api/v1/profile/context-delivery` answers, built by the gateway's own model."""
    return ContextDeliveryLimits(**set_).model_dump()


class _Gateway:
    limits: dict[str, Any] | Exception = _limits()

    async def context_delivery_limits(self) -> dict[str, Any]:
        if isinstance(self.limits, Exception):
            raise self.limits
        return self.limits

    async def check_conventions_before_editing(self, project_id: str, paths: list[str], **_: Any) -> dict[str, Any]:  # noqa: ANN401
        return {
            "results": [{"path": p, "conventions": [_conv("hook-on-a-copy", PATH_BODY)]} for p in paths],
            "project_conventions": [_conv("test-seen-red", PROJECT_BODY),
                                    _conv("second-project-rule", PROJECT_BODY + " 2", "should")],
            "warnings": [], "procedures": [], "degraded": [],
        }


@pytest.fixture(autouse=True)
def _wired(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _project(_project: str | None) -> str:
        return "p"

    async def _repo(_project_id: str, _repo: str) -> str:
        return ""

    async def _line(*_a: Any, **_k: Any) -> ReaderLine:  # noqa: ANN401
        return ReaderLine()

    async def _placed(_client: Any, _project_id: str, paths: list[str]) -> SimpleNamespace:  # noqa: ANN401
        return SimpleNamespace(outside=[], asked=list(paths))

    async def _nearby(*_a: Any, **_k: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return []

    monkeypatch.setattr(enforcement, "get_client", _Gateway)
    monkeypatch.setattr(enforcement, "resolve_project", _project)
    monkeypatch.setattr(enforcement, "resolve_repo", _repo)
    monkeypatch.setattr(enforcement, "read_line", _line)
    monkeypatch.setattr(enforcement, "place_caller_paths", _placed)
    monkeypatch.setattr(enforcement, "_retrieve_nearby_knowledge", _nearby)


@pytest.mark.asyncio
async def test_by_default_the_project_rules_are_counted_not_repeated() -> None:
    answer = await enforcement.check_conventions_before_editing(["services/x.py"])

    assert PATH_BODY in answer, f"control: the rule bound to the path did not arrive: {answer[:400]}"
    assert PROJECT_BODY not in answer, "the project's rulebook was repeated by the check"
    line = re.search(r'<project_rules_not_repeated count="(\d+)">([^<]+)</project_rules_not_repeated>', answer)
    assert line, f"the left-out project rules are not named by a count: {answer[:600]}"
    assert line.group(1) == "2", line.group(0)
    assert "include_project_rules=True" in line.group(2), line.group(0)


@pytest.mark.asyncio
async def test_a_caller_without_the_hooks_gets_them_when_it_asks() -> None:
    answer = await enforcement.check_conventions_before_editing(["services/x.py"], include_project_rules=True)

    assert PROJECT_BODY in answer and PATH_BODY in answer, answer[:600]
    assert "<project_rules_not_repeated" not in answer


@pytest.mark.asyncio
@pytest.mark.parametrize("off", ["rulebook_at_start", "session_total"])
async def test_a_person_whose_rulebook_is_switched_off_gets_the_rules_in_the_check(
    monkeypatch: pytest.MonkeyPatch, off: str,
) -> None:
    monkeypatch.setattr(_Gateway, "limits", _limits(**{off: 0}))

    answer = await enforcement.check_conventions_before_editing(["services/x.py"])

    assert PROJECT_BODY in answer, f"{off}=0 hands over no rulebook, and the check still left the rules out"
    assert "<project_rules_not_repeated" not in answer, answer[:600]


@pytest.mark.asyncio
async def test_a_rulebook_capped_by_a_limit_still_arrives_so_its_rules_are_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_Gateway, "limits", _limits(rulebook_at_start=10_000, session_total=200_000))

    answer = await enforcement.check_conventions_before_editing(["services/x.py"])

    assert PROJECT_BODY not in answer and LINE.search(answer), answer[:600]


@pytest.mark.asyncio
async def test_the_line_says_when_to_ask_again_and_does_not_claim_the_whole_rulebook() -> None:
    line = LINE.search(await enforcement.check_conventions_before_editing(["services/x.py"]))
    assert line, "control: the project rules were not counted"
    text = line.group(2)

    assert "whole" not in text, (
        f"the line claims the window holds the whole rulebook, which a rulebook that does not fit "
        f"or one a person switched off does not give: {text}"
    )
    assert "left" in text and "include_project_rules=True" in text, (
        f"the line does not say to ask again when the rulebook left rules out: {text}"
    )
    delivery = "council-hooks deliver-to-agent"
    [matcher] = [r.matcher for r in _registrations() if r.event == "PreToolUse" and r.script == delivery]
    missing = [tool for tool in matcher.split("|") if tool not in text]
    assert not missing, f"the line does not name {missing}, before which the delivery hook hands the rulebook over"


@pytest.mark.asyncio
async def test_limits_that_cannot_be_read_leave_the_rules_counted_and_say_so_in_the_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(_Gateway, "limits", RuntimeError("gateway is restarting"))

    with caplog.at_level(logging.WARNING, logger=enforcement.logger.name):
        answer = await enforcement.check_conventions_before_editing(["services/x.py"])

    assert PATH_BODY in answer and LINE.search(answer), answer[:600]
    assert any("gateway is restarting" in (r.exc_text or "") for r in caplog.records), (
        "the failed read of the person's limits left no cause in the log"
    )


@pytest.mark.asyncio
async def test_the_client_reads_the_limits_where_the_gateway_serves_them() -> None:
    asked: list[tuple[str, str]] = []

    class _Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return _limits()

    async def _request(method: str, path: str, **_: Any) -> _Response:  # noqa: ANN401
        asked.append((method, path))
        return _Response()

    client = AsyncHTTPClient.__new__(AsyncHTTPClient)
    client._request = _request  # type: ignore[method-assign]  # noqa: SLF001

    assert await client.context_delivery_limits() == _limits()
    served = {(m, r.path) for r in profile_router.routes if isinstance(r, APIRoute) for m in r.methods or ()}
    assert asked and asked[0] in served, f"the client asks {asked}, which the gateway's profile routes do not serve"
