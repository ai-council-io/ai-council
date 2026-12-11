"""The human speaks to the worker directly, and the mentor defers.

Two things were wrong while a workspace turn was running.

**The human had no way in.** A message typed mid-turn went to
``orchestrator.SubmitUserPrompt``, queued behind the turn, and started a NEW one
once it finished — the UI even said so ("type to queue · runs after this turn").
For a chat that is right; for someone watching an agent work it is not. The
correction lands after the work it was about is finished, and the worker has to
be talked out of what it just did instead of never doing it.

**The only mid-turn voice was the mentor's.** So redirecting the worker meant
waiting for a supervisor to paraphrase you at the next boundary. The mentor is a
supervisor, not a switchboard, and a paraphrase is not what you said.

Both are now one path: the words go verbatim into the worker's own session, and
where they cannot (between legs, while the mentor reviews) they are held and
delivered FIRST at the next leg — ahead of the mentor's own correction, with the
mentor told what was said so its next verdict judges against it.
"""
from __future__ import annotations

import pytest
from ai_council_proto.ai_council.agent.v1 import InterjectRequest
from council_agent.handlers.interject import InterjectOutcome, interject
from council_agent.mentor_supervisor import MentorSession, MentorSupervisor
from council_agent.turn.context import HeldDirective


class _Runner:
    """Stands in for the worker's runner. ``live`` is whether a leg is being
    driven right now — the only thing that decides where the words go."""

    def __init__(self, *, live: bool = True, raises: bool = False) -> None:
        self.live = live
        self.raises = raises
        self.heard: list[str] = []

    async def interject(self, content: str) -> bool:
        if self.raises:
            msg = "stdin is closed"
            raise RuntimeError(msg)
        if not self.live:
            return False
        self.heard.append(content)
        return True


async def _say(
    text: str,
    *,
    runner: _Runner | None,
    held: dict[str, list[HeldDirective]],
    legs_started: set[str] | None = None,
    message_id: str = "msg-1",
) -> InterjectOutcome:
    registry = {"turn-1": runner} if runner is not None else {}
    return await interject(
        InterjectRequest(
            prompt_request_id="turn-1",
            content=text,
            message_prompt_request_id=message_id,
        ),
        runner_registry=registry,  # type: ignore[arg-type]
        human_directives=held,
        legs_started={"turn-1"} if legs_started is None else legs_started,
    )


def _words(held: dict[str, list[HeldDirective]]) -> dict[str, list[str]]:
    return {k: [d.content for d in v] for k, v in held.items()}


@pytest.mark.asyncio
class TestItReachesTheWorkTheHumanIsWatching:
    async def test_a_live_turn_hears_it_verbatim(self) -> None:
        runner, held = _Runner(live=True), {}

        outcome = await _say("stop, use the existing script", runner=runner, held=held)

        assert runner.heard == ["stop, use the existing script"]
        assert outcome.response.delivered_live is True
        assert held == {}, "delivered live — nothing to hold"

    async def test_between_legs_it_is_held_not_dropped(self) -> None:
        """The mentor reviewing is invisible to the person typing; their words
        must not vanish because they arrived in that gap."""
        runner, held = _Runner(live=False), {}

        outcome = await _say("use the existing script", runner=runner, held=held)

        assert outcome.response.queued_for_next_leg is True
        assert _words(held) == {"turn-1": ["use the existing script"]}
        assert held["turn-1"][0].prompt_request_id == "msg-1", (
            "the message keeps the chat row it already owns"
        )

    async def test_a_turn_that_never_started_its_legs_promises_nothing(
        self,
    ) -> None:
        """A turn parked in the sign-in gate has no leg that will ever read a
        held directive. Claiming one dropped the message from the caller's
        queue and let it die with the turn (2026-08-18, task 0b5ef2ec)."""
        runner, held = _Runner(live=False), {}

        outcome = await _say(
            "look at the subscription flow", runner=runner, held=held,
            legs_started=set(),
        )

        assert outcome.error == ""
        assert outcome.response.delivered_live is False
        assert outcome.response.queued_for_next_leg is False
        assert held == {}, "nothing held — the caller keeps it and runs it"

    async def test_a_finished_turn_reports_neither(self) -> None:
        """So the caller submits a fresh turn — correct once there is no work in
        progress to speak into."""
        held: dict[str, list[HeldDirective]] = {}

        outcome = await _say("anything", runner=None, held=held)

        assert outcome.error == ""
        assert outcome.response.delivered_live is False
        assert outcome.response.queued_for_next_leg is False
        assert held == {}

    async def test_a_runner_that_raises_is_an_error_not_a_silent_loss(
        self,
    ) -> None:
        runner, held = _Runner(raises=True), {}

        outcome = await _say("careful", runner=runner, held=held)

        assert "interject raised" in outcome.error

    async def test_several_are_kept_in_order(self) -> None:
        runner, held = _Runner(live=False), {}

        await _say("first", runner=runner, held=held)
        await _say("second", runner=runner, held=held)

        assert _words(held) == {"turn-1": ["first", "second"]}

    @pytest.mark.parametrize("blank", ["", "   ", "\n"])
    async def test_an_empty_message_is_refused(self, blank: str) -> None:
        runner, held = _Runner(), {}

        outcome = await _say(blank, runner=runner, held=held)

        assert outcome.error != ""
        assert runner.heard == []


def _supervisor() -> MentorSupervisor:
    async def _never_asked(resume: str, message: str) -> tuple[str, str]:
        raise AssertionError("no LLM turn should be needed here")

    return MentorSupervisor(session=MentorSession(_never_asked))


class TestTheMentorDefersToTheHuman:
    def test_a_steer_formed_before_the_human_spoke_is_dropped(self) -> None:
        """It was formed looking at work the human has since redirected.
        Delivering it afterwards has the supervisor argue with the person it
        works for — and arrive with the same apparent authority."""
        supervisor = _supervisor()
        supervisor._pending_steer = "add a unit test for the parser"  # noqa: SLF001

        supervisor.observe_human_directive("drop the parser, use the script")

        assert supervisor.has_pending_steer is False
        assert supervisor.take_pending_steer() == ""

    def test_the_mentor_is_told_what_was_said(self) -> None:
        """Not bypassed — told. A mentor that never heard the instruction grades
        the worker against a brief nobody is working to any more."""
        supervisor = _supervisor()

        supervisor.observe_human_directive("use the existing script")

        assert supervisor.human_directives == ("use the existing script",)
        assert any(
            "use the existing script" in line
            for line in supervisor._trajectory  # noqa: SLF001
        )

    def test_the_final_review_is_told_these_outrank_the_brief(self) -> None:
        supervisor = _supervisor()
        supervisor.observe_human_directive("skip the migration for now")

        facts = supervisor._final_facts()  # noqa: SLF001

        assert "skip the migration for now" in facts
        assert "OUTRANK" in facts

    def test_a_question_only_turn_still_carries_them(self) -> None:
        """``_final_facts`` used to return "" whenever no code changed, which
        would hide the redirection on exactly the turns that are pure
        conversation."""
        supervisor = _supervisor()
        supervisor.observe_human_directive("answer about the gateway instead")

        facts = supervisor._final_facts()  # noqa: SLF001

        assert supervisor.changed_code is False
        assert "answer about the gateway instead" in facts

    @pytest.mark.parametrize("blank", ["", "   "])
    def test_nothing_is_recorded_for_an_empty_directive(
        self, blank: str,
    ) -> None:
        supervisor = _supervisor()
        supervisor._pending_steer = "keep this"  # noqa: SLF001

        supervisor.observe_human_directive(blank)

        assert supervisor.human_directives == ()
        assert supervisor.take_pending_steer() == "keep this"
