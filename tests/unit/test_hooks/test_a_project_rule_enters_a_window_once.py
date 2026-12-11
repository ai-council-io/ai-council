"""CD-3: a project rule enters one context window once — by the prompt's rotation or by the rulebook,
never by both, and never twice by either.

Two channels carry the project's rules. The delivery hook hands the whole rulebook over on the
first Read, Bash, Edit, MultiEdit or Write of a window; `project-conventions.sh` rotates through it,
a few rules per prompt. Until CD-3 the rotation kept going after the rulebook had arrived, and the
rulebook repeated what the rotation had already brought: measured on keycloak-bench
(`knowledge/note/572982348c904182ac21d13f6d6f807c`), 61 % of the rule text a run received was a rule
the window already held, and the rotation ran on notifications about background tasks too. In the
runs with 3–8 rotations and those with 26–34 the agent followed the checkable rules the same.

Now: while the window holds the rulebook a prompt brings only a rule the window does not hold at its
version (added or edited since — `test_a_rule_changed_mid_session_reaches_the_reader.py`); before it,
the rotation skips what an earlier prompt of the window brought; the rulebook leaves out what the
prompts brought and says how many; a background-task notification turns nothing; a compaction opens
a window that holds none of it.

The hooks are the real ones on the stand of the delivery-limit tests; only the network is replaced.

WHAT TURNS THESE RED: rotation over the rulebook; a rulebook that repeats the prompt's rules or does
not count them; rotation that wraps within a window; a notification that turns the rotation; a record
that outlives its window.
"""

from __future__ import annotations

import collections
import re
from pathlib import Path

import pytest

from tests.unit.test_hooks.test_a_rule_changed_mid_session_reaches_the_reader import (
    _book,
    _serve,
    _tool_call,
)
from tests.unit.test_hooks.test_hooks_honour_the_person_s_delivery_limits import _session, _Stand

RULE = re.compile(r"\(convention/rule-(\d\d)\)")
NOTIFICATION = (
    "<task-notification>\n<task-id>bq1x2y3z4</task-id>\n<status>completed</status>\n"
    "<summary>Background command \"sleep 1\" completed (exit code 0)</summary>\n</task-notification>"
)
ARRIVED_WITH_A_PROMPT = "arrived with a prompt earlier in this context window"
COMPACTION = '{"type":"system","subtype":"compact_boundary","content":"Conversation compacted"}\n'


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    stand = _Stand(tmp_path)
    _serve(stand, _book())
    return stand


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    path = tmp_path / "main.jsonl"
    path.write_text('{"type":"user","message":{"content":"hi"}}\n', encoding="utf-8")
    return path


def _prompt(stand: _Stand, session: str, transcript: Path, text: str = "go on") -> str:
    return stand._run("council-hooks project-conventions", {  # noqa: SLF001
        "hook_event_name": "UserPromptSubmit", "session_id": session, "cwd": str(stand.tree),
        "transcript_path": str(transcript), "prompt": text,
    })


def _rules(*outputs: str) -> collections.Counter[str]:
    return collections.Counter(n for out in outputs for n in RULE.findall(out))


def test_a_window_holding_the_rulebook_gets_no_rule_from_a_prompt(stand: _Stand, transcript: Path) -> None:
    session = _session()
    book = _tool_call(stand, session, transcript)
    assert len(_rules(book)) == 20, f"control: the rulebook did not arrive whole: {book[:300]}"
    for _ in range(3):
        out = _prompt(stand, session, transcript)
        assert not _rules(out), f"a prompt brought rules the window already holds: {sorted(_rules(out))}"


def test_the_first_prompt_and_the_rulebook_carry_each_rule_once(stand: _Stand, transcript: Path) -> None:
    session = _session()
    prompt = _prompt(stand, session, transcript)
    by_prompt = _rules(prompt)
    assert 0 < len(by_prompt) < 20, f"control: the prompt did not carry part of the book: {sorted(by_prompt)}"
    book = _tool_call(stand, session, transcript)
    both = _rules(prompt, book)
    assert set(both) == {f"{i:02d}" for i in range(20)}, f"a rule reached the window by neither: {sorted(both)}"
    assert max(both.values()) == 1, (
        f"rules the prompt brought came again with the rulebook: {sorted(k for k, v in both.items() if v > 1)}"
    )
    assert f"{len(by_prompt)} " in book and ARRIVED_WITH_A_PROMPT in book, (
        f"the rulebook does not say how many rules the prompt brought: {book[:600]}"
    )


def test_prompts_before_the_rulebook_never_bring_a_rule_twice(stand: _Stand, transcript: Path) -> None:
    session = _session()
    outs = [_prompt(stand, session, transcript) for _ in range(6)]
    counts = _rules(*outs)
    assert set(counts) == {f"{i:02d}" for i in range(20)}, f"control: the rotation did not cover the book: {counts}"
    assert max(counts.values()) == 1, f"the rotation brought a rule twice in one window: {counts}"


def test_a_background_task_notification_turns_no_rotation(stand: _Stand, transcript: Path) -> None:
    control = _prompt(stand, _session(), transcript)
    session = _session()
    noticed = _prompt(stand, session, transcript, NOTIFICATION)
    assert not _rules(noticed), f"a notification about a background task brought rules: {noticed[:300]}"
    after = _prompt(stand, session, transcript)
    assert _rules(after) == _rules(control), (
        "the notification moved the rotation: the next prompt did not start where a first prompt starts"
    )


def test_a_compaction_opens_a_window_the_rulebook_reaches_whole(stand: _Stand, transcript: Path) -> None:
    session = _session()
    _prompt(stand, session, transcript)
    _tool_call(stand, session, transcript)
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write(COMPACTION)
    prompt = _prompt(stand, session, transcript)
    assert _rules(prompt), "control: the new window's first prompt brought nothing"
    book = _tool_call(stand, session, transcript)
    both = _rules(prompt, book)
    assert set(both) == {f"{i:02d}" for i in range(20)}, (
        f"the new window lost rules the old window had been given: {sorted(both)}"
    )
    assert max(both.values()) == 1, f"a rule came twice in the new window: {both}"
