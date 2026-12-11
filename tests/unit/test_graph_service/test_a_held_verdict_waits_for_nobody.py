"""A verdict the project's second opinion did not confirm waits for nobody (KR-32, ADR-195 §6, KC-2.19).

Until KR-32 such a verdict was a proposal: the screen's Proposals tab listed it with an Apply button,
and a person's application was its confirmation. That is the form the owner rejected on 2026-10-14 —
a person made the instrument that settles what the system could not (convention «A mechanism answers
for its own correctness — it never hands a person the job of verifying it»). Now it is HELD: not
applied, with its cause, shown in the journal and counted on System Health, and applied by nobody.

What turns this red: a road that lets anyone apply a held verdict (the applier taking an actor again,
the RPC back on the contract or the servicer); the Marks catalogue's RPC back; a stored ``proposed``
read as anything but held; a held row of the journal that loses what holds it on the wire; an undo
refusal that still tells a person to apply the verdict again.

The behaviour on a real store — no pass applies a held verdict, a newer applied verdict supersedes
it, the journal lists it among the deltas — is `tests/integration/test_a_verdict_is_applied_as_a_delta_neo4j.py`.
"""

from __future__ import annotations

import inspect
import json

from ai_council_proto.ai_council.graph import v1 as graph_proto
from graph_service import claim_review_rpcs, servicer
from graph_service.domain import claim_application, claim_journal, claim_reviews

PID = "11111111-1111-1111-1111-111111111111"


def test_the_applier_takes_no_person() -> None:
    """The only road a person had to a held verdict was `apply_answered_reviews(actor=…)`."""
    assert "actor" not in inspect.signature(claim_application.apply_answered_reviews).parameters
    assert not hasattr(claim_application, "_PERSON_STATES"), "no state is open to a person"


def test_the_contract_has_no_apply_and_no_marks_catalogue() -> None:
    for gone in ("ApplyKnowledgeReviewProposalRequest", "ApplyKnowledgeReviewProposalResponse",
                 "ListKnowledgeClaimsRequest", "ListKnowledgeClaimsResponse", "KnowledgeClaimRow"):
        assert not hasattr(graph_proto, gone), f"{gone} is still on the contract"
    for gone in ("apply_knowledge_review_proposal", "list_knowledge_claims"):
        assert not hasattr(graph_proto.GraphServiceBase, gone), f"the contract still serves {gone}"
        assert not hasattr(servicer.GraphServiceImpl, gone), f"the servicer still serves {gone}"
    assert not hasattr(claim_journal, "claims_on_line"), "the catalogue's reader has no reader left"


def test_held_is_spelled_once_and_the_old_spelling_reads_as_held() -> None:
    assert claim_reviews.APPLICATION_HELD == "held"
    assert claim_application.APPLICATION_HELD is claim_reviews.APPLICATION_HELD
    assert set(claim_reviews.HELD_SPELLINGS) == {"held", "proposed"}, (
        "rows written before KR-32 say `proposed`: a reader that knows only `held` would lose them"
    )
    assert not hasattr(claim_reviews, "APPLICATION_PROPOSED")


def test_a_held_row_of_the_journal_carries_what_holds_it_on_the_wire() -> None:
    reasons = ["the second opinion disagreed — claude-opus-5-5: nothing"]
    row = claim_review_rpcs._claim_delta_row({  # noqa: SLF001 — the wire mapper itself
        "fqn": f"{PID}::claim-review/1", "op": claim_journal.JOURNAL_OP_HELD,
        "entry_fqn": f"{PID}::knowledge/note/e", "request_fqn": f"{PID}::claim-review/1",
        "verdict": json.dumps({"form": "code"}), "applied_at": "2026-10-01T06:00:00+00:00",
        "held_because": reasons,
    })
    applied = claim_review_rpcs._claim_delta_row({"fqn": f"{PID}::claim-delta/a", "op": "add"})  # noqa: SLF001

    assert (row.op, row.held_because, row.before, row.after) == (claim_journal.JOURNAL_OP_HELD, reasons, None, None)
    assert applied.held_because == []


def test_an_undo_refusal_does_not_send_anyone_to_apply_the_verdict_again() -> None:
    words = claim_application.undo_refusal_words("an_undo_is_not_undone")
    assert "apply" not in words.lower(), words


class _Store:
    """The two statements of a journal page, answered as Neo4j may hand rows back after the cut: in
    any order. The page was cut newest first, a tie by key ascending."""

    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows

    async def query(self, cypher: str, **_params: object) -> list[dict[str, object]]:
        if "journal-count" in cypher:
            return [{"n": len(self.rows)}]
        return list(reversed(self.rows))


def _cut_row(at: str, key: str) -> dict[str, object]:
    delta = {"fqn": key, "op": "add", "applied_at": at}
    return {"at": at, "key": key, "delta": delta, "held": None, "entry_title": "", "repo_id": "", "branch": ""}


async def test_a_page_keeps_the_order_it_was_cut_in_a_tie_by_key_ascending() -> None:
    """The applier writes many deltas at one moment, and the page statement cuts a tie by key ascending
    (`ORDER BY at DESC, key`); a page re-sorted with one reversed sort would turn the tie round."""
    cut = [_cut_row("2026-11-06T10:00:01+00:00", f"{PID}::claim-delta/c"),
           _cut_row("2026-11-06T10:00:00+00:00", f"{PID}::claim-delta/a"),
           _cut_row("2026-11-06T10:00:00+00:00", f"{PID}::claim-delta/b")]

    page = await claim_journal.list_claim_deltas(_Store(cut), project_id=PID)  # type: ignore[arg-type]

    assert [row["fqn"] for row in page.rows] == [row["key"] for row in cut]
    assert page.total == len(cut)
