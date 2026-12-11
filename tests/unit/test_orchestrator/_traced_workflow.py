"""A workflow and activity small enough to prove one thing: tracing survives the workflow sandbox.

Kept in its own module with nothing but temporalio imports, because the sandbox re-imports the
module a workflow is defined in, and a test module drags pytest and the SDK in with it.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import activity, workflow


@activity.defn
async def traced_echo(value: str) -> str:
    return value


@workflow.defn
class TracedEchoWorkflow:
    @workflow.run
    async def run(self, value: str) -> str:
        return await workflow.execute_activity(
            traced_echo, value, start_to_close_timeout=timedelta(seconds=30),
        )
