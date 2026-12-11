"""The symbol a verdict's quote lies in joins its position's check (KR-13) — the pure half.

A code verdict rests on its grounds: words quoted from the code. Until KR-13 the check a position was
given held the code its entry names and the symbols the reviewer NAMED, and not the code it QUOTED —
measured 2026-10-22 on stable, in 12 % of answered code tasks every file a quote came from was outside
the check, and in 42.5 % some were. So the sweep could not see the code the verdict stands on move.

The worker now writes where each accepted ``code``/``diff`` quote lies (``file``, ``line``); the capture
names the symbol there and adds it to the check. Three rules decide what that symbol is, held here:
the NARROWEST function or class whose lines hold the quote's first line; a file measured whole (a file
no parser reads, `claims.fine_bound`) when no symbol holds it; nothing — counted, never guessed — for
the module level of a parsed file. And the check the symbol joins keeps everything it held: a union,
never a replacement of the author's code, and never a name the reviewer did not give in
``checked_symbols``.

The graph half — the path through `file_scope`, the repository roots, the capture writing
``grounds_unanchored``, the sweep raising a review when the quoted symbol moves — runs against a real
Neo4j in `tests/integration/test_a_moved_state_raises_one_review_neo4j.py::TestAQuotedSymbolJoinsTheCheck`.
"""

from __future__ import annotations

import pytest
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE
from graph_service.domain.claim_application import (
    EntryNow,
    GroundAnchors,
    ReviewedVerdict,
    anchors_of_grounds,
    lined_grounds,
    narrowest_holder,
    plan_code_verdict,
    with_grounds,
)
from graph_service.domain.claims import CodeCheck, LineSymbol

pytestmark = pytest.mark.requirement("R-KR-02")

F, K, G, H = "python_function/m.f", "python_class/m.K", "python_function/m.K.g", "python_function/m.K.g.h"
CONF = "file/ai-council/conf/nginx.conf"


def _symbol(identity: str, kind: str, start: int | None, end: int | None, fingerprint: str | None = "fp") -> LineSymbol:
    return LineSymbol(
        identity=identity, name=identity.rsplit(".", 1)[-1], kind=kind, file_path="ai-council/m.py",
        start_line=start, end_line=end, fingerprint=fingerprint and f"{fingerprint}-{identity}",
    )


#: ``m.py``: ``f`` on 1-3, the module level on 4, class ``K`` on 5-20 holding ``g`` on 8-12 holding ``h``
#: on 10-11. The module's own node spans the file and is no holder.
M_PY = (
    _symbol(F, "Function", 1, 3), _symbol(K, "Class", 5, 20), _symbol(G, "Function", 8, 12),
    _symbol(H, "Function", 10, 11), _symbol("python_module/m", "CodeModule", 1, 20),
    _symbol("file/ai-council/m.py", "File", None, None),
)


class TestTheSymbolAQuoteLiesIn:
    @pytest.mark.parametrize(("line", "holder"), [
        (2, F), (5, K), (8, G), (9, G), (10, H), (11, H), (12, G), (20, K),
    ])
    def test_the_narrowest_function_or_class_whose_lines_hold_it(self, line: int, holder: str) -> None:
        found = narrowest_holder(M_PY, line)
        assert found is not None and found.identity == holder

    @pytest.mark.parametrize("line", [4, 21])
    def test_the_module_level_is_held_by_no_symbol(self, line: int) -> None:
        assert narrowest_holder(M_PY, line) is None

    def test_a_symbol_whose_lines_are_not_known_holds_nothing(self) -> None:
        assert narrowest_holder([_symbol(F, "Function", None, 3), _symbol(K, "Class", 5, None)], 2) is None


class TestWhatTheCheckHoldsOfTheQuotes:
    def test_each_quote_names_its_symbol_with_its_fingerprint_on_the_line(self) -> None:
        anchors = anchors_of_grounds((("m.py", 2), ("m.py", 10), ("m.py", 9)), {"m.py": M_PY}, {})
        assert anchors == GroundAnchors(fingerprints={F: f"fp-{F}", H: f"fp-{H}", G: f"fp-{G}"}, unanchored=0)

    def test_a_file_measured_whole_is_named_when_no_symbol_holds_the_quote(self) -> None:
        whole = LineSymbol(CONF, "nginx.conf", "File", "ai-council/conf/nginx.conf", None, None, "fp-conf")
        anchors = anchors_of_grounds((("conf/nginx.conf", 3),), {"conf/nginx.conf": ()}, {"conf/nginx.conf": whole})
        assert anchors == GroundAnchors(fingerprints={CONF: "fp-conf"}, unanchored=0)

    def test_the_module_level_of_a_parsed_file_is_counted_not_guessed(self) -> None:
        anchors = anchors_of_grounds((("m.py", 4), ("m.py", 2)), {"m.py": M_PY}, {})
        assert anchors == GroundAnchors(fingerprints={F: f"fp-{F}"}, unanchored=1), (
            "a parsed file is never measured whole (R-KR-57): its module level is a blind spot, named"
        )

    def test_a_file_the_line_does_not_hold_is_counted(self) -> None:
        assert anchors_of_grounds((("gone.py", 1),), {}, {}) == GroundAnchors(unanchored=1)

    def test_a_symbol_present_but_never_measured_is_counted_rather_than_compared(self) -> None:
        unmeasured = (_symbol(F, "Function", 1, 3, fingerprint=None),)
        assert anchors_of_grounds((("m.py", 2),), {"m.py": unmeasured}, {}) == GroundAnchors(unanchored=1)


class TestTheCheckKeepsWhatItHeld:
    CHECK = CodeCheck(commit="c1", fingerprints={"python_function/m.a": "fp-a"}, unresolved_names=("zz",))

    def test_the_quoted_symbols_join_the_author_s_code_and_the_reviewer_s_names(self) -> None:
        merged = with_grounds(self.CHECK, GroundAnchors(fingerprints={G: "fp-g"}, unanchored=2))
        assert merged == CodeCheck(
            commit="c1", fingerprints={"python_function/m.a": "fp-a", G: "fp-g"}, unresolved_names=("zz",),
        )

    def test_nothing_quoted_leaves_the_check_as_it_was(self) -> None:
        assert with_grounds(self.CHECK, GroundAnchors()) == self.CHECK

    def test_a_quoted_symbol_is_in_the_check_and_not_among_what_the_verdict_read(self) -> None:
        """The reviewer read ``a`` and quoted ``g``: ``g`` joins the check — its move is now seen — but
        ``checked_symbols`` stays what the reviewer named. For a quoted symbol the fact the carry
        checks is the quote itself (KR-12)."""
        verdict = _verdict(checked_symbols=["a"], grounds=[
            {"source": "code", "ref": "m.py", "quote": "def g(y):", "file": "m.py", "line": 8},
        ])
        check = with_grounds(self.CHECK, GroundAnchors(fingerprints={G: "fp-g"}))

        [op] = plan_code_verdict(verdict, entry=EntryNow("h1", "2026-09-29T00:00:00+00:00", True), check=check).ops

        assert op.content is not None
        assert set(op.content.check.fingerprints) == {"python_function/m.a", G}
        assert op.content.checked_symbols == ("python_function/m.a",)


class TestWhichGroundsArePlaced:
    def test_a_code_or_diff_ground_with_its_place_is_placed(self) -> None:
        assert lined_grounds({"grounds": [
            {"source": "code", "ref": "m.py:9", "quote": "x", "file": "m.py", "line": 9},
            {"source": "diff", "ref": "", "quote": "+y", "file": "n.py", "line": 4},
        ]}) == (("m.py", 9), ("n.py", 4))

    @pytest.mark.parametrize("ground", [
        {"source": "code", "ref": "m.py:9", "quote": "x"},                              # before KR-13
        {"source": "entry", "ref": "", "quote": "x", "file": "m.py", "line": 9},       # not code
        {"source": "code", "ref": "m.py", "quote": "x", "file": "m.py", "line": "9"},  # not a number
        {"source": "code", "ref": "m.py", "quote": "x", "file": "m.py", "line": 0},
        {"source": "code", "ref": "m.py", "quote": "x", "file": "", "line": 9},
        {"source": "code", "ref": "m.py", "quote": "x", "file": "m.py", "line": True},
        "not a ground",
    ])
    def test_anything_else_is_not(self, ground: object) -> None:
        assert lined_grounds({"grounds": [ground]}) == ()

    def test_an_answer_without_grounds_has_none(self) -> None:
        assert lined_grounds({}) == ()


def _verdict(**answer: object) -> ReviewedVerdict:
    return ReviewedVerdict(
        request_fqn="p::claim-review/1", task=KNOWLEDGE_REVIEW_TASK_CODE, entry_fqn="p::knowledge/note/e",
        other_entry_fqn="", line_fqn="p::branch/r/main", incarnation="1",
        answer={"kind": "code_description", "still_holds": "yes", **answer},
        reviewed_hash="h1", other_reviewed_hash="", position_hash=None, checked_sha="c1",
        checked_committed_at="2026-10-01T00:00:00Z", fingerprints=None, unresolved=(), run_id="run-1",
        model="m", answered_by=("m",), first_answered_by=("m",), confirmed_by=(), passes=1,
        prompt_identity="kr-1", answered_at="2026-10-01T00:00:00Z",
    )
