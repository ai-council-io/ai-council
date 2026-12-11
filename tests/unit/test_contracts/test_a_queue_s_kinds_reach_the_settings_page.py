"""Every count of a project's review queue reaches the settings page, and "not said" stays "not said" (KR-27).

The road crosses four hops, each a filter that drops a field it does not name, with no error and no
failing test of its own: graph-service's message, review-service's `KnowledgeQueue`, `AgentWorkQueue`,
the gateway's schema. So the population is read off the producer — `ReviewQueue`, whatever it grows —
and the REAL code of each hop carries it; a count a hop forgets is red here by name. What stays behind
is a decision, and is written down with its reason below.

The other half is the wire. A server older than these fields sends none of them, and a bare `int32`
would read that as 0: «40 entries wait: 0 code tasks, 0 pairs», a sentence nobody measured. So the
counts by kind are `optional` on both messages, and a real encode and decode tells an absent count from
a true zero.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import GetKnowledgeReviewQueueRequest, KnowledgeReviewQueue
from ai_council_proto.ai_council.review.v1 import AgentWorkQueue
from api_gateway.routes.review import _work_queue as gateway_work_queue
from graph_service.domain import claim_review_queue as queue
from graph_service.domain.claim_review_queue import ReviewQueue
from graph_service.servicer import GraphServiceImpl
from review_service.knowledge_measurements import GraphKnowledgeQueues
from review_service.servicer import _work_queue as review_work_queue

PID = "p"

#: What the producer has and the page does not read, with the reason: an undocumented omission is
#: indistinguishable from an oversight.
STAYS_BEHIND = {"paused_at": "the page reads the switch from the project's own settings"}
#: The count the settings contract has its own word for.
PAGE_NAME = {"taken_today": "spent_today"}
#: The counts by kind, which a server older than them does not send.
BY_KIND = ("waiting_code", "waiting_pairs", "taken_today_code", "taken_today_pairs")


def _every_field_its_own_value() -> ReviewQueue:
    """A queue on which a lost, defaulted or swapped field shows: no two counts are alike."""
    values: dict[str, Any] = {}
    for number, field in enumerate(dataclasses.fields(ReviewQueue), start=1):
        values[field.name] = "2026-11-05T00:00:00+00:00" if field.type == "str" else number * 10
    return ReviewQueue(**values)


class _GraphOverTheWire:
    """The real graph servicer behind a stub, its answer encoded and decoded as the wire does it."""

    async def get_knowledge_review_queue(self, request: GetKnowledgeReviewQueueRequest) -> KnowledgeReviewQueue:
        answer = await GraphServiceImpl(repository=object()).get_knowledge_review_queue(request)  # type: ignore[arg-type]
        return KnowledgeReviewQueue().parse(bytes(answer))


async def _on_the_page(produced: ReviewQueue, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    async def read(_repo: object, **_kwargs: Any) -> ReviewQueue:  # noqa: ANN401
        return produced

    monkeypatch.setattr(queue, "knowledge_review_queue", read)
    held = await GraphKnowledgeQueues(_GraphOverTheWire()).of(PID)  # type: ignore[arg-type]
    return gateway_work_queue(review_work_queue(held, 500)).model_dump()


class TestEveryCountReachesThePage:
    async def test_every_field_of_the_producer_arrives_with_its_value(self, monkeypatch: pytest.MonkeyPatch) -> None:
        produced = _every_field_its_own_value()

        page = await _on_the_page(produced, monkeypatch)

        for field in dataclasses.fields(ReviewQueue):
            if field.name in STAYS_BEHIND:
                continue
            name = PAGE_NAME.get(field.name, field.name)
            assert name in page, f"{field.name} of the queue has no field on the page"
            assert page[name] == getattr(produced, field.name), f"{field.name} did not arrive as {name}"

    def test_this_gate_is_about_the_counts_by_kind(self) -> None:
        """The population is derived, so nothing else says the fields of KR-27 are in it."""
        assert set(BY_KIND) <= {field.name for field in dataclasses.fields(ReviewQueue)}

    def test_what_stays_behind_is_still_the_producer_s(self) -> None:
        names = {field.name for field in dataclasses.fields(ReviewQueue)}
        assert set(STAYS_BEHIND) <= names and set(PAGE_NAME) <= names, "a stale reason explains nothing"


class TestNotSaidIsNotZero:
    async def test_a_server_older_than_the_counts_reads_as_not_said(self) -> None:
        older = bytes(KnowledgeReviewQueue(waiting=40, taken_today=7))

        class _Older:
            async def get_knowledge_review_queue(self, _request: object) -> KnowledgeReviewQueue:
                return KnowledgeReviewQueue().parse(older)

        held = await GraphKnowledgeQueues(_Older()).of(PID)  # type: ignore[arg-type]
        page = gateway_work_queue(review_work_queue(held, 500)).model_dump()

        assert (page["waiting"], page["spent_today"]) == (40, 7), "the control: the rest still arrives"
        assert {name: page[name] for name in BY_KIND} == dict.fromkeys(BY_KIND)

    async def test_a_true_zero_is_a_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Control: a queue of pairs alone has no code task, and the page may say so."""
        page = await _on_the_page(
            ReviewQueue(
                waiting=3, probes_waiting=0, taken_today=0, waiting_code=0, waiting_pairs=3,
                taken_today_code=0, taken_today_pairs=0,
            ),
            monkeypatch,
        )

        assert {name: page[name] for name in BY_KIND} == {
            "waiting_code": 0, "waiting_pairs": 3, "taken_today_code": 0, "taken_today_pairs": 0,
        }

    def test_a_queue_with_no_kinds_has_none_on_the_page(self) -> None:
        """Ticket distillation shares the line and has no such split: review-service never sets them."""
        page = gateway_work_queue(AgentWorkQueue(waiting=40, spent_today=6, resets_at="00:00 UTC")).model_dump()

        assert {name: page[name] for name in BY_KIND} == dict.fromkeys(BY_KIND)
