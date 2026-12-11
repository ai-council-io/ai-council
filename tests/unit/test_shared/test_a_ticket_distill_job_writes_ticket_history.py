"""An entry the ticket-distill job writes is ticket history, said by the token it writes with (KC-D7).

The job's token names the job (`mint_ticket_distill_token`, ``job=TICKET_DISTILL_JOB``), so the write
path can stamp the entry's provenance from it — no tag the model writes, and no reconciliation that
runs later and only for the notes a run reported. Review does not check ticket history against the
current code (R-KR-46), so this one rule decides what review never takes.

WHAT TURNS THESE RED: the job no longer mapped to its provenance; another writer — a person, the
knowledge reviewer, an unknown job — claimed as ticket history; the graph's provenance vocabulary
spelling the word differently from this rule.
"""

from __future__ import annotations

import pytest
from ai_council_shared.agent_job_contract import (
    TICKET_DISTILL_JOB,
    TICKET_HISTORY_PROVENANCE,
    provenance_source_for_job,
)
from graph_service.domain.provenance import KNOWN_SOURCES, SOURCE_DISTILL

pytestmark = pytest.mark.requirement("R-KR-46")


def test_the_ticket_distill_job_writes_ticket_history() -> None:
    assert provenance_source_for_job(TICKET_DISTILL_JOB) == TICKET_HISTORY_PROVENANCE


@pytest.mark.parametrize("job", ["", "knowledge_review", "branch_name", "a-job-nobody-named"])
def test_any_other_writer_claims_no_provenance(job: str) -> None:
    assert provenance_source_for_job(job) == "", (
        "an empty source lets graph-service record the writer as a session — anything else would "
        "file a person's entry as ticket history and take it out of review"
    )


def test_the_graph_knows_the_word_the_rule_writes() -> None:
    assert SOURCE_DISTILL == TICKET_HISTORY_PROVENANCE
    assert TICKET_HISTORY_PROVENANCE in KNOWN_SOURCES, (
        "a source graph-service does not know is stored as 'unknown', and review would take the entry"
    )
