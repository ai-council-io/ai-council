"""Git is the arbiter of a shift: a raised code task stands only when a file of its moved code changed (KR-17).

The sweep reads a line's code from the graph, and the graph can say «moved» for code no commit
touched — read while it is written, or holding a stub's mark on a real node. On the stand, 2026-10-22
11:00:24Z, one pass raised ten code tasks whose code an independent read found exactly as checked;
on two release lines 41 borrowed tasks in three days went to the model without a diff. These are the
rules that decide, from git's answer and the line's code, whether a raise is real.

The store's half — which raises are listed, what a verdict writes, the carry reading it — is held on
a real Neo4j in `tests/integration/test_a_moved_state_raises_one_review_neo4j.py::TestARaiseIsConfirmedByGit`.
"""

from __future__ import annotations

from graph_service.domain.claim_confirm import (
    CONFIRMED,
    UNCONFIRMED,
    UNREADABLE,
    file_of,
    git_trusted_code,
    judge_raise,
)
from graph_service.domain.claims import CodeCheck, LineSymbol

F = "python_function/m.f"
G = "python_function/n.g"
CONF = "file/ai-council/conf/nginx.conf"


def _symbol(identity: str, path: str, fingerprint: str | None) -> LineSymbol:
    return LineSymbol(identity=identity, name=identity.rsplit(".", 1)[-1], kind="Function", file_path=path,
                      start_line=1, end_line=2, fingerprint=fingerprint)


CHECK = CodeCheck(commit="P", fingerprints={F: "fp-f", G: "fp-g"})


class TestTheVerdict:
    def test_a_moved_symbol_in_a_file_git_says_changed_confirms(self) -> None:
        symbols = {F: _symbol(F, "ai-council/m.py", "fp-f2"), G: _symbol(G, "ai-council/n.py", "fp-g")}

        verdict = judge_raise(CHECK, symbols, {"ai-council/m.py"})

        assert (verdict.verdict, verdict.settled) == (CONFIRMED, ())

    def test_moved_code_only_in_files_git_says_did_not_change_is_not_confirmed(self) -> None:
        symbols = {F: _symbol(F, "ai-council/m.py", "fp-phantom"), G: _symbol(G, "ai-council/n.py", "fp-g")}

        verdict = judge_raise(CHECK, symbols, {"ai-council/other.py"})

        assert (verdict.verdict, verdict.settled) == (UNCONFIRMED, (F,))

    def test_one_changed_file_confirms_and_the_rest_is_settled(self) -> None:
        symbols = {F: _symbol(F, "ai-council/m.py", "fp-f2"), G: _symbol(G, "ai-council/n.py", "fp-phantom")}

        verdict = judge_raise(CHECK, symbols, {"ai-council/m.py"})

        assert (verdict.verdict, verdict.settled) == (CONFIRMED, (G,)), (
            "g moved in the graph only: the carry takes it at its checked fingerprint"
        )

    def test_a_symbol_the_line_no_longer_holds_is_not_refuted_by_files_it_cannot_name(self) -> None:
        symbols = {G: _symbol(G, "ai-council/n.py", "fp-g")}

        verdict = judge_raise(CHECK, symbols, set())

        assert verdict.verdict == UNREADABLE
        assert F in verdict.why

    def test_a_symbol_gone_beside_a_changed_file_is_confirmed(self) -> None:
        symbols = {G: _symbol(G, "ai-council/n.py", "fp-g2")}

        assert judge_raise(CHECK, symbols, {"ai-council/n.py"}).verdict == CONFIRMED

    def test_a_file_the_line_no_longer_holds_names_its_own_path(self) -> None:
        check = CodeCheck(commit="P", fingerprints={CONF: "fp-c"})

        assert judge_raise(check, {}, {"ai-council/conf/nginx.conf"}).verdict == CONFIRMED
        assert judge_raise(check, {}, set()).verdict == UNCONFIRMED

    def test_a_check_that_never_compared_a_symbol_counts_it_moved(self) -> None:
        """KR-14's remainder: unknown at P, in a file that changed between P and F by construction."""
        check = CodeCheck(commit="P", fingerprints={F: "", G: "fp-g"})
        symbols = {F: _symbol(F, "ai-council/m.py", "fp-f"), G: _symbol(G, "ai-council/n.py", "fp-g")}

        assert judge_raise(check, symbols, {"ai-council/m.py"}).verdict == CONFIRMED

    def test_nothing_moved_any_more_is_not_confirmed(self) -> None:
        """The graph returned to the code checked between the raise and the confirmation."""
        symbols = {F: _symbol(F, "ai-council/m.py", "fp-f"), G: _symbol(G, "ai-council/n.py", "fp-g")}

        assert judge_raise(CHECK, symbols, {"ai-council/m.py"}).verdict == UNCONFIRMED


class TestWhereCodeLives:
    def test_a_symbol_s_file_and_a_file_s_own_path(self) -> None:
        assert file_of(F, {F: _symbol(F, "ai-council/m.py", "x")}) == "ai-council/m.py"
        assert file_of(CONF, {}) == "ai-council/conf/nginx.conf"
        assert file_of(F, {}) == ""


class TestTheCarryReadsTheSameAnswer:
    def test_a_settled_identity_takes_its_checked_fingerprint(self) -> None:
        now = {F: "fp-f2", G: "fp-phantom"}

        assert git_trusted_code(CHECK, now, (G,)) == {F: "fp-f2", G: "fp-g"}

    def test_nothing_settled_is_the_line_as_read(self) -> None:
        now = {F: "fp-f2", G: "fp-g"}

        assert git_trusted_code(CHECK, now, ()) == now
