"""Ask a model the way the host worker asks it, and write down who the endpoint said answered.

    ask_like_the_worker.py <claude-binary> <model> <out.json>

Run from the repository root under the project venv (`uv run --no-sync python`) by smoke leg 16zc
(scripts/internal/answered-by-leg.sh, ADR-166). It imports the worker's own
`agent_runner.run_agent` — the argv, the stream reader and the collection of who answered are the
production ones, not a copy of them — and writes `{"answered_by": [...], "problem": "..."}` to
<out.json>. A FILE, never stdout: the runner logs, and a log line landing in the middle of the JSON
would read as a broken answer rather than as the log it is.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

from agent_job_worker import agent_runner


async def _ask(binary: str, model: str) -> dict[str, object]:
    answered: list[str] = []
    with tempfile.TemporaryDirectory() as cwd:
        result = await agent_runner.run_agent(
            claude_binary=binary, model=model, cwd=cwd,
            prompt="Reply with the word ok and nothing else.", timeout_seconds=120,
            validate=lambda text: (text, None), correct=None,
            answered_by_out=answered,
        )
    return {"answered_by": answered, "problem": result.problem or ""}


def main() -> None:
    binary, model, out = sys.argv[1:4]
    Path(out).write_text(json.dumps(asyncio.run(_ask(binary, model))), encoding="utf-8")


if __name__ == "__main__":
    main()
