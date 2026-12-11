"""The two ends of ``RunPromptResponse.deferred_reason`` must say the same word.

council-agent runs on the VM and deliberately does NOT depend on
``ai_council_shared`` (install minimality — see ``council_agent/git_http.py``
for the same trade made for the same reason), so the deferral vocabulary is
declared twice: once on the agent that emits it, once on the Council side that
reads it.

A typo in either copy does not fail loudly. It makes the reader stop
recognising "this turn never ran", which silently turns a deferred turn back
into a finished one — the exact defect the vocabulary exists to prevent, wearing
the costume of a spelling mistake. So the two copies are pinned here.
"""

from __future__ import annotations

from ai_council_shared import prompt_events
from council_agent.turn import context


def test_the_agent_and_council_defer_by_the_same_name() -> None:
    assert (
        context.DEFER_SIGN_IN_IN_PROGRESS
        == prompt_events.DEFER_SIGN_IN_IN_PROGRESS
    )
