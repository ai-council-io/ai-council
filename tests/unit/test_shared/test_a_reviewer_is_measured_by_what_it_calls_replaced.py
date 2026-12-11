"""The knowledge reviewer is measured by what it calls replaced, per model and per prompt (ADR-195,
KC-2.6, R-KR-20).

Pinned here as pure rules shared by the worker that answers and the service that scores:

* which marks of a verdict say an entry is replaced — only a pair task's «replaces» and «replaced
  by» (KC-2.19) — and that an expected answer is spelled the way the verdict's marks are, project
  prefix or not;
* which model answered a pass, so a measurement made with one is not read as another's;
* the prompt's fingerprint: stable for one code, different when the prompt, the tools or the answer's
  schema change — the identity a measurement counts for.
"""

from __future__ import annotations

import json

import pytest
from ai_council_shared.knowledge_review import (
    KNOWLEDGE_REVIEW_ALLOWED_TOOLS,
    knowledge_review_output_schema,
    knowledge_review_prompt_identity,
    prompt_identity_of,
    replacement_action,
    replacement_actions,
    reviewer_model,
)

pytestmark = pytest.mark.requirement("R-KR-20")

PID = "11111111-2222-3333-4444-555555555555"


def _pair(relation: str, other: str) -> str:
    """A stored pair verdict, as `verdict_json` writes it."""
    return json.dumps({
        "form": "pair", "entry_fqn": f"{PID}::knowledge/note/x", "other_entry_fqn": other,
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "",
        "divergence": "", "relation": relation, "what": "w",
        "grounds": [{"source": "other_entry", "ref": "", "quote": "q"}], "checked_symbols": [],
    })


def _outdated() -> str:
    return json.dumps({
        "form": "code", "entry_fqn": f"{PID}::knowledge/note/x", "other_entry_fqn": "",
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description",
        "still_holds": "no", "divergence": "direct_contradiction", "relation": "", "what": "w",
        "grounds": [{"source": "diff", "ref": "", "quote": "q"}], "checked_symbols": [],
    })


@pytest.mark.parametrize(("relation", "replaced"), [
    ("replaced_by", {"superseded_by knowledge/decision/a"}),
    ("replaces", {"supersedes knowledge/decision/a"}),
    ("disputes", set()),
    ("alongside", set()),
])
def test_replaced_is_what_replaces_and_replaced_by_name_and_nothing_else(
    relation: str, replaced: set[str],
) -> None:
    assert replacement_actions(_pair(relation, f"{PID}::knowledge/decision/a")) == replaced


def test_an_outdated_description_of_code_is_not_a_replacement() -> None:
    assert replacement_actions(_outdated()) == frozenset()


def test_an_expected_answer_is_spelled_as_the_verdict_names_it() -> None:
    answer = _pair("replaced_by", f"{PID}::knowledge/decision/a")

    assert replacement_action("superseded_by", f"{PID}::knowledge/decision/a") in replacement_actions(answer)
    assert replacement_action("superseded_by", "knowledge/decision/a") in replacement_actions(answer)


def test_an_unreadable_answer_replaces_nothing() -> None:
    assert replacement_actions("") == replacement_actions("{not json") == frozenset()


@pytest.mark.parametrize(("models", "named"), [
    (["claude-sonnet-5"], "claude-sonnet-5"),
    (["claude-opus-5-5"], "claude-opus-5-5"),
    (["claude-opus-5"], "claude-opus-5"),
    (["qwen3-coder-480b"], "qwen3-coder-480b"),
    (["claude-sonnet-5", "claude-haiku-4-5"], "claude-sonnet-5+claude-haiku-4-5"),
    (["claude-sonnet-5", " claude-sonnet-5 "], "claude-sonnet-5"),
    ([], ""),
    ([" "], ""),
])
def test_a_pass_is_named_by_the_model_that_answered_it(models: list[str], named: str) -> None:
    """The model, not its family: Opus 5 and Opus 5.5 are two reviewers, measured apart (R-KR-39)."""
    assert reviewer_model(models) == named


def test_the_prompt_fingerprint_is_stable_for_one_code() -> None:
    first = knowledge_review_prompt_identity()

    assert first == knowledge_review_prompt_identity()
    assert first.startswith("kr-") and len(first) == len("kr-") + 16


def test_the_prompt_fingerprint_moves_with_the_prompt_the_tools_and_the_schema() -> None:
    schema = knowledge_review_output_schema()
    base = prompt_identity_of("the prompt", KNOWLEDGE_REVIEW_ALLOWED_TOOLS, schema)

    assert prompt_identity_of("the prompt.", KNOWLEDGE_REVIEW_ALLOWED_TOOLS, schema) != base
    assert prompt_identity_of("the prompt", KNOWLEDGE_REVIEW_ALLOWED_TOOLS + ",Bash", schema) != base
    assert prompt_identity_of("the prompt", KNOWLEDGE_REVIEW_ALLOWED_TOOLS, {**schema, "x": 1}) != base
