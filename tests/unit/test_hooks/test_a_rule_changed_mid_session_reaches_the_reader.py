"""A project rule added or edited after the rulebook reached a reader comes to that reader, whole.

The rulebook arrives once per window (the delivery hook). Before this, a rule created or
edited later reached the same reader only when the prompt channel's rotation came round to it —
up to a full cycle of turns later — and since CD-3 the rotation does not run while the rulebook is in
the window at all (ADR-178 item 2, variant B). So the rulebook's delivery now records the version of
every rule it carried (`<marker>.versions`, the server's `content_hash`), and the prompt hook
brings every rule whose version the window does not hold — first, whole, under a header that says
it replaces the earlier text.

The record is committed by whoever handed the text over, never by the server that renders it, the same
discipline as the convention ledger: a turn that did not print cannot claim a rule is held.

What it does not do, by construction: announce a RETIRED rule, and reach a subagent (only the main
agent prompts).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from mcp_server.hook_delivery.project_rules import HOOK_DELIVERY_BUDGET_CHARS

from tests.unit.test_hooks.rules_route import deliver
from tests.unit.test_hooks.test_hooks_honour_the_person_s_delivery_limits import _session, _Stand

HEADER = "Project rules your rulebook did not carry, or that changed since it was delivered"


def _book(n: int = 20, size: int = 900, edited: dict[int, str] | None = None) -> list[dict]:
    edited = edited or {}
    return [
        {
            "name": f"rule-{i}", "severity": "must", "scope": "project",
            "fqn": f"convention/rule-{i:02d}",
            "description": f"R{i:02d} {edited.get(i, '')}" + ("r" * (size - 4)),
            "content_hash": f"h{i:02d}-{edited.get(i, 'v1')}",
        }
        for i in range(n)
    ]


def _format(tmp: Path, rules: list[dict], *, snapshot: Path | None, out: Path | None,
            cursor: Path | None = None, budget: int = HOOK_DELIVERY_BUDGET_CHARS,
            limit: int | None = None) -> str:
    """One render of the rules channel by mcp-server, with the window record and the versions
    file the hook keeps (HK-1.2)."""
    del tmp
    return deliver(rules, cursor=cursor, window=snapshot, versions_out=out, limit=limit, budget=budget)


def _rows(path: Path) -> dict[str, list[str]]:
    """fqn -> the columns after it, as the record is written."""
    return {line.split("\t")[0]: line.split("\t")[1:] for line in path.read_text(encoding="utf-8").splitlines() if line}


def _versions(path: Path) -> dict[str, str]:
    return {fqn: row[0] for fqn, row in _rows(path).items()}


def _snapshot_of(tmp: Path, rules: list[dict]) -> Path:
    path = tmp / "window.versions"
    path.write_text("".join(f"{c['fqn']}\t{c['content_hash']}\n" for c in rules), encoding="utf-8")
    return path


def _section(text: str) -> str:
    """The added-or-changed section: from its header to the rotation's `Project rules:`."""
    if HEADER not in text:
        return ""
    rest = text[text.index(HEADER):]
    return rest.split("\nProject rules:")[0]


# ---------------------------------------------------------------------------
# The formatter
# ---------------------------------------------------------------------------


def test_a_window_holding_every_version_adds_nothing(tmp_path: Path) -> None:
    """With the record current the prompt brings nothing: since CD-3 no rotation runs over a rulebook
    the window holds (`test_a_project_rule_enters_a_window_once.py`). The control is the same book with
    no record, which the rotation does carry."""
    book = _book()
    plain = _format(tmp_path, book, snapshot=None, out=None, cursor=tmp_path / "c1")
    held = _format(tmp_path, book, snapshot=_snapshot_of(tmp_path, book), out=tmp_path / "o",
                   cursor=tmp_path / "c2")
    assert "(convention/rule-00)" in plain, f"control: the rotation carried nothing: {plain[:200]}"
    assert held == ""


def test_an_edited_rule_arrives_first_whole_and_once(tmp_path: Path) -> None:
    snapshot = _snapshot_of(tmp_path, _book())
    out = _format(tmp_path, _book(edited={7: "NEW"}), snapshot=snapshot, out=tmp_path / "o",
                  cursor=tmp_path / "c")
    assert out.startswith(HEADER), out[:200]
    section = _section(out)
    assert "R07 NEW" in section and section.count("(convention/rule-07)") == 1
    assert out.count("(convention/rule-07)") == 1, "the edited rule is repeated by the rotation"
    assert _versions(tmp_path / "o")["convention/rule-07"] == "h07-NEW"


def test_a_rule_the_window_does_not_name_is_new(tmp_path: Path) -> None:
    book = _book()
    snapshot = _snapshot_of(tmp_path, book[:-1])
    out = _format(tmp_path, book, snapshot=snapshot, out=tmp_path / "o", cursor=tmp_path / "c")
    assert "(convention/rule-19)" in _section(out)


def test_what_does_not_fit_waits_unrecorded_and_comes_next_turn(tmp_path: Path) -> None:
    """Twenty edits of 900 characters against an 8 000 channel: whole rules only, and the rest
    must still read as new on the next turn — nothing records them before they are printed."""
    old, new = _book(), _book(edited={i: "NEW" for i in range(20)})
    snapshot = _snapshot_of(tmp_path, old)
    first = _format(tmp_path, new, snapshot=snapshot, out=tmp_path / "o1", cursor=tmp_path / "c")
    carried = set(re.findall(r"R(\d{2}) NEW", _section(first)))
    assert 0 < len(carried) < 20
    assert {f"convention/rule-{i}" for i in carried} == set(_versions(tmp_path / "o1")), (
        "the record names rules this turn did not carry, or misses some it did"
    )
    # The caller commits what was printed; the next turn continues with the rest.
    snapshot.write_text(snapshot.read_text(encoding="utf-8") + (tmp_path / "o1").read_text(encoding="utf-8"),
                        encoding="utf-8")
    second = _format(tmp_path, new, snapshot=snapshot, out=tmp_path / "o2", cursor=tmp_path / "c")
    again = set(re.findall(r"R(\d{2}) NEW", _section(second)))
    assert again and not again & carried


def test_the_rulebook_render_records_only_the_rules_it_carried(tmp_path: Path) -> None:
    """A rule a person's limit left out is not in the window, so the record does not say it is: a
    record of every rule told the prompt channel and the end-of-turn checklist that the window held
    rules it was never handed (`test_a_rule_the_rulebook_left_out_is_not_recorded_as_held.py`)."""
    book = _book()
    text = _format(tmp_path, book, snapshot=None, out=tmp_path / "o",
                   budget=180000, limit=3000)
    carried = set(re.findall(r"\((convention/rule-\d\d)\)", text))
    assert 0 < len(carried) < len(book), "control: the limit cut nothing"
    assert set(_versions(tmp_path / "o")) == carried


def test_a_server_that_signs_nothing_is_versioned_by_what_is_shown(tmp_path: Path) -> None:
    book = [{k: v for k, v in c.items() if k != "content_hash"} for c in _book(3)]
    _format(tmp_path, book, snapshot=None, out=tmp_path / "a")
    _format(tmp_path, book, snapshot=None, out=tmp_path / "b")
    book[1]["description"] = "R01 edited"
    _format(tmp_path, book, snapshot=None, out=tmp_path / "c")
    a, b, c = _versions(tmp_path / "a"), _versions(tmp_path / "b"), _versions(tmp_path / "c")
    assert a == b, "an unsigned rule's version is not stable"
    assert a["convention/rule-01"] != c["convention/rule-01"] and a["convention/rule-00"] == c["convention/rule-00"]


# ---------------------------------------------------------------------------
# The hooks: the rulebook's delivery records, the prompt reads and commits
# ---------------------------------------------------------------------------


def _serve(stand: _Stand, rules: list[dict]) -> None:
    """What the stand's gateway answers for the project rulebook from now on."""
    (stand.tmp / "rulebook.json").write_text(json.dumps(rules), encoding="utf-8")


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    stand = _Stand(tmp_path)
    _serve(stand, _book())
    return stand


def _prompt(stand: _Stand, session: str, transcript: Path) -> str:
    return stand._run("council-hooks project-conventions", {  # noqa: SLF001
        "hook_event_name": "UserPromptSubmit", "session_id": session, "cwd": str(stand.tree),
        "transcript_path": str(transcript), "prompt": "go on",
    })


def _tool_call(stand: _Stand, session: str, transcript: Path) -> str:
    return stand._run("council-hooks deliver-to-agent", {  # noqa: SLF001
        "hook_event_name": "PreToolUse", "session_id": session, "cwd": str(stand.tree),
        "transcript_path": str(transcript), "tool_name": "Read",
        "tool_input": {"file_path": str(stand.tree / "services" / "x.py")},
    })


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    path = tmp_path / "main.jsonl"
    path.write_text('{"type":"user","message":{"content":"hi"}}\n', encoding="utf-8")
    return path


def test_control_before_the_rulebook_nothing_is_called_changed(stand: _Stand, transcript: Path) -> None:
    """No record, no section — a window without the rulebook must not receive it one prompt at a time."""
    out = _prompt(stand, _session(), transcript)
    assert "Project rules:" in out and HEADER not in out


def test_an_unchanged_rulebook_adds_nothing_after_it(stand: _Stand, transcript: Path) -> None:
    session = _session()
    assert "R00" in _tool_call(stand, session, transcript), "the rulebook was not delivered"
    assert HEADER not in _prompt(stand, session, transcript)


def test_an_edit_after_the_rulebook_arrives_on_the_next_prompt_and_only_then(
        stand: _Stand, transcript: Path) -> None:
    session = _session()
    _tool_call(stand, session, transcript)
    _serve(stand, _book(edited={3: "EDITED"}))
    first = _prompt(stand, session, transcript)
    assert first.startswith(HEADER) and "R03 EDITED" in _section(first), first[:300]
    assert HEADER not in _prompt(stand, session, transcript), "the same edit came twice"


def test_a_rule_added_after_the_rulebook_arrives(stand: _Stand, transcript: Path) -> None:
    session = _session()
    _tool_call(stand, session, transcript)
    _serve(stand, _book(21))
    assert "(convention/rule-20)" in _section(_prompt(stand, session, transcript))


def test_a_compaction_leaves_the_new_window_without_a_record(stand: _Stand, transcript: Path) -> None:
    """The record describes a window; after a compaction the rulebook comes again, and until it does
    nothing may be sent as a change against a book the window no longer holds."""
    session = _session()
    _tool_call(stand, session, transcript)
    _prompt(stand, session, transcript)
    with transcript.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"system","subtype":"compact_boundary","content":"Conversation compacted"}\n')
    _serve(stand, _book(edited={3: "EDITED"}))
    assert HEADER not in _prompt(stand, session, transcript)
