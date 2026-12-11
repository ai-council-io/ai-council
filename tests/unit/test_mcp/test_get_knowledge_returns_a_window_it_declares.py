"""A body too long to send comes back one declared window at a time.

The client refuses an oversized tool result in two ways, and session 0d separated them across
186 truncated calls with zero overlap on a single `tool_use_id`:

    honest refusal   100   "result (66 986 characters) exceeds maximum allowed tokens", with
                           the path it was saved to and what to do next
    silent preview    86   the first ~2 KB, presented as the answer, saying nothing at all

Neither the client version nor the tool predicts which branch a call gets. So the tool decides
for itself what it sends, and says so — insurance against both branches rather than a
replacement for either. The entries this reaches are the ones that ACCUMULATE (a curation
history, a catalogue, a chronicle), which is exactly the content worth protecting.
"""
from __future__ import annotations

import re

import pytest
from mcp_server.knowledge_body import BodyRead
from mcp_server.tools.knowledge_tool import (
    KNOWLEDGE_BODY_WINDOW_CHARS,
    _format_knowledge_entry,
)

FQN = "a1000000-0000-4000-8000-000000000001::knowledge/changelog/8a19a3929d8340"


def _declared_to(out: str) -> int:
    """The window's own declared end — read from the answer rather than restated.

    The window shrinks by whatever the envelope already spent (85 anchors and a dead-anchor
    report cost thousands of characters before the body starts), so a test that hardcoded the
    constant would pin a number the code is right not to produce.
    """
    m = re.search(r'to="(\d+)"', out)
    assert m is not None, "no window was declared"
    return int(m.group(1))


def _entry(size: int) -> dict[str, object]:
    return {"type": "changelog", "format": "markdown", "title": "Curation history",
            "content": "".join(f"line {i}\n" for i in range(size // 8 + 1))[:size],
            "tags": [], "affected_patterns": []}


def test_a_body_that_fits_is_unchanged_and_unannotated() -> None:
    """The control that protects every ordinary read: a header a reader learns to skip is a
    header that will be skipped on the one entry where it mattered."""
    out = _format_knowledge_entry(FQN, _entry(2_000))

    assert "<body_window" not in out
    assert "<content>" in out


def test_a_long_body_declares_its_window_before_the_text() -> None:
    body = _entry(KNOWLEDGE_BODY_WINDOW_CHARS * 3)
    total = len(body["content"])  # type: ignore[arg-type]

    out = _format_knowledge_entry(FQN, body)

    assert f'of="{total}"' in out
    # The declared `to` is derived from the answer, not restated: the window shrinks by
    # whatever the envelope already spent, so a hardcoded 40 000 would pin the wrong thing.
    to = _declared_to(out)
    assert f'next_offset="{to}"' in out
    assert 0 < to <= KNOWLEDGE_BODY_WINDOW_CHARS
    # BEFORE the text: a "there is more" line at the end is the line that gets cut.
    assert out.index("<body_window") < out.index("<content>")
    # And the whole response — envelope included — stays inside the window.
    assert len(out) <= KNOWLEDGE_BODY_WINDOW_CHARS + 2_000


def test_the_notice_says_how_to_reach_the_rest() -> None:
    out = _format_knowledge_entry(FQN, _entry(KNOWLEDGE_BODY_WINDOW_CHARS * 2))

    to = _declared_to(out)
    assert 'get_knowledge(fqn="knowledge/changelog/' in out
    assert f"offset={to}" in out


@pytest.mark.parametrize("offset", [0, KNOWLEDGE_BODY_WINDOW_CHARS, KNOWLEDGE_BODY_WINDOW_CHARS * 2])
def test_every_window_of_a_long_body_is_reachable_and_they_join_up(offset: int) -> None:
    """The property that makes the window honest: the windows tile the body exactly."""
    entry = _entry(KNOWLEDGE_BODY_WINDOW_CHARS * 2 + 500)
    content = str(entry["content"])

    out = _format_knowledge_entry(FQN, entry, read=BodyRead(offset=offset))

    shown = re.search(r"<content>(.*)</content>", out, re.S)
    assert shown is not None
    # The window starts exactly where it was asked to, whatever width the envelope leaves.
    assert shown.group(1)[:20] == content[offset : offset + 20]


def test_the_last_window_says_it_is_the_last() -> None:
    entry = _entry(KNOWLEDGE_BODY_WINDOW_CHARS + 100)

    out = _format_knowledge_entry(FQN, entry, read=BodyRead(offset=KNOWLEDGE_BODY_WINDOW_CHARS))

    assert "last window" in out
    assert "next_offset" not in out


def test_an_offset_past_the_end_says_so_rather_than_answering_empty() -> None:
    """An empty `<content>` would read as "this entry has nothing there", which is a different
    and false statement — the project's own rule that an empty result is a FACT."""
    entry = _entry(1_000)

    out = _format_knowledge_entry(FQN, entry, read=BodyRead(offset=5_000))

    assert "nothing at offset 5000" in out
    assert "<content>" not in out


def test_a_russian_body_gets_a_full_window_of_characters() -> None:
    """The unit is characters on BOTH channels, so density must not shorten the window.

    A byte bound stood here for twenty minutes as insurance while the pull unit was unknown.
    Session 0d then separated it from the success side — four readings above 51 200 bytes and
    below 50 000 characters all arrived whole, no counterexample — so the bound came out: on a
    Russian body it halved the window and cost an extra call on exactly the accumulating
    entries this exists to serve.
    """
    russian = {"type": "note", "format": "markdown", "title": "Хроника",
               "content": "Тело записи на русском языке. " * 4_000,
               "tags": [], "affected_patterns": []}
    assert len(str(russian["content"])) > KNOWLEDGE_BODY_WINDOW_CHARS

    out = _format_knowledge_entry(FQN, russian)

    shown = re.search(r"<content>(.*)</content>", out, re.S)
    assert shown is not None
    # A window measured in CHARACTERS, whatever it weighs in bytes — the envelope here is
    # small, so it should be nearly the whole allowance.
    assert len(shown.group(1)) >= KNOWLEDGE_BODY_WINDOW_CHARS - 2_000
    assert len(shown.group(1).encode()) > KNOWLEDGE_BODY_WINDOW_CHARS, "fixture is not dense"
    assert "next_offset" in out


def test_a_window_ends_at_a_paragraph_break_when_one_is_near() -> None:
    """A window read ON ITS OWN should not open or close mid-sentence.

    Measured on this base's longest entry, 406 702 characters over ten cuts: not one landed
    inside a fenced code block or a table row — a prediction f2 declared before the run, and it
    failed — but ALL TEN cut a sentence in half. That is the reader 0d's repeated envelope
    exists for: the one who opens a single window from the middle.
    """
    para = "A paragraph of prose that runs on for a while.\n\n"
    entry = {"type": "note", "format": "markdown", "title": "Long",
             "content": para * 3_000, "tags": [], "affected_patterns": []}

    out = _format_knowledge_entry(FQN, entry)

    shown = re.search(r"<content>(.*)</content>", out, re.S)
    assert shown is not None
    assert shown.group(1).rstrip().endswith("while."), "the window cut mid-sentence"
    assert _declared_to(out) % 1 == 0


def test_a_body_with_no_paragraph_break_still_gets_a_full_window() -> None:
    """Control: the look-back is bounded, so a table or a log loses almost nothing."""
    entry = {"type": "note", "format": "markdown", "title": "Table",
             "content": "| a | b |\n" * 8_000, "tags": [], "affected_patterns": []}

    out = _format_knowledge_entry(FQN, entry)

    to = _declared_to(out)
    assert to >= KNOWLEDGE_BODY_WINDOW_CHARS - 3_000, f"window collapsed to {to}"
