"""What the two rules hooks send mcp-server, what they keep from its answer, and what they say when
it refuses (HK-1.2).

The delivery hook (`council-hooks deliver-to-agent`, the rulebook on a reader's first tool call) and
`council-hooks project-conventions` (a turn of the rotation, on a prompt) render nothing since
HK-1.2: they POST to `<AI_COUNCIL_MCP_URL>/hooks/project-rules` what only the machine knows — the channel and its
ceiling, how much the session was handed, the rotation's cursor, the versions the reader's window
holds, what prompts brought — and keep on the machine what the answer tells them to record. The
person's limits the server reads itself (ADR-149). The stand answers with
mcp-server's real renderer (`rules_route.py`), so what is held here is the hooks' half of the
contract.

A refused render is told the way a refused read always was (`delivery::read_failure_notice`): 404
heals silently, 401/403 is a token notice, anything else the UNAVAILABLE banner — and nothing a
refused render would have recorded is recorded.

WHAT TURNS THESE RED: a hook that names the wrong channel or ceiling, or drops the session's count; a
rotation that does not send back where the server said to go next; a window or a prompt's record
that never reaches the server; a refusal that is silent, misnamed, or recorded as a delivery.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mcp_server.hook_delivery.person_limits import DeliveryLimits

from tests.unit.test_hooks.rules_route import render_answer
from tests.unit.test_hooks.test_a_rule_changed_mid_session_reaches_the_reader import _prompt, _tool_call
from tests.unit.test_hooks.test_hooks_honour_the_person_s_delivery_limits import (
    _rulebook,
    _rules,
    _session,
    _Stand,
)


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    path = tmp_path / "main.jsonl"
    path.write_text('{"type":"user","message":{"content":"hi"}}\n', encoding="utf-8")
    return path


def _bodies(stand: _Stand) -> list[dict[str, object]]:
    if not stand.rules_bodies.exists():
        return []
    return [json.loads(line) for line in stand.rules_bodies.read_text(encoding="utf-8").splitlines() if line]


def _fqns(text: str) -> set[str]:
    return {f"convention/rule-{n}" for n in _rules(text)}


class TestWhatTheHooksSend:
    def test_the_rulebook_asks_for_its_own_channel(self, stand: _Stand) -> None:
        stand.set_limits(rulebook_at_start=3000)
        out = stand.tool_call(_session())

        (body,) = _bodies(stand)
        assert body["project"] == stand.project_id
        assert (body["channel"], body["budget_chars"]) == ("rulebook_at_start", 180_000), (
            "the rulebook's channel is not the prompt's")
        assert body["spent_chars"] == 0, "a fresh session was handed nothing yet"
        assert "limit_chars" not in body and "limits_max_age_s" not in body, "the limits are the server's to read"
        assert "cursor" not in body, "the rulebook is not a turn of the rotation"
        assert "window" not in body
        assert body["held"] == {}
        assert 1 <= len(_rules(out)) <= 3, "control: the server held the rulebook to the person's limit"

    def test_what_the_session_was_handed_goes_with_the_next_request(self, stand: _Stand) -> None:
        """The session's count is the machine's (HK-D2); the server needs it to know what is left."""
        stand.set_limits(session_total=100_000)
        session = _session()
        printed = stand.prompt(session).rstrip("\n")
        stand.prompt(session)

        one, two = _bodies(stand)
        assert one["spent_chars"] == 0
        assert two["spent_chars"] == len(printed) > 0, "the count of what the first prompt handed over"

    def test_without_a_limit_nothing_is_counted(self, stand: _Stand) -> None:
        """The control: the default costs nothing, so a session with no limit keeps no count."""
        session = _session()
        assert _rules(stand.prompt(session))
        stand.prompt(session)
        assert [b["spent_chars"] for b in _bodies(stand)] == [0, 0]

    def test_a_fresh_read_of_the_limits_is_asked_for_only_when_named(self, stand: _Stand) -> None:
        stand.extra_env["AI_COUNCIL_DELIVERY_LIMITS_TTL_S"] = "0"
        stand.prompt(_session())
        stand.extra_env["AI_COUNCIL_DELIVERY_LIMITS_TTL_S"] = "soon"
        stand.prompt(_session())

        named, garbage = _bodies(stand)
        assert named["limits_max_age_s"] == 0
        assert "limits_max_age_s" not in garbage, "a value that is not whole seconds is not sent"

    def test_a_prompt_turns_the_rotation_from_where_the_server_said(self, stand: _Stand) -> None:
        stand.set_limits(rules_per_prompt=2500)
        session = _session()
        first, second = stand.prompt(session), stand.prompt(session)

        one, two = _bodies(stand)
        assert (one["channel"], one["budget_chars"], one["cursor"]) == ("rules_per_prompt", 8000, "")
        stop = render_answer(_rulebook(), one, DeliveryLimits.from_profile({"rules_per_prompt": 2500}))["next_cursor"]
        assert stop, "control: a limited turn of 20 rules stops somewhere"
        assert two["cursor"] == stop, "the hook did not keep where the rotation stopped"
        assert _rules(first) and _rules(second) and set(_rules(first)).isdisjoint(_rules(second))

    def test_after_the_rulebook_a_prompt_sends_the_versions_the_window_holds(
        self, stand: _Stand, transcript: Path,
    ) -> None:
        session = _session()
        _tool_call(stand, session, transcript)
        _prompt(stand, session, transcript)

        book, prompt = _bodies(stand)
        recorded = dict(render_answer(_rulebook(), book)["versions"])  # type: ignore[arg-type]
        assert len(recorded) == 20, "control: the rulebook's answer stood for every rule"
        assert prompt["window"] == recorded

    def test_the_rulebook_is_told_what_a_prompt_already_brought(
        self, stand: _Stand, transcript: Path,
    ) -> None:
        stand.set_limits(rules_per_prompt=2500)
        session = _session()
        brought = _fqns(_prompt(stand, session, transcript))
        assert brought, "control: the prompt brought some rules"
        _tool_call(stand, session, transcript)

        book = _bodies(stand)[-1]
        assert set(book["held"]) == brought  # type: ignore[arg-type]


class TestARefusedRender:
    @pytest.mark.parametrize(("status", "says"), [
        (404, None),
        (401, "not authorized (HTTP 401)"),
        (403, "not authorized (HTTP 403)"),
        (503, "AI Council UNAVAILABLE"),
    ])
    def test_a_prompt_tells_it_by_its_status(self, stand: _Stand, status: int, says: str | None) -> None:
        stand.rules_status.write_text(str(status), encoding="utf-8")
        out = stand.prompt(_session())

        assert not _rules(out), "a refused render delivered rules"
        if says is None:
            assert out.strip() == "", f"a stale project must heal silently, got: {out[:200]}"
        else:
            assert says in out

    def test_control_an_answered_prompt_delivers(self, stand: _Stand) -> None:
        assert _rules(stand.prompt(_session()))

    def test_a_refused_rulebook_is_not_recorded_as_delivered(self, stand: _Stand) -> None:
        session = _session()
        stand.rules_status.write_text("503", encoding="utf-8")
        assert not _rules(stand.tool_call(session))

        stand.rules_status.write_text("200", encoding="utf-8")
        # A 503 is remembered on the machine as "Council away" for 30 s, and no hook asks in that
        # time (HK-7.44); the memory is let go here as its expiry would, so the next call asks.
        remembered = sorted((stand.state_root / "_projects").glob("council-away-*"))
        assert remembered, "control: the 503 was remembered as Council away"
        for memory in remembered:
            memory.unlink()
        assert len(_rules(stand.tool_call(session))) == 20, "the refused attempt claimed the rulebook"

    def test_an_answer_that_is_not_a_render_delivers_nothing_and_says_so(self, stand: _Stand) -> None:
        garbage = stand.tmp / "garbage.json"
        garbage.write_text('{"detail": "a proxy page, not a render"}', encoding="utf-8")
        curl = stand.bin / "curl"
        answer = stand.tmp / "rulebook.json.answer.json"
        script = curl.read_text(encoding="utf-8")
        assert f"src={answer}" in script, "control: the stand's arm names its answer file"
        curl.write_text(script.replace(f"src={answer}", f"src={garbage}"), encoding="utf-8")
        session = _session()

        stand.council.rules_instead = garbage

        out = stand.prompt(session)
        assert not _rules(out)
        assert "AI Council UNAVAILABLE" in out, out[:300]
        assert not _rules(stand.tool_call(session))

        curl.write_text(script, encoding="utf-8")
        stand.council.rules_instead = None
        assert len(_rules(stand.tool_call(session))) == 20, "a garbled answer was recorded as the rulebook"
