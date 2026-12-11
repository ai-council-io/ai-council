"""Why X was chosen, as graph data rather than prose (AM-9.3.a).

Acceptance for the block: the question "why was X chosen" is answered from the graph.

Today that answer exists only inside entry bodies, so it cannot be asked. The shape makes the
rationale an EDGE property, which is what the roadmap means by "edge context":

    (KnowledgeEntry)-[:CHOSE    {reason, valid_from, valid_until}]->(Option {name})
    (KnowledgeEntry)-[:REJECTED {reason, valid_from, valid_until}]->(Option {name})

An `Option` is usually not in the graph at all — the road not taken has no code by definition —
so it gets its own label rather than trying to point at an entity that does not exist.

## Why this block goes first (ADR-063)

It is where `valid_until` gets exercised on edges whose supersession is an EXPLICIT authorial
act. A later decision superseding an earlier one is something the author states; nothing has to
be inferred from a diff. Failure is safe: not recording that you supersede leaves "no data",
never "wrong data".

## Time is on the base line only

Per ADR-063(a) these edges carry no branch dimension. Their history is the history of one line.
"""

from __future__ import annotations

import pytest
from graph_service.domain.decision_options import (
    NO_REASON_RECORDED,
    DecisionRationale,
    OptionChoice,
    RationaleError,
    build_rationale,
    explain_choice,
    parse_rationale_payload,
    summarise_option_rows,
    supersede_choice,
)

_T1 = "2026-01-01T00:00:00Z"
_T2 = "2026-06-01T00:00:00Z"


class TestBuildingARationale:
    def test_a_choice_with_rejected_alternatives(self) -> None:
        rationale = build_rationale(
            chosen="Temporal",
            reason="durable timers and replay we can test",
            rejected=[("dramatiq", "no durable timers"), ("Celery", "no replay")],
            at=_T1,
        )
        assert isinstance(rationale, DecisionRationale)
        assert rationale.chosen.name == "Temporal"
        assert rationale.chosen.reason == "durable timers and replay we can test"
        assert [r.name for r in rationale.rejected] == ["Celery", "dramatiq"]

    def test_rejected_alternatives_are_sorted_so_the_answer_is_stable(self) -> None:
        rationale = build_rationale(
            chosen="X", reason="because", rejected=[("z", "no"), ("a", "no")], at=_T1,
        )
        assert [r.name for r in rationale.rejected] == ["a", "z"]

    def test_a_choice_needs_no_rejected_alternatives(self) -> None:
        """Recording only "we chose X because Y" is already worth more than prose."""
        rationale = build_rationale(chosen="X", reason="because", rejected=[], at=_T1)
        assert rationale.rejected == ()

    def test_every_edge_carries_the_instant_it_became_valid(self) -> None:
        rationale = build_rationale(chosen="X", reason="because", rejected=[("y", "no")], at=_T1)
        assert rationale.chosen.valid_from == _T1
        assert rationale.rejected[0].valid_from == _T1
        assert rationale.chosen.valid_until is None


class TestRefusals:
    def test_a_choice_without_a_reason_is_refused(self) -> None:
        """The reason is the entire point; an unreasoned choice is prose with extra steps."""
        with pytest.raises(RationaleError, match="reason"):
            build_rationale(chosen="X", reason="   ", rejected=[], at=_T1)

    def test_a_choice_without_a_name_is_refused(self) -> None:
        with pytest.raises(RationaleError, match="chosen"):
            build_rationale(chosen="", reason="because", rejected=[], at=_T1)

    def test_the_same_option_cannot_be_both_chosen_and_rejected(self) -> None:
        """A contradiction stored as data would be answered back as a contradiction."""
        with pytest.raises(RationaleError, match="both"):
            build_rationale(
                chosen="Temporal", reason="because",
                rejected=[("Temporal", "no")], at=_T1,
            )

    def test_the_comparison_ignores_case_and_surrounding_space(self) -> None:
        """`Temporal` and ` temporal ` are the same option to a reader, so also here."""
        with pytest.raises(RationaleError, match="both"):
            build_rationale(
                chosen="Temporal", reason="because",
                rejected=[(" temporal ", "no")], at=_T1,
            )

    def test_a_duplicate_rejected_option_is_refused_rather_than_silently_merged(self) -> None:
        with pytest.raises(RationaleError, match="twice"):
            build_rationale(
                chosen="X", reason="because",
                rejected=[("y", "one reason"), ("Y", "another reason")], at=_T1,
            )

    def test_a_rejected_option_without_a_name_is_refused(self) -> None:
        with pytest.raises(RationaleError, match="name"):
            build_rationale(chosen="X", reason="because", rejected=[("", "no")], at=_T1)


class TestARejectedOptionMayLackAReason:
    """Forcing a reason on every rejection invites junk reasons, so absence is allowed —
    but it must be DISTINGUISHABLE, the same lesson as AM-10.1's `recorded`."""

    def test_it_is_accepted(self) -> None:
        rationale = build_rationale(
            chosen="X", reason="because", rejected=[("y", "")], at=_T1,
        )
        assert rationale.rejected[0].reason == ""

    def test_the_explanation_says_so_rather_than_showing_a_blank(self) -> None:
        rationale = build_rationale(
            chosen="X", reason="because", rejected=[("y", "")], at=_T1,
        )
        answer = explain_choice(rationale)
        assert NO_REASON_RECORDED in answer
        assert "  " not in answer.replace("\n", " ").strip(), "a blank reason leaked through"


class TestExplainingTheChoice:
    def test_the_answer_names_the_choice_its_reason_and_what_was_rejected(self) -> None:
        rationale = build_rationale(
            chosen="Temporal",
            reason="durable timers",
            rejected=[("dramatiq", "no durable timers")],
            at=_T1,
        )
        answer = explain_choice(rationale)
        assert "Temporal" in answer
        assert "durable timers" in answer
        assert "dramatiq" in answer

    def test_a_superseded_choice_is_reported_as_history_not_as_the_answer(self) -> None:
        """The dangerous wrong answer is presenting a retired decision as current."""
        rationale = build_rationale(chosen="X", reason="because", rejected=[], at=_T1)
        retired = supersede_choice(rationale, at=_T2, by="a later decision")
        answer = explain_choice(retired)
        assert "no longer" in answer.lower() or "superseded" in answer.lower()


class TestSupersession:
    """ADR-063: an explicit authorial act, and history is never rewritten."""

    def test_it_closes_the_validity_interval_rather_than_deleting(self) -> None:
        rationale = build_rationale(chosen="X", reason="because", rejected=[("y", "no")], at=_T1)
        retired = supersede_choice(rationale, at=_T2, by="ADR-099")
        assert retired.chosen.valid_from == _T1, "history must not be rewritten"
        assert retired.chosen.valid_until == _T2
        assert retired.superseded_by == "ADR-099"

    def test_the_rejected_edges_are_closed_too(self) -> None:
        """They described the same moment; leaving them open would date them wrongly."""
        rationale = build_rationale(chosen="X", reason="because", rejected=[("y", "no")], at=_T1)
        retired = supersede_choice(rationale, at=_T2, by="ADR-099")
        assert retired.rejected[0].valid_until == _T2

    def test_superseding_twice_keeps_the_first_instant(self) -> None:
        """Supersession happened once; a second call must not move the record."""
        rationale = build_rationale(chosen="X", reason="because", rejected=[], at=_T1)
        once = supersede_choice(rationale, at=_T2, by="ADR-099")
        twice = supersede_choice(once, at="2026-12-01T00:00:00Z", by="ADR-100")
        assert twice.chosen.valid_until == _T2
        assert twice.superseded_by == "ADR-099"

    def test_a_live_rationale_reports_itself_as_current(self) -> None:
        rationale = build_rationale(chosen="X", reason="because", rejected=[], at=_T1)
        assert rationale.is_current is True
        assert supersede_choice(rationale, at=_T2, by="ADR-099").is_current is False

    def test_superseding_at_an_instant_before_the_choice_is_refused(self) -> None:
        """A decision cannot be retired before it was made; that inverts the interval."""
        rationale = build_rationale(chosen="X", reason="because", rejected=[], at=_T2)
        with pytest.raises(RationaleError, match="before"):
            supersede_choice(rationale, at=_T1, by="ADR-099")


class TestTheEdgeShapeIsWhatGetsStored:
    """The properties a writer must persist, kept in one place so the cypher cannot drift."""

    def test_an_option_choice_renders_its_edge_properties(self) -> None:
        choice = OptionChoice(name="X", reason="because", valid_from=_T1)
        props = choice.edge_properties()
        assert props["reason"] == "because"
        assert props["valid_from"] == _T1
        assert "valid_until" not in props, "an open interval stores no end, not a null"

    def test_a_closed_interval_renders_its_end(self) -> None:
        choice = OptionChoice(name="X", reason="because", valid_from=_T1, valid_until=_T2)
        assert choice.edge_properties()["valid_until"] == _T2


class TestParsingTheWirePayload:
    """AM-9.3.b: the rationale arrives as a JSON string, following `cited_files`' idiom.

    A MALFORMED rationale is refused rather than dropped. The author meant to record
    something; silently ignoring it loses their work and they find out months later, when the
    graph cannot answer a question they believe they answered.
    """

    def test_a_full_payload_parses(self) -> None:
        payload = (
            '{"chosen": {"name": "Temporal", "reason": "durable timers"}, '
            '"rejected": [{"name": "dramatiq", "reason": "no durable timers"}]}'
        )
        rationale = parse_rationale_payload(payload, at=_T1)
        assert rationale is not None
        assert rationale.chosen.name == "Temporal"
        assert rationale.rejected[0].name == "dramatiq"

    def test_a_choice_without_rejected_alternatives_parses(self) -> None:
        rationale = parse_rationale_payload(
            '{"chosen": {"name": "X", "reason": "because"}}', at=_T1,
        )
        assert rationale is not None
        assert rationale.rejected == ()

    def test_absence_means_no_rationale_not_an_error(self) -> None:
        """Almost every entry has none, and that must stay the cheap default."""
        for empty in ("", "   ", "{}", "null"):
            assert parse_rationale_payload(empty, at=_T1) is None

    def test_malformed_json_is_refused(self) -> None:
        with pytest.raises(RationaleError, match="JSON"):
            parse_rationale_payload("{not json", at=_T1)

    def test_a_payload_that_is_not_an_object_is_refused(self) -> None:
        with pytest.raises(RationaleError, match="object"):
            parse_rationale_payload('["Temporal"]', at=_T1)

    def test_rejected_alternatives_without_a_choice_are_refused(self) -> None:
        """"We rejected these" with nothing chosen cannot answer "why X"."""
        with pytest.raises(RationaleError, match="chosen"):
            parse_rationale_payload(
                '{"rejected": [{"name": "dramatiq", "reason": "no"}]}', at=_T1,
            )

    def test_a_rejected_entry_that_is_not_an_object_is_refused(self) -> None:
        with pytest.raises(RationaleError, match="object"):
            parse_rationale_payload(
                '{"chosen": {"name": "X", "reason": "y"}, "rejected": ["dramatiq"]}', at=_T1,
            )

    def test_a_missing_reason_key_reads_as_no_reason_recorded(self) -> None:
        """For a REJECTED option only — the choice still needs its reason."""
        rationale = parse_rationale_payload(
            '{"chosen": {"name": "X", "reason": "y"}, "rejected": [{"name": "z"}]}', at=_T1,
        )
        assert rationale is not None
        assert rationale.rejected[0].reason == ""

    def test_the_validation_from_build_rationale_still_applies(self) -> None:
        """Parsing must not become a second, laxer door into the same data."""
        with pytest.raises(RationaleError, match="both"):
            parse_rationale_payload(
                '{"chosen": {"name": "X", "reason": "y"}, '
                '"rejected": [{"name": "x", "reason": "no"}]}',
                at=_T1,
            )

    def test_the_server_stamps_the_instant_not_the_caller(self) -> None:
        """A client-supplied `valid_from` would let a caller backdate history."""
        rationale = parse_rationale_payload(
            '{"chosen": {"name": "X", "reason": "y"}, "valid_from": "1999-01-01T00:00:00Z"}',
            at=_T1,
        )
        assert rationale is not None
        assert rationale.chosen.valid_from == _T1


class TestSummarisingWhoChoseAnOption:
    """AM-9.3.b: "why was X chosen" is asked by OPTION NAME, not by entry FQN.

    A reader who wants to know why Temporal was picked knows "Temporal" — not the FQN of the
    decision that picked it. So the answer is assembled from rows keyed by option name, and
    this pure step is where the honest distinctions live.
    """

    def _row(self, **kw: object) -> dict[str, object]:
        base: dict[str, object] = {
            "entry_fqn": "proj::knowledge/decision/abc",
            "title": "Orchestration",
            "kind": "CHOSE",
            "reason": "durable timers",
            "valid_from": _T1,
            "valid_until": None,
        }
        base.update(kw)
        return base

    def test_a_chosen_option_reports_the_decision_that_chose_it(self) -> None:
        answer = summarise_option_rows([self._row()], option="Temporal")
        assert answer["option"] == "Temporal"
        assert answer["chosen_by"][0]["title"] == "Orchestration"
        assert answer["chosen_by"][0]["reason"] == "durable timers"

    def test_a_rejected_option_reports_who_rejected_it_and_why(self) -> None:
        """As valuable as the choice: "why NOT Kafka" is the question people actually ask."""
        answer = summarise_option_rows(
            [self._row(kind="REJECTED", reason="no durable timers")], option="dramatiq",
        )
        assert answer["chosen_by"] == []
        assert answer["rejected_by"][0]["reason"] == "no durable timers"

    def test_the_same_option_can_be_chosen_here_and_rejected_there(self) -> None:
        """The reason lives on the edge precisely so this is representable."""
        answer = summarise_option_rows(
            [
                self._row(title="Orchestration", kind="CHOSE", reason="fits"),
                self._row(title="Job queue", kind="REJECTED", reason="too heavy"),
            ],
            option="Temporal",
        )
        assert [c["title"] for c in answer["chosen_by"]] == ["Orchestration"]
        assert [r["title"] for r in answer["rejected_by"]] == ["Job queue"]

    def test_a_superseded_edge_goes_to_history_not_to_the_answer(self) -> None:
        """A retired choice presented as current is the answer a reader acts on wrongly."""
        answer = summarise_option_rows(
            [self._row(valid_until="2026-06-01T00:00:00Z")], option="Temporal",
        )
        assert answer["chosen_by"] == []
        assert answer["history"][0]["valid_until"] == "2026-06-01T00:00:00Z"

    def test_no_rows_is_a_stated_absence_not_an_empty_success(self) -> None:
        """"Nobody recorded a decision about X" and "X was never considered" read alike,
        so the answer says which it is rather than returning silence."""
        answer = summarise_option_rows([], option="Kafka")
        assert answer["found"] is False
        assert "Kafka" in answer["summary"]

    def test_a_blank_reason_renders_as_not_recorded(self) -> None:
        answer = summarise_option_rows(
            [self._row(kind="REJECTED", reason="")], option="dramatiq",
        )
        assert answer["rejected_by"][0]["reason"] == NO_REASON_RECORDED
