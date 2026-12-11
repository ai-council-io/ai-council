"""The payload allowlist is enforced on the table, not only on the RPC (AF-25).

`IngestHandler._filter_hook_payload` guards what a CLIENT sends. It was the only
guard, and it is not the only writer: the GDPR cascade appends its audit row through
the ORM directly. Its keys happen to be allowlisted; nothing required them to be, so
the rule that keeps a file path out of `client_hook_event` did not apply to our own
code — the code most likely to have a path in scope.

The effect on a real PostgreSQL is proven in
`tests/integration/test_telemetry_service.py`. What is checked here is the half an
integration run cannot show cheaply: that the guard is WIRED to the model at all, and
that the two directions of the trust boundary stay different on purpose.
"""

from __future__ import annotations

import pytest
from ai_council_shared.hook_events import HookEvent
from ai_council_telemetry.storage.models import (
    ClientHookEvent,
    _reject_unregistered_hook_event,
)
from sqlalchemy import event as sa_event


def test_the_guard_is_attached_to_the_model() -> None:
    """Wiring, not behaviour: a guard nobody registered is a docstring."""
    assert sa_event.contains(
        ClientHookEvent,
        "before_insert",
        _reject_unregistered_hook_event,
    ), "the payload guard is not registered — every ORM write bypasses it"


def test_an_undeclared_event_type_is_refused() -> None:
    row = ClientHookEvent(
        session_id="s",
        event_type="invented_event_type",
        payload={"anything": "at all"},
    )

    with pytest.raises(ValueError, match="not declared"):
        _reject_unregistered_hook_event(None, None, row)


def test_a_key_outside_the_allowlist_is_refused() -> None:
    """`file_path` is legal on a file_read and never on a delivery."""
    row = ClientHookEvent(
        session_id="s",
        event_type=HookEvent.KNOWLEDGE_DELIVERED,
        payload={"project_id": "p", "file_path": "src/leaked.py"},
    )

    with pytest.raises(ValueError, match="file_path"):
        _reject_unregistered_hook_event(None, None, row)


@pytest.mark.parametrize("event", list(HookEvent))
def test_every_declared_type_can_write_its_own_keys(event: HookEvent) -> None:
    """Derived from the vocabulary so a new type is exercised without being listed.

    Guards against the opposite failure of the two above: a guard that refuses a
    legitimate write would take the GDPR cascade's audit row down with it.
    """
    row = ClientHookEvent(
        session_id="s",
        event_type=event,
        payload=dict.fromkeys(event.payload_keys, "v"),
    )

    _reject_unregistered_hook_event(None, None, row)


def test_a_row_with_no_payload_is_fine() -> None:
    """Most hook events carry nothing; `None` must not read as "unknown key"."""
    row = ClientHookEvent(session_id="s", event_type=HookEvent.SESSION_END)

    _reject_unregistered_hook_event(None, None, row)
