"""Deciding whether two session ids belong to the same Claude Code session.

## What is broken without this

One Claude Code session writes two unrelated `agent_session` rows: the hooks file every
`file_read` / `file_edit` under Claude Code's own session id, the MCP transport files every tool
call under its `mcp-session-id`. Measured 2026-08-14 across the install: 469 hook sessions, 1020
MCP sessions, **zero shared ids**. Nothing could put a session's tool calls beside the files it
edited, and the live dashboard showed each half as its own half-blind session.

## Why co-observation, and why the refusal matters more than the match

`X-AI-Council-Session-ID` exists in the resolution order for exactly this and cannot be set —
`.mcp.json` headers resolve when the config loads, not per session. But both channels observe the
SAME discrete tool call, so a narrow window identifies the pair.

The part that has to be right is the ambiguous case. Several agents routinely run side by side on
one machine — that is why per-session hook state exists at all — so two sessions can call the same
tool within the same second. A wrong link is worse than none: it would attribute one agent's file
edits to another agent's entries, and every downstream number (provenance, the timeline, the
funnel) would inherit the mix-up while looking perfectly consistent. So the rule is the project's
own: no evidence, no action.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ai_council_telemetry.session_link import (
    LINK_WINDOW_SECONDS,
    decide_link,
    is_malformed_session_id,
)

NOW = datetime(2026, 8, 14, 23, 45, 0, tzinfo=UTC)
MCP_A = "ecee50ba30274cd9a1495fa8577e8e70"
MCP_B = "aa11bb22cc33dd44ee55ff6677889900"
MCP_BROKEN = "curate-b969f0d7-705e-4529-99e8-2b79647788db}"

#: Candidates that already existed before this window. The window tests are ABOUT the
#: window, so durability is satisfied for them on purpose — otherwise every one of them
#: would pass for the new reason instead of the one it was written for.
DURABLE = frozenset({MCP_A, MCP_B, MCP_BROKEN})


def _cand(session_id: str, offset_seconds: float) -> tuple[str, datetime]:
    return session_id, NOW - timedelta(seconds=offset_seconds)


class TestAnUnambiguousMatch:
    def test_one_candidate_in_the_window_links(self) -> None:
        decision = decide_link(
            candidates=[_cand(MCP_A, 1.0)], observed_at=NOW,
            seen_before=DURABLE, gap_in_window=False,
        )
        assert decision.mcp_session_id == MCP_A
        assert decision.linked is True

    def test_the_same_session_seen_several_times_is_still_one_candidate(self) -> None:
        """A session that called the tool twice in the window is not an ambiguity — it is one
        session, and refusing there would make a busy session permanently unlinkable."""
        decision = decide_link(
            candidates=[_cand(MCP_A, 0.5), _cand(MCP_A, 2.0)], observed_at=NOW, seen_before=DURABLE,
            gap_in_window=False,
        )
        assert decision.linked is True
        assert decision.mcp_session_id == MCP_A


class TestRefusals:
    def test_two_different_sessions_refuse_to_link(self) -> None:
        decision = decide_link(
            candidates=[_cand(MCP_A, 1.0), _cand(MCP_B, 1.2)], observed_at=NOW, seen_before=DURABLE,
            gap_in_window=False,
        )
        assert decision.linked is False
        assert decision.mcp_session_id == ""
        assert "ambiguous" in decision.reason.lower()
        # The reason has to be readable by whoever wonders why the dashboard is still split.
        assert "2" in decision.reason

    def test_no_candidate_refuses_to_link(self) -> None:
        decision = decide_link(candidates=[], observed_at=NOW, seen_before=DURABLE, gap_in_window=False)
        assert decision.linked is False
        assert decision.mcp_session_id == ""
        assert decision.reason

    def test_a_candidate_outside_the_window_is_not_evidence(self) -> None:
        """The window is what makes co-observation mean anything: any two events are 'together'
        if the window is wide enough."""
        decision = decide_link(
            candidates=[_cand(MCP_A, LINK_WINDOW_SECONDS + 5)], observed_at=NOW, seen_before=DURABLE,
            gap_in_window=False,
        )
        assert decision.linked is False

    def test_a_candidate_from_the_future_is_not_evidence(self) -> None:
        """The hook fires AFTER the tool call, so a later MCP row is a different event — clock
        skew included, accepting it would link on coincidence."""
        decision = decide_link(
            candidates=[_cand(MCP_A, -30.0)], observed_at=NOW,
            seen_before=DURABLE, gap_in_window=False,
        )
        assert decision.linked is False

    def test_an_empty_session_id_is_not_a_candidate(self) -> None:
        decision = decide_link(candidates=[_cand("", 1.0)], observed_at=NOW, seen_before=DURABLE, gap_in_window=False)
        assert decision.linked is False


class TestTheWindow:
    def test_the_window_is_narrow_enough_to_mean_something(self) -> None:
        """Wide windows are how a correlation becomes a coincidence. The hook runs immediately
        after the tool returns, so seconds are plenty; minutes would not be.
        """
        assert 0 < LINK_WINDOW_SECONDS <= 60

    def test_the_boundary_is_inclusive_so_a_link_is_not_lost_to_rounding(self) -> None:
        decision = decide_link(
            candidates=[_cand(MCP_A, LINK_WINDOW_SECONDS)], observed_at=NOW, seen_before=DURABLE,
            gap_in_window=False,
        )
        assert decision.linked is True


class TestRefusalsThatCannotCreateALink:
    """The two rules added on 2026-08-23. Both may forbid a link; neither may produce one.

    Each test comes with the POSITIVE CONTROL beside it — the same input with the refuting
    property removed. Without the control, a version that simply stopped linking altogether
    would pass every one of these.
    """

    def test_a_candidate_seen_only_inside_this_window_is_refused(self) -> None:
        decision = decide_link(
            candidates=[_cand(MCP_A, 1.0)], observed_at=NOW, seen_before=frozenset(), gap_in_window=False,
        )
        assert decision.linked is False
        assert "outside this window" in decision.reason

    def test_control_the_same_candidate_links_once_it_has_a_prior_call(self) -> None:
        decision = decide_link(
            candidates=[_cand(MCP_A, 1.0)], observed_at=NOW, seen_before={MCP_A}, gap_in_window=False,
        )
        assert decision.linked is True
        assert decision.mcp_session_id == MCP_A

    def test_a_malformed_candidate_id_is_refused(self) -> None:
        decision = decide_link(
            candidates=[_cand(MCP_BROKEN, 1.0)], observed_at=NOW, seen_before={MCP_BROKEN}, gap_in_window=False,
        )
        assert decision.linked is False
        assert "unexpanded shell default" in decision.reason

    def test_control_the_same_id_without_the_brace_links(self) -> None:
        clean = MCP_BROKEN.rstrip("}")
        decision = decide_link(
            candidates=[_cand(clean, 1.0)], observed_at=NOW, seen_before={clean}, gap_in_window=False,
        )
        assert decision.linked is True

    def test_a_malformed_candidate_does_not_clear_the_way_for_another(self) -> None:
        """Dropping the broken id before the ambiguity count would turn a refusal into a link.

        That is the one direction this mechanism must never loosen, so the malformed candidate
        still counts as a second session and the window stays ambiguous.
        """
        decision = decide_link(
            candidates=[_cand(MCP_A, 1.0), _cand(MCP_BROKEN, 1.2)],
            observed_at=NOW,
            seen_before=DURABLE,
            gap_in_window=False,
        )
        assert decision.linked is False
        assert "ambiguous" in decision.reason.lower()

    def test_the_malformed_check_recognises_both_halves_of_the_expansion(self) -> None:
        assert is_malformed_session_id("curate-abc}") is True
        assert is_malformed_session_id("${CLAUDE_CODE_SESSION_ID:-}") is True
        assert is_malformed_session_id("curate-abc") is False
        assert is_malformed_session_id(MCP_A) is False


class TestALostEventMustNotManufactureAUniqueWindow:
    """AF-371: the coverage signal this surface owes is a REFUSAL, not a count.

    Every other check here is one-way — it may forbid a link, never create one. Data
    loss violates that from outside the code: a dropped `mcp_tool_call` removes a
    candidate, and removing a candidate is exactly what turns an ambiguous window into
    a unique one. The refusal that should have fired writes a link instead.

    The control is the same input with no gap. Without it, "refuses" would be
    satisfied by an implementation that had simply stopped linking.
    """

    def test_a_gap_over_the_window_refuses_a_link_that_would_otherwise_be_written(self) -> None:
        decision = decide_link(
            candidates=[_cand(MCP_A, 1.0)],
            observed_at=NOW,
            seen_before=DURABLE,
            gap_in_window=True,
        )
        assert decision.linked is False
        assert decision.mcp_session_id == ""
        assert "gap" in decision.reason.lower()

    def test_control_the_same_input_without_a_gap_links(self) -> None:
        decision = decide_link(
            candidates=[_cand(MCP_A, 1.0)],
            observed_at=NOW,
            seen_before=DURABLE,
            gap_in_window=False,
        )
        assert decision.linked is True
        assert decision.mcp_session_id == MCP_A

    def test_an_empty_window_under_a_gap_does_not_report_absence_as_established(self) -> None:
        """`no tool call observed` is a claim; under a gap it is not one we can make.

        The verdict does not change — both refuse — so this is about the REASON a
        person reads. An absence produced by inability must not be reported in the
        words of an absence that was observed.
        """
        observed = decide_link(
            candidates=[], observed_at=NOW, seen_before=DURABLE, gap_in_window=False,
        )
        unknown = decide_link(
            candidates=[], observed_at=NOW, seen_before=DURABLE, gap_in_window=True,
        )
        assert observed.linked is False
        assert unknown.linked is False
        assert observed.reason != unknown.reason
        assert "gap" in unknown.reason.lower()
