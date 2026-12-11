"""A repository the forge refuses backs off; one that answers is asked again at once.

## What it used to do instead

Ask forever, at the sweep's own cadence. Measured on production 2026-09-14: project
ab000000's repo `big-crm` had been deleted or renamed on the forge, and the poll produced
`288` warnings a day — `Forge poll failed … forge HTTP 404` — plus the same 404 in
`sync_branches._merges_from_forge` and `ticket_source_poll._check_code_resolution`.

The swallow itself is right and stays (one dead repo must not pause the sweep for every
other project — `knowledge/decision/e9410f167a6b400c9a5e48522c1e8c03`). What was missing is
that a swallowed failure taught the sweep nothing: the 289th ask had exactly as much reason
to succeed as the 2nd, and the operator had no surface saying why the repo was quiet.

## Why the policy is a pure function with its own test

It is arithmetic over one integer, it decides how hard this product hits somebody else's
server, and it is read from SQL. Left inline in the repository method it would be checkable
only by driving Postgres, which is how a cap ends up asserted nowhere.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from state_service.poll_backoff import POLL_BACKOFF_CAP, next_poll_delay


class TestItGrows:
    def test_the_first_failure_waits_but_not_long(self) -> None:
        """Long enough to skip the next sweep, short enough that a forge restart is
        not punished with hours of silence."""
        first = next_poll_delay(1)

        assert timedelta(minutes=5) <= first <= timedelta(minutes=30)

    @pytest.mark.parametrize("failures", [1, 2, 3, 4, 5, 6])
    def test_each_failure_waits_longer_than_the_one_before(self, failures: int) -> None:
        assert next_poll_delay(failures + 1) > next_poll_delay(failures)

    def test_a_day_is_the_ceiling(self) -> None:
        """Without a cap the delay passes a month within a fortnight, and a repository
        restored on the forge would stay invisible long after somebody fixed it."""
        assert next_poll_delay(1000) == POLL_BACKOFF_CAP
        assert timedelta(hours=24) == POLL_BACKOFF_CAP

    def test_the_ceiling_is_reached_within_a_day_of_failing(self) -> None:
        """A control on the growth rate, which the two rules above do not pin: a base
        or a factor that made the climb take a fortnight would satisfy both."""
        elapsed = sum(
            (next_poll_delay(n) for n in range(1, 12)), start=timedelta()
        )

        assert elapsed >= POLL_BACKOFF_CAP, (
            f"eleven failures cover only {elapsed} — the backoff climbs too slowly to "
            f"reach its own ceiling in the day the ceiling is measured in"
        )


class TestItStops:
    def test_a_repository_that_has_not_failed_is_due_now(self) -> None:
        """The reset path. Zero is what a success writes, and it must mean `ask again`
        rather than `wait the base delay` — a repo answering every sweep would otherwise
        drift to a ten-minute cadence for no reason at all."""
        assert next_poll_delay(0) == timedelta(0)

    def test_a_negative_count_is_treated_as_none(self) -> None:
        """Nothing writes one; the row is an integer column and this is what stops a
        corrupt value becoming a negative delay, i.e. a poll due in the past forever."""
        assert next_poll_delay(-3) == timedelta(0)
