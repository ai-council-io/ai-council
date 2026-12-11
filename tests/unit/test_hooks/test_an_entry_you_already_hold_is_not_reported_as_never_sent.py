"""`withheld_knowledge` is computed by graph-service, crosses every hop, and is rendered by nobody.

Measured live 2026-09-08 against the running stack, three calls under ONE fresh session id,
`services/graph-service/src/graph_service/domain/knowledge.py`:

    curl ".../context-for-path?path=<that file>&branch=stable&session_id=$SID&tree=probe"

    call 1: withheld= 0   delivered= 10   candidates= [148]
    call 2: withheld= 10  delivered= 0    candidates= []
    call 3: withheld= 10  delivered= 0    candidates= []

The per-session redelivery filter (`graph_service.domain.redelivery`) drops what this session
already holds. It is doing its job. What it produces is a THIRD population that the hook's
knowledge line does not have a word for, and the two symptoms are the two ends of the same
omission:

* **It reports the wrong cause.** On the live delivery that opened this file the line read
  `148 entries apply here — 1 in full, 1 quoted, 0 named below. 146 more matched and were not
  sent to this hook — list_knowledge(name_match=...) or brief_me_on(...) reaches them.` Most of
  those 146 had been sent — to this very session, minutes earlier. A reader who follows that
  advice re-fetches what is already in their context, which is the cost the filter exists to
  avoid, paid twice.
* **It says nothing at all.** Call 2 above returns an empty `knowledge` list, so the renderer's
  `if knowledge:` never fires and the whole block is absent. "No knowledge is anchored to this
  file" and "every entry anchored here is already in your context" render identically — as
  silence — and they are opposite facts.

The count that would tell the reader how much was NEVER sent has the same shape of defect one
level down: `candidates` describes the delivery and rides on each entry, so it vanishes exactly
when the entry list empties. `get_context_for_path` therefore carries it on the envelope as
`knowledge_candidates`, and this file pins the renderer against both keys.

WHAT TURNS THESE RED (run before trusting them): delete the `withheld` term from the knowledge
line in the render (`mcp_server.hook_delivery.file_context`) — every test here except the two controls fails, and the
controls keep passing, which is what makes them controls.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest
from mcp_server.hook_delivery.file_context import FileContextRequest, ReportAddress

from tests.unit.test_hooks.file_context_route import rendered

HOOKS = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions"

#: What `context.sh` sets the channel to — the state under test.
WIDE = "180000"


class _Renderer:
    """The server's render (HK-1.2) on the channel ``budget`` names; a ``report`` path, once set,
    receives the render report as the hook files it."""

    def __init__(self, budget: int) -> None:
        self.request = FileContextRequest(budget=budget, total=budget)
        self.report: Path | None = None


def _load(monkeypatch: pytest.MonkeyPatch, budget: str = WIDE) -> _Renderer:  # noqa: ARG001
    return _Renderer(int(budget))


def _entries(n: int, *, candidates: int) -> list[dict]:
    return [
        {
            "type": "decision",
            "title": f"entry number {i}",
            "content": f"first line of entry {i}\nsecond line",
            "fqn": f"p::knowledge/decision/n{i}",
            "matched_by": [f"anchor{i}.py"],
            "candidates": candidates,
        }
        for i in range(n)
    ]


def _render(module: _Renderer, capsys: pytest.CaptureFixture[str],  # noqa: ARG001
            tmp_path: Path, payload: dict) -> str:  # noqa: ARG001
    request = module.request
    if module.report is not None:
        request = dataclasses.replace(request, reader=ReportAddress(session_id="sess-1", project_id="proj-1"))
    laid = rendered(payload, request)
    if module.report is not None and laid.report is not None:
        module.report.write_text(json.dumps(laid.report))
    return laid.text + "\n" if laid.text else ""


def _knowledge_line(out: str) -> str:
    return next((ln for ln in out.splitlines() if ln.startswith("  Knowledge: ")), "")


# --------------------------------------------------------------------------------------
# The defect
# --------------------------------------------------------------------------------------

def test_what_this_session_already_holds_is_not_reported_as_never_sent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """148 matched, 2 delivered, 8 withheld as already held — 138 were never sent.

    The number the reader acts on is the last one. Reporting 146 there sends them after 8
    entries they are already holding, and the advice attached to it ("list_knowledge reaches
    them") is the part that costs: it is an instruction to spend context re-fetching context.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": _entries(2, candidates=148),
        "withheld_knowledge": 8,
        "knowledge_candidates": 148,
    })

    line = _knowledge_line(out)
    assert line, "no knowledge line was rendered at all"
    assert "146 more matched" not in line, (
        "the 8 entries this session already holds are counted as never sent"
    )
    assert "138 more matched and were not sent to this hook" in line, (
        f"the never-sent remainder is not stated: {line}"
    )
    assert "8 of them were delivered to this session earlier" in line, (
        f"nothing says the 8 were withheld because this session already holds them: {line}"
    )


def test_a_response_that_withheld_everything_still_speaks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Call 2 of the live probe: `knowledge` empty, ten entries withheld.

    Today the renderer prints nothing, so this is indistinguishable from a file no entry is
    anchored to. The envelope count is what keeps the never-sent remainder speakable once the
    entries that used to carry it are gone.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": [],
        "withheld_knowledge": 10,
        "knowledge_candidates": 148,
    })

    line = _knowledge_line(out)
    assert line, (
        "every entry was withheld and the hook said nothing — silence here reads as "
        "'nothing is anchored to this file'"
    )
    assert "148" in line, f"the reader is not told how many entries applied: {line}"
    assert "10 of them were delivered to this session earlier" in line, (
        f"nothing says the ten were withheld because this session already holds them: {line}"
    )
    assert "138 more matched and were not sent to this hook" in line, (
        f"the never-sent remainder is not stated: {line}"
    )


def test_the_split_accounts_for_every_entry_that_matched(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Tiers + already-held + never-sent == the count, read off the rendered line.

    Derived from the line rather than restated, so a future wording change cannot quietly
    drop a term — the same reason the sibling file reads its arithmetic back out of the text.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": _entries(3, candidates=40),
        "withheld_knowledge": 7,
        "knowledge_candidates": 40,
    })

    line = _knowledge_line(out)
    counts = [int(n) for n in re.findall(r"\d+", line)]
    total, tiers, held, unsent = counts[0], counts[1:3], counts[3], counts[4]  # two forms since KC-1.1
    assert sum(tiers) + held + unsent == total, (
        f"the split does not account for every entry: {line}"
    )


# --------------------------------------------------------------------------------------
# The controls — the direction the fix must NOT move
# --------------------------------------------------------------------------------------

def test_a_delivery_that_withheld_nothing_reads_exactly_as_before(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Zero withheld prints no withheld clause.

    A line that always carries the term would put `0 already delivered` in front of every
    reader on every file, which is the same cost as the omission with none of the benefit —
    and it would move the positions the sibling file's arithmetic reads.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": _entries(2, candidates=9),
        "withheld_knowledge": 0,
        "knowledge_candidates": 9,
    })

    line = _knowledge_line(out)
    assert "delivered to this session earlier" not in line, (
        f"a withheld clause with nothing withheld: {line}"
    )
    assert "7 more matched and were not sent to this hook" in line, line


def test_an_empty_delivery_with_nothing_withheld_stays_silent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """No knowledge, none withheld — the hook says nothing, as it always has.

    The control on the over-correction: this change must not make the channel start
    announcing the absence of knowledge on every file in the repository.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": [], "withheld_knowledge": 0, "knowledge_candidates": 0,
    })

    assert not _knowledge_line(out), f"the hook announced an empty delivery: {out!r}"


def test_a_response_that_predates_the_envelope_count_still_renders(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """An older graph-service sends no `knowledge_candidates`; the line falls back to the rows.

    The hook is installed per developer and the server is deployed on its own schedule, so the
    two versions are routinely apart. The fallback claims only what it can see — the count the
    entries carry — and never invents the difference.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": _entries(2, candidates=148), "withheld_knowledge": 8,
    })

    line = _knowledge_line(out)
    assert "148" in line, f"the per-entry count was dropped with the envelope one: {line}"
    assert "138 more matched and were not sent to this hook" in line, line


# --------------------------------------------------------------------------------------
# The second half, added 2026-09-09: a count is not a road back
# --------------------------------------------------------------------------------------
#
# Saying "ten were delivered earlier" is true and unusable the moment those ten are no longer
# in the reader's window — a compaction, a long turn or a restart empties it inside the
# twenty-minute redelivery window, and nothing about that window keeps them there. So
# graph-service now names them: `withheld` carries one address row per withheld entry
# (`fqn`, `title`, `type`, no body), and these tests pin what the renderer does with it.
#
# The convention `a-convention-arrives-whole-or-is-not-made-to-look-like-one` rule 4 prefers a
# countable omission to an unusable name, BECAUSE a convention's name is not an address. A
# knowledge fqn IS the argument `get_knowledge` takes, so rule 4 inverts here: the name is the
# road back, not decoration.


#: A real project prefix, because the address the reader is handed is the SHORT form and a
#: fixture without a UUID never exercises the shortening that produces it.
_PID = "3f2a91c4-5b7e-4d18-9a02-6c1e8f4b3d7a"


def _withheld(n: int) -> list[dict]:
    """Address rows in the shape `without_recently_delivered` produces — no body, by design."""
    return [
        {"fqn": f"{_PID}::knowledge/note/held{i}", "title": f"held entry {i}",
         "type": "note"}
        for i in range(n)
    ]


def test_a_withheld_entry_is_named_by_an_address_the_reader_can_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Each withheld row gets a line carrying the fqn `get_knowledge` takes.

    Mutation that turns this red: render the `withheld` count and drop the rows.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": _entries(1, candidates=9),
        "withheld_knowledge": 2,
        "withheld": _withheld(2),
        "knowledge_candidates": 9,
    })

    for i in range(2):
        assert f'get_knowledge("knowledge/note/held{i}")' in out, (
            f"held entry {i} was counted and never addressed:\n{out}"
        )
        assert f"held entry {i}" in out, f"the held line carries no title:\n{out}"


def test_the_held_clause_points_at_the_lines_when_they_are_there(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The header must not say "not repeated here" over lines that repeat the addresses.

    The digits and the phrase that carries them are unchanged — the sibling arithmetic test
    reads the fifth number off this line — and only the sentence's tail moves.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": _entries(1, candidates=9),
        "withheld_knowledge": 2,
        "withheld": _withheld(2),
        "knowledge_candidates": 9,
    })

    line = _knowledge_line(out)
    assert "2 of them were delivered to this session earlier" in line, line
    assert "addressed below" in line, (
        f"the header still says the two are not repeated, over two lines naming them: {line}"
    )
    assert "are not repeated here" not in line, line


def test_a_held_line_carries_the_address_and_never_the_body(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The cost control, and the reason the row has no `content` field to begin with.

    Withholding exists to stop re-spending the channel on bodies the session already holds.
    A held line carrying a body would re-deliver exactly what was withheld, under a sentence
    saying it had not been — the defect wearing the fix's clothes. It must also not wear the
    markings of a delivered entry: no `>` quote prefix, no four-space body indent.
    """
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": [],
        "withheld_knowledge": 1,
        "withheld": [{
            "fqn": "p::knowledge/note/held0", "title": "held entry 0", "type": "note",
            # A row a future server might carry anyway. The renderer must not print it.
            "content": "A BODY THAT MUST NOT BE RE-DELIVERED",
        }],
        "knowledge_candidates": 4,
    })

    assert "A BODY THAT MUST NOT BE RE-DELIVERED" not in out, (
        f"the withheld body was re-delivered under a sentence saying it was not:\n{out}"
    )
    held_line = next(ln for ln in out.splitlines() if "held0" in ln)
    assert "delivered to this session earlier" in held_line, (
        f"the held line does not say, where it is read, why it carries no body: {held_line}"
    )
    assert not held_line.startswith("    > "), (
        f"a held line wearing the quote tier's markings: {held_line}"
    )


def test_a_server_that_sends_only_the_count_reads_exactly_as_before(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The skew control. The hook is installed per developer, graph-service is a container on
    its own deploy schedule, so a hook that knows about rows routinely meets a server that
    sends none. It must claim only what it can see."""
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": _entries(1, candidates=9),
        "withheld_knowledge": 2,
        "knowledge_candidates": 9,
    })

    line = _knowledge_line(out)
    assert "2 of them were delivered to this session earlier" in line, line
    assert "and are not repeated here" in line, (
        f"the header promised addresses this server never sent: {line}"
    )
    assert "get_knowledge" not in out.replace(_knowledge_line(out), ""), (
        "an address was invented for an entry the server did not name"
    )


def test_the_count_never_shrinks_below_the_rows_it_was_sent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Two keys carry one fact and the producer gates their agreement; the renderer still
    reads the larger, because understating here would leave a named entry uncounted and the
    line's own arithmetic open."""
    context = _load(monkeypatch)

    out = _render(context, capsys, tmp_path, {
        "knowledge": [], "withheld_knowledge": 0, "withheld": _withheld(3),
        "knowledge_candidates": 5,
    })

    line = _knowledge_line(out)
    assert "3 of them were delivered to this session earlier" in line, line
    assert "2 more matched and were not sent to this hook" in line, (
        f"the never-sent remainder was computed against a count of zero: {line}"
    )


def test_an_omission_outranks_a_held_address_for_the_last_of_the_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Both populations name entries, and only one of them is unreachable any other way.

    An omitted entry never reached this session in any form; a held one was delivered minutes
    ago and may well still be in the window. So when the channel cannot afford every name, the
    held addresses yield first and the omissions keep theirs.

    The omitted entries carry no body, so no tier can raise one above its name and the contest
    is between names alone. Bodies would only spoil the control: names are priced inside the
    knowledge section (ADR-157), and bodies fill that section on any channel wide enough to
    carry them, so no roomy channel would leave a held address its line.

    The control runs the other way, where every name fits: without it this passes over a
    renderer that never prints a held line at all, which is the state that shipped. Measured on
    this input — roomy 30 omissions + 6 held, narrow 19 omissions + 0 held.
    """
    payload = {
        "knowledge": [
            {"type": "decision", "title": f"entry number {i}", "content": "",
             "fqn": f"{_PID}::knowledge/decision/n{i}", "matched_by": [f"anchor{i}.py"],
             "candidates": 60}
            for i in range(30)
        ],
        "withheld_knowledge": 6,
        "withheld": _withheld(6),
        "knowledge_candidates": 60,
    }

    def counts(out: str) -> tuple[int, int]:
        lines = out.splitlines()
        return (
            sum(1 for ln in lines if "not shown here (" in ln),
            sum(1 for ln in lines if "re-read it with" in ln),
        )

    out_roomy = _render(_load(monkeypatch), capsys, tmp_path, payload)
    assert counts(out_roomy) == (30, 6), (
        f"control: a channel with room for every name named {counts(out_roomy)} of (30, 6) — "
        f"this input discriminates nothing:\n{out_roomy}"
    )

    out_narrow = _render(_load(monkeypatch, budget="3000"), capsys, tmp_path, payload)
    narrow_omitted, narrow_held = counts(out_narrow)

    assert narrow_held == 0, (
        f"{narrow_held} held addresses survived a channel that dropped "
        f"{30 - narrow_omitted} omissions to fit"
    )
    assert narrow_omitted, (
        f"the omissions yielded before the held addresses:\n{out_narrow}"
    )
    assert "are not repeated here" in _knowledge_line(out_narrow), (
        "the header promises addresses below that the channel could not afford"
    )


def test_the_render_report_counts_only_omitted_entries_as_unnamed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The report partitions what REACHED this hook. A withheld entry did not.

    `_render_report` slices the omitted list by the unnamed count, so folding held rows into
    that number moves the named/not_shown boundary and files delivered entries as never shown.
    """
    context = _load(monkeypatch)
    report = tmp_path / "report.json"
    context.report = report

    _render(context, capsys, tmp_path, {
        "knowledge": _entries(4, candidates=40),
        "withheld_knowledge": 3,
        "withheld": _withheld(3),
        "knowledge_candidates": 40,
        "delivery_id": "d-1",
    })

    payload = json.loads(report.read_text())["payload"]
    assert payload["not_shown"] == "", (
        f"held rows were charged to the omitted tier's unnamed count: {payload}"
    )
    for key in ("whole", "quoted", "named", "not_shown"):
        assert "held" not in payload[key], (
            f"a withheld entry was reported as rendered in tier {key}: {payload}"
        )
