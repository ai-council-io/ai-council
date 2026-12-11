"""What a build adds to the host agent-job worker (ADR-230).

`main.main` asks `ai_council_shared.extensions.load_extension("agent_job_worker", …)` for the
build's extension once, before it opens its metrics listener or connects to Temporal, and hands it
to `main.build_worker`. The contract's own method is the open behaviour: no activities beyond the
ones `registry.collect_host_activities` discovers in `agent_job_worker.activities`.

What it does not do:
- It does not check an extension's activities: Temporal's own validation at worker construction
  does. An activity named like an open one is refused there, not here.
- It does not remove anything: an extension adds to the open worker, it cannot take an open
  activity away.
- An extension activity is not marked with `registry.register_host_activity`: the extension is the
  only place that names it, so importing its module registers nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence


class AgentJobWorkerExtension:
    """The open worker: everything it runs is discovered in `agent_job_worker.activities`."""

    def activities(self) -> Sequence[Callable[..., object]]:
        """Activity functions registered on the worker after the open ones."""
        return ()
