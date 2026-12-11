"""The person at the terminal is told which entries Council sent the agent about a file.

When the context hook (`council-hooks context`) hands the agent the entries about a place, it does so through
`additionalContext`, which the model reads and the person never sees. The rulebook has had a
receipt for that since it shipped — the delivery hook prints the person a `systemMessage`,
`AI Council: sent the project rulebook in full to the agent (… chars, off-screen) — confirmed on
the next call.` — because without one "the delivery is invisible on their screen and
indistinguishable from nothing having happened". The entries about a file had no receipt.

Measured 2026-10-28 on keycloak (`DefaultKeyManager.java`, three entries; task note
`knowledge/note/59461ccaf21b4f6d87688e912fb17b79`): the agent's first Read carried the three
entries in `hook_additional_context`, and under `Reading …DefaultKeyManager.java` the screen showed
only the rulebook's line. The agent then told its user it had checked the knowledge base itself.

What the client does with the line was measured before the code (Claude Code 2.1.312, two hooks of
one PreToolUse round, one refusing and one adding context, each printing a `systemMessage`): it
SHOWS BOTH, each as its own `PreToolUse:Read says: …` row, records both as `hook_system_message`
attachments under the same `toolUseID`, keeps the indent of a multi-line message and wraps a long
line rather than cutting it. So the receipt does not compete with the rulebook's line, and these
tests check each hook's own answer.

The receipt says only what the hook knows. It knows it HANDED the text over, so it says "sent". Text
printed inline has no witness — the program's witness (`council-hooks/src/refusal.rs`) judges
refusals, and the inline ledger is booked at the print — so the inline receipt claims nothing more.
Text that was queued is handed over by the delivery hook through a refusal, which IS witnessed: its
receipt is printed by the drain, in the same message as the drain's own "— confirmed on the next
call.", and again with the repeat when the hand-over is LOST.

WHAT TURNS THESE RED: no receipt from the context hook; a receipt printed when the context is
QUEUED; a held-back entry named as sent; a receipt that does not travel back with a LOST hand-over.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.test_hooks.program_place import place
from tests.unit.test_hooks.test_a_denied_read_carries_the_file_s_knowledge import (
    FILE,
    PID,
    _gate_refused,
    _Stand,
)

TITLE = (
    "Realm keys: how DefaultKeyManager picks the signing key, and why rotating keys keeps old "
    "tokens valid"
)
CONTEXT = "council-hooks context"
DELIVERY = "council-hooks deliver-to-agent"
GATE = "council-hooks kb-gate"
CONTEXT_ONLY = frozenset({CONTEXT})


def _entry(n: int, title: str, body: str = "a short body") -> dict[str, object]:
    return {
        "type": "note", "title": title, "fqn": f"{PID}::knowledge/note/{n:032x}",
        "content": body, "content_hash": f"{n:064x}", "matched_by": [FILE],
    }


def _serve(stand: _Stand, knowledge: list[dict[str, object]],
           withheld: list[dict[str, object]] | None = None) -> None:
    """What the gateway answers `context-for-path` with from now on (the stand's route renders it)."""
    payload: dict[str, object] = {"knowledge": knowledge}
    if withheld:
        payload["withheld"] = withheld
        payload["withheld_knowledge"] = len(withheld)
    (stand.tmp / "context.json").write_text(json.dumps(payload), encoding="utf-8")


def _rulebook(stand: _Stand) -> None:
    (stand.tmp / "rulebook.json").write_text(json.dumps([{
        "fqn": "convention/one-rule", "severity": "must", "name": "One rule",
        "description": "ONE-RULE-BODY: the project's only rule.",
    }]), encoding="utf-8")


def _said(answers: dict[str, dict[str, object]], script: str) -> str:
    """The line one hook asked the client to show the person."""
    return str(answers.get(script, {}).get("systemMessage", ""))


def _open(stand: _Stand, tool: str, path: str = FILE) -> tuple[str, dict[str, object]]:
    if tool == "Bash":
        return tool, {"command": f"cat {path}"}
    return tool, {"file_path": str(stand.proj / path)}


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


@pytest.mark.parametrize("tool", ["Read", "Bash"])
def test_the_first_open_tells_the_person_which_entries_were_sent(stand: _Stand, tool: str) -> None:
    titles = [TITLE, "Ticket #11693: Automatic realm key rotation", "Ticket #50440: Key priority"]
    _serve(stand, [_entry(i, t) for i, t in enumerate(titles, 1)])
    _rulebook(stand)

    first = stand.round("PreToolUse", *_open(stand, tool))

    # Since CD-4 the first open goes through: the entries came beside it, and the gate checks that.
    assert not _gate_refused(first), f"the entries came beside the first open and it was refused: {first}"
    receipt = _said(first, CONTEXT)
    assert receipt.startswith(f"AI Council: sent the agent 3 entries about {FILE} (off-screen):"), (
        f"the entries reached the agent and the person was told nothing about them: {first}"
    )
    for title in titles:
        assert f"\n  {title}" in receipt, f"{title!r} is not named whole on its own line: {receipt}"
    assert "deliver" not in receipt.lower(), (
        f"the hook knows it SENT the text, not that the model has it: {receipt}"
    )
    assert "sent the project rulebook" in _said(first, DELIVERY), (
        f"control: the rulebook's own line is gone from the same round: {first}"
    )


def test_an_entry_the_server_held_back_is_not_named_as_sent(stand: _Stand) -> None:
    held: dict[str, object] = {"fqn": f"{PID}::knowledge/note/{7:032x}", "title": TITLE, "type": "note"}
    _serve(stand, [], withheld=[held])

    first = stand.round("PreToolUse", *_open(stand, "Read"), only=CONTEXT_ONLY)

    assert "delivered to this session earlier" in str(first[CONTEXT].get("additionalContext")), (
        f"control: the held entry did not reach the render as an address: {first}"
    )
    assert _said(first, CONTEXT) == "", (
        "an entry the reader already holds was reported to the person as sent now"
    )


def test_a_name_already_shown_in_this_window_is_not_reported_again(stand: _Stand) -> None:
    # Too large to arrive whole, so it is named — and a name shown once is not repeated.
    _serve(stand, [_entry(1, TITLE, body="x" * 20_000)])
    first = stand.round("PreToolUse", *_open(stand, "Read"), only=CONTEXT_ONLY)
    assert TITLE not in _said(first, CONTEXT), f"a name was listed as a title sent: {first}"
    assert "the title of 1 entry" in _said(first, CONTEXT), f"control: {first}"

    other = "services/keys/KeyProvider.java"
    (stand.proj / other).write_text("class KeyProvider {}\n", encoding="utf-8")
    second = stand.round("PreToolUse", *_open(stand, "Read", other), only=CONTEXT_ONLY)

    assert "shown to you earlier" in str(second[CONTEXT].get("additionalContext")), (
        f"control: the second file's render did not see the name as shown before: {second}"
    )
    assert _said(second, CONTEXT) == "", (
        f"the person was told again about a name the agent was already given: {second}"
    )


def test_names_alone_are_counted_and_not_listed(stand: _Stand) -> None:
    named = [_entry(i, f"Large entry number {i}", body="y" * 20_000) for i in range(1, 4)]
    _serve(stand, named)

    receipt = _said(stand.round("PreToolUse", *_open(stand, "Read"), only=CONTEXT_ONLY), CONTEXT)

    assert receipt == (
        f"AI Council: sent the agent the titles of 3 entries about {FILE}, not their text (off-screen)."
    ), receipt


def test_entries_sent_whole_beside_names_are_listed_and_the_names_counted(stand: _Stand) -> None:
    _serve(stand, [_entry(1, TITLE), _entry(2, "Large entry", body="z" * 20_000)])

    receipt = _said(stand.round("PreToolUse", *_open(stand, "Read"), only=CONTEXT_ONLY), CONTEXT)

    assert receipt == (
        f"AI Council: sent the agent 1 entry about {FILE} in full, and the title of 1 more"
        f" (off-screen):\n  {TITLE}"
    ), receipt


def test_more_than_five_titles_end_in_a_count_and_no_title_is_cut(stand: _Stand) -> None:
    titles = [f"{TITLE} — part {i}" for i in range(1, 8)]
    _serve(stand, [_entry(i, t) for i, t in enumerate(titles, 1)])

    receipt = _said(stand.round("PreToolUse", *_open(stand, "Read"), only=CONTEXT_ONLY), CONTEXT)

    lines = receipt.split("\n")
    assert lines[0] == f"AI Council: sent the agent 7 entries about {FILE} (off-screen):", receipt
    assert lines[1:] == [f"  {t}" for t in titles[:5]] + ["  and 2 more"], receipt
    assert "…" not in receipt and "..." not in receipt, receipt


def test_the_file_is_named_as_the_checkout_knows_it(stand: _Stand) -> None:
    """Inside one repository of a multi-repo project the server spells the path with the
    repository's name in front (ADR-046). The person never typed it: measured live 2026-10-28, the
    first version printed `keycloak/services/…` for a file they open as `services/…`."""
    config = json.loads((stand.hooks / "config.json").read_text(encoding="utf-8"))
    config["projects"] = {}
    (stand.hooks / "config.json").write_text(json.dumps(config), encoding="utf-8")
    cache = place("project-resolution", str(stand.proj), stand.name)
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(f"{PID} keyrepo", encoding="utf-8")
    _serve(stand, [_entry(1, TITLE)])

    receipt = _said(stand.round("PreToolUse", *_open(stand, "Read"), only=CONTEXT_ONLY), CONTEXT)

    assert "keyrepo" in stand.asked.read_text(encoding="utf-8"), (
        "control: the server was not asked for the repository-prefixed path"
    )
    assert receipt.startswith(f"AI Council: sent the agent 1 entry about {FILE} (off-screen):"), receipt


def test_a_title_spread_over_lines_is_named_on_one(stand: _Stand) -> None:
    _serve(stand, [_entry(1, "Realm keys:\n  how the key is picked")])

    receipt = _said(stand.round("PreToolUse", *_open(stand, "Read"), only=CONTEXT_ONLY), CONTEXT)

    assert receipt.endswith("\n  Realm keys: how the key is picked"), receipt


# ---------------------------------------------------------------------------
# Context too large for the inline channel: queued whole, handed over by the drain
# ---------------------------------------------------------------------------


def _record(stand: _Stand, tool_use_id: str, refusal: str) -> None:
    """The two rows the client writes for a refused call: the call, and its erroring result
    carrying the client's prefix and the text of the ONE refusal it kept."""
    with stand.transcript.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": tool_use_id, "name": "Read"}]}}) + "\n")
        fh.write(json.dumps({"type": "user", "message": {"content": [{
            "type": "tool_result", "tool_use_id": tool_use_id, "is_error": True,
            "content": f"PreToolUse:Read hook error: {refusal}"}]}}) + "\n")


def _reason(answers: dict[str, dict[str, object]], script: str) -> str:
    return str(answers.get(script, {}).get("permissionDecisionReason", ""))


def test_queued_entries_are_reported_when_handed_over_and_again_when_lost(stand: _Stand) -> None:
    _serve(stand, [_entry(1, TITLE, body="w" * 10_000)])
    tool, read = _open(stand, "Read")

    queued = stand.round("PreToolUse", tool, read, only=CONTEXT_ONLY)
    assert "queued WHOLE" in str(queued[CONTEXT].get("additionalContext")), (
        f"control: the context fit inline, so nothing here exercises the queue: {queued}"
    )
    assert _said(queued, CONTEXT) == "", (
        f"the person was told the entries were sent while they sat in the queue: {queued}"
    )

    drained = stand.round("PreToolUse", tool, read, tool_use_id="toolu_drain")
    said = _said(drained, DELIVERY)
    assert "1 deferred item(s)" in said, f"control: the drain did not hand the queue over: {drained}"
    assert f"sent the agent 1 entry about {FILE} (off-screen):\n  {TITLE}" in said, (
        f"the queued entries were handed over and the person was not told which: {said}"
    )

    # The client kept the GATE's refusal for that call: the drain's text never reached the model.
    _record(stand, "toolu_drain", _reason(drained, GATE))
    again = stand.round("PreToolUse", tool, read, tool_use_id="toolu_again")
    said = _said(again, DELIVERY)
    assert "did not reach the agent" in said, f"control: the loss was not detected: {again}"
    assert f"\n  {TITLE}" in said, f"the repeat did not say which entries it carried: {said}"

    _record(stand, "toolu_again", _reason(again, DELIVERY))
    after = stand.round("PreToolUse", tool, read, tool_use_id="toolu_after")
    assert TITLE not in _said(after, DELIVERY), (
        f"a hand-over the model received was reported to the person a second time: {after}"
    )
