"""Exercise a lost review-service process inside the installed review container."""

import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import cast

from ai_council_proto.ai_council.forge.v1 import ForgeServiceStub
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from ai_council_proto.ai_council.review.v1 import GetReviewRunRequest, ReviewRunState, RunReviewResponse
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from review_service.main import build_servicer, settings

_ABANDON = """
import asyncio, os
from review_service.main import build_servicer
from review_service.run_registry import ReviewRunRegistry

async def start():
    service = build_servicer(None, None, None)
    if os.getenv("SMOKE_DROP_REVIEW_RECEIPT") == "1":
        service._runs = ReviewRunRegistry()
    run = await service._runs.dispatch_branch(
        run_id="request", project_id="smoke", line=("smoke", "review"),
        work=asyncio.Event().wait,
    )
    print(run.run_id, flush=True)
    os._exit(0)

asyncio.run(start())
"""


async def check_retry(previous_id: str) -> None:
    service = build_servicer(
        cast(GraphServiceStub, None), cast(ForgeServiceStub, None), cast(StateServiceStub, None),
    )
    old = await service.get_review_run(GetReviewRunRequest(project_id="smoke", run_id=previous_id))
    assert old.state == ReviewRunState.UNDETERMINED, (
        f"interrupted review read back as {ReviewRunState(old.state).name}"
    )
    assert "restarted" in old.failure_reason, old.failure_reason

    async def finish() -> RunReviewResponse:
        return RunReviewResponse(stored=True)

    retry = await service._runs.dispatch_branch(
        run_id="request", project_id="smoke", line=("smoke", "review"), work=finish,
    )
    assert retry.run_id != previous_id, "a retry reused the interrupted run's ID"
    await service.wait_for_run(retry.run_id)
    outcome = await service.get_review_run(GetReviewRunRequest(project_id="smoke", run_id=retry.run_id))
    assert outcome.state == ReviewRunState.COMPLETED and outcome.result and outcome.result.stored


def main() -> None:
    # The receipt is written on the shipped volume. The smoke owns only its temporary directory.
    mount = settings.run_journal_path.parent
    assert mount.is_mount(), f"{mount} is not mounted in review-service"
    with tempfile.TemporaryDirectory(prefix="restart-smoke-", dir=mount) as tmp:
        settings.run_journal_path = Path(tmp) / "runs.sqlite3"
        child = subprocess.run(
            [sys.executable, "-c", _ABANDON], check=True, capture_output=True, text=True,
            timeout=10, env={**os.environ, "AI_COUNCIL_RUN_JOURNAL_PATH": str(settings.run_journal_path)},
        )
        asyncio.run(asyncio.wait_for(check_retry(child.stdout.strip()), timeout=10))


if __name__ == "__main__":
    main()
