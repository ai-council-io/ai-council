"""The end-of-turn checklist says which project rules this window holds — from the window's own record,
never from the fact that a rulebook went out.

Until 2026-12-07 the hook sent one flag, "this window received the rulebook", and the template took
it to mean every PROJECT-scope MUST rule: "The 68 PROJECT-scope MUST rules were delivered to this
session in full, with their bodies … they are not repeated here." The rulebook of that very session
had ended "25 more project rules exist and were NOT delivered (17 of them MUST)", and the agent,
asked whether it had read one of those 17, answered that the checklist had confirmed all 68 arrived
(`knowledge/note/018a7b813ddc43c5872338ab2140be2a`). A delivery verdict is the doer's — here, the
record the hook keeps of what the window was handed (`<marker>.versions`).

Now: with the record, the rules it holds at their version are counted and not repeated, every other
MUST rule is shown whole; with only the flag (a hook of the previous release, or a marker restored
without its record) nothing is claimed about which rules arrived, and the way to read them is named;
with neither, every rule is shown, as before.

The inputs are those where the broken version answers differently: a record holding fewer MUST
rules than the project has.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp_server.hook_delivery.project_rules import version_of
from starlette.testclient import TestClient

FULL_CLAIM = "were delivered to this session in full"


def _rule(i: int, scope: str = "project", version: str = "v1") -> dict[str, Any]:
    return {
        "name": f"rule-{i}", "severity": "must", "scope": scope,
        "fqn": f"p-1::convention/rule-{i}", "description": f"BODY-{i} must be followed.",
        "content_hash": f"h{i}-{version}",
    }


PROJECT = [_rule(i) for i in range(4)]
BOUND = _rule(9, scope="entity")


def _render(rules: list[dict[str, Any]], budget: int | None = None, **kwargs: Any) -> str:  # noqa: ANN401
    from mcp_server.reflection_core import render_completion_check

    context = {"conventions": rules, "must_conventions": rules, "smells": []}
    client = MagicMock()
    client.get_reflection_context = AsyncMock(return_value=context)
    with patch("mcp_server.reflection_core.get_client", return_value=client):
        return asyncio.run(render_completion_check("p-1", edited_files=["a.py"], budget_chars=budget, **kwargs))


def _record(*rules: dict[str, Any]) -> dict[str, str]:
    return {r["fqn"]: version_of(r) for r in rules}


def test_the_rules_the_window_holds_are_counted_and_the_rest_shown_whole() -> None:
    text = _render([*PROJECT, BOUND], window=_record(PROJECT[0], PROJECT[1]))

    assert FULL_CLAIM not in text
    assert "2 of the project's 4 PROJECT-scope MUST rules" in text, text
    assert "BODY-0" not in text and "BODY-1" not in text, "a rule the window holds was repeated"
    for missing in ("BODY-2", "BODY-3", "BODY-9"):
        assert missing in text, f"{missing} is not in the window and was not shown"


def test_a_rule_held_at_an_older_version_is_shown() -> None:
    old = _rule(0, version="v0")
    text = _render(PROJECT, window=_record(old, PROJECT[1], PROJECT[2], PROJECT[3]))

    assert "BODY-0" in text, "the window holds an older text of rule-0, and the checklist said nothing"
    assert "3 of the project's 4" in text


def test_a_window_holding_every_rule_repeats_none() -> None:
    text = _render([*PROJECT, BOUND], window=_record(*PROJECT))

    assert "4 of the project's 4" in text
    assert not any(f"BODY-{i}" in text for i in range(4))
    assert "BODY-9" in text, "control: a rule bound to the files is not part of any project delivery"


def test_without_the_window_s_record_nothing_is_claimed_about_which_rules_arrived() -> None:
    """A hook of the previous release sends the flag only; so does one whose marker came back
    from the transcript without its record."""
    text = _render([*PROJECT, BOUND], rules_already_delivered=True)

    assert FULL_CLAIM not in text
    assert "of the project's" not in text, "a count of delivered rules nobody measured"
    assert not any(f"BODY-{i}" in text for i in range(4)), "control: the rulebook was delivered"
    assert "BODY-9" in text
    assert "include_project_rules=true" in text, "the way to read what the rulebook left out is not named"


def test_without_a_rulebook_every_rule_is_shown() -> None:
    text = _render([*PROJECT, BOUND])
    assert all(f"BODY-{i}" in text for i in (0, 1, 2, 3, 9))


def test_a_narrow_channel_counts_what_the_window_lacks_and_leaves_the_held_ones_out() -> None:
    """The channel's count is of the rules the window lacks — never of the ones it holds."""
    big = [{**r, "description": f"BODY-{i} " + "x" * 3_000} for i, r in enumerate(PROJECT)]
    text = _render(big, budget=4_500, window=_record(big[0], big[1]))

    assert len(text) <= 4_500
    shown = sum(f"BODY-{i}" in text for i in (2, 3))
    assert f"{2 - shown} more MUST rules" in text, text[-800:]
    assert "BODY-0" not in text and "BODY-1" not in text


# ---------------------------------------------------------------------------
# The route: the hook POSTs the window's record; the GET of the previous release still answers
# ---------------------------------------------------------------------------


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, list[dict[str, Any]]]:
    import mcp_server.client as client_module
    import mcp_server.reflection_core as reflection_core

    calls: list[dict[str, Any]] = []

    async def resolve(project: str | None) -> str:
        return "p-1"

    async def render(project_id: str, edited: list[str] | None, **kwargs: Any) -> str:  # noqa: ANN401
        calls.append({"project": project_id, "edited": edited, **kwargs})
        return "checklist"

    import mcp_server.hook_delivery.route as route  # noqa: PLC0415 — binds resolve_project at import

    monkeypatch.setattr(client_module, "resolve_project", resolve)
    monkeypatch.setattr(route, "resolve_project", resolve)
    monkeypatch.setattr(reflection_core, "render_completion_check", render)
    from mcp_server.server import mcp  # noqa: PLC0415 — the real registration

    return TestClient(mcp.streamable_http_app()), calls


AUTH = {"Authorization": "Bearer hook-token"}


def test_the_window_the_hook_posts_reaches_the_render(asked: tuple[TestClient, list[dict[str, Any]]]) -> None:
    http, calls = asked
    body = {"project": "ai_council", "edited_files": ["a.py", "b.py"], "budget_chars": 9_900,
            "window": {"p-1::convention/rule-0": "h0-v1"}, "rulebook_in_window": True}
    got = http.post("/mcp/hooks/completion-check", json=body, headers=AUTH)

    assert (got.status_code, got.text) == (200, "checklist")
    assert calls == [{"project": "p-1", "edited": ["a.py", "b.py"], "budget_chars": 9_900,
                      "window": {"p-1::convention/rule-0": "h0-v1"}, "rules_already_delivered": True}]


def test_a_rulebook_without_its_record_is_sent_as_such(asked: tuple[TestClient, list[dict[str, Any]]]) -> None:
    http, calls = asked
    got = http.post("/mcp/hooks/completion-check", headers=AUTH,
                    json={"project": "ai_council", "edited_files": ["a.py"], "window": None,
                          "rulebook_in_window": True})
    assert got.status_code == 200
    assert calls[0]["window"] is None and calls[0]["rules_already_delivered"] is True
    assert calls[0]["budget_chars"] is None


@pytest.mark.parametrize("body", [
    {"edited_files": ["a.py"]},
    {"project": "ai_council", "edited_files": "a.py"},
    {"project": "ai_council", "window": ["p-1::convention/rule-0"]},
    {"project": "ai_council", "budget_chars": 0},
    {"project": "ai_council", "rulebook_in_window": "yes"},
])
def test_a_malformed_body_is_refused_by_name(
    asked: tuple[TestClient, list[dict[str, Any]]], body: dict[str, Any],
) -> None:
    http, calls = asked
    got = http.post("/mcp/hooks/completion-check", json=body, headers=AUTH)
    assert got.status_code == 400, got.text
    assert not calls


def test_the_get_of_the_previous_release_is_answered_without_a_record(
    asked: tuple[TestClient, list[dict[str, Any]]],
) -> None:
    http, calls = asked
    got = http.get("/mcp/hooks/completion-check", headers=AUTH,
                   params={"project": "ai_council", "edited_files": "a.py", "rules_delivered": "1"})
    assert got.status_code == 200
    assert calls[0]["rules_already_delivered"] is True
    assert calls[0].get("window") is None
