"""Tests for enforcement tool XML formatters — FQN display cleaning (M5).

Every FQN emitted by brief_me_on / check_conventions_before_editing /
find_similar_implementations must go through the same display cleaning as
search_code output (strip project UUID prefix + filesystem noise like
``services.X.src.``). Raw storage FQNs leaking into one tool while another
tool shows cleaned ones made the audit conclude the datastores were
inconsistent — they are not; only the presentation was.
"""
from __future__ import annotations

import re

import pytest
from mcp_server.tools.enforcement import (
    _file_kind_query,
    _fmt_brief,
    _fmt_check,
    _fmt_similar,
    _retrieve_nearby_knowledge,
)
from mcp_server.tools.response_budget import RESPONSE_TOKEN_BUDGET, estimate_tokens
from mcp_server.writer_line import NO_LINE, ReaderLine

_PID = "a1000000-0000-4000-8000-000000000001"
_RAW_CLASS = f"{_PID}::python_class/services.mcp-server.src.mcp_server.gateway_client.AsyncHTTPClient"
_CLEAN_CLASS = "python_class/mcp_server.gateway_client.AsyncHTTPClient"


class TestFmtSimilarCleansFqns:
    def test_result_fqn_cleaned(self) -> None:
        xml = _fmt_similar({
            "total_searched": 1,
            "results": [{"fqn": _RAW_CLASS, "node_type": "Class", "file_path": "x.py", "score": 0.9}],
        })
        assert _CLEAN_CLASS in xml
        assert _PID not in xml
        assert "services.mcp-server.src." not in xml


class TestFmtBriefCleansFqns:
    def test_target_dependency_and_similar_fqns_cleaned(self) -> None:
        xml = _fmt_brief({
            "target_fqn": f"{_PID}::file/services/mcp-server/src/mcp_server/gateway_client.py",
            "target_type": "File",
            "knowledge": [],
            "conventions": [],
            "dependencies": [{"fqn": _RAW_CLASS, "relationship": "CALLS"}],
            "smells": [],
            "findings": [],
            "similar": [{"fqn": _RAW_CLASS, "score": 0.88, "snippet": "class AsyncHTTPClient"}],
        })
        assert _PID not in xml
        assert xml.count(_CLEAN_CLASS) == 2  # dependency + similar
        assert "file/services/mcp-server/src/mcp_server/gateway_client.py" in xml


class TestFmtBriefKnowledgeFullText:
    """Knowledge entries in a brief must be delivered in full — brief_me_on is
    often the only surface a knowledge entry reaches the agent through, so a
    mid-sentence excerpt loses exactly the field-verified detail it exists for."""

    def test_knowledge_content_not_truncated(self) -> None:
        # Body far longer than the old 300-char clip, with a sentinel past it.
        body = ("A. " * 200) + "SENTINEL_TAIL_MARKER"
        assert len(body) > 300
        xml = _fmt_brief({
            "target_fqn": "file/services/orchestrator/src/orchestrator_service/main.py",
            "target_type": "File",
            "knowledge": [{"type": "note", "title": "RUNBOOK", "content": body}],
            "conventions": [],
            "dependencies": [],
            "smells": [],
            "findings": [],
            "similar": [],
        })
        # The tail past the former cut point must survive — no clipping, no ellipsis.
        assert "SENTINEL_TAIL_MARKER" in xml
        assert "..." not in xml


class TestFmtCheckCleansFqns:
    def test_positive_example_fqn_cleaned(self) -> None:
        xml = _fmt_check({
            "project_conventions": [],
            "results": [{
                "path": "services/api-gateway/src/api_gateway/routes/projects.py",
                "conventions": [],
                "violations": [],
                "findings": [],
                "positive_examples": [{"fqn": _RAW_CLASS, "score": 0.9, "snippet": "..."}],
            }],
            "warnings": [],
        })
        assert _CLEAN_CLASS in xml
        assert _PID not in xml


class TestFmtCheckD1ConventionDedup:
    """D1: a convention's full text appears exactly once per response —
    repeats (second path, project+path duplication) become references."""

    def test_repeated_convention_referenced_not_duplicated(self) -> None:
        rule = {"severity": "must", "name": "shared-rule", "description": "Full body of the shared rule. " * 20}
        xml = _fmt_check({
            "project_conventions": [rule],
            "results": [
                {"path": "a.py", "conventions": [rule], "violations": [], "findings": [], "positive_examples": []},
                {"path": "b.py", "conventions": [rule], "violations": [], "findings": [], "positive_examples": []},
            ],
            "warnings": [],
        })
        assert xml.count("Full body of the shared rule.") == 20  # one emission
        # ONE ref, not two: the paths carry the same rule set, so they are answered by one
        # `<path_group>` naming both. Twelve modules of a package usually share a rulebook, and
        # paying for twelve copies of the block is what pushed the live answer to 107 KB.
        assert xml.count("<convention_ref") == 1
        assert 'files="a.py,b.py"' in xml
        assert 'name="shared-rule">full text above' in xml

    def test_distinct_path_conventions_keep_full_text(self) -> None:
        xml = _fmt_check({
            "project_conventions": [],
            "results": [
                {"path": "a.py", "conventions": [{"severity": "must", "name": "rule-a", "description": "Body A"}],
                 "violations": [], "findings": [], "positive_examples": []},
                {"path": "b.py", "conventions": [{"severity": "should", "name": "rule-b", "description": "Body B"}],
                 "violations": [], "findings": [], "positive_examples": []},
            ],
            "warnings": [],
        })
        assert "Body A" in xml and "Body B" in xml
        # Both bodies live in ONE pool at the top and each path block points at its own rule.
        # The pool is what lets a MUST bound to the third path outrank a project-scope note
        # instead of competing with its own neighbours for a per-block allowance.
        assert xml.count("<convention_ref") == 2
        assert 'name="rule-a">full text above' in xml
        assert 'name="rule-b">full text above' in xml


class TestSimilarKnowledgeDedup:
    """M13: knowledge entries are hoisted into one shared block."""

    def test_shared_block_and_refs(self) -> None:
        from mcp_server.tools.enforcement import _fmt_similar

        k1 = {"title": "ADR-XYZ", "content": "UNIQUEBODYONE and padding text"}
        k2 = {"title": "Other note", "content": "body two"}
        data = {
            "total_searched": 3,
            "results": [
                {"fqn": "p::python_module/a", "node_type": "PythonModule",
                 "file_path": "a.py", "score": 0.9, "snippet": "s1",
                 "patterns": [], "knowledge": [k1, k2]},
                {"fqn": "p::python_module/b", "node_type": "PythonModule",
                 "file_path": "b.py", "score": 0.8, "snippet": "s2",
                 "patterns": [], "knowledge": [k1]},
            ],
        }
        out = _fmt_similar(data)
        # full body appears exactly once (shared block), not per result
        assert out.count("UNIQUEBODYONE") == 1
        assert '<shared_knowledge count="2">' in out
        assert out.count("<knowledge_refs>") == 2
        assert 'title="ADR-XYZ"' in out


class TestFmtCheckSizeBudget:
    """`check_conventions_before_editing` must fit in a tool result.

    Measured 2026-07-27 on this project: one call rendered ~77 KB, overflowed the
    client's cap, and left a single-line JSON artifact with no line boundaries to
    chunk on — the worker fell back to `jq`/`grep` guessing and the mentor
    reported it as a tool failure. Bodies are still never clipped (the
    never-truncate MUST); what does not fit is named so the agent can fetch it.
    """

    @staticmethod
    def _conv(name: str, size: int, severity: str = "must") -> dict:
        return {"name": name, "severity": severity, "description": "y" * size}

    def test_response_fits_and_omissions_are_named(self) -> None:
        data = {
            "project_conventions": [self._conv(f"rule-{i}", 9_000) for i in range(20)],
            "results": [],
        }
        out = _fmt_check(data)
        assert len(out) < 40_000
        emitted = out.count("<project_convention ")
        assert 0 < emitted < 20
        assert f'<omitted count="{20 - emitted}"' in out
        assert 'list_conventions(name_match="rule-19")' in out
        assert out.count("y" * 9_000) == emitted   # nothing clipped

    def test_must_conventions_win_the_budget_over_notes(self) -> None:
        data = {
            "project_conventions": [
                self._conv("note-rule", 20_000, severity="note"),
                self._conv("must-rule", 20_000, severity="must"),
            ],
            "results": [],
        }
        out = _fmt_check(data)
        assert 'name="must-rule"' in out
        assert out.index("<omitted") > out.index('name="must-rule"')
        assert 'name="note-rule"' in out.split("<omitted")[1]

    def test_a_rule_larger_than_the_whole_budget_is_named_not_delivered(self) -> None:
        """The reversal of an earlier decision, and the reason is the client rather than taste.

        The character budget always admitted its FIRST item, arguing that dropping a lone rule
        hides it entirely. Two things changed that. The omission is now NAMED, so the rule is not
        hidden — it is one `list_conventions` away. And the cap being respected belongs to the
        CLIENT: a 60 000-character body is ~30 000 estimated tokens against a 25 000-token cap,
        so admitting it does not deliver the rule, it destroys the whole answer and the
        accounting with it.
        """
        out = _fmt_check(
            {"project_conventions": [self._conv("enormous", 60_000)], "results": []},
        )
        assert "y" * 60_000 not in out
        assert '<unread_rule name="enormous"' in out
        assert estimate_tokens(out) <= RESPONSE_TOKEN_BUDGET

    def test_small_responses_carry_no_omitted_block(self) -> None:
        out = _fmt_check({
            "project_conventions": [self._conv("small", 50)],
            "results": [{
                "path": "a.py",
                "conventions": [self._conv("path-rule", 50, severity="should")],
            }],
        })
        assert "<omitted" not in out
        assert 'name="small"' in out
        assert 'name="path-rule"' in out

    def test_a_ref_never_claims_text_that_was_omitted(self) -> None:
        """Caught by verifying the deployed container, not by the suite: marking a
        convention "emitted" before the budget check made a path block print
        `full text above` for a body that had in fact been dropped."""
        # Two rules on ONE path, both too big to fit together: the first is delivered and the
        # second is not, so the same block carries one ref of each kind — which is the only
        # shape in which the two can be told apart.
        out = _fmt_check({
            "project_conventions": [self._conv("first-rule", 20_000)],
            "results": [{"path": "a.py", "conventions": [
                self._conv("path-a", 30_000), self._conv("path-b", 30_000),
            ]}],
        })

        # The property, stated over whatever the budget decided rather than over a rule named
        # in advance: no reference may claim a body the answer does not carry.
        omitted = set(re.findall(r'<unread_rule name="([^"]+)"', out))
        assert omitted, "the fixture must overflow, or this asserts nothing"
        for name in omitted:
            assert f'name="{name}">full text above' not in out
        assert 'name="path-b">body not in this answer' in out, out

    def test_a_ref_is_true_without_the_omitted_list(self) -> None:
        """Measured live 2026-09-23: 49 rules were omitted, the list named 32 and COUNTED 17, and a
        path block said "named in the omitted list below" about one of the 17. A reference is read
        where it stands, so it must be true on its own: the body is not here, and here is how to
        fetch it — whatever the list below managed to print."""
        rules = [
            self._conv(f"a project rule whose name is as long as the real ones are, number {i:03d}",
                       3_000)
            for i in range(300)
        ]
        out = _fmt_check({
            "project_conventions": rules,
            # A NOTE, as the live probe was: the list names what it can in the pool's order, and
            # the rule it could not name is the one whose ref used to point at it.
            "results": [{"path": "a.py", "conventions": [
                self._conv("late-path-rule", 30_000, severity="note"),
            ]}],
        })

        assert "<not_named" in out, "the fixture must overflow the omitted list, or this asserts nothing"
        named = set(re.findall(r'<unread_rule name="([^"]+)"', out))
        assert "late-path-rule" not in named, "the live shape: the ref's rule is one the list counts"
        refs = re.findall(r'<convention_ref [^>]*name="([^"]+)">([^<]*)</convention_ref>', out)
        assert refs, out
        for name, text in refs:
            if text == "full text above":
                continue
            assert "omitted list" not in text or name in named, (name, text)
            assert "list_conventions" in text, (name, text)

    def test_an_emitted_rule_is_still_referenced_as_above(self) -> None:
        shared = self._conv("shared-rule", 50)
        out = _fmt_check({
            "project_conventions": [shared],
            "results": [{"path": "a.py", "conventions": [shared]}],
        })
        assert 'name="shared-rule">full text above' in out
        assert "<omitted" not in out


class TestNotBoundHere:
    """Pointers to knowledge no binding would surface.

    2026-07-27: the Fast Refresh rule was bound to the 13 files its cleanup had
    already FIXED, so `check_conventions_before_editing` on a 14th returned
    nothing about it and an agent re-introduced the defect. Retrieval DID find it
    (rank 6, score 0.708, measured) — what failed was a rule-shape classifier
    that dropped it. So this block classifies nothing: titles out, judgement left
    to the reader.
    """

    _NEAR = [
        {"title": "Fast Refresh hygiene in ui/", "type": "note",
         "score": 0.708, "fqn": "pid::knowledge/note/fr"},
        {"title": "react19-set-state-in-effect", "type": "note",
         "score": 0.722, "fqn": "pid::knowledge/note/r19"},
    ]

    def test_titles_are_surfaced_with_a_way_to_open_them(self) -> None:
        out = _fmt_check(
            {"project_conventions": [], "results": []}, nearby=self._NEAR,
        )
        assert "Fast Refresh hygiene in ui/" in out
        assert "get_knowledge" in out
        assert 'fqn="pid::knowledge/note/fr"' in out

    def test_no_bodies_are_included(self) -> None:
        """Titles only — bodies would cost what the conventions need, and the
        similarity endpoint does not return them anyway."""
        out = _fmt_check(
            {"project_conventions": [], "results": []}, nearby=self._NEAR,
        )
        assert "<entry title=" in out
        assert "</entry>" not in out          # self-closing, no body

    def test_it_makes_no_claim_about_what_these_are(self) -> None:
        """An earlier version asserted "this is a rule" from prose; measured
        against the real corpus that was exactly backwards."""
        out = _fmt_check(
            {"project_conventions": [], "results": []}, nearby=self._NEAR,
        )
        assert "NOT bound to these paths" in out
        assert "<convention " not in out
        assert "<project_convention" not in out

    def test_absent_by_default(self) -> None:
        assert "not_bound_here" not in _fmt_check(
            {"project_conventions": [], "results": []},
        )

    def test_it_survives_a_full_conventions_budget(self) -> None:
        """Its own allowance: conventions are emitted first and on a real rulebook
        would spend everything, which would make this block dead exactly when it
        is needed."""
        out = _fmt_check(
            {
                "project_conventions": [
                    {"name": f"c{i}", "severity": "must", "description": "y" * 9_000}
                    for i in range(12)
                ],
                "results": [],
            },
            nearby=self._NEAR,
        )
        assert "<omitted" in out                       # conventions overflowed…
        assert "Fast Refresh hygiene in ui/" in out    # …and the pointer survived

    def test_the_block_is_bounded(self) -> None:
        flood = [
            {"title": f"entry-{i}" + "x" * 200, "type": "note", "score": 0.6,
             "fqn": f"pid::k/{i}"}
            for i in range(50)
        ]
        out = _fmt_check(
            {"project_conventions": [], "results": []}, nearby=flood,
        )
        assert len(out) < 6_000


class TestFileKindQuery:
    def test_it_describes_the_file_kind_not_the_change(self) -> None:
        """Measured: folding the intent in buries the structural entries."""
        q = _file_kind_query(["ui/src/features/workspace/components/NewTaskDialog.tsx"])
        assert "a React component file" in q
        assert "its exports" in q

    def test_an_unknown_extension_degrades_gracefully(self) -> None:
        """Completeness of the extension map is NOT required for correctness."""
        assert "a source file at Makefile.frob" in _file_kind_query(["Makefile.frob"])

    def test_no_paths_no_query(self) -> None:
        assert _file_kind_query([]) == ""


class TestNearbyRetrieval:
    @pytest.mark.asyncio
    async def test_it_skips_entries_already_delivered_bound(self) -> None:
        class _Client:
            asked_bar = ""
            asked_line: ReaderLine | None = None

            async def find_similar_knowledge(
                self, project_id: str, query: str, *, limit: int, bar: str, line: ReaderLine,
            ) -> dict:
                self.asked_bar = bar
                self.asked_line = line
                return {"results": [
                    {"title": "Fast Refresh hygiene in ui/", "type": "note",
                     "score": 0.7, "fqn": "f1"},
                    {"title": "Already bound", "type": "note",
                     "score": 0.8, "fqn": "f2"},
                ]}

        # The result in the gateway's own shape, built by its response model: this test once handed
        # the exclusion `results[].knowledge`, a field no producer emitted, and passed while the
        # exclusion was empty on every real call. The whole road is driven end to end in
        # tests/unit/test_contracts/test_a_bound_entry_is_never_called_unbound.py.
        from api_gateway.schemas.enforcement import (
            CheckConventionsResponse,
            ConventionCheckResultSchema,
        )

        result = CheckConventionsResponse(results=[
            ConventionCheckResultSchema(path="x.tsx", bound_knowledge_fqns=["f2"]),
        ]).model_dump()
        client = _Client()
        on_x = ReaderLine(branch="feat/x")
        out = await _retrieve_nearby_knowledge(client, "pid", ["x.tsx"], result, line=on_x)
        assert client.asked_line == on_x, "the net searched every branch instead of the reader's line"
        assert [e["title"] for e in out] == ["Fast Refresh hygiene in ui/"]
        assert client.asked_bar == "relevance", (
            "the net asks whether an entry bears on these files, not whether it is a duplicate"
        )

    @pytest.mark.asyncio
    async def test_a_retrieval_failure_never_fails_the_check(self) -> None:
        class _Boom:
            async def find_similar_knowledge(self, *a: object, **k: object) -> dict:  # noqa: PLR6301
                msg = "qdrant down"
                raise RuntimeError(msg)

        assert await _retrieve_nearby_knowledge(
            _Boom(), "pid", ["x.tsx"], {"results": []}, line=NO_LINE,
        ) == []

    @pytest.mark.asyncio
    async def test_no_paths_means_no_call(self) -> None:
        class _NeverCalled:
            async def find_similar_knowledge(self, *a: object, **k: object) -> dict:  # noqa: PLR6301
                raise AssertionError("must not be called")

        assert await _retrieve_nearby_knowledge(
            _NeverCalled(), "pid", [], {"results": []}, line=NO_LINE,
        ) == []


class TestFmtSimilarCarriesDegradation:
    """The last hop of AF-74: a marker that reaches the renderer must reach the agent.

    `find_similar_implementations` is documented as the call to make INSTEAD of inventing
    a pattern. An empty `<similar_implementations>` therefore reads as licence to invent,
    and that reading has to be blocked by words rather than by a status code.
    """

    _MARKER = {
        "kind": "similar_code",
        "target": "payment retry",
        "detail": "connection refused",
    }

    def test_the_banner_is_rendered_above_the_content(self) -> None:
        xml = _fmt_similar({
            "total_searched": 0, "results": [], "degraded": [self._MARKER],
        })

        assert "<degraded" in xml
        assert "INCOMPLETE" in xml
        assert 'kind="similar_code"' in xml
        assert xml.index("<degraded") < xml.index("</similar_implementations>")

    def test_a_partial_answer_keeps_both_the_hits_and_the_banner(self) -> None:
        """The half that arrived is still worth answering; the half that did not is named."""
        xml = _fmt_similar({
            "total_searched": 1,
            "results": [{
                "fqn": _RAW_CLASS, "node_type": "Class", "file_path": "x.py", "score": 0.9,
            }],
            "degraded": [{
                "kind": "knowledge_enrichment", "target": "x", "detail": "boom",
            }],
        })

        assert _CLEAN_CLASS in xml
        assert 'kind="knowledge_enrichment"' in xml

    def test_a_healthy_answer_has_no_banner(self) -> None:
        """The control case — a banner on every answer becomes furniture."""
        xml = _fmt_similar({"total_searched": 1, "results": [], "degraded": []})

        assert "<degraded" not in xml

    def test_the_banner_is_rendered_exactly_once(self) -> None:
        """Two authors added it to the same formatter on the same day (observed live).

        `_fmt_similar` grew a second `fmt_degraded` call while a parallel change added one
        at the top, and the tool answered with the banner printed TWICE — a warning that
        looks like two separate failures of the same section. Counting it is the only way
        the next such collision fails here instead of on a screen.
        """
        xml = _fmt_similar({
            "total_searched": 0, "results": [], "degraded": [self._MARKER],
        })

        assert xml.count("<degraded") == 1, "the incompleteness banner was rendered twice"
