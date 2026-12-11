"""The delivery audit follows every render wider than the inline channel to its fate, and counts what the
portions of such a render carried.

`delivery_bench` records each run's renders from `Reader.wide_fates`, so the fates are pinned here on a
corpus whose answers are known before the run:

* a render handed over whole — drained from the queue by a refusal, or every part out, beside calls or in
  the refusal before a write — is `complete`;
* a render a newer one of the same file replaced while it waited is `superseded`, not lost;
* a render whose parts never went out although calls that could have carried them went through is
  `lost_while_alive`, and one still waiting when the session ended with no call gone by empty is
  `undelivered_at_end`;
* the portion channel feeds "rules before the first write" like the queue does, a write the refusal
  stopped is not the first write, and a write of `ba.py` is not a write of the file rendered as `a.py`;
* read from stdin on a host with this file alone, the instrument's own copy of the drain's matcher is
  what the installer registers.

Transcripts of the portion road are from 2026-09-28 … 10-12, when arm B of ADR-178 item 1 ran; they are
still on disk and still read.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest

from tests.unit.test_hooks.audit_transcripts import (
    REPO,
    _load,
    _parked,
    _part,
    _queue_body,
    _queued,
    _run,
    _Transcript,
)


@pytest.fixture
def audit() -> ModuleType:
    return _load("delivery_audit_wide_renders", "delivery_audit.py")


def _every_road(path: Path) -> None:
    """One session; every road a wide render can take and every fate it can meet, in this order."""
    t = _Transcript("s-wide")
    # Queued, drained by the refusal that brought the rulebook.
    t.call("toolu_rb", "Read", {"file_path": "/r/services/r.py"})
    t.ok("toolu_rb")
    t.context("toolu_rb", _queued("services/r.py"))
    t.call("toolu_book", "Bash", {"command": "ls"})
    t.deny("toolu_book", "Bash", "the project rulebook in full, 1 deferred item(s)",
           "Project rules:\n  [MUST] Book rule body. (convention/book-rule)\n\n" + _queue_body("rule-r"))
    t.call("toolu_book2", "Bash", {"command": "ls"})
    t.ok("toolu_book2")
    # Queued, drained by the refusal of the next call.
    t.call("toolu_qa", "Read", {"file_path": "/r/services/a.py"})
    t.ok("toolu_qa")
    t.context("toolu_qa", _queued("services/a.py"))
    t.call("toolu_next1", "Grep")
    t.deny("toolu_next1", "Grep", "1 deferred item(s)", _queue_body("rule-a"))
    t.call("toolu_again1", "Grep")
    t.ok("toolu_again1")
    # Two parts beside the next two calls.
    t.call("toolu_pb", "Read", {"file_path": "/r/services/b.py"})
    t.ok("toolu_pb")
    t.context("toolu_pb", _parked("services/b.py", 2))
    for k in (1, 2):
        t.call(f"toolu_b{k}", "Bash", {"command": "ls"})
        t.ok(f"toolu_b{k}")
        t.context(f"toolu_b{k}", _part("services/b.py", k, 2))
    # Part 1 beside a call, part 2 — with a rule — in the refusal of the write; the write then goes through.
    t.call("toolu_pw", "Read", {"file_path": "/r/services/w.py"})
    t.ok("toolu_pw")
    t.context("toolu_pw", _parked("services/w.py", 2))
    t.call("toolu_w1", "Bash", {"command": "ls"})
    t.ok("toolu_w1")
    t.context("toolu_w1", _part("services/w.py", 1, 2))
    t.call("toolu_edit", "Edit", {"file_path": "/r/services/w.py", "old_string": "a", "new_string": "b"})
    t.deny("toolu_edit", "Edit", "the waiting parts of a wide context, which carry rules",
           _part("services/w.py", 2, 2, "rule-w"))
    t.call("toolu_edit2", "Edit", {"file_path": "/r/services/w.py", "old_string": "a", "new_string": "b"})
    t.ok("toolu_edit2")
    # Queued again, drained by a refusal.
    t.call("toolu_qb", "Read", {"file_path": "/r/services/q.py"})
    t.ok("toolu_qb")
    t.context("toolu_qb", _queued("services/q.py"))
    t.call("toolu_next2", "Grep")
    t.deny("toolu_next2", "Grep", "1 deferred item(s)", _queue_body("rule-q"))
    t.call("toolu_again2", "Grep")
    t.ok("toolu_again2")
    # Superseded: a newer render of the same file replaced the waiting parts, and went out itself.
    t.call("toolu_sb", "Read", {"file_path": "/r/services/s.py"})
    t.ok("toolu_sb")
    t.context("toolu_sb", _parked("services/s.py", 3))
    t.call("toolu_sb2", "Read", {"file_path": "/r/services/s.py"})
    t.ok("toolu_sb2")
    t.context("toolu_sb2", _parked("services/s.py", 1))
    t.call("toolu_s1", "Bash", {"command": "ls"})
    t.ok("toolu_s1")
    t.context("toolu_s1", _part("services/s.py", 1, 1))
    # Lost while alive: two parts, and four calls that could carry them went through without them.
    t.call("toolu_lb", "Read", {"file_path": "/r/services/l.py"})
    t.ok("toolu_lb")
    t.context("toolu_lb", _parked("services/l.py", 2))
    for k in range(4):
        t.call(f"toolu_l{k}", "Bash", {"command": "ls"})
        t.ok(f"toolu_l{k}")
    # Undelivered at the end: the session ended with a part waiting, and every call carried a part.
    t.call("toolu_tb", "Read", {"file_path": "/r/services/t.py"})
    t.ok("toolu_tb")
    t.context("toolu_tb", _parked("services/t.py", 2))
    t.call("toolu_t1", "Bash", {"command": "ls"})
    t.ok("toolu_t1")
    t.context("toolu_t1", _part("services/t.py", 1, 2))
    t.write(path)


def _fates(audit: ModuleType, path: Path, root: Path) -> list[dict]:
    corpus = audit.Corpus([str(root)], "2026-01-01", "", [], [])
    reader = audit.Reader(str(path), audit.kb_tools(str(REPO)))
    reader.scan(corpus, frozenset())
    drain = audit.hook_matcher(str(REPO), "PreToolUse", "council-hooks deliver-to-agent")
    return reader.wide_fates(audit.PORTION_HOOK_TOOLS, drain)


def test_each_wide_render_is_followed_to_its_fate(audit: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "root" / "-tmp-wide" / "s-wide.jsonl"
    _every_road(path)
    fates = _fates(audit, path, tmp_path / "root")
    assert [(w["rel"], w["treated"], w["fate"]) for w in fates] == [
        ("services/r.py", "queue", "complete"),
        ("services/a.py", "queue", "complete"),
        ("services/b.py", "portions", "complete"),
        ("services/w.py", "portions", "complete"),
        ("services/q.py", "queue", "complete"),
        ("services/s.py", "portions", "superseded"),
        ("services/s.py", "portions", "complete"),
        ("services/l.py", "portions", "lost_while_alive"),
        ("services/t.py", "portions", "undelivered_at_end"),
    ], fates
    assert [sorted(w["delivered"]) for w in fates if w["treated"] == "portions"] == [
        [1, 2], [1, 2], [], [1], [], [1]], "the parts each render handed over, the refusal's included"
    lost = next(w for w in fates if w["fate"] == "lost_while_alive")
    assert lost["missed_carriers"] >= 4, "four calls that could have carried the parts went through without them"
    tail = next(w for w in fates if w["fate"] == "undelivered_at_end")
    assert tail["missed_carriers"] == 0


def test_the_portion_channel_counts_for_rules_before_the_first_write(audit: ModuleType, tmp_path: Path) -> None:
    _every_road(tmp_path / "root" / "-tmp-wide" / "s-wide.jsonl")
    main = _run(audit, tmp_path / "root")["populations"]["main/interactive"]
    assert main["portion.events"] == 6, "five parts beside calls and one refusal carrying one part"
    assert main["portion.standins"] == 6 and main["queue.standins"] == 3, main
    assert main["before_work.first_writes"] == 1, "the write the refusal stopped changed nothing"
    assert main["before_work.rules_before"] == 1, "the refusal's part carried the file's rule before the write"


def test_a_first_write_of_another_file_with_the_same_tail_is_not_the_render_s(
    audit: ModuleType, tmp_path: Path,
) -> None:
    """A write to `/r/ba.py` is not a write of the file rendered as `a.py` (`_same_file`, a `/` boundary)."""
    t = _Transcript("s-tail")
    t.call("toolu_tl", "Read", {"file_path": "/r/a.py"})
    t.ok("toolu_tl")
    t.context("toolu_tl", _parked("a.py", 1))
    t.call("toolu_t1", "Bash", {"command": "ls"})
    t.ok("toolu_t1")
    t.context("toolu_t1", _part("a.py", 1, 1, "rule-t"))
    t.call("toolu_tw", "Edit", {"file_path": "/r/ba.py", "old_string": "a", "new_string": "b"})
    t.ok("toolu_tw")
    t.write(tmp_path / "root" / "-tmp-tail" / "s-tail.jsonl")
    main = _run(audit, tmp_path / "root")["populations"]["main/interactive"]
    assert main["before_work.first_writes"] == 1 and main.get("before_work.rules_before", 0) == 0, main
    assert main["before_work.no_rules_seen"] == 1, main


def test_the_matchers_it_falls_back_to_are_the_installer_s(audit: ModuleType, tmp_path: Path) -> None:
    """Read from stdin on a host with this file alone, the instrument uses its own copy of the drain's
    matcher; that copy must be what the table of registrations registers."""
    lone = tmp_path / "lone"
    lone.mkdir()
    for event, script in audit._MATCHER_FALLBACK:  # noqa: SLF001
        assert audit.hook_matcher(str(REPO), event, script) == audit.hook_matcher(str(lone), event, script), (
            f"{script}: the installer registers another matcher than the instrument's fallback"
        )
    other = tmp_path / "checkout"
    (other / "council-hooks").mkdir(parents=True)
    (other / "council-hooks" / "hook-registrations.json").write_text(
        '{"claude-code": [{"event": "PreToolUse", "matcher": "Read|Zzz", "hook": "deliver-to-agent", "timeout": 5}]}',
        encoding="utf-8")
    read = audit.hook_matcher(str(other), "PreToolUse",
                              "council-hooks deliver-to-agent")
    assert read == {"Read", "Zzz"}, "control: the table of registrations is read"
