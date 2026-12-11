"""KC-2.19 on the MCP surfaces: `brief_me_on`, `get_knowledge` and `list_knowledge` hand an entry over
as its author wrote it, with what knowledge review marked beside it, in the words the Read hook uses.

The stand that started KC-2 (v2b, `knowledge/decision/eea69b44a18047e8a8d597db8ddb4a20`) carried the stale
entry to the agent through `brief_me_on`, not through the hook — so these surfaces are the lever as much
as the hook is. The marks here are built by graph-service's producers (`claims.stored_claim`,
`claims.label_for`, `claim_delivery.claim_payload`) and pushed through the gateway's own schemas, the
filter between the producer and these renderers.

WHAT TURNS THESE RED: a marked entry's body held back, or the body held as anything but whole by the read
recorder; a mark missing or said after the body; a replaced entry without what replaced it; a dispute
without its wording; an entry review never reached called anything; a listing with no badge; the gateway
dropping `claim`; the MCP marks and the hook's marks worded apart; a brief that does not say its code
implements a replaced approach, or says it while an entry still stands.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from api_gateway.schemas.enforcement import BriefMeOnResponse
from api_gateway.schemas.knowledge import KnowledgeListResponse
from graph_service.domain.claim_delivery import claim_payload
from graph_service.domain.claims import ReaderClaim, Relation, label_for, stored_claim
from mcp_server.hook_delivery import file_context
from mcp_server.tools.enforcement import _fmt_brief
from mcp_server.tools.formatters import review_marks
from mcp_server.tools.knowledge_tool import _format_knowledge_entry, _format_knowledge_list

from tests.council_hooks_program import held_after_read

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
PID = "8d1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
LINE = f"{PID}::branch/r/main"
METHOD = "python_function/ai-council.services.api.routes.Router.get"
NEWER = "2026-09-30T00:00:00+00:00"
#: What a reviewer said one entry supersedes in another — a point of it, the rest standing (KR-41).
PART = "KR-37 replaces the KR-14 detail on checks_pending. The rest of KR-14 stands"

pytestmark = pytest.mark.requirement("R-KR-25", "R-KR-28", "R-KR-29", "R-KR-30", "R-KR-31", "R-KR-32", "R-KR-48")


def _fqn(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


def _stored(name: str, **props: str) -> Any:  # noqa: ANN401
    return stored_claim({
        "fqn": f"{PID}::claim/{name}", "entry_fqn": _fqn(name), "kind": "code_description",
        "entry_hash": f"h-{name}", "verified_commit": "c-main1234",
        "verified_fingerprints": json.dumps({METHOD: "fp-main"}),
        "written_at": "2026-09-29T00:00:00+00:00", "updated_at": "2026-10-01T10:00:00+00:00", **props,
    }, LINE)


def _claim(name: str, *, code: str = "fp-main", standing: str = "current",
           replaced_by: tuple[str, ...] = (), replaces: tuple[str, ...] = (), words: str = "",
           disputes: tuple[tuple[str, str], ...] = (), **props: str) -> dict[str, Any]:
    """``words`` are a supersession's — what the reviewer said is superseded (KR-41)."""
    reader = ReaderClaim(
        _fqn(name), standing, _stored(name, **props), 0,  # type: ignore[arg-type]
        superseded_by=tuple(Relation(_stored(o), "c-main1234", words) for o in replaced_by),
        replaces=tuple(Relation(_stored(o), "c-main1234", words) for o in replaces),
        disputes=tuple(Relation(_stored(o), "", w) for o, w in disputes),
    )
    titles = {_fqn(o): {"title": f"{o} title", "type": "note"}
              for o in (*replaced_by, *replaces, *(d[0] for d in disputes))}
    return claim_payload(reader, label_for(reader, {METHOD: code}, entry_hash_now=f"h-{name}"), titles)


def _outdated(name: str) -> dict[str, Any]:
    return _claim(name, code_committed_at=NEWER, diverges_since="c-div5678", divergence="get keeps blank lines")


def _entry(name: str, claim: dict[str, Any] | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "fqn": _fqn(name), "type": "note", "title": f"{name} title", "content": f"BODY-{name} text",
        "content_hash": f"h-{name}", "matched_by": ["Router.get"], "branches": ["main"],
    }
    if claim is not None:
        entry["claim"] = claim
    return entry


def _brief(*entries: dict[str, Any]) -> str:
    """The brief as the agent receives it: through the gateway's response model, then the renderer."""
    data = BriefMeOnResponse.model_validate({
        "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": list(entries),
    }).model_dump()
    return _fmt_brief(data)


class TestTheBrief:
    def test_a_marked_entry_arrives_whole_with_its_mark_above_the_body(self) -> None:
        out = _brief(_entry("outdated", _outdated("outdated")), _entry("holds", _claim("holds")), _entry("plain"))

        assert "BODY-outdated" in out and "BODY-holds" in out and "BODY-plain" in out, "review hides nothing"
        mark = "Review marked this entry OUTDATED at c-div567. The code now: get keeps blank lines"
        assert mark in out and out.index(mark) < out.index("BODY-outdated"), "the mark is read before the body"
        assert '<review label="outdated" commit="c-div5678"' in out
        holds = out[out.index('title="holds title"'):out.index("BODY-holds")]
        assert "<review" not in holds, "an entry that holds carries no mark"
        held = {fqn for fqn, _ in held_after_read("brief_me_on", out)}
        assert held == {_fqn("outdated"), _fqn("holds"), _fqn("plain")}, "each body is held whole"

    def test_a_superseded_entry_arrives_whole_and_names_what_superseded_it(self) -> None:
        out = _brief(
            _entry("old", _claim("old", standing="superseded", replaced_by=("new",))),
            _entry("new", _claim("new", replaces=("old",))),
        )

        assert "BODY-old" in out and "BODY-new" in out
        assert '<replaced_by fqn="knowledge/note/new" title="new title" read_with="get_knowledge" />' in out
        assert '<replaces fqn="knowledge/note/old" title="old title" since="c-main1234" />' in out

    def test_a_supersession_says_in_the_reviewer_s_words_what_it_supersedes(self) -> None:
        """KR-41: the words ride beside the mark and in the element, as a dispute's always did."""
        out = _brief(
            _entry("old", _claim("old", standing="superseded", replaced_by=("new",), words=PART)),
            _entry("new", _claim("new", replaces=("old",), words=PART)),
        )

        assert f"⚠ Review found it SUPERSEDED by new title (knowledge/note/new): {PART}" in out
        assert f"Supersedes old title (knowledge/note/old) since c-main12: {PART}" in out
        assert (f'<replaced_by fqn="knowledge/note/new" title="new title" read_with="get_knowledge">{PART}'
                "</replaced_by>") in out
        assert f'<replaces fqn="knowledge/note/old" title="old title" since="c-main1234">{PART}</replaces>' in out
        for said in ("REPLACED", "read that one", "that one is history"):
            assert said not in out, f"the old wording {said!r} told the reader more than review found"

    def test_a_dispute_rides_with_the_entry(self) -> None:
        out = _brief(_entry("a", _claim("a", disputes=(("b", "blank lines only, or every line?"),))))

        assert ('<disputed_by fqn="knowledge/note/b" title="b title">blank lines only, or every line?'
                "</disputed_by>") in out

    def test_an_entry_review_never_reached_is_called_nothing(self) -> None:
        out = _brief(_entry("plain"))

        assert "BODY-plain" in out and "<review" not in out and "not yet verified" not in out


class TestTheBriefRoadCarriesTheMarks:
    def test_a_mark_crosses_rag_and_the_gateway_to_the_renderer(self) -> None:
        """Measured live 2026-10-01: graph-service attached what review found, and the brief still lost
        it — rag-service's message and the gateway's field-by-field projection both dropped it. This
        drives the real hops: rag's one constructor of the wire item, the gateway's one mapper of it,
        the response model, the renderer."""
        from api_gateway.routes.enforcement import _knowledge_item as gateway_item  # noqa: PLC0415
        from rag_service.servicer import _knowledge_item as rag_item  # noqa: PLC0415

        item = gateway_item(rag_item(_entry("outdated", _outdated("outdated"))))
        data = BriefMeOnResponse.model_validate({
            "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": [item.model_dump()],
        }).model_dump()

        assert item.claim is not None and item.claim["label"]["kind"] == "outdated"
        out = _fmt_brief(data)
        assert "Review marked this entry OUTDATED" in out and "BODY-outdated" in out

    def test_an_entry_review_said_nothing_about_crosses_without_one(self) -> None:
        from api_gateway.routes.enforcement import _knowledge_item as gateway_item  # noqa: PLC0415
        from rag_service.servicer import _knowledge_item as rag_item  # noqa: PLC0415

        assert gateway_item(rag_item(_entry("plain"))).claim is None

    @pytest.mark.parametrize("still_standing", [False, True])
    def test_a_replaced_approach_crosses_every_hop_to_the_brief(self, still_standing: bool) -> None:  # noqa: FBT001
        """R-KR-32 on the brief: graph-service's own payload, rag-service's reader of it and its
        response, the gateway's projection, the renderer — the road a brief takes, hop by hop."""
        from api_gateway.routes.enforcement import _brief_response as gateway_response  # noqa: PLC0415
        from graph_service.domain.claim_delivery import briefing_payload, replaced_approach  # noqa: PLC0415
        from rag_service.enforcement import _briefing_payload  # noqa: PLC0415
        from rag_service.servicer import _brief_response as rag_response  # noqa: PLC0415

        old = _entry("old", _claim("old", standing="superseded", replaced_by=("new",)))
        entries = [old, _entry("plain")] if still_standing else [old]
        claims = {e["fqn"]: e["claim"] for e in entries if "claim" in e}
        wire = json.dumps(briefing_payload(entries, replaced_approach([e["fqn"] for e in entries], claims)))
        knowledge, replaced = _briefing_payload(wire)
        brief = rag_response({
            "target_fqn": f"{PID}::{METHOD}", "target_type": "Function",
            "knowledge": knowledge, "replaced_approach": replaced,
        })

        out = _fmt_brief(gateway_response(brief).model_dump())

        if still_standing:
            assert "<replaced_approach" not in out, "an entry nobody replaced still describes this code"
        else:
            assert ('<replaced_approach read_with="get_knowledge">Every entry about this code was superseded, '
                    "in whole or in part. Read what superseded them before extending this code.") in out
            assert '  <replaced_by fqn="knowledge/note/new" title="new title" />' in out
            assert out.index("<replaced_approach") < out.index("BODY-old"), "said above the entries"


class TestGetKnowledge:
    @pytest.mark.parametrize(("claim", "says"), [
        (_outdated("e"), "Review marked this entry OUTDATED at c-div567"),
        (_claim("e", standing="superseded", replaced_by=("new",)),
         "⚠ Review found it SUPERSEDED by new title (knowledge/note/new) — read that one before relying on this."),
        (_claim("e", standing="superseded", replaced_by=("new",), words=PART),
         f"⚠ Review found it SUPERSEDED by new title (knowledge/note/new): {PART}"),
        (_claim("e", replaces=("old",)), "Supersedes old title (knowledge/note/old) since c-main12."),
        (_claim("e", replaces=("old",), words=PART),
         f"Supersedes old title (knowledge/note/old) since c-main12: {PART}"),
        (_claim("e", code="fp-branch"), "Review found it holding on other code (c-main12)"),
        # R-KR-58: the same label under a DECISION says it is not re-reviewed against code.
        (_claim("e", kind="decision", code="fp-branch"),
         "This is a decision; the code under it has moved since it was checked (c-main12): "
         "1 symbol(s) changed on yours — it is not re-reviewed against code, read the code yourself."),
        ({**_claim("e"), "standing": "archived", "label": {"kind": "archived", "archive_reason": "never true"}},
         "Archived by review: false since it was written (never true)"),
        # KR-14: a verdict recorded after its line moved on says what it did not compare — never «moved».
        (_claim("e", verified_fingerprints=json.dumps({METHOD: ""})),
         "Review found it holding at c-main12; the line moved on before the answer was recorded, and 1 of 1 "
         "symbol it names is not compared with your code yet — read it yourself."),
    ])
    def test_what_review_marked_is_said_above_the_whole_body(self, claim: dict[str, Any], says: str) -> None:
        out = _format_knowledge_entry(_fqn("e"), _entry("e", claim))

        assert says in out and "BODY-e" in out
        assert out.index(says) < out.index("BODY-e"), "said after the body, it arrives after the decision"

    def test_an_entry_that_holds_reads_as_written(self) -> None:
        out = _format_knowledge_entry(_fqn("e"), _entry("e", _claim("e")))

        assert "<review" not in out and "BODY-e" in out


class TestTheListing:
    @pytest.mark.parametrize(("claim", "badge"), [
        (_claim("e", standing="superseded", replaced_by=("new",)), "[SUPERSEDED, WHOLE OR PART]"),
        (_outdated("e"), "[OUTDATED]"),
        (_claim("e", kind="decision", code_committed_at=NEWER, diverges_since="c", divergence="w"),
         "[CODE DIVERGES]"),
        (_claim("e", disputes=(("b", "w"),)), "[DISPUTED]"),
        (_claim("e", code="fp-branch"), "[CHECKED ON OTHER CODE]"),
        (_claim("e", verified_fingerprints=json.dumps({METHOD: ""})), "[NOT COMPARED YET]"),
    ])
    def test_every_marked_row_says_what_review_marked(self, claim: dict[str, Any], badge: str) -> None:
        data = KnowledgeListResponse.model_validate({"entries": [_entry("e", claim)], "total": 1}).model_dump()

        assert badge in _format_knowledge_list(data)

    def test_a_row_review_found_holding_carries_no_badge(self) -> None:
        data = KnowledgeListResponse.model_validate({"entries": [_entry("e", _claim("e"))], "total": 1}).model_dump()

        assert "[" not in _format_knowledge_list(data).split("e title", 1)[1].split("\n", 1)[0]


def test_the_hook_and_the_mcp_surfaces_word_every_mark_alike() -> None:
    """One set of sentences over every label kind and every relation: the Read hook prints, beside
    an entry, exactly what review_marks says — indented as the body is."""
    hook = file_context
    since, keeps = "c-div5678", "keeps blank lines"
    claims = [
        _claim("a"), _claim("b", code="fp-branch"), _claim("c", verified_fingerprints="{}"),
        _claim("d", code_committed_at=NEWER, diverges_since=since, divergence=keeps),
        _claim("e", code_committed_at="2026-09-20T00:00:00+00:00", diverges_since=since, divergence=keeps),
        _claim("f", kind="decision", code_committed_at=NEWER, diverges_since=since, divergence=keeps),
        # R-KR-58: a decision under moved code is worded as a decision, not as an entry "holding".
        _claim("n", kind="decision", code="fp-branch"),
        # KR-14: code never compared is pending, not moved.
        _claim("p", verified_fingerprints=json.dumps({METHOD: ""})),
        _claim("g", kind="measurement", measured_at="2026-09-29T00:00:00+00:00", verified_fingerprints="{}"),
        _claim("h", kind="", verified_commit="", verified_fingerprints="{}"),
        {**_claim("i"), "label": {"kind": "something_new"}},
        _claim("j", standing="superseded", replaced_by=("k",)),
        _claim("k", replaces=("j",), disputes=(("l", "which one?"),)),
        _claim("q", standing="superseded", replaced_by=("r",), words=PART),
        _claim("r", replaces=("q",), words=PART),
        {**_claim("m", code_committed_at=NEWER, diverges_since=since, divergence=keeps),
         "label": {**_outdated("m")["label"], "of_earlier_text": True}},
    ]
    assert {c["label"]["kind"] for c in claims} >= {
        "verified_on_code", "verified_on_other_code", "check_pending", "outdated", "code_diverges", "measured",
        "not_checked_on_code", "superseded", "something_new",
    }, "every label kind, or the parity holds for a subset"
    for claim in claims:
        assert hook._mark_lines({"claim": claim}) == [f"    {m}" for m in review_marks(claim)], claim["label"]  # noqa: SLF001
