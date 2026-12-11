"""Knowledge too big for the inline channel is queued whole, never shortened to names.

`context.sh` prints into `additionalContext`, which evicts near 10 000 characters, so the
renderer capped knowledge bodies at 8 000 and printed the entries' NAMES instead. A name is not
an entry. This project has already measured what that costs on the rules side: four sessions
cited rules from their titles, and the citations were wrong — one rule turned out to govern
where documentation is placed, not what it had been used to justify.

There is a 200 000-character channel one hook over: `deliver-to-agent` drains
`pending-delivery/` through a PreToolUse deny, before the work. So the answer is not a smaller
budget, it is the right pipe — render wide, print inline when it fits, queue it WHOLE when it
does not, and say plainly that what is on screen is a pointer and not the material.

**Half of that was corrected on 2026-09-08, and the half that changed is knowledge.** "Render
wide" stands for CONVENTIONS: a rule has no pull path, so a named one is simply lost, and this
file's controls still pin that a convention body arrives whole at any channel size. It was wrong
for knowledge, which `get_knowledge` can fetch — and the project had already written the
distinction down one service over, where `KNOWLEDGE_RESPONSE_BUDGET_CHARS = 12_000` is
deliberately half the conventions budget for exactly that reason. Letting knowledge inherit the
raise cost, measured across the 131 files carrying more than twelve entries:

    average delivered per file touch    71 994 characters
    average candidates per file             22, of which 10 were ever named
    changelog                          146 impressions, 24 019 characters each — 5x the mean

So the sentence "at the channel's real size nothing is named instead of shown", which this file
used to assert, is no longer the contract: knowledge is bounded by its OWN budget, and what does
not fit is quoted verbatim or named — never dropped, and never clipped into looking whole. The
tier split itself is pinned in `test_a_wide_channel_does_not_entitle_knowledge_to_all_of_it.py`.

Placement is the context hook's own, driven end to end on the program (`context_program`).
"""
from __future__ import annotations

import re
from pathlib import Path

from mcp_server.hook_delivery.file_context import FileContextRequest, render_file_context

from tests.hook_table import registrations
from tests.unit.test_hooks.context_program import render, run_context_hook

HOOKS_ROOT = Path(__file__).resolve().parents[3] / "scripts" / "hooks"

HOOKS = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions"

BODY = "A KNOWLEDGE BODY THAT MUST ARRIVE WHOLE. " * 120  # ~5 KB per entry


#: A convention body far past every budget in the formatter. Conventions are rendered
#: unconditionally — `never-truncate-convention-text-when-delivering-it` — and this is what
#: proves the 2026-09-08 change did not reach them.
RULE = "A CONVENTION BODY THAT MUST NEVER BE CUT. " * 700  # ~29 KB


def _payload(entries: int, conventions: int = 0) -> dict:
    return {
        "conventions": [
            {"severity": "must", "name": f"rule-{i}", "description": RULE,
             "fqn": f"convention/rule-{i}"}
            for i in range(conventions)
        ],
        "knowledge": [
            {"type": "note", "title": f"entry-{i}", "content": BODY,
             "fqn": f"knowledge/note/{i}", "target": "x.py"}
            for i in range(entries)
        ],
    }


def _render(entries: int, budget: str | None, conventions: int = 0) -> str:
    """The server's render (HK-1.2) for the narrow channel, or for the one ``budget`` names — the
    hook names the wide one, and a channel the hook names is the whole render's ceiling too."""
    request = FileContextRequest() if budget is None else FileContextRequest(budget=int(budget), total=int(budget))
    return render_file_context(_payload(entries, conventions), request).text


def test_the_narrow_budget_still_drops_bodies() -> None:
    """The control. Without it, a wide render proves nothing — the input has to be one the
    narrow version answers differently on."""
    out = _render(6, budget=None)

    assert out.count(BODY.strip()) < 6, "the default budget carried 30 KB — the control is dead"


def test_the_wide_budget_buys_knowledge_more_room_but_not_the_whole_channel() -> None:
    """What replaced "at the channel's real size nothing is named instead of shown".

    Two claims, and they pull in opposite directions on purpose — dropping either one gives a
    version that passes half this test and is wrong:

    * the wide channel still buys knowledge something (otherwise the fix is just "cap
      everything at the narrow budget", and the queue that exists to carry a big delivery
      would be carrying nothing);
    * and it does not buy it everything (otherwise every 5 KB body arrives in full, which on a
      live hot file is the 71 994-character delivery this change exists to stop).

    What the extra room buys has changed twice, and the input with it. Until 2026-09-09 it was
    whole bodies; then quotes of the opening, measured on thirty entries as "narrow 14 quoted /
    16 named, wide 21 quoted / 9 named". Since KC-1.1 (2026-10-01) the middle tier prints titles
    and addresses while still being priced as quotes, so on thirty such entries both channels
    print the same thirty names and the wide one buys NOTHING — the room the quotes used is left
    unspent. That is the measured variant shipped; spending the room on whole bodies changes what
    an agent receives, and it is weighed with the volume and uptake KC-1.1 measures after its
    rollout (`knowledge/note/cf88a837caeb4689ad3bd90f1f27597f`), not here. So the input is three
    entries, where the extra room still decides a body: narrow carries one whole, wide two.
    """
    narrow = _render(3, budget=None)
    wide = _render(3, budget="180000")

    assert wide.count(BODY.strip()) > narrow.count(BODY.strip()), (
        "the wide channel bought knowledge nothing — the queue is pointless"
    )
    assert wide.count(BODY.strip()) < 3, (
        "knowledge inherited the whole 180 000-character channel again"
    )
    assert "not shown here (" in wide, (
        "control: at this size the wide budget must still be binding on something"
    )


def test_every_entry_that_is_not_delivered_whole_is_still_named() -> None:
    """The half of the old claim that did NOT change: nothing is silently absent.

    Bounding knowledge is only defensible because the reader is told what was left out and can
    fetch it. A budget that quietly drops the rest is the defect wearing the fix's clothes.
    """
    out = _render(6, budget="180000")

    for i in range(6):
        assert f"entry-{i}" in out, f"entry-{i} vanished — neither delivered nor named"
    assert 'get_knowledge("knowledge/note/5")' in out, "the named entry carries no address"


def test_a_convention_is_still_delivered_whole_at_any_channel_size() -> None:
    """The control that says the change is knowledge-only.

    A 29 KB rule body is past the knowledge budget, past the total budget and past the narrow
    channel. It must arrive whole on both renders anyway: a convention has no pull path, so a
    named one is gone, and that is the trade `never-truncate-convention-text-when-delivering-it`
    refuses. If a future budget ever reaches conventions, this line goes red before the rule
    does.
    """
    for budget in (None, "180000"):
        out = _render(1, budget=budget, conventions=1)
        assert RULE.strip() in out, f"a convention body was cut at budget={budget}"


# ---------------------------------------------------------------------------
# Where the rendered text is placed
# ---------------------------------------------------------------------------


def _route(msg: str, tmp: Path) -> tuple[str, list[Path]]:
    """Where the context hook — on the program since HK-3.2 — puts a render of ``msg``: what it
    hands the model beside the call, and what it parks in the reader's queue."""
    run = run_context_hook(tmp, render(msg))
    return run.said, sorted((run.session_dir / "pending-delivery").glob("context-*"))


def test_a_small_context_still_prints_inline(tmp_path: Path) -> None:
    """The common case must not change: a short answer costs no extra turn."""
    out, queued = _route("short context", tmp_path)

    assert out == "short context"
    assert queued == []


def test_a_large_context_is_queued_whole(tmp_path: Path) -> None:
    big = "X" * 20_000
    out, queued = _route(big, tmp_path)

    assert len(queued) == 1, "the context was not queued"
    assert big in queued[0].read_text(), "the queued copy is not the whole thing"
    assert big not in out, "the whole context went to the narrow channel anyway"


def test_the_pointer_carries_nothing_to_act_on(tmp_path: Path) -> None:
    """A stand-in must not wear the material's markings. Naming the entries here would spend
    the channel on labels a reader must not act on — the exact failure the rules side paid for
    before this pattern was adopted."""
    out, _ = _route("[MUST] a rule body\n" + "X" * 20_000, tmp_path)

    assert "[MUST]" not in out, "the pointer quoted the material it stands for"
    assert "queued" in out.lower()


def _drain_tools() -> set[str]:
    """The tools the delivery hook fires on — the table of registrations the installer writes."""
    [matcher] = [reg.matcher for reg in registrations(HOOKS_ROOT)
                 if reg.event == "PreToolUse" and reg.name == "council-hooks deliver-to-agent"]
    return set(matcher.split("|"))


def test_the_pointer_names_exactly_the_calls_that_carry_the_material(tmp_path: Path) -> None:
    """The queue goes out only as the refusal of a call the delivery hook fires on. Until
    2026-10-12 the pointer said "arrives on your next tool call", and an agent that then only
    grepped or asked the knowledge base ended its turn with the material still parked — 10 of 30
    attempts on the currency stand (2026-10-01). The list is read from the table of registrations, so a matcher that
    changes without the sentence, or the other way round, goes red here."""
    out, _ = _route("X" * 20_000, tmp_path)

    named = re.search(r"arrives with your next (.+?) call, and with no other tool", out)
    assert named, f"the pointer does not say which calls carry the material: {out!r}"
    assert set(re.split(r", | or ", named.group(1))) == _drain_tools(), named.group(1)
