"""The host worker's shipped example leaves the model to the host CLI's configuration (ADR-166).

The host `agent-job-worker` runs every background job — document and ticket ingest, the
review's second pass, branch naming, the contradiction judge — with ``claude --model
<AI_COUNCIL_CLAUDE_MODEL>``, and the flag beats ``ANTHROPIC_MODEL``. An installation on its own
model gateway therefore has to tell the worker which model to ask for, and an example that pins
one takes the host CLI's own choice away. How the offline bundle's installer mirrors the gateway's
settings into the worker's env file is checked with the bundle.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_the_shipped_worker_example_does_not_pin_a_model() -> None:
    """An example that SETS the variable would disable the host CLI's configuration.

    The worker falls back to ``ANTHROPIC_MODEL`` in the operator's
    ``~/.claude/settings.json``; an example line pinning ``claude-sonnet-5`` is copied by
    every operator and silently takes that road away — the very defect this pairing
    exists to close (ADR-166 amendment, 2026-10-19).
    """
    example = (
        REPO_ROOT / "infrastructure" / "scripts" / "agent-job-worker.env.example"
    ).read_text()

    assert not any(
        line.strip().startswith("AI_COUNCIL_CLAUDE_MODEL=")
        for line in example.splitlines()
    ), "the shipped example pins the worker's model, disabling the CLI's own configuration"
