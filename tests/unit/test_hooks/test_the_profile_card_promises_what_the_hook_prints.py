"""Profile's "Knowledge already sent" card may promise only what the hook actually prints.

## What it does NOT do

It does not read the card's PROSE and judge it. A gate that matched the sentence against a list
of forbidden words would be a hand-maintained registry, and the sentence it was written for was
true when somebody typed it — the drift is what has to be caught, not the wording. So the card
declares its claim as one value (`HELD_BACK` in `ui/src/features/profile/lib/context-delivery.ts`)
and SELECTS its sentence from it, and this gate compares that value against the hook's measured
behaviour.

The hole that leaves, stated here because this is where a reader meets the gate: somebody can
rewrite the sentence under the `nothing` key to promise an address again, and nothing here will
say so. What is held is the pair (claim, behaviour); what is not held is (sentence, claim), and
that half is `context-delivery.test.ts`, which asserts the rendered `what` carries the sentence
the flag selects.

## What it does

Two arms of the REAL file render (mcp-server's, HK-1.2), over the same payload, differing only in the reader's
`knowledge-shown` ledger:

* **held** — the withheld entry is in the ledger. That is the ordinary case since KC-0.1: the
  server withholds only what the reader's own hook said it holds WHOLE, and the hook writes every
  such entry into that ledger. No address is printed.
* **disagree** — the same entry is not in the ledger, which happens only when the two ledgers have
  come apart. The address IS printed.

The second arm is the control, and the gate is worthless without it: with no address printed in
either arm, "the normal case prints none" would be a statement about a probe that cannot see one.

## Why it exists

2026-10-15, while filming scene 8 of the 0.1 film. Profile said «The agent gets its address
instead and can reopen it»; the hook, on a neighbouring file, printed «2 of them were delivered to
this session earlier and are not repeated here» and no address at all. Both halves had been true
once: the address was printed on every touch until ADR-157 (2026-09-23) gave the reader a ledger,
and KC-0.1 (2026-09-30) then made the withheld set a SUBSET of that ledger — after which the
address branch became unreachable except on disagreement. The card was never revisited. Owner's
decision the same day: the behaviour is right and measured, the text was wrong (option A).

WHAT TURNS THIS RED: make the formatter address a withheld entry the reader was already shown;
flip `HELD_BACK` without the behaviour moving; delete the flag.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.test_hooks.file_context_route import HookRender

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
CARD = REPO / "ui" / "src" / "features" / "profile" / "lib" / "context-delivery.ts"

PID = "5d0c7a4e-2b9f-4c61-8e3a-91f0b6d2c4a7"
HELD_FQN = f"{PID}::knowledge/note/h{0:031d}"

#: The two answers the card may give, and the one the hook's behaviour is read as.
NOTHING = "nothing"
ADDRESS = "address"


def _load(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, shown: tuple[str, ...]) -> HookRender:  # noqa: ARG001
    """The server's render (HK-1.2) as `context.sh` asks for it, for a reader whose window holds ``shown``."""
    agent = tmp_path / f"agent-{len(shown)}"
    agent.mkdir(exist_ok=True)
    (agent / "knowledge-shown").write_text("".join(f"{f}\n" for f in shown), encoding="utf-8")
    return HookRender(agent, tmp_path / f"pending-{len(shown)}")


def _render(module: HookRender, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> str:  # noqa: ARG001
    """One withheld entry and one delivered one, as graph-service hands them over."""
    payload = {
        "knowledge": [
            {
                "type": "note", "title": "delivered entry", "fqn": f"{PID}::knowledge/note/{1:032d}",
                "content": "A" * 300, "matched_by": ["services/x.py"], "candidates": 2,
                "content_hash": f"{1:064d}",
            },
        ],
        "withheld": [{"fqn": HELD_FQN, "title": "an entry this reader holds", "type": "note"}],
        "withheld_knowledge": 1,
        "knowledge_candidates": 2,
    }
    text = module.text(payload)
    return text + "\n" if text else ""


def _addresses(out: str) -> list[str]:
    return re.findall(r'get_knowledge\("(knowledge/note/h[0-9]+)"\)', out)


def _declared_outcome() -> str:
    """What the Profile card says a reader is handed for an entry that was held back."""
    source = CARD.read_text(encoding="utf-8")
    match = re.search(r"export const HELD_BACK\s*:\s*\w+\s*=\s*'([a-z]+)'", source)
    assert match, (
        "ui/src/features/profile/lib/context-delivery.ts no longer declares `HELD_BACK`, so the "
        "card's claim about a held-back entry is prose again and nothing compares it with the "
        "hook — re-read this file's docstring before deleting the flag"
    )
    return match.group(1)


def test_the_card_claims_what_the_hook_does_for_an_entry_the_reader_holds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    held = _render(_load(monkeypatch, tmp_path, shown=(HELD_FQN,)), capsys, tmp_path)
    printed = _addresses(held)

    observed = ADDRESS if printed else NOTHING
    assert _declared_outcome() == observed, (
        f"Profile's card says a held-back entry gets {_declared_outcome()!r}, and the hook gives "
        f"it {observed!r}. Addresses printed in the ordinary case: {printed!r}. Change whichever "
        f"of the two is wrong — they are a pair, and the card is read by people who cannot see "
        f"the hook's output."
    )


def test_control_the_probe_can_see_an_address_when_the_ledgers_disagree(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Without this, the test above measures a probe that cannot see an address at all.

    The ledgers coming apart is the one case the address branch still serves (ADR-157): the
    server withheld an entry this reader's `knowledge-shown` does not name, so the honest answer
    is the address.
    """
    disagree = _render(_load(monkeypatch, tmp_path, shown=()), capsys, tmp_path)

    assert _addresses(disagree) == [HELD_FQN.split("::", 1)[1]], (
        "the formatter printed no address even for a withheld entry the reader was never shown, "
        f"so the sibling test proves nothing:\n{disagree}"
    )
