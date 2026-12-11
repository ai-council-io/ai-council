"""KC-2.19: the Read hook delivers a reviewed entry WHOLE, with what review marked beside it.

Review never rewrites an entry and never hides it (R-KR-48): an outdated, replaced or disputed entry
reaches the reader as its author wrote it, and the marks — outdated since a commit, the code diverging
from a decision, replaced by another entry, disputed — stand above its body, where a decision is read
before it is acted on. An entry review found to hold carries no mark.

The marks here are built by graph-service's own producers — `claims.stored_claim`, `claims.label_for`
over a reader's fingerprints, `claim_delivery.claim_payload` — so the payload the renderer is given is
the one `GetContextForPath` sends (`tests/integration/test_a_reader_is_told_each_entry_s_position_neo4j.py`
reads it off a real graph), not a shape typed for this file.

WHAT TURNS THESE RED: a marked entry's body held back or cut; a mark missing, or a label painted fine
that is not; a replaced entry shown without what replaced it; a dispute without its wording; an entry
review never reached called «not yet verified»; code whose every entry was replaced not said to
implement the replaced approach (R-KR-32); a held entry's address silent about a later mark; a mark
printed so it reads as a rule.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from graph_service.domain.claim_delivery import claim_payload
from graph_service.domain.claims import ReaderClaim, Relation, label_for, stored_claim
from mcp_server.hook_delivery.file_context import FileContextRequest, ReportAddress

from tests.unit.test_hooks.file_context_route import rendered, window_of

REPO = Path(__file__).resolve().parents[3]
#: Where the delivery instrument lives: a tool of the checkout, not a file the hooks ship.
INTERNAL = REPO / "scripts" / "internal"
PID = "7c1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
LINE = f"{PID}::branch/r/main"
METHOD = "python_function/ai-council.services.api.routes.Router.get"
WRITTEN = "2026-09-29T00:00:00+00:00"
WIDE = "180000"

pytestmark = pytest.mark.requirement("R-KR-13", "R-KR-14", "R-KR-15", "R-KR-25", "R-KR-28", "R-KR-29",
                                     "R-KR-30", "R-KR-31", "R-KR-32", "R-KR-48")


def _fqn(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


def _short(name: str) -> str:
    return f"knowledge/note/{name}"


def _stored(name: str, **props: str) -> Any:  # noqa: ANN401
    return stored_claim({
        "fqn": f"{PID}::claim/{name}", "entry_fqn": _fqn(name), "kind": "code_description",
        "entry_hash": "h-" + name, "verified_commit": "c-main1234",
        "verified_fingerprints": json.dumps({METHOD: "fp-main"}),
        "written_at": WRITTEN, "updated_at": "2026-10-01T10:00:00+00:00", **props,
    }, LINE)


def _claim(name: str, *, code: str = "fp-main", standing: str = "current", body_hash: str | None = None,
           replaced_by: tuple[str, ...] = (), replaces: tuple[str, ...] = (), words: str = "",
           disputes: tuple[tuple[str, str], ...] = (), **props: str) -> dict[str, Any]:
    """What review found about entry ``name`` as `claim_delivery.claim_payload` sends it, for a reader
    whose code for the method has fingerprint ``code`` and who reads the entry's text ``body_hash``;
    ``words`` are a supersession's — what the reviewer said is superseded (KR-41)."""
    reader = ReaderClaim(
        _fqn(name), standing, _stored(name, **props), 0,  # type: ignore[arg-type]
        superseded_by=tuple(Relation(_stored(o), "c-main1234", words) for o in replaced_by),
        replaces=tuple(Relation(_stored(o), "c-main1234", words) for o in replaces),
        disputes=tuple(Relation(_stored(o), "", wording) for o, wording in disputes),
    )
    titles = {_fqn(o): {"title": f"{o} title", "type": "note"}
              for o in (*replaced_by, *replaces, *(d[0] for d in disputes))}
    label = label_for(reader, {METHOD: code}, entry_hash_now=body_hash or "h-" + name)
    return claim_payload(reader, label, titles)


def _entry(name: str, *, body: int = 600, claim: dict[str, Any] | None = None) -> dict[str, Any]:
    lines = [f"BODY-{name} opening"]
    while sum(len(x) + 1 for x in lines) < body:
        lines.append(f"line {len(lines)} of {name} " + "w" * 60)
    entry: dict[str, Any] = {
        "type": "note", "title": f"{name} title", "fqn": _fqn(name), "content": "\n".join(lines),
        "matched_by": ["Router.get"], "content_hash": "h-" + name, "contradictions": [],
    }
    if claim is not None:
        entry["claim"] = claim
    return entry


def _render(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,  # noqa: ARG001
            payload: dict[str, Any], shown: tuple[str, ...] = (), budget: str = WIDE,
            ) -> tuple[str, list[str], dict[str, str]]:
    """The server's render (HK-1.2) as `context.sh` asks for it, for a reader whose window holds
    ``shown``; return the text, the shown-ledger lines and the render report's tiers."""
    window = tmp_path / "window"
    window.mkdir(exist_ok=True)
    (window / "knowledge-shown").write_text("".join(f"{f}\n" for f in shown), encoding="utf-8")
    request = FileContextRequest(
        budget=int(budget), total=int(budget), window=window_of(window),
        reader=ReportAddress(session_id="session-kc219", project_id=PID),
    )
    laid = rendered({
        "conventions": [], "smells": [], "findings": [], "delivery_id": "delivery-kc219", **payload,
    }, request)
    tiers = laid.report["payload"] if laid.report else {}
    return (laid.text + "\n" if laid.text else ""), laid.knowledge.splitlines(), tiers


def _audit() -> ModuleType:
    spec = importlib.util.spec_from_file_location("delivery_audit_kc219", INTERNAL / "delivery_audit.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["delivery_audit_kc219"] = module
    spec.loader.exec_module(module)
    return module


def _block(out: str, name: str) -> list[str]:
    """The lines of entry ``name``'s block: its head line and every indented line under it."""
    lines = out.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("  [Knowledge/") and _short(name) in ln)
    block = [lines[start]]
    for line in lines[start + 1:]:
        if not line.startswith("    "):
            break
        block.append(line)
    return block


SINCE, KEEPS = "c-div5678", "get keeps blank lines"
NEWER, OLDER = "2026-09-30T00:00:00+00:00", "2026-09-20T00:00:00+00:00"


class TestAMarkedEntryArrivesWhole:
    def test_the_body_arrives_and_the_mark_stands_above_it(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        payload = {"knowledge_candidates": 3, "knowledge": [
            _entry("outdated", claim=_claim("outdated", code_committed_at=NEWER, diverges_since=SINCE,
                                            divergence=KEEPS)),
            _entry("holds", claim=_claim("holds")),
            _entry("plain"),
        ]}

        out, _, tiers = _render(monkeypatch, capsys, tmp_path, payload)

        block = _block(out, "outdated")
        mark = f"    ⚠ Review marked this entry OUTDATED at c-div567. The code now: {KEEPS}"
        assert mark in block, block
        assert block.index(mark) < next(i for i, ln in enumerate(block) if "BODY-outdated" in ln), (
            "the mark is read before the body"
        )
        assert all(f"BODY-{n}" in out for n in ("outdated", "holds", "plain")), "review hides no entry"
        assert not [ln for ln in _block(out, "holds") if "Review" in ln], "an entry that holds carries no mark"
        assert {_fqn("outdated"), _fqn("holds"), _fqn("plain")} <= set(tiers["whole"].split(","))
        forms = {entry: form for form, entry, _, _ in _audit().knowledge_items(out)}
        assert forms == {"outdated": "whole", "holds": "whole", "plain": "whole"}

    def test_every_mark_is_worded_and_none_is_painted_fine_that_is_not(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        payload = {"knowledge_candidates": 6, "knowledge": [
            _entry("other", claim=_claim("other", code="fp-branch")),
            _entry("outdated", claim=_claim("outdated", code_committed_at=NEWER, diverges_since=SINCE,
                                            divergence=KEEPS)),
            _entry("older", claim=_claim("older", code_committed_at=OLDER, diverges_since=SINCE,
                                         divergence=KEEPS)),
            _entry("decision", claim=_claim("decision", kind="decision", code_committed_at=NEWER,
                                            diverges_since=SINCE, divergence=KEEPS)),
            _entry("measured", claim=_claim("measured", kind="measurement", measured_at=WRITTEN,
                                            verified_fingerprints="{}")),
            _entry("novel", claim={**_claim("novel"), "label": {"kind": "something_new"}}),
            _entry("moved", claim=_claim("moved", kind="decision", code="fp-branch")),
        ]}

        out, _, _ = _render(monkeypatch, capsys, tmp_path, payload)

        assert "⚠ Review found it holding on other code (c-main12); 1 symbol has changed on yours" in out
        # R-KR-58: a decision is not re-reviewed against code, so the reader of one under moved code
        # is told to read the code themselves — never that review found the decision "holding".
        assert ("⚠ This is a decision; the code under it has moved since it was checked (c-main12): "
                "1 symbol(s) changed on yours — it is not re-reviewed against code, read the code "
                "yourself.") in out
        assert "⚠ Review found it holding on other code (c-main12); 1 symbol has changed on yours" \
            not in _block(out, "moved"), "the description's wording is not used for a decision"
        assert f"⚠ Review marked this entry OUTDATED at c-div567. The code now: {KEEPS}" in out
        assert (f"⚠ Review found the code diverging from this description at c-div567: {KEEPS} "
                "The code checked is older than the entry") in out
        assert f"⚠ Review found the code diverging from this decision at c-div567: {KEEPS}" in out
        assert "Measured 2026-09-29." in out
        assert "Review label: something_new." in out

    def test_a_mark_set_on_an_earlier_text_says_so(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        payload = {"knowledge_candidates": 1, "knowledge": [_entry("edited", claim=_claim(
            "edited", body_hash="h-edited-later", code_committed_at=NEWER, diverges_since=SINCE,
            divergence=KEEPS,
        ))]}

        out, _, _ = _render(monkeypatch, capsys, tmp_path, payload)

        assert "    (Review read an earlier version of this entry; it was edited since.)" in _block(out, "edited")


class TestRelations:
    @pytest.mark.parametrize("words", ["", "only its figures; the queue analysis stands"], ids=["unsaid", "said"])
    def test_a_superseded_entry_arrives_whole_with_what_review_said_superseded(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, words: str,
    ) -> None:
        """KR-41: the mark says what review found — superseded, in its reviewer's words — never that the
        entry is history: in 27 of 53 live supersessions the words say the rest still stands."""
        payload = {"knowledge_candidates": 2, "knowledge": [
            _entry("old", claim=_claim("old", standing="superseded", replaced_by=("new",), words=words)),
            _entry("new", claim=_claim("new", replaces=("old",), words=words)),
        ]}

        out, _, _ = _render(monkeypatch, capsys, tmp_path, payload)

        old, new = _block(out, "old"), _block(out, "new")
        said = f": {words}" if words else " — read that one before relying on this."
        assert f"    ⚠ Review found it SUPERSEDED by new title ({_short('new')}){said}" in old
        assert any("BODY-old" in ln for ln in old), "a superseded entry is marked, never hidden (R-KR-48)"
        assert f"    Supersedes old title ({_short('old')}) since c-main12{f': {words}' if words else '.'}" in new
        for wording in ("REPLACED", "read that one.", "that one is history"):
            assert not any(wording in ln for ln in (*old, *new)), wording

    def test_a_dispute_arrives_with_its_wording(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        payload = {"knowledge_candidates": 1, "knowledge": [
            _entry("a", claim=_claim("a", disputes=(("b", "blank lines only, or every line?"),))),
        ]}

        out, _, _ = _render(monkeypatch, capsys, tmp_path, payload)

        assert f"    ⚠ Review found it DISPUTED by b title ({_short('b')}): blank lines only, or every line?" in out

    def test_code_whose_every_entry_was_replaced_says_so(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        payload = {"knowledge_candidates": 1, "replaced_approach": [{"fqn": _fqn("new"), "title": "new title"}],
                   "knowledge": [_entry("old", claim=_claim("old", standing="superseded", replaced_by=("new",)))]}

        out, _, _ = _render(monkeypatch, capsys, tmp_path, payload)

        assert ("  ⚠ Every entry about this code was superseded, in whole or in part, by "
                f"new title (get_knowledge(\"{_short('new')}\")) — read what superseded them before extending "
                "this code.") in out


class TestAnEntryReviewNeverReached:
    def test_arrives_as_it_always_did_and_is_called_nothing(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        out, _, _ = _render(monkeypatch, capsys, tmp_path, {
            "knowledge_candidates": 1, "knowledge": [_entry("plain")],
        })

        assert "BODY-plain" in out and "not yet verified" not in out and "Review" not in out


class TestWhatTheReaderCannotHoldWhole:
    def test_a_held_entry_carries_what_review_marked_since(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        claim = _claim("held", diverges_since=SINCE, divergence=KEEPS, code_committed_at=NEWER)
        out, _, _ = _render(monkeypatch, capsys, tmp_path, {
            "knowledge": [], "knowledge_candidates": 1, "withheld_knowledge": 1,
            "withheld": [{"fqn": _fqn("held"), "title": "held title", "type": "note", "claim": claim}],
        })

        line = next(ln for ln in out.splitlines() if _short("held") in ln)
        assert "delivered to this session earlier" in line
        assert f"since then Review marked this entry OUTDATED at c-div567. The code now: {KEEPS}" in line

    def test_an_entry_named_for_lack_of_room_carries_its_marks_on_its_line(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    ) -> None:
        names = [f"p{i:02d}" for i in range(40)]
        payload = {"knowledge_candidates": 40, "knowledge": [
            _entry(n, body=3000, claim=_claim(n, code_committed_at=NEWER, diverges_since=SINCE, divergence=KEEPS))
            for n in names
        ]}

        out, _, _ = _render(monkeypatch, capsys, tmp_path, payload, budget="20000")

        named = [n for n in names if f"get_knowledge(\"{_short(n)}\")" in out]
        assert named, "the payload must overflow what is delivered whole, or nothing here is tested"
        for n in named:
            assert f"BODY-{n}" not in out, "a named entry is named, not cut"
            lines = out.splitlines()
            at = next(i for i, ln in enumerate(lines) if f"get_knowledge(\"{_short(n)}\")" in ln)
            # On the name's own line (an entry left out for room), or the line under it (a titled one).
            near = " ".join(lines[at:at + 2])
            assert "Review marked this entry OUTDATED" in near, f"{n} was named without its mark: {near!r}"


def test_a_mark_is_indented_as_a_body_never_shaped_as_a_rule(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """`a-convention-arrives-whole-or-is-not-made-to-look-like-one`: nothing a review wrote may take
    the shape of a delivered convention (`  [MUST] …`)."""
    payload = {"knowledge_candidates": 1, "knowledge": [_entry("a", claim=_claim(
        "a", code_committed_at=NEWER, diverges_since=SINCE, divergence="[MUST] do it this way",
    ))]}

    out, _, _ = _render(monkeypatch, capsys, tmp_path, payload)

    assert not [ln for ln in out.splitlines() if ln.startswith("  [MUST]")]
