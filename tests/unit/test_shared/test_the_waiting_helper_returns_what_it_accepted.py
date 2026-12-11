"""`wait_for_value` returns the reading it accepted, not a later one.

Written after session 0d found the defect by reading a diff whose tests stayed green. Removing
the poll-count budget from `_wait_for_worker_turns` replaced one snapshot with two — a
predicate reading and a return reading — and callers there assert on the EXACT list while the
scenario deliberately produces a duplicate (a deferred turn is re-offered until it can run).

So a race closed by the original loop's accident of shape was reopened one step later, by the
change that fixed a different race. This file makes the shape explicit rather than accidental.

The blocking twins and the file readers hold the same three properties for a test that waits on
what ANOTHER process writes (2026-10-25): the accepted reading is the returned one, the budget is
time and the failure says so, and a record still being written is not a record yet.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tests.waiting import (
    file_text,
    finished_lines,
    json_records,
    wait_for_value,
    wait_for_value_blocking,
    wait_until,
    wait_until_awaited,
    wait_until_blocking,
)


class TestTheAcceptedReadingIsTheReturnedOne:
    @pytest.mark.asyncio
    async def test_a_source_that_grows_after_acceptance_does_not_change_the_answer(
        self,
    ) -> None:
        """The live shape: the list keeps growing while the caller compares it exactly."""
        readings = [["a"], ["a", "b"], ["a", "b", "b"], ["a", "b", "b", "c"]]
        calls = {"n": 0}

        def _read() -> list[str]:
            value = readings[min(calls["n"], len(readings) - 1)]
            calls["n"] += 1
            return value

        got = await wait_for_value(_read, lambda v: "b" in v, "a 'b' to appear")

        assert got == ["a", "b"], (
            "the returned value must be the reading that satisfied the condition; a second "
            f"read after the wait picks up whatever arrived since, here {got}"
        )

    @pytest.mark.asyncio
    async def test_an_already_satisfied_source_is_read_once(self) -> None:
        calls = {"n": 0}

        def _read() -> list[str]:
            calls["n"] += 1
            return ["done"]

        assert await wait_for_value(_read, lambda v: bool(v), "anything") == ["done"]
        assert calls["n"] == 1, f"read {calls['n']} times for an immediate answer"


class TestTheBudgetIsTimeAndSaysSo:
    @pytest.mark.asyncio
    async def test_the_failure_names_what_was_awaited_and_how_long(self) -> None:
        with pytest.raises(AssertionError) as raised:
            await wait_until(lambda: False, "the thing that never happens", budget_s=0.05)

        message = str(raised.value)
        assert "the thing that never happens" in message, (
            f"a reader cannot act on a timeout that does not name its subject; got {message!r}"
        )
        assert "0.05s" in message, (
            "the elapsed budget separates 'never happens' from 'had not happened yet', and "
            f"those lead to opposite repairs; got {message!r}"
        )

    @pytest.mark.asyncio
    async def test_a_condition_true_at_the_last_poll_still_passes(self) -> None:
        """The predicate is asked BEFORE the deadline check — a race a test must not lose."""
        flips = {"n": 0}

        def _ready() -> bool:
            flips["n"] += 1
            return flips["n"] >= 3

        await wait_until(_ready, "a late arrival", budget_s=5.0)

    @pytest.mark.asyncio
    async def test_the_failure_carries_the_last_reading(self) -> None:
        """"Never happened" and "happened differently" lead to different repairs; the reading tells them apart."""
        with pytest.raises(AssertionError) as raised:
            await wait_for_value(lambda: ["file_read"], lambda v: "recall" in v, "a recall", budget_s=0.05)

        assert "['file_read']" in str(raised.value), (
            f"the reading the wait gave up on must travel with the failure; got {raised.value}"
        )


class TestAPredicateWaitSaysWhatItCouldSee:
    """A predicate has no reading to quote, so the caller names the state worth seeing."""

    @pytest.mark.asyncio
    async def test_the_evidence_is_read_when_the_wait_gives_up(self) -> None:
        events = ["start:job-1"]
        with pytest.raises(AssertionError) as raised:
            await wait_until(
                lambda: "end:job-1" in events, "job-1 to end", budget_s=0.05,
                evidence=lambda: {"events": events},
            )

        assert "start:job-1" in str(raised.value), (
            f"the state at the moment of giving up must travel with the failure; got {raised.value}"
        )

    def test_the_blocking_twin_reads_it_too(self) -> None:
        with pytest.raises(AssertionError, match="status=updating"):
            wait_until_blocking(
                lambda: False, "the installer to finish", budget_s=0.05,
                evidence=lambda: "status=updating",
            )

    @pytest.mark.asyncio
    async def test_an_awaited_predicate_is_awaited(self) -> None:
        """A condition only a query can answer — a workflow's own view of its keys."""
        asked = {"n": 0}

        async def _released() -> bool:
            asked["n"] += 1
            return asked["n"] >= 3

        await wait_until_awaited(_released, "the key to be released", budget_s=5.0)
        assert asked["n"] == 3

    @pytest.mark.asyncio
    async def test_an_awaited_predicate_that_never_holds_fails_saying_so(self) -> None:
        async def _never() -> bool:
            return False

        with pytest.raises(AssertionError, match=r"the key to be released.*0\.05s|0\.05s.*the key"):
            await wait_until_awaited(_never, "the key to be released", budget_s=0.05)


class TestTheBlockingTwinsKeepTheSameShape:
    """The same three properties for a test with no event loop — every test that runs a hook."""

    def test_a_source_that_grows_after_acceptance_does_not_change_the_answer(self) -> None:
        readings = [["a"], ["a", "b"], ["a", "b", "c"]]
        calls = {"n": 0}

        def _read() -> list[str]:
            value = readings[min(calls["n"], len(readings) - 1)]
            calls["n"] += 1
            return value

        assert wait_for_value_blocking(_read, lambda v: "b" in v, "a 'b' to appear") == ["a", "b"]

    def test_the_failure_names_what_was_awaited_how_long_and_what_it_last_read(self) -> None:
        with pytest.raises(AssertionError) as raised:
            wait_for_value_blocking(lambda: 7, lambda v: v > 7, "the count to pass seven", budget_s=0.05)

        message = str(raised.value)
        assert "the count to pass seven" in message and "0.05s" in message and "7" in message, message

    def test_a_condition_true_at_the_last_poll_still_passes(self) -> None:
        flips = {"n": 0}

        def _ready() -> bool:
            flips["n"] += 1
            return flips["n"] >= 3

        wait_until_blocking(_ready, "a late arrival", budget_s=5.0)

    def test_a_predicate_wait_that_never_holds_fails_saying_so(self) -> None:
        with pytest.raises(AssertionError, match="the thing that never happens"):
            wait_until_blocking(lambda: False, "the thing that never happens", budget_s=0.05)


class TestAFileAnotherProcessWritesIsReadAsItsRecords:
    def test_a_file_not_written_yet_reads_as_nothing(self, tmp_path: Path) -> None:
        assert file_text(tmp_path / "not-yet") == ""
        assert json_records(tmp_path / "not-yet") == []

    def test_a_line_still_being_written_is_not_a_record(self, tmp_path: Path) -> None:
        """A stand-in that writes a body and its newline in two writes is read between them."""
        record = tmp_path / "posted.txt"
        record.write_text('{"event_type": "file_read"}\n{"event_type": "knowl', encoding="utf-8")

        assert json_records(record) == [{"event_type": "file_read"}], (
            "the unterminated tail is a write in progress, not a malformed record"
        )

    def test_finished_lines_are_the_same_records_read_as_text(self, tmp_path: Path) -> None:
        record = tmp_path / "posts.log"
        record.write_text('{"project_id": "p"}\n\n/api/v1/analysis\n{"project_', encoding="utf-8")

        assert finished_lines(record) == ['{"project_id": "p"}', "/api/v1/analysis"]

    def test_a_finished_body_without_its_newline_is_not_a_record_yet(self, tmp_path: Path) -> None:
        record = tmp_path / "posted.txt"
        record.write_text('{"event_type": "knowledge_recalled"}', encoding="utf-8")

        assert json_records(record) == []

    def test_a_finished_line_that_is_not_json_is_refused_by_name(self, tmp_path: Path) -> None:
        """A complete line will not change: a body the sender broke is a finding, not a gap to wait out."""
        record = tmp_path / "posted.txt"
        record.write_text('{"ok": 1}\n\n{"session_id": "it\'s\n', encoding="utf-8")

        with pytest.raises(ValueError, match=r"posted\.txt.* line 3"):
            json_records(record)

    def test_a_wait_on_a_record_written_in_two_steps_returns_it_whole(self, tmp_path: Path) -> None:
        """The race this module exists for, driven by a real second writer."""
        record = tmp_path / "posted.txt"

        def _sender() -> None:
            with record.open("a", encoding="utf-8") as sink:
                sink.write(json.dumps({"event_type": "file_read"}) + "\n")
                sink.flush()
                time.sleep(0.2)
                sink.write(json.dumps({"event_type": "knowledge_recalled"}))
                sink.flush()
                time.sleep(0.2)
                sink.write("\n")

        writer = threading.Thread(target=_sender)
        writer.start()
        try:
            got = wait_for_value_blocking(
                lambda: json_records(record),
                lambda posted: any(r["event_type"] == "knowledge_recalled" for r in posted),
                "the recall to reach the record",
                budget_s=10,
            )
        finally:
            writer.join()

        assert [r["event_type"] for r in got] == ["file_read", "knowledge_recalled"]
