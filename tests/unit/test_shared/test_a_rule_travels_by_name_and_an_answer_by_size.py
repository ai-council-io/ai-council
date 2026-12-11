"""Contract v10 (ADR-169): a rule travels by NAME, and an answer travels only below a size.

Production, 2026-09-25: one review of 270 files started its workflow with a 12 939 026-byte
message and Temporal's gRPC frontend refused it at 4 MiB (``knowledge/note/051d7b47…``). Most of
the weight was rule bodies — every call carried the bodies of every rule reaching its files,
half of them Cyrillic, which Temporal's JSON writes six bytes a character. Two properties close
both legs of the wire by construction, and this file holds their shared halves:

* **by name** — a group names each rule by `staged_rule_name` of its identity
  (``fqn`` and ``content_hash``). The body lives once in the ``review-rules`` staging area, written by
  the orchestrator and read by the host worker, and never enters a Temporal message. The name is
  CONTENT-addressed: an edited rule has a new hash, hence a new name, so a worker can never read
  an old body under a new identity or the reverse;
* **by size** — the worker refuses an answer larger than `REVIEW_REPLY_CAP_BYTES` as Temporal
  will encode it, so one wave of answers stays under the 2 MiB result ceiling whatever the model
  wrote. `review_answer_wire_bytes` is measured against Temporal's own converter below, not
  restated from its documentation.

And the envelope carries the doer's word on what it read (`REVIEW_RULES_READ_KEY`): the number
of rule bodies that reached the prompt, which review-service compares with what it sent.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_CONTRACT_VERSION,
    REVIEW_REPLY_CAP_BYTES,
    REVIEW_RULES_READ_KEY,
    ReviewAnswerEnvelopeError,
    ReviewGroupInput,
    review_answer_wire_bytes,
    unwrap_review_answer,
    wrap_review_answer,
)
from ai_council_shared.staging import (
    ALL_AREAS,
    REVIEW_RULES_AREA,
    slug_segment,
    staged_rule_name,
)
from temporalio.converter import DataConverter

_FQN = "11111111-1111-1111-1111-111111111111::convention/thin-gateway"
_HASH = "a" * 64


class TestARuleIsNamedByItsContent:
    def test_the_name_is_stable_for_one_identity(self) -> None:
        assert staged_rule_name(_FQN, _HASH) == staged_rule_name(_FQN, _HASH)

    def test_an_edited_rule_gets_a_new_name(self) -> None:
        assert staged_rule_name(_FQN, "b" * 64) != staged_rule_name(_FQN, _HASH)

    def test_another_rule_with_the_same_body_gets_another_name(self) -> None:
        assert staged_rule_name(_FQN + "-2", _HASH) != staged_rule_name(_FQN, _HASH)

    def test_the_name_is_one_safe_path_segment(self) -> None:
        name = staged_rule_name(_FQN, _HASH)
        assert slug_segment(name) == name
        assert name.endswith(".md")

    def test_the_area_is_a_declared_staging_area(self) -> None:
        assert REVIEW_RULES_AREA in ALL_AREAS

    def test_a_group_names_its_rules_and_carries_no_body_by_default(self) -> None:
        group = ReviewGroupInput(rule_refs=[staged_rule_name(_FQN, _HASH)])
        assert group.rules == []


class TestTheContractMoved:
    def test_the_version_is_the_one_rules_by_name_arrived_in(self) -> None:
        """A v9 worker decodes a v10 group fine and drops `rule_refs`: it would judge against
        no rules and report an ordinary success. The bump turns that into a refusal."""
        assert AGENT_JOB_CONTRACT_VERSION >= 10  # noqa: PLR2004


class TestTheEnvelopeCarriesWhatWasRead:
    def test_the_count_comes_back(self) -> None:
        answer = unwrap_review_answer(wrap_review_answer("{}", ["m"], rules_read=3))

        assert (answer.reply, answer.answered_by, answer.rules_read) == ("{}", ("m",), 3)

    def test_the_key_is_on_the_wire(self) -> None:
        assert json.loads(wrap_review_answer("{}", [], rules_read=0))[REVIEW_RULES_READ_KEY] == 0

    @pytest.mark.parametrize("value", [None, "3", -1, 2.5, True])
    def test_a_missing_or_malformed_count_is_refused(self, value: object) -> None:
        envelope = json.loads(wrap_review_answer("{}", [], rules_read=0))
        if value is None:
            del envelope[REVIEW_RULES_READ_KEY]
        else:
            envelope[REVIEW_RULES_READ_KEY] = value
        with pytest.raises(ReviewAnswerEnvelopeError):
            unwrap_review_answer(json.dumps(envelope))


class TestAnAnswerIsWeighedAsTemporalWillCarryIt:
    @pytest.mark.parametrize(
        "text",
        ["plain", "Правило: сервисный слой не вызывает репозиторий", 'quote " and \\ slash'],
    )
    def test_the_weight_is_the_converters_own(self, text: str) -> None:
        """Derived from the producer: the helper must agree with `DataConverter.default`,
        because a restated encoding would report a number about itself (Cyrillic costs six
        bytes a character there, one in the helper's naive neighbour ``len(text)``)."""
        wrapped = wrap_review_answer(text, ["m"], rules_read=1)
        payloads = asyncio.run(DataConverter.default.encode([wrapped]))

        assert review_answer_wire_bytes(wrapped) == len(payloads[0].data)

    def test_one_wave_of_capped_answers_fits_the_result_ceiling(self) -> None:
        """Sixteen calls a wave (`REVIEW_CALLS_IN_FLIGHT`), each at the cap, under 2 MiB."""
        from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT

        assert REVIEW_CALLS_IN_FLIGHT * REVIEW_REPLY_CAP_BYTES < 2 * 1024 * 1024


class TestACallIsWeighedAsTemporalWillCarryIt:
    def test_the_weight_is_the_converters_own(self) -> None:
        """Derived from the producer, like the answer's: a call inside the dispatch is a
        dataclass the converter writes as JSON, Cyrillic hunks and all."""
        from ai_council_shared.agent_job_contract import ReviewUnitInput, review_call_wire_bytes

        group = ReviewGroupInput(
            anchor="api",
            units=[ReviewUnitInput(path="api/x.py", operation="modified",
                                   hunks="@@ -1 +1 @@\n-старое\n+новое \"в кавычках\"")],
            rule_refs=[staged_rule_name(_FQN, _HASH)], model="claude-opus-5", language="ru",
        )
        payloads = asyncio.run(DataConverter.default.encode([group]))

        assert review_call_wire_bytes(group) == len(payloads[0].data)

    def test_one_wave_of_capped_calls_fits_the_start_ceiling(self) -> None:
        from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT
        from ai_council_shared.agent_job_contract import REVIEW_CALL_CAP_BYTES

        assert REVIEW_CALLS_IN_FLIGHT * REVIEW_CALL_CAP_BYTES < 2 * 1024 * 1024
