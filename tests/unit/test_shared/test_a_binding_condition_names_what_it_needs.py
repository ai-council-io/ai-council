"""A convention's binding is refused at the door unless it can bind — and the refusal is the fix.

## What was wrong, measured 2026-09-23

A customer's agent had to reverse-engineer `binding_conditions` from three consecutive
refusals. The refusals were accurate and useless: `conditions: Field required;
fqn_match: Extra inputs are not permitted` says what is wrong with the input and nothing
about what right looks like, so every round trip bought one more key of the format.

Two quieter holes sat beside it:

* The gateway's condition model was FLAT — every field optional, `type` a free string. A
  typo in `type`, an `fqn_match` without a `pattern`, a pattern that does not compile, an
  operator that is neither AND nor OR: all accepted, and all then skipped by graph-service's
  `_build_match_cypher` with a log line nobody reads (an unknown operator even turned into OR).
* An `entity` rule with no conditions at all was stored without a word. It binds nothing by
  construction — `binds_nothing` said so in the listing, afterwards, to nobody who was asking.

## What this pins

The shared contract (`ai_council_shared.convention_binding`) is what the gateway validates
with and what the MCP tool publishes as its schema, so the two can no longer disagree about the
format. Every refusal here carries the corrected input or the canonical shape, and the scope
rules refuse every pairing that would store a rule reaching no one.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_shared.convention_binding import (
    CANONICAL_BINDING_EXAMPLE,
    CONDITION_TYPES,
    BindingConditions,
    binding_contract_refusal,
)
from pydantic import ValidationError

#: One well-formed condition of every kind the binding engine evaluates. The set of kinds is
#: checked against the contract below, so a kind added to the contract without an entry here
#: fails by name instead of going untested.
_ONE_OF_EACH: dict[str, dict[str, Any]] = {
    "fqn_match": {"type": "fqn_match", "pattern": "services/api-gateway/src/"},
    "name_match": {"type": "name_match", "pattern": "^create_app$"},
    "node_type_match": {"type": "node_type_match", "labels": ["Class", "PythonModule"]},
    "has_property": {"type": "has_property", "key": "endpoint_type", "value": "rest"},
    "has_smell": {"type": "has_smell", "smell_types": ["god_component"]},
    "has_pattern": {"type": "has_pattern", "pattern_types": ["repository"]},
    "dependency_match": {
        "type": "dependency_match", "pattern": "graph_service", "direction": "incoming",
    },
}


def _refusal(body: object) -> str:
    with pytest.raises(ValidationError) as exc:
        BindingConditions.model_validate(body)
    return str(exc.value)


class TestEveryKindTheEngineEvaluates:
    def test_the_examples_cover_every_kind_the_contract_accepts(self) -> None:
        assert set(_ONE_OF_EACH) == set(CONDITION_TYPES)

    @pytest.mark.parametrize("kind", sorted(_ONE_OF_EACH))
    def test_a_well_formed_condition_of_each_kind_is_accepted(self, kind: str) -> None:
        parsed = BindingConditions.model_validate({"conditions": [_ONE_OF_EACH[kind]]})
        dumped = parsed.model_dump(mode="json")
        assert dumped["conditions"][0]["type"] == kind
        assert dumped["operator"] == "AND"

    def test_the_canonical_example_the_refusals_print_is_itself_accepted(self) -> None:
        """A refusal that prints an example the contract refuses would send the author in a
        circle — the one outcome worse than printing no example at all."""
        BindingConditions.model_validate(json.loads(CANONICAL_BINDING_EXAMPLE))

    def test_what_is_stored_carries_only_the_fields_of_the_kind(self) -> None:
        """The flat model used to store eight keys per condition, seven of them null."""
        parsed = BindingConditions.model_validate({"conditions": [_ONE_OF_EACH["fqn_match"]]})
        assert parsed.model_dump(mode="json")["conditions"][0] == _ONE_OF_EACH["fqn_match"]


class TestTheShortFormIsAnsweredWithTheRewrite:
    def test_the_short_form_is_refused_with_the_canonical_rewrite_of_the_same_input(self) -> None:
        """The first of the customer's three refusals, answered with the whole fix at once."""
        message = _refusal({"fqn_match": "services/api-gateway/src/"})
        assert '"conditions"' in message
        assert '{"type": "fqn_match", "pattern": "services/api-gateway/src/"}' in message

    def test_a_condition_written_without_type_is_answered_with_its_rewrite(self) -> None:
        """The second refusal: the list was right, the condition was not."""
        message = _refusal({"conditions": [{"fqn_match": "services/api-gateway/src/"}]})
        assert '{"type": "fqn_match", "pattern": "services/api-gateway/src/"}' in message

    def test_a_list_field_written_as_one_value_is_rewritten_as_a_list(self) -> None:
        message = _refusal({"node_type_match": "Class"})
        assert '{"type": "node_type_match", "labels": ["Class"]}' in message

    def test_something_that_is_not_an_object_names_the_shape(self) -> None:
        message = _refusal("fqn_match=services/")
        assert '"operator"' in message
        assert '"conditions"' in message


class TestWhatTheEngineWouldSilentlySkipIsRefused:
    def test_an_unknown_kind_is_refused_and_every_known_kind_is_named(self) -> None:
        message = _refusal({"conditions": [{"type": "fqn_matchh", "pattern": "x"}]})
        for kind in CONDITION_TYPES:
            assert kind in message

    def test_a_kind_without_its_required_field_is_refused_by_the_field_name(self) -> None:
        message = _refusal({"conditions": [{"type": "fqn_match"}]})
        assert "pattern" in message

    def test_a_field_of_another_kind_is_refused(self) -> None:
        message = _refusal({"conditions": [
            {"type": "fqn_match", "pattern": "x", "labels": ["Class"]},
        ]})
        assert "labels" in message

    def test_a_pattern_that_does_not_compile_is_refused_with_the_regex_error(self) -> None:
        message = _refusal({"conditions": [{"type": "fqn_match", "pattern": "services/(api"}]})
        assert "services/(api" in message
        assert "regular expression" in message

    def test_a_blank_pattern_is_refused(self) -> None:
        assert "pattern" in _refusal({"conditions": [{"type": "name_match", "pattern": "   "}]})

    def test_an_operator_that_is_neither_and_nor_or_is_refused(self) -> None:
        """`_build_match_cypher` joins with OR for anything that is not AND."""
        message = _refusal({"operator": "ANY", "conditions": [_ONE_OF_EACH["fqn_match"]]})
        assert "AND" in message and "OR" in message

    def test_an_empty_list_is_refused(self) -> None:
        assert "conditions" in _refusal({"operator": "AND", "conditions": []})

    def test_a_list_field_may_not_be_empty(self) -> None:
        assert "labels" in _refusal({"conditions": [{"type": "node_type_match", "labels": []}]})


class TestWhatAnOlderWriterSendsStillPasses:
    def test_a_null_field_of_another_kind_counts_as_absent(self) -> None:
        """Every condition stored through the flat model carries seven nulls, and the UI's edit
        form sends the stored JSON straight back. Refusing a null would lock every existing
        rule against editing; a null says "not supplied", the same rule StoredView reads by."""
        parsed = BindingConditions.model_validate({"conditions": [{
            "type": "fqn_match", "pattern": "x", "labels": None, "key": None, "value": None,
            "smell_types": None, "pattern_types": None, "direction": None,
        }]})
        assert parsed.model_dump(mode="json")["conditions"][0] == {
            "type": "fqn_match", "pattern": "x",
        }

    def test_the_operator_is_read_in_either_case(self) -> None:
        """graph-service upper-cases it, so a lowercase operator always worked; keep it working."""
        parsed = BindingConditions.model_validate(
            {"operator": "or", "conditions": [_ONE_OF_EACH["fqn_match"]]},
        )
        assert parsed.operator == "OR"


class TestAScopeThatWouldReachNoOneIsRefused:
    def test_an_entity_rule_without_conditions(self) -> None:
        """The silent case the customer's agent could not see."""
        refusal = binding_contract_refusal("entity", has_conditions=False, globs=[])
        assert refusal is not None
        # The refusal is the way out: the shape to write, and the two other scopes.
        assert CANONICAL_BINDING_EXAMPLE in refusal
        assert "scope='path'" in refusal
        assert "scope='project'" in refusal

    @pytest.mark.parametrize("scope", ["project", "path"])
    def test_conditions_on_a_scope_that_never_evaluates_them(self, scope: str) -> None:
        refusal = binding_contract_refusal(scope, has_conditions=True, globs=["docs/**"])
        assert refusal is not None
        assert "scope='entity'" in refusal

    def test_a_path_rule_without_globs(self) -> None:
        refusal = binding_contract_refusal("path", has_conditions=False, globs=[])
        assert refusal is not None
        assert "reaches no file" in refusal

    def test_blank_globs_are_no_globs(self) -> None:
        assert binding_contract_refusal("path", has_conditions=False, globs=["  "]) is not None

    @pytest.mark.parametrize("scope", ["entity", "project"])
    def test_globs_on_a_scope_that_never_consults_them(self, scope: str) -> None:
        refusal = binding_contract_refusal(
            scope, has_conditions=scope == "entity", globs=["docs/**"],
        )
        assert refusal is not None
        assert "scope='path'" in refusal

    @pytest.mark.parametrize(
        ("scope", "has_conditions", "globs"),
        [
            ("entity", True, []),
            ("path", False, ["docs/**"]),
            ("project", False, []),
        ],
    )
    def test_each_scope_with_its_own_way_of_binding_is_accepted(
        self, scope: str, has_conditions: bool, globs: list[str],
    ) -> None:
        """The control: a checker that refused everything would pass every test above."""
        assert binding_contract_refusal(scope, has_conditions=has_conditions, globs=globs) is None

    def test_a_partial_update_is_not_judged_on_the_half_it_did_not_send(self) -> None:
        """An update naming only `scope` cannot see the stored conditions, and refusing on a
        guess would block a legitimate edit."""
        assert binding_contract_refusal("entity", has_conditions=None, globs=None) is None
        assert binding_contract_refusal(None, has_conditions=True, globs=None) is None
