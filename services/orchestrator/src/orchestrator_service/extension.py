"""What a build adds to the orchestrator's Temporal worker (ADR-230).

`main.main` asks `ai_council_shared.extensions.load_extension("orchestrator_service", …)` for the
build's extension once, before it connects to Temporal, and hands it to `worker.build_worker` and
to the schedule step. The contract's own methods are the open behaviour: no workflows, no
activities, no schedules.

What it does not do:
- It does not check what an extension's workflows are: Temporal's own validation at worker
  construction does, under the same sandbox as the open workflows. A workflow named like an open
  one is refused there, not here.
- It does not remove anything: an extension adds to the open worker, it cannot take an open
  workflow, activity or schedule away.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from temporalio.client import Client


class OrchestratorExtension:
    """The open orchestrator: everything it runs is in `worker.OPEN_WORKFLOWS` and `OPEN_ACTIVITIES`."""

    def workflows(self) -> Sequence[type]:
        """Workflow classes registered on the worker after the open ones."""
        return ()

    def activities(self) -> Sequence[Callable[..., object]]:
        """Activity functions registered on the worker after the open ones."""
        return ()

    async def ensure_schedules(self, client: Client) -> None:
        """Create or reconcile the extension's schedules; runs after the open schedules."""
        del client
