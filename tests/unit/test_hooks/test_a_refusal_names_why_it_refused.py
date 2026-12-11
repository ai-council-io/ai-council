"""The KB-first gate's refusal says WHY it refused — the condition it actually checked.

The gate opens per PLACE: a territory (`services/<name>`, or a top-level directory) is open once a
knowledge call in the agent's current window named it, or once the marker `council-hooks kb-marker` writes
for it is there. Its refusal said one thing for every case — "this session has not done so yet" —
and that was false whenever the agent HAD asked, about something else. Measured 2026-10-27 on
keycloak (`knowledge/note/8c78851ce7374f6e95e88c81f5ac2622`): 27 knowledge calls by a class name and
by ticket, then a refusal saying none had been made; the agent concluded the gate "keys on file paths
rather than the class name I passed", and said so on camera. The real condition was a paragraph
further down, and a reader reads the first line (the 2026-10-21 lesson,
`knowledge/changelog/088519b8444e47bfb61a3f2dba0e712a`).

So the sentence right after `BLOCKED by the AI Council KB-first gate: … was not executed.` names
the case: asked elsewhere in this window; asked only before the last compaction; never asked; or —
with no transcript to read — only what the gate could see. Each test drives the real gate,
`council-hooks kb-gate`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_hooks.gate_stand import GateStand, bash, carrier, gate_refused, read_of, refused

COMPACTION = {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"}


def _kb_call(tool: str, call_id: str, **arguments: str) -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": call_id, "name": f"mcp__ai-council__{tool}", "input": arguments}]}}


#: Three questions about a class and its tickets — none of them names the place its file is in.
ELSEWHERE = (
    _kb_call("list_knowledge", "toolu_1", name_match="brute"),
    _kb_call("get_knowledge", "toolu_2", fqn="knowledge/note/65a7d4387ce04c979ba92cd2d1a65543"),
    _kb_call("brief_me_on", "toolu_3", target="DefaultBruteForceProtector"),
)


def _cause(out: dict) -> str:
    """The first paragraph of the refusal, as its reader meets it: the header stepped over."""
    assert refused(out), "the gate let the call through"
    reason = str(out["permissionDecisionReason"])
    assert gate_refused(reason), "the gate's own sentence no longer opens the refusal"
    return carrier(reason).split("\n\n", 1)[0]


@pytest.fixture
def stand(tmp_path: Path) -> GateStand:
    return GateStand(tmp_path)


def _read_code(stand: GateStand) -> dict:
    return stand.run("Read", read_of(stand.proj / "services/api/x.py"))


def test_an_agent_that_asked_about_something_else_is_told_so(stand: GateStand) -> None:
    """The keycloak case: questions in this window, none about this place."""
    stand.write(stand.parent, *ELSEWHERE)

    cause = _cause(_read_code(stand))

    assert "has not done so" not in cause and "not asked" not in cause, cause
    assert "3 times" in cause, f"the refusal does not count the questions it saw: {cause}"
    assert "services/api" in cause, f"the refusal does not name the place it opens per: {cause}"


def test_an_agent_that_asked_elsewhere_is_given_the_one_call_that_opens_this_place(
    stand: GateStand,
) -> None:
    """What to do is the question about THIS place, named with the path the agent was opening —
    not the three-step list for a session that never asked."""
    stand.write(stand.parent, *ELSEWHERE)

    reason = carrier(str(_read_code(stand)["permissionDecisionReason"]))

    assert 'brief_me_on(target="services/api/x.py")' in reason, reason[:1500]


def test_an_agent_whose_questions_are_all_before_the_compaction_is_told_so(stand: GateStand) -> None:
    stand.write(stand.parent, *ELSEWHERE, COMPACTION)

    cause = _cause(_read_code(stand))

    assert "compacted" in cause, f"the refusal does not say the questions predate the compaction: {cause}"
    assert "3 times" in cause, cause


def test_an_agent_that_never_asked_is_told_exactly_that(stand: GateStand) -> None:
    """The control: the one case where "you have not asked" is true says it."""
    cause = _cause(_read_code(stand))

    assert "not asked the knowledge base anything" in cause, cause


def test_with_no_transcript_the_refusal_claims_only_what_the_gate_saw(stand: GateStand) -> None:
    """No transcript, no count: the gate cannot know whether the agent asked, so it must not say
    "you have not asked" — only that it found no question about this place."""
    stand.parent.unlink()

    cause = _cause(_read_code(stand))

    assert "not asked" not in cause and "times" not in cause, cause
    assert "found no question" in cause and "services/api" in cause, cause


def test_a_read_of_the_whole_project_is_told_the_same_without_a_place(stand: GateStand) -> None:
    """`grep -rn foo` names no path — the territory is the window itself — and the cause says so
    without inventing a place."""
    cause = _cause(stand.run("Bash", bash("grep -rn foo")))

    assert "not asked the knowledge base anything" in cause, cause
    assert "named" not in cause, cause


# ---------------------------------------------------------------------------
# Found in passing, live in the session that wrote these tests: the command splitter cut a
# command at a `|` INSIDE quotes, so `grep -n "a\|b" services/x.py` lost its file operand, the
# read was judged a whole-project one, and any earlier knowledge call opened it.
# ---------------------------------------------------------------------------


def test_a_quoted_alternation_keeps_its_file_and_its_territory(stand: GateStand) -> None:
    stand.write(stand.parent, *ELSEWHERE)

    out = stand.run("Bash", bash('grep -n "brief target\\|def x" services/api/x.py'))

    assert refused(out), "a quoted `|` turned a read of services/api into a whole-project read"
    assert "services/api" in _cause(out)


def test_a_real_pipe_after_a_quoted_alternation_is_still_a_filter(stand: GateStand) -> None:
    """The control: a pipe OUTSIDE quotes still separates — `docker logs x | grep "a\\|b"` reads
    nothing in the project."""
    out = stand.run("Bash", bash('docker logs svc 2>&1 | grep "error\\|warn"'))

    assert not refused(out)
