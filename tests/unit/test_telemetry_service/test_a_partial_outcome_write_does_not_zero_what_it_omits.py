"""A partial outcome write must not overwrite the columns it says nothing about (AF-374).

`update_rework_rate` runs 24 hours after the outcome row is stored, and it sends a
`SessionOutcome` carrying four fields. proto3 scalars have no presence, so that message also
carries `smells_after=0`, `total_mcp_calls=0` and every other default — indistinguishable,
at the receiver, from a measurement of zero. The upsert then writes them over the smell delta
the evaluation stored the day before.

The call site's comment asserted the opposite ("existing fields are preserved"), and no test
contradicted it, because every test drove the converter with a fully-populated message.

These tests run the real converter over the real repository payload rule. The wipe cannot be
demonstrated from the live table — every row there carries `smells_after=0` in both buckets,
so the data gives the same answer whichever way the code behaves. It is a property of the
code, so it is pinned at the code.
"""
from __future__ import annotations

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.telemetry.v1 import SessionOutcome as ProtoSessionOutcome
from ai_council_telemetry.grpc_handlers.converters import session_outcome_to_row

_MEASURED_AT = Timestamp(seconds=1_770_000_000)


def _rework_only() -> ProtoSessionOutcome:
    """Exactly what `update_rework_rate` sends: four fields set, fourteen defaulted."""
    return ProtoSessionOutcome(
        session_id="sess-1",
        files_touched_again_24_h=["src/a.py"],
        rework_rate=0.5,
        rework_denominator=2,
        measured_at=_MEASURED_AT,
    )


class TestTheMaskDecidesWhatIsWritten:
    def test_an_unmasked_partial_message_carries_every_default(self) -> None:
        """The defect, stated as a fact about the message rather than about the table.

        This is what the receiver saw before the mask existed: a request meaning "record the
        rework rate" and carrying, indistinguishably, "the session introduced no smells and
        made no tool calls".
        """
        row = session_outcome_to_row(_rework_only())

        assert row["smells_after"] == 0
        assert row["total_mcp_calls"] == 0
        assert row["reanalysis_duration_ms"] == 0

    def test_a_masked_write_omits_the_columns_it_does_not_claim(self) -> None:
        row = session_outcome_to_row(
            _rework_only(),
            ["files_touched_again_24h", "rework_rate", "rework_denominator"],
        )

        assert "smells_after" not in row, (
            "a key absent from the payload is neither inserted nor updated; a key present "
            "with value 0 overwrites whatever the evaluation measured"
        )
        assert "total_mcp_calls" not in row
        assert row["rework_rate"] == 0.5
        assert row["rework_denominator"] == 2

    def test_identity_and_clock_travel_on_every_write(self) -> None:
        """Without these two the masked row cannot be upserted at all."""
        row = session_outcome_to_row(_rework_only(), ["rework_rate"])

        assert row["session_id"] == "sess-1"
        assert row["measured_at"] is not None

    def test_an_empty_mask_still_means_all_of_them(self) -> None:
        """The complete write — the hourly evaluation — is unchanged by this field."""
        full = session_outcome_to_row(_rework_only())
        assert len(full) == len(session_outcome_to_row(_rework_only(), []))

    def test_a_misspelled_field_is_refused_rather_than_ignored(self) -> None:
        """Silently dropping it would drop the one column the request existed to write."""
        with pytest.raises(ValueError, match="rework_ratio"):
            session_outcome_to_row(_rework_only(), ["rework_ratio"])


class TestAnUnmeasurableRateReachesTheColumnAsNull:
    def test_none_is_not_coerced_to_zero(self) -> None:
        outcome = ProtoSessionOutcome(
            session_id="sess-2",
            rework_rate=None,
            rework_denominator=0,
            measured_at=_MEASURED_AT,
        )

        row = session_outcome_to_row(outcome, ["rework_rate", "rework_denominator"])

        assert row["rework_rate"] is None, (
            "the column is nullable precisely so 'not measurable' is storable; 0.0 is the "
            "healthiest value the rate can take"
        )
        assert row["rework_denominator"] == 0

    def test_a_measured_zero_still_arrives_as_zero(self) -> None:
        """The control: making None survive must not make every rate disappear."""
        outcome = ProtoSessionOutcome(
            session_id="sess-3",
            rework_rate=0.0,
            rework_denominator=7,
            measured_at=_MEASURED_AT,
        )

        row = session_outcome_to_row(outcome, ["rework_rate", "rework_denominator"])

        assert row["rework_rate"] == 0.0
        assert row["rework_denominator"] == 7
