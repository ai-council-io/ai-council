"""What the Read and edit hook sends mcp-server about its reader, what it keeps from the answer, and
what it says when the render is refused (HK-1.2).

`context.sh` renders nothing since HK-1.2: it POSTs to
`<AI_COUNCIL_MCP_URL>/hooks/file-context?<its context-for-path query>` what only the machine knows —
the channel's ceilings, how much the session was handed and the reader's window (each rule's age
since its latest delivery, the entries it was shown) — and keeps on the machine what the answer
tells it to record, once the text reached the reader. The person's limits the server reads itself
(ADR-149). The stand answers with mcp-server's real renderer
(`file_context_route.py`), so what is held here is the hook's half of the contract.

A refused render is told the way a refused read always was (`hook_handle_read_failure`): 404 heals
silently, 401/403 is a token notice, anything else — and an answer that is not a render — the
UNAVAILABLE banner, and nothing a refused render would have recorded is recorded.

WHAT TURNS THESE RED: a body that drops the wide channel, the inline ceiling, the session's count,
the place or the window; a spent session that is not told so, or told twice; a window that sends a
rule's oldest delivery instead of its latest, a malformed line, or an fqn twice; a query that is not
the one the gateway used to get; a ledger committed for a refused render; a body other than the
one the bash hook built (`council-hooks/tests/render_parity.rs`).
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from tests.unit.test_hooks.test_hooks_honour_the_person_s_delivery_limits import _session, _Stand


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def _bodies(stand: _Stand) -> list[dict[str, object]]:
    if not stand.context_bodies.exists():
        return []
    return [json.loads(line) for line in stand.context_bodies.read_text(encoding="utf-8").splitlines() if line]


def _window(stand: _Stand, session: str) -> Path:
    (window,) = {p.parent for p in stand.state_root.rglob("conventions-delivered") if session in str(p)}
    return window


class TestWhatTheHookSends:
    def test_the_wide_channel_the_inline_ceiling_the_place_and_the_session_s_count(self, stand: _Stand) -> None:
        stand.read_file(_session())

        (body,) = _bodies(stand)
        assert body["project"] == stand.project_id
        assert body["budget_chars"] == 180_000, "the render is for the wide channel, placed by size after"
        assert body["inline_chars"] == 8_000
        assert str(body["place"]).endswith("x.py"), body["place"]
        assert body["spent_chars"] == 0
        assert "limits" not in body and "limits_max_age_s" not in body, "the limits are the server's to read"

    def test_what_the_session_was_handed_rides_the_body(self, stand: _Stand) -> None:
        stand.set_limits(session_total=500_000)
        session = _session()
        first = stand.read_file(session)
        stand.read_file(session, file="y.py")

        one, two = _bodies(stand)
        assert one["spent_chars"] == 0
        spent = two["spent_chars"]
        assert isinstance(spent, int) and spent >= len(first) > 0, "the first file's context was counted and sent"

    def test_a_spent_session_is_told_once_and_the_rest_is_silence(self, stand: _Stand) -> None:
        stand.set_limits(session_total=3000)
        session = _session()
        first = stand.read_file(session)
        spent = [stand.read_file(session, file=f) for f in ("y.py", "x.py", "y.py")]

        assert "F00" in first, "the first file fits the total"
        told = [out for out in spent if "context-delivery total" in out]
        assert len(told) == 1, spent
        assert all("F0" not in out and "K0" not in out for out in spent), "a spent session was handed file context"

    def test_the_query_is_the_one_the_gateway_used_to_get(self, stand: _Stand) -> None:
        stand.read_file(_session())

        (url,) = [u for u in stand.url_log.read_text(encoding="utf-8").splitlines() if "hooks/file-context" in u]
        assert "/mcp/hooks/file-context?path=services/x.py&branch=" in url, url
        assert "&session_id=" in url and "&agent_id=" in url and "&tree=" in url

    def test_the_window_sends_each_rule_s_latest_delivery_and_each_entry_once(self, stand: _Stand) -> None:
        session = _session()
        stand.read_file(session)
        window = _window(stand, session)
        now = int(time.time())
        (window / "conventions-delivered").write_text(
            f"aaaa {now - 3600}\naaaa {now - 120}\nbbbb {now - 30}\ncccc 0\nmalformed line here\ndddd soon\n\n",
            encoding="utf-8",
        )
        (window / "knowledge-shown").write_text(
            "p::knowledge/note/one\np::knowledge/note/one\n\np::knowledge/note/two\n", encoding="utf-8")

        stand.read_file(session, file="y.py")

        sent = _bodies(stand)[-1]["window"]
        assert isinstance(sent, dict), sent
        assert set(sent["conventions"]) == {"aaaa", "bbbb"}, "only `<key> <positive epoch>` lines are a delivery"
        assert 115 <= sent["conventions"]["aaaa"] <= 130, "a rule's age is since its LATEST delivery"
        assert 25 <= sent["conventions"]["bbbb"] <= 40
        assert sorted(sent["knowledge"]) == ["p::knowledge/note/one", "p::knowledge/note/two"]


class TestWhatTheHookKeeps:
    def test_an_inline_render_commits_its_rules_and_its_entries_to_the_window(self, stand: _Stand) -> None:
        session = _session()
        out = stand.read_file(session)
        assert "[MUST]" in out and "[Knowledge/" in out, "control: the render printed rules and knowledge"

        window = _window(stand, session)
        delivered = (window / "conventions-delivered").read_text(encoding="utf-8").split()
        assert len(delivered) >= 2 and all(len(k) == 32 for k in delivered[::2]), delivered
        assert (window / "knowledge-shown").read_text(encoding="utf-8").strip(), "the entries shown were not kept"

    def test_a_refused_render_records_nothing(self, stand: _Stand) -> None:
        session = _session()
        stand.context_status.write_text("503", encoding="utf-8")
        out = stand.read_file(session)

        assert "UNAVAILABLE" in out
        assert not list(stand.state_root.rglob("conventions-delivered")), "a refused render filed rules as delivered"


class TestARefusedRender:
    @pytest.mark.parametrize(("status", "says"), [
        (404, None),
        (401, "not authorized (HTTP 401)"),
        (403, "not authorized (HTTP 403)"),
        (503, "AI Council UNAVAILABLE"),
    ])
    def test_it_is_told_by_its_status(self, stand: _Stand, status: int, says: str | None) -> None:
        stand.context_status.write_text(str(status), encoding="utf-8")
        out = stand.read_file(_session())

        assert "[MUST]" not in out, "a refused render delivered rules"
        if says is None:
            assert out.strip() == "", f"a stale project must heal silently, got: {out[:200]}"
        else:
            assert says in out

    @pytest.mark.parametrize("answer", [
        '{"detail": "a proxy page, not a render"}',
        # A near-render only the answer's verdict can refuse: every field there, the report a string.
        '{"text": "  [MUST] NOT-A-RENDER", "convention_keys": [], "knowledge_shown": [], "receipt": "",'
        ' "report": "a string"}',
    ])
    def test_an_answer_that_is_not_a_render_is_an_outage(self, stand: _Stand, answer: str) -> None:
        stand.serve_instead(answer)
        out = stand.read_file(_session())

        assert "[MUST]" not in out
        assert "AI Council UNAVAILABLE" in out, out[:300]

    def test_control_an_answered_render_delivers(self, stand: _Stand) -> None:
        assert "[MUST]" in stand.read_file(_session())


# The interpreter path against the jq path is gone with `context.sh` (HK-3.2): the program has one
# road. The body it builds over the same window — a rule delivered several times sends its LATEST
# delivery, a malformed line is skipped, an fqn is sent once — is compared with the bash hook's own
# `_hook_file_context_body` in `council-hooks/tests/render_parity.rs`.
