"""A reader's window state belongs to its compaction epoch — for a subagent as much as for the main agent.

What a window HOLDS (the rulebook marker, the file-rule and knowledge ledgers, the directory throttle)
stops being true the moment the client compacts it. For the main agent a `SessionStart` with
`source=compact` used to drop that state; a SUBAGENT's compaction fires no hook at all, so its
marker and ledgers outlived the window they described — measured 2026-09-28: 24 of ~330 subagents
compacted, 279 tool calls after it, each told "the rulebook is in your window" by a marker left from
before (`knowledge/note/31cc899267f844b69d0e5bae361f7410`, item 7a).

The hook program names the directory that state lives in (`council-hooks/src/window.rs`, asked here
through `council-hooks place window`): `<agent dir>/window-<N>`, where N counts
the `compact_boundary` records that entered THIS reader's transcript since its state began. A new
compaction is a new, empty directory — nothing is deleted, so two hooks racing on the same call
cannot remove what the other just wrote.

It reads only what the transcript grew by since the last call, and nothing on the first: a
transcript ten times the largest measured one (`LARGEST_TRANSCRIPT`) costs the first call nothing.
"""

from __future__ import annotations

import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests.scale_profile import HEADROOM, LARGEST_TRANSCRIPT
from tests.unit.test_hooks.program_place import place

SESSION = "5e5510a0-0000-4000-8000-00000000c0de"
SUBAGENT = "a1b2c3d4e5f6a7b8c"


def _record(kind: str, **extra: object) -> str:
    return json.dumps({"type": kind, "uuid": os.urandom(8).hex(), "sessionId": SESSION, **extra},
                      separators=(",", ":"))


def _boundary() -> str:
    return _record("system", subtype="compact_boundary", content="Conversation compacted", level="info")


class _Reader:
    """A transcript and what the program names for it on a hook call."""

    def __init__(self, root: Path, agent: str = "") -> None:
        self.agent = agent
        #: What the client hands every hook of the session, a subagent's included.
        self.client_transcript = root / f"{SESSION}.jsonl"
        own = root / SESSION / "subagents" / f"agent-{agent}.jsonl"
        self.transcript = own if agent else self.client_transcript
        self.transcript.parent.mkdir(parents=True, exist_ok=True)
        self.transcript.touch()

    def append(self, *lines: str) -> None:
        with self.transcript.open("a", encoding="utf-8") as fh:
            for line in lines:
                fh.write(line + "\n")

    def window(self) -> Path:
        return place("window", SESSION, self.agent, str(self.client_transcript))

    def agent_dir(self) -> Path:
        return place("agent", SESSION, self.agent)


@pytest.fixture
def main_reader(tmp_path: Path) -> _Reader:
    return _Reader(tmp_path)


def test_the_first_window_is_window_0_and_exists(main_reader: _Reader) -> None:
    main_reader.append(_record("user", message={"role": "user", "content": "hi"}))
    window = main_reader.window()
    assert window.name == "window-0" and window.is_dir()


def test_a_compaction_opens_a_new_empty_window(main_reader: _Reader) -> None:
    first = main_reader.window()
    (first / "rulebook-p").touch()
    main_reader.append(_record("assistant", message={"id": "m1", "content": []}), _boundary())
    second = main_reader.window()
    assert second.name == "window-1", second
    assert not (second / "rulebook-p").exists(), "the new window inherited what the compaction erased"
    assert (first / "rulebook-p").exists(), "the old window's state was deleted rather than left behind"


def test_growth_without_a_compaction_keeps_the_window(main_reader: _Reader) -> None:
    first = main_reader.window()
    main_reader.append(*(_record("assistant", message={"id": f"m{i}", "content": []}) for i in range(50)))
    assert main_reader.window() == first


def test_a_compaction_quoted_in_text_is_not_a_compaction(main_reader: _Reader) -> None:
    """The discriminating input: the marker's own words inside a string, where JSON escapes the quotes."""
    first = main_reader.window()
    quoted = json.dumps({"type": "system", "subtype": "compact_boundary"}, separators=(",", ":"))
    main_reader.append(_record("assistant", message={"id": "m1", "content": [{"type": "text", "text": quoted}]}),
                       _record("user", message={"role": "user", "content": [
                           {"type": "tool_result", "tool_use_id": "t", "content": quoted}]}))
    assert main_reader.window() == first


def test_a_subagent_s_compaction_is_its_own(tmp_path: Path) -> None:
    main, sub = _Reader(tmp_path), _Reader(tmp_path, SUBAGENT)
    main_first, sub_first = main.window(), sub.window()
    assert main_first != sub_first, "a subagent shares its parent's window directory"
    sub.append(_boundary())
    assert sub.window().name == "window-1"
    assert main.window() == main_first, "the parent's window moved on the subagent's compaction"


def test_two_compactions_between_calls_are_both_counted(main_reader: _Reader) -> None:
    main_reader.window()
    main_reader.append(_boundary(), _record("user", message={"role": "user", "content": "x"}), _boundary())
    assert main_reader.window().name == "window-2"


def test_a_rewritten_transcript_opens_a_new_window(main_reader: _Reader) -> None:
    main_reader.append(*(_record("assistant", message={"id": f"m{i}", "content": []}) for i in range(5)))
    first = main_reader.window()
    # Same size or larger, different bytes where the last read stopped: not the file that was read.
    text = main_reader.transcript.read_text(encoding="utf-8").replace('"m4"', '"q4"')
    main_reader.transcript.write_text(text + _record("user", message={"content": "more"}) + "\n", encoding="utf-8")
    assert main_reader.window() != first


def test_a_shrunk_transcript_opens_a_new_window(main_reader: _Reader) -> None:
    main_reader.append(*(_record("assistant", message={"id": f"m{i}", "content": []}) for i in range(5)))
    first = main_reader.window()
    main_reader.transcript.write_text(_record("user", message={"content": "fresh"}) + "\n", encoding="utf-8")
    assert main_reader.window() != first


def test_no_transcript_is_window_0(tmp_path: Path) -> None:
    assert place("window", SESSION, "", str(tmp_path / "absent.jsonl")).name == "window-0"


def test_state_kept_before_windows_existed_moves_into_the_first_one(main_reader: _Reader) -> None:
    """A live session keeps its rulebook marker and ledgers across the upgrade, instead of re-receiving them."""
    agent_dir = main_reader.agent_dir()
    assert not (agent_dir / "window-scan").exists(), "precondition: this reader has never had a window"
    (agent_dir / "rulebook-p").touch()
    (agent_dir / "conventions-delivered").write_text("k 1\n", encoding="utf-8")
    (agent_dir / "knowledge-shown").write_text("knowledge/note/x\n", encoding="utf-8")
    (agent_dir / "seen").mkdir()
    (agent_dir / "seen" / "d").touch()
    window = main_reader.window()
    for name in ("rulebook-p", "conventions-delivered", "knowledge-shown", "seen/d"):
        assert (window / name).exists(), f"{name} was left behind at the agent level"
        assert not (agent_dir / name).exists(), f"{name} is now in two places"


def test_racing_hooks_agree_on_the_window_after_a_compaction(main_reader: _Reader) -> None:
    main_reader.window()
    main_reader.append(_boundary())
    with ThreadPoolExecutor(max_workers=8) as pool:
        windows = set(pool.map(lambda _: main_reader.window(), range(8)))
    assert len(windows) == 1, f"eight hooks on one call disagree about the window: {sorted(map(str, windows))}"
    assert windows.pop().name == "window-1"
    assert main_reader.window().name == "window-1", "a racing writer moved the epoch past the one compaction"


def test_a_transcript_ten_times_the_largest_costs_the_first_call_nothing(tmp_path: Path) -> None:
    reader = _Reader(tmp_path)
    size = LARGEST_TRANSCRIPT.bytes * HEADROOM
    with reader.transcript.open("r+b") as fh:
        fh.truncate(size)  # sparse: the size is real, the disk is not spent
    started = time.monotonic()
    first = reader.window()
    elapsed = time.monotonic() - started
    assert first.name == "window-0"
    assert elapsed < 0.5, f"the first call took {elapsed:.1f}s on a {size / 1e9:.1f} GB transcript — it read it"
    reader.append(_boundary())
    started = time.monotonic()
    assert reader.window().name == "window-1", "the compaction appended after the first call was missed"
    assert time.monotonic() - started < 0.5, "the second call read more than the transcript grew by"


def test_compactions_before_the_reader_s_state_began_are_history(main_reader: _Reader) -> None:
    """The window starts where the transcript stands when the state begins — after an upgrade, a
    swept state directory, a resumed session. Boundaries already in the file describe windows that
    are gone; a reader of the whole file would count them and open a window nobody compacted into.

    This is the input on which "the first call reads nothing" is visible as a RESULT: a sparse
    transcript cannot show it by time, because its holes read at once.
    """
    main_reader.append(_boundary(), _record("user", message={"content": "a"}), _boundary())
    assert main_reader.window().name == "window-0"
    assert main_reader.window().name == "window-0", "the second call counted what the first call left behind"
    main_reader.append(_boundary())
    assert main_reader.window().name == "window-1"


def test_a_transcript_written_after_the_state_began_counts_every_compaction_in_it(tmp_path: Path) -> None:
    """The state began while the transcript was only a name: nothing in it can be history."""
    reader = _Reader(tmp_path)
    reader.transcript.unlink()
    assert reader.window().name == "window-0"
    reader.append(_record("user", message={"content": "a"}), _boundary())
    assert reader.window().name == "window-1", "a compaction after the state began was taken for history"


def test_a_compaction_written_with_json_whitespace_is_still_a_compaction(main_reader: _Reader) -> None:
    """The client writes compact JSON; JSON allows `"subtype": "compact_boundary"` all the same."""
    main_reader.window()
    main_reader.append(json.dumps({"type": "system", "subtype": "compact_boundary", "content": "x"}))
    assert main_reader.window().name == "window-1"
