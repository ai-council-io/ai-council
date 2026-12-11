"""The Neo4j driver is configured to drop the notifications this graph produces by design.

## What it used to do instead

Log ~3 000 records a day in production, every one of them
`Neo.ClientNotification.Statement.UnknownLabelWarning` or its property twin. Neo4j raises those
for any statement naming a label or property the store has not seen — which for this graph is
ORDINARY rather than a defect: a project analysed before a layer existed holds no `:Measure`
nodes, and a `MATCH` that finds none is the correct answer to the correct question.

The cost is not the volume. It is that the WARNINGs worth reading — a deprecated clause, a
cartesian product, a query no index can serve — sit among them, and a channel that is 3 000
parts noise is a channel nobody reads.

## Why this is asserted on the CONFIG and not on a log

The driver decides this, not our code: there is no branch of ours to exercise. What can go
wrong is the spelling — `notifications_disabled_categories` is the 5.x name and is deprecated
in 6.x, and a deprecated keyword is accepted silently for a while and then is not. So the test
pins what we pass AND that the driver accepts it, which is the half a string comparison misses.
"""

from __future__ import annotations

import pytest
from neo4j import AsyncGraphDatabase, NotificationDisabledClassification
from neo4j.exceptions import ConfigurationError


class TestWhatWePass:
    def test_the_repository_disables_the_unrecognized_class(self) -> None:
        import inspect

        from graph_service import repository

        source = inspect.getsource(repository)

        assert "notifications_disabled_classifications" in source
        assert "NotificationDisabledClassification.UNRECOGNIZED" in source

    def test_the_warning_floor_is_kept(self) -> None:
        """The control on the other side: dropping to INFO would bring back the ~700-character
        "index already exists" record per index per start, which the floor exists to stop."""
        import inspect

        from graph_service import repository

        assert 'notifications_min_severity="WARNING"' in inspect.getsource(repository)


class TestWhatTheDriverAccepts:
    """The half a source-text assertion cannot reach: that the keyword is still the right one."""

    def test_the_keyword_is_accepted_by_this_driver(self) -> None:
        driver = AsyncGraphDatabase.driver(
            "bolt://127.0.0.1:1",
            auth=("u", "p"),
            notifications_disabled_classifications=[
                NotificationDisabledClassification.UNRECOGNIZED,
            ],
        )

        assert driver is not None

    def test_the_control_a_nonsense_keyword_is_refused(self) -> None:
        """Without this, "accepted" would prove only that the constructor validates nothing."""
        with pytest.raises((ConfigurationError, TypeError, ValueError)):
            AsyncGraphDatabase.driver(
                "bolt://127.0.0.1:1", auth=("u", "p"), notifications_disabled_nonsense=[],
            )
