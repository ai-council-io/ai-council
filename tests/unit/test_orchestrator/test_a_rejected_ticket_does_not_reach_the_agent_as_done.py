"""The binding's status classification travels from the row to the queued ticket (ADR-112).

Three hops, and each can lose it silently: the listing that builds `TicketSourceToPoll`, the
decode of the stored text, and the per-ticket verdict. A loss anywhere produces the SAME
prompt the product had before this field existed — a work queue with no verdict — so nothing
downstream reports it. That is why the verdict is asserted on the item the workflow dispatches
rather than on the classifier, which has its own tests.

The classification is applied at SYNC time, not stamped on the graph node, and that is a
decision: the operator edits the mapping and the next sweep must obey it, while the two-tier
change detection deliberately does not re-fetch an unchanged ticket. A stamped lifecycle would
therefore stay wrong until the ticket itself changed in Redmine — the stale-by-construction
shape this project keeps finding.
"""

from __future__ import annotations

import json

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.ticketing.v1 import Ticket
from orchestrator_service.activities.ticket_source_poll import (
    TicketSourceToPoll,
    _build_distill_item,
    _status_mapping_of,
)

_MAPPING = {"12": "rejected", "9": "awaiting_acceptance"}


def _source(mapping_json: str) -> TicketSourceToPoll:
    return TicketSourceToPoll(
        source_id="s1",
        project_id="p1",
        owner_id="u1",
        provider="redmine",
        base_url="https://redmine.example",
        project_identifier="proj",
        status_mapping_json=mapping_json,
    )


def _ticket(status_id: int, *, closed: bool) -> Ticket:
    return Ticket(
        external_id="10704",
        subject="Add a DAG",
        status="Отклонён" if status_id == 12 else "Closed",
        status_id=status_id,
        status_is_closed=closed,
        fingerprint="f",
        updated_on=Timestamp(seconds=1),
    )


class TestWhatTheQueuedTicketCarries:
    def test_a_status_the_operator_called_rejected_is_not_queued_as_done(self) -> None:
        """The founding case. `is_closed` is True for a rejected ticket, so without the
        mapping this item says "done" and the note records a feature nobody built."""
        item = _build_distill_item(
            _ticket(12, closed=True), "graph/fqn", _MAPPING,
        )

        assert item.lifecycle == "rejected"
        assert item.lifecycle_decided_by == "mapping"

    def test_an_unmapped_status_still_carries_a_verdict_marked_as_the_trackers(self) -> None:
        item = _build_distill_item(
            _ticket(77, closed=True), "graph/fqn", _MAPPING,
        )

        assert item.lifecycle == "done"
        assert item.lifecycle_decided_by == "tracker"

    def test_a_ticket_without_a_status_id_carries_no_verdict(self) -> None:
        item = _build_distill_item(_ticket(0, closed=False), "graph/fqn", _MAPPING)

        assert item.lifecycle == ""
        assert item.lifecycle_decided_by == "unknown"

    def test_the_reference_fields_are_untouched(self) -> None:
        """THE CONTROL: the watermark fields the workflow re-supplies when it stamps the
        record `distilled` must not have moved, or a sweep would wipe them."""
        item = _build_distill_item(_ticket(12, closed=True), "graph/fqn", _MAPPING)

        assert (item.external_id, item.subject, item.fingerprint) == (
            "10704", "Add a DAG", "f",
        )
        assert item.graph_fqn == "graph/fqn"
        assert item.updated_on_seconds == 1


class TestWhatTheSweepDecodes:
    def test_the_stored_text_becomes_the_mapping(self) -> None:
        assert _status_mapping_of(_source(json.dumps(_MAPPING))) == _MAPPING

    def test_a_binding_that_classified_nothing_decodes_to_nothing(self) -> None:
        for raw in ("", "{}"):
            assert _status_mapping_of(_source(raw)) == {}

    def test_an_unreadable_row_falls_back_instead_of_failing_the_sweep(self) -> None:
        """A sweep that raised here would stop syncing every ticket of the binding over a
        field whose whole job is a one-word hint. The tracker answers instead, and the
        warning names the source."""
        assert _status_mapping_of(_source("{not json")) == {}

    def test_an_unusable_entry_is_dropped_and_the_rest_survive(self) -> None:
        """The write hop refuses such an entry outright; this is the older-row path, where
        dropping the entry costs one status its classification and dropping the whole
        mapping would cost every status theirs."""
        raw = json.dumps({"12": "rejected", "13": "finished-ish"})

        assert _status_mapping_of(_source(raw)) == {"12": "rejected"}
