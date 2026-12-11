"""Canonical council-agent toolkit-update status vocabulary (T-VMU).

Single source of truth for the ``developer_vm.update_status`` strings that
flow between the root updater (shell), council-agent, agent-gateway,
state-service, the orchestrator workflow, api-gateway and the UI.

The shell updater (``council-agent-update.sh`` & co.) and the TypeScript UI
(``VMsSettingsPage.tsx`` ``TERMINAL_UPDATE_FAIL``) cannot import this module,
so they carry the same literals — keep them in sync with this file.  The
Python cluster services (orchestrator, state-service) import from here so a
status rename can't silently desync them.
"""
from __future__ import annotations

from typing import Final

# In-flight.
UPDATING: Final = "updating"

# Terminal — success.
SUCCEEDED: Final = "succeeded"
# Terminal — the agent was already on the target (updater no-op); the
# operator should see this as a success, not a hang.
NOOP: Final = "noop"

# Terminal — failures.
FAILED: Final = "failed"
ROLLED_BACK: Final = "rolled_back"
TIMED_OUT: Final = "timed_out"
DISPATCH_FAILED: Final = "dispatch_failed"

# Statuses the agent ECHOES (from the root updater's ``result.json``) that
# mean "the update terminated badly".  state-service folds these into
# ``update_status`` ONLY while an update is in flight (status == UPDATING).
AGENT_TERMINAL_FAILURES: Final = frozenset({FAILED, ROLLED_BACK})

# Every terminal status (the orchestrator workflow writes exactly one).
TERMINAL: Final = frozenset(
    {SUCCEEDED, NOOP, FAILED, ROLLED_BACK, TIMED_OUT, DISPATCH_FAILED},
)

# Every terminal status that means "the update did NOT reach the target" — used
# to recognise a LATE success (the agent reports the requested bundle after the
# workflow already wrote one of these) and stop showing a stale failure.
TERMINAL_FAILURES: Final = frozenset(
    {FAILED, ROLLED_BACK, TIMED_OUT, DISPATCH_FAILED},
)
