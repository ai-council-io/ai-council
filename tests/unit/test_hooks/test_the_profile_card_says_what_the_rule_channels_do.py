"""Profile's two rule channels may say about the hooks only what the hooks do.

## What it does NOT do

It does not read the card's PROSE. The card declares three claims as values in
`ui/src/features/profile/lib/context-delivery.ts` and SELECTS its sentences from them; this gate
compares the values with the behaviour of the real hooks, and `context-delivery.test.ts` holds
that each sentence is the one its value selects. What is not held: a sentence rewritten under
the key it already sits at, and the "Off" hints, whose tools are pinned on the server side
(`tests/unit/test_mcp_server/test_check_conventions_does_not_repeat_the_rulebook.py`) and by the
vitest only as names.

## What it does

* `PROMPT_AFTER_RULEBOOK` — what a prompt brings once the window holds the rulebook. Observed by
  handing a window the rulebook through the delivery hook and then sending prompts through
  `council-hooks project-conventions`, twice: after a rulebook that fit its channel, and after one
  that had no room for every rule. The control is a prompt in a window WITHOUT the rulebook, which
  must bring rules, or "no rule after the rulebook" says nothing.
* `RULEBOOK_ARRIVES` — how often the rulebook comes. Observed across a compaction; the control is
  a second tool call in the SAME window, which must bring none.
* `RULEBOOK_BEFORE` — the calls it arrives before: the PreToolUse matcher the delivery hook
  (`council-hooks deliver-to-agent`) is registered with in the installer's executed `HOOK_DEFS`.

## Why it exists

2026-11-10. After CD-3 the card still said the prompt rules «take turns, so the whole rulebook
comes round over several prompts» and the rulebook was «handed to each agent once, before its
first action» — both false since CD-3 and ADR-179, both written when they were true, neither
re-read (`knowledge/note/a7ee52db0c754fa29eb3ab7cf75a9b54`). Only `HELD_BACK` was held by a gate.

WHAT TURNS THIS RED: rotation over the rulebook again, or a card claiming it; a rule the rulebook
had no room for that no prompt brings, or a card claiming one does; a rulebook once per
agent, or a card claiming it; a matcher or a card list that gains or loses a tool.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.test_hooks.test_a_project_rule_enters_a_window_once import COMPACTION, _prompt, _rules
from tests.unit.test_hooks.test_a_rule_changed_mid_session_reaches_the_reader import _book, _serve, _tool_call
from tests.unit.test_hooks.test_hook_discipline import _registrations
from tests.unit.test_hooks.test_hooks_honour_the_person_s_delivery_limits import _session, _Stand

REPO = Path(__file__).resolve().parents[3]
#: The delivery hook, on the program since HK-3.2, as the installer's table names it.
DELIVERY = "council-hooks deliver-to-agent"
CARD = REPO / "ui" / "src" / "features" / "profile" / "lib" / "context-delivery.ts"


def _declared(name: str) -> str:
    match = re.search(rf"export const {name}\s*:\s*\w+\s*=\s*'([a-z-]+)'", CARD.read_text(encoding="utf-8"))
    assert match, (
        f"context-delivery.ts no longer declares `{name}`, so what the card says about the rule "
        f"channels is prose again and nothing compares it with the hooks — re-read this file's docstring"
    )
    return match.group(1)


def _declared_tools() -> list[str]:
    match = re.search(r"export const RULEBOOK_BEFORE\s*=\s*\[([^\]]*)\]", CARD.read_text(encoding="utf-8"))
    assert match, "context-delivery.ts no longer declares `RULEBOOK_BEFORE`"
    return re.findall(r"'([A-Za-z]+)'", match.group(1))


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


#: More rules than the rulebook's channel (180 000 characters, `deliver_to_agent_rulebook.rs`) carries.
#: Two-digit numbers: the rule pattern reads `rule-NN`.
CUT_RULES, CUT_SIZE = 99, 2_000


def _what_a_prompt_brings(*, after_whole: bool, after_cut: bool) -> str:
    """The card's claim the hooks bear out: rules after a rulebook that fit, after one that did not."""
    if after_whole:
        return "turns"
    if after_cut:
        return "missing-or-changed"
    return "new-or-changed"


def test_the_card_says_what_a_prompt_brings_once_the_rulebook_has_arrived(stand: _Stand, transcript: Path) -> None:
    before = _prompt(stand, _session(), transcript)
    assert _rules(before), f"control: a prompt in a window without the rulebook brought no rule: {before[:300]}"

    session = _session()
    assert _rules(_tool_call(stand, session, transcript)), "control: the rulebook did not arrive"
    after_whole = _rules(*(_prompt(stand, session, transcript) for _ in range(3)))

    _serve(stand, _book(CUT_RULES, CUT_SIZE))
    session = _session()
    rulebook = _rules(_tool_call(stand, session, transcript))
    assert 0 < len(rulebook) < CUT_RULES, f"control: the rulebook was not cut ({len(rulebook)} rules)"
    after_cut = _rules(_prompt(stand, session, transcript))
    assert not set(after_cut) & set(rulebook), "a prompt repeated a rule the rulebook carried"

    observed = _what_a_prompt_brings(after_whole=bool(after_whole), after_cut=bool(after_cut))

    assert _declared("PROMPT_AFTER_RULEBOOK") == observed, (
        f"Profile says a prompt in a window holding the rulebook brings {_declared('PROMPT_AFTER_RULEBOOK')!r}; "
        f"the hooks bring {observed!r} (rules after a whole rulebook: {sorted(after_whole)}; "
        f"after a cut one: {len(after_cut)})"
    )


def test_the_card_says_how_often_the_rulebook_arrives(stand: _Stand, transcript: Path) -> None:
    session = _session()
    assert _rules(_tool_call(stand, session, transcript)), "control: the rulebook did not arrive"
    assert not _rules(_tool_call(stand, session, transcript)), (
        "control: a second call in the same window brought the rulebook again, so a rulebook after a "
        "compaction would say nothing about windows"
    )
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write(COMPACTION)
    observed = "every-window" if _rules(_tool_call(stand, session, transcript)) else "once-per-agent"

    assert _declared("RULEBOOK_ARRIVES") == observed, (
        f"Profile says the rulebook arrives {_declared('RULEBOOK_ARRIVES')!r}; the hooks hand it over {observed!r}"
    )


def test_the_card_names_the_calls_the_rulebook_arrives_before() -> None:
    matchers = [r.matcher for r in _registrations() if r.event == "PreToolUse" and r.script == DELIVERY]
    assert len(matchers) == 1, f"{DELIVERY} is registered {len(matchers)} times on PreToolUse: {matchers}"

    assert sorted(_declared_tools()) == sorted(matchers[0].split("|")), (
        f"Profile names {_declared_tools()} as the calls the rulebook arrives before; the installer registers "
        f"{DELIVERY} on {matchers[0]!r}"
    )
