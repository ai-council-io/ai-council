"""Binding conditions are validated, never silently discarded.

Two silent-input-loss defects, both hit live on 2026-07-24 while creating a
convention:

1. ``BindingConditions`` is a pydantic model with ``conditions`` defaulting to
   an empty list, and pydantic ignores unknown keys by default. A body written
   in the short form the docs advertised — ``{"fqn_match": "..."}`` — therefore
   validated cleanly into ``{"operator": "AND", "conditions": []}``: the
   author's patterns vanished, the convention was stored with no conditions at
   all, and nothing anywhere said so. The same hole swallows a plain typo
   (``patern``, ``labels_``).
2. Binding conditions are only ever evaluated for ``scope="entity"``
   (``_run_initial_binding`` and the rebind Cypher both filter on it), so
   conditions supplied alongside ``scope="project"`` are dead weight the API
   accepted without a word.

Bodies are fed through ``model_validate`` — the same path FastAPI takes for a
JSON request — rather than the constructor.
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway.schemas.conventions import ConventionCreate, ConventionUpdate
from pydantic import ValidationError


def _canonical() -> dict[str, Any]:
    return {
        "operator": "OR",
        "conditions": [{"type": "fqn_match", "pattern": "graph_service/repository.py"}],
    }


def _create(**overrides: Any) -> dict[str, Any]:
    return {"name": "r", "description": "d", **overrides}


class TestUnknownKeysRejected:
    def test_short_form_is_rejected_not_silently_emptied(self) -> None:
        """The exact shape that lost its conditions in production."""
        with pytest.raises(ValidationError) as exc:
            ConventionCreate.model_validate(
                _create(binding_conditions={"fqn_match": "graph_service/repository.py"}),
            )
        assert "fqn_match" in str(exc.value)

    def test_typo_in_a_condition_key_is_rejected(self) -> None:
        with pytest.raises(ValidationError) as exc:
            ConventionCreate.model_validate(_create(binding_conditions={
                "operator": "OR",
                "conditions": [{"type": "fqn_match", "patern": "x"}],
            }))
        assert "patern" in str(exc.value)

    def test_canonical_form_still_validates(self) -> None:
        body = ConventionCreate.model_validate(
            _create(binding_conditions=_canonical()),
        )
        assert body.binding_conditions is not None
        assert body.binding_conditions.model_dump(mode="json") == _canonical()

    def test_a_typo_in_the_kind_is_rejected_not_skipped_by_the_engine(self) -> None:
        """The flat model took any `type`; graph-service then skipped the condition with a log
        line, and the rule bound less than its author wrote."""
        with pytest.raises(ValidationError) as exc:
            ConventionCreate.model_validate(_create(binding_conditions={
                "conditions": [{"type": "fqn_matchh", "pattern": "x"}],
            }))
        assert "fqn_match" in str(exc.value)

    def test_update_rejects_unknown_keys_too(self) -> None:
        with pytest.raises(ValidationError):
            ConventionUpdate.model_validate({"binding_conditions": {"fqn_match": "x"}})


class TestConditionsRequireEntityScope:
    def test_project_scope_with_conditions_is_rejected(self) -> None:
        """Conditions are never evaluated for a project-scope rule; accepting
        them lets the author believe in a binding that will never happen."""
        with pytest.raises(ValidationError) as exc:
            ConventionCreate.model_validate(
                _create(scope="project", binding_conditions=_canonical()),
            )
        message = str(exc.value)
        assert "scope" in message
        assert "entity" in message

    def test_project_scope_without_conditions_is_fine(self) -> None:
        body = ConventionCreate.model_validate(_create(scope="project"))
        assert body.binding_conditions is None

    def test_entity_scope_with_conditions_is_fine(self) -> None:
        body = ConventionCreate.model_validate(
            _create(scope="entity", binding_conditions=_canonical()),
        )
        assert body.binding_conditions is not None

    def test_empty_condition_list_is_rejected(self) -> None:
        """An empty list is the shape a swallowed short form used to produce —
        it must not be a valid way to say "bind to nothing"."""
        with pytest.raises(ValidationError):
            ConventionCreate.model_validate(
                _create(binding_conditions={"operator": "AND", "conditions": []}),
            )

    def test_update_rejects_project_scope_with_conditions(self) -> None:
        with pytest.raises(ValidationError):
            ConventionUpdate.model_validate(
                {"scope": "project", "binding_conditions": _canonical()},
            )


class TestARuleThatReachesNobodyIsRefusedAtCreation:
    """Every scope has exactly one way to bind, and a rule without it reaches no one.

    `path` without globs was refused (ADR-111) and `project` with conditions was refused
    (2026-07-24). The two pairings beside them were stored in silence: an `entity` rule with no
    conditions — `scope` defaults to entity, so this is what an author who forgot the conditions
    gets — and a `path` rule carrying conditions nobody evaluates.
    """

    def test_an_entity_rule_without_conditions_is_refused(self) -> None:
        with pytest.raises(ValidationError) as exc:
            ConventionCreate.model_validate(_create())
        message = str(exc.value)
        assert "scope='path'" in message
        assert "scope='project'" in message

    def test_a_path_rule_with_conditions_is_refused(self) -> None:
        with pytest.raises(ValidationError) as exc:
            ConventionCreate.model_validate(_create(
                scope="path", path_globs=["docs/**"], binding_conditions=_canonical(),
            ))
        assert "scope='entity'" in str(exc.value)

    def test_an_update_naming_only_the_scope_is_not_judged(self) -> None:
        """A partial update cannot see the stored conditions; refusing on a guess would block a
        legitimate edit — so only what the request carries is judged."""
        body = ConventionUpdate.model_validate({"scope": "entity"})
        assert body.scope == "entity"

    def test_an_update_that_carries_both_halves_is_judged(self) -> None:
        with pytest.raises(ValidationError):
            ConventionUpdate.model_validate(
                {"scope": "path", "path_globs": ["docs/**"], "binding_conditions": _canonical()},
            )
