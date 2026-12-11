"""KC-1.1 on the stand: the middle tier names an entry by its title and address, without its opening.

The Read hook shows a knowledge entry in one of three forms — whole, a quote of its opening, or a
name. The quote is the form the incident of 2026-09-28 came through: the opening of an entry whose
claim no longer held (`knowledge/note/8fabfe9f38504b8e8bfe490d8c0cdf61`), and the opening is what
the body corrects further down in 17 % of the entries over 8 000 characters
(`knowledge/note/b3908b32c0574546a38fa108d547b04a`). Quotes are also the least read form: opened in
0.6 % of deliveries against 9-10 % uptake of whole bodies (`knowledge/note/868c0a36262a412b8195e2df2d3c47c1`).

KC-1.1 replaces the quote with the entry's title and address and changes nothing else: the same
entries arrive whole and the same warnings ride with each entry. It ran on the currency stand as the
experiment `title-instead-of-quote` (ADR-178) and was decided B on 2026-10-01 by its preregistration
(`knowledge/decision/eea69b44a18047e8a8d597db8ddb4a20`, rule P3): no worse than the quote on the planted path
(7 stale against 9) and on twenty one-shot cases (40 of 40 current, as before). The quote is gone from the
render; what is left of it is its price, so the whole tier is what it was.

## What it does NOT do

- Touch the other surfaces that quote an opening. `brief_me_on` and `explore_entity` quote a few
  entries through the MCP server; this is the hook's formatter only, as the item names it.
- Spend the room a quote used on more whole bodies. The whole tier is decided exactly as before, so
  the one variable the stand compares is the quote itself; what the freed room should buy is a
  separate question with its own measurement.

WHAT TURNS THESE RED: print the opening again; drop the contradiction lines from the titled form; put
the address anywhere but on the entry's first line (the delivery instrument reads the form there); count
titled entries as quoted in the header, the ledger or the render report; spend a quote's room on bodies.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp_server.hook_delivery.file_context import ReportAddress

from tests.unit.test_hooks.file_context_route import Channel, rendered, window_of

REPO = Path(__file__).resolve().parents[3]
#: Where the delivery instrument lives: a tool of the checkout, not a file the hooks ship.
INTERNAL = REPO / "scripts" / "internal"
PID = "6b1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
#: What `context.sh` sets the channel to for a Read — the state every delivery is rendered in.
WIDE = "180000"


def _fqn(i: int) -> str:
    return f"{PID}::knowledge/note/{i:032d}"


def _short(i: int) -> str:
    return _fqn(i).split("::", 1)[1]


def _entry(i: int, body: int, *, contradictions: list[dict[str, str]] | None = None) -> dict[str, object]:
    """An entry as graph-service's shaper hands it over. The body is hard-wrapped like the base's own
    prose, so a quote of it ends on a line boundary, and it opens with a marker no other entry holds."""
    lines = [f"BODY{i:03d} opening line of entry {i}"]
    while sum(len(x) + 1 for x in lines) < body:
        lines.append(f"line {len(lines)} of entry {i} " + "w" * 60)
    return {
        "type": "note", "title": f"entry {i} title", "fqn": _fqn(i), "content": "\n".join(lines),
        "matched_by": ["services/x.py"], "content_hash": f"{i:064d}",
        "contradictions": contradictions or [],
    }


#: Two small entries that arrive whole, then enough 4 000-character ones that the knowledge budget
#: (12 000) prices some in the middle tier and names the rest — every tier present, so no assertion
#: below is vacuous.
#: Entry 3 is contradicted: the warning must ride with it whichever form it takes.
STALE = {
    "fqn": f"{PID}::knowledge/decision/{'f' * 32}", "title": "the corrected entry",
    "direction": "this_is_stale", "reason": "the code moved on", "stale_reason": "the code moved on",
    "source": "declared",
}
PAYLOAD: dict[str, object] = {
    "knowledge": [_entry(0, 300), _entry(1, 300)]
    + [_entry(i, 4_000, contradictions=[STALE] if i == 3 else None) for i in range(2, 30)],
    "conventions": [], "smells": [], "findings": [], "knowledge_candidates": 30,
    "delivery_id": "delivery-kc11",
}


def _render(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],  # noqa: ARG001
            tmp_path: Path) -> tuple[str, list[str], dict[str, str], Channel]:
    """The server's render (HK-1.2) as `context.sh` asks for it, for a reader whose window holds
    nothing — the text, the pending ledger's lines, the render report's tiers and the channel."""
    window = tmp_path / "window"
    window.mkdir(exist_ok=True)
    (window / "knowledge-shown").write_text("", encoding="utf-8")
    channel = Channel(int(WIDE))
    request = dataclasses.replace(
        channel.request, window=window_of(window),
        reader=ReportAddress(session_id="session-kc11", project_id=PID),
    )
    laid = rendered(PAYLOAD, request)
    tiers = laid.report["payload"] if laid.report else {}
    return (laid.text + "\n" if laid.text else ""), laid.knowledge.splitlines(), tiers, channel


def _knowledge() -> list[dict[str, Any]]:
    entries = PAYLOAD["knowledge"]
    assert isinstance(entries, list)
    return entries


def _middle(module: Channel) -> list[str]:
    """The entries the allocation puts in the middle tier — derived from the renderer's own `_by_tier`,
    never restated: these are the ones that used to arrive as a quote."""
    _, middle, _ = module._by_tier(_knowledge(), 0)
    return [str(k["fqn"]).split("::", 1)[1] for k, _ in middle]


def _addressed(out: str) -> list[str]:
    return re.findall(r'not shown here \(\d+ KB\); read it with get_knowledge\("([^"]+)"\)', out)


def _whole(out: str) -> list[str]:
    """Entries whose WHOLE body is on the page."""
    return [_short(i) for i, e in enumerate(PAYLOAD["knowledge"])  # type: ignore[arg-type]
            if all(f"    {line}" in out for line in str(e["content"]).splitlines())]


def _header(out: str) -> str:
    return next((ln for ln in out.splitlines() if ln.startswith("  Knowledge: ")), "")


def test_no_opening_reaches_the_reader(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    out, _, _, module = _render(monkeypatch, capsys, tmp_path)
    middle = _middle(module)
    assert len(middle) >= 5, "the payload must put entries in the middle tier, or nothing below is tested"
    assert "quoted from a" not in out and not [ln for ln in out.splitlines() if ln.startswith("    > ")], out
    for fqn in middle:
        i = int(fqn.rsplit("/", 1)[1])
        assert f"BODY{i:03d}" not in out, f"{fqn}'s opening still reaches the reader"
        assert fqn in _addressed(out), f"{fqn} lost its address"


def test_a_titled_entry_carries_its_address_on_its_first_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Where the delivery instrument reads the form (`delivery_audit.knowledge_items`): a titled entry
    whose marker sat on a later line would be counted as delivered WHOLE, and every uptake figure after
    KC-1.1 would credit bodies nobody received."""
    out, _, _, module = _render(monkeypatch, capsys, tmp_path)
    spec = importlib.util.spec_from_file_location("delivery_audit_kc11", INTERNAL / "delivery_audit.py")
    assert spec and spec.loader
    audit = importlib.util.module_from_spec(spec)
    sys.modules["delivery_audit_kc11"] = audit
    spec.loader.exec_module(audit)
    forms = {entry: form for form, entry, _, _ in audit.knowledge_items(out)}
    for fqn in _middle(module):
        assert forms.get(fqn.rsplit("/", 1)[1]) == "named", (fqn, forms.get(fqn.rsplit("/", 1)[1]))
    for fqn in _whole(out):
        assert forms.get(fqn.rsplit("/", 1)[1]) == "whole", fqn


def test_the_whole_tier_is_what_the_allocation_decided(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The room a quote used is not spent on more bodies: the bodies on the page are exactly the ones the
    allocation chose, with the middle tier still priced at a quote's cost."""
    out, _, _, module = _render(monkeypatch, capsys, tmp_path)
    whole, _, _ = module._by_tier(_knowledge(), 0)
    assert _whole(out) == [str(k["fqn"]).split("::", 1)[1] for k in whole], _whole(out)


def test_the_warning_rides_with_the_title(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """A title alone can carry a claim (the incident's did), so the contradiction a quote carried must
    not be lost with the quote."""
    out, _, _, module = _render(monkeypatch, capsys, tmp_path)
    assert _short(3) in _middle(module), "the contradicted entry must sit in the middle tier"
    lines = out.splitlines()
    at = next(i for i, ln in enumerate(lines) if f'get_knowledge("{_short(3)}")' in ln)
    assert lines[at].startswith("  [Knowledge/note] entry 3 title — on services/x.py  — not shown here ("), lines[at]
    assert lines[at + 1].startswith(f"    ⚠ SUPERSEDED ON THIS POINT by {STALE['fqn'].split('::')[1]}"), lines[at + 1]
    assert lines[at + 2] == "      why: the code moved on", lines[at + 2]


def test_the_account_line_names_two_forms_and_tells_the_truth(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    out, _, _, _ = _render(monkeypatch, capsys, tmp_path)
    header = _header(out)
    found = re.search(r"Knowledge: (\d+) entries apply here — (\d+) in full, (\d+) named below\.", header)
    assert found and "quoted" not in header, header
    total, in_full, named = (int(g) for g in found.groups())
    assert in_full == len(_whole(out)) and named == len(_addressed(out)), header
    unnamed = re.search(r"(\d+) could not be named for space", header)
    assert in_full + named + (int(unnamed.group(1)) if unnamed else 0) == total, header


def test_the_ledger_and_the_report_file_titles_as_names(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """A titled entry was shown in part: the ledger names it without a version key (the reader holds
    nothing of it), and the render report files it as named."""
    out, ledger, tiers, module = _render(monkeypatch, capsys, tmp_path)
    entries = {line.split(" ", 1)[0]: line for line in ledger}
    for fqn in _middle(module):
        full = f"{PID}::{fqn}"
        assert entries.get(full) == full, f"{fqn} is not in the ledger as shown in part: {entries.get(full)!r}"
    for fqn in _whole(out):
        full = f"{PID}::{fqn}"
        assert entries.get(full, "").startswith(f"{full} "), f"{fqn} lost its version key"
    assert tiers["quoted"] == "", tiers
    named = tiers["named"].split(",")
    assert all(f"{PID}::{fqn}" in named for fqn in _middle(module)), tiers
