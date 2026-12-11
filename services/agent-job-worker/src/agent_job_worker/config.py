"""Configuration for the host-side agent-job-worker (ADR-055)."""

from __future__ import annotations

from pathlib import Path

from ai_council_shared.agent_job_contract import AGENT_JOB_QUEUE
from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Env-driven settings (``AI_COUNCIL_`` prefix). Deliberately minimal — the
    worker needs a Temporal endpoint on its queue and how to invoke ``claude``."""

    service_name: str = "agent-job-worker"

    # Temporal. A DEDICATED queue (not the shared orchestrator queue): this
    # worker registers only the host-job activities, so on a shared queue it
    # would steal and fail sibling activities it lacks. The orchestrator
    # workflows dispatch host activities with ``task_queue=`` set to this value. Mirrors the
    # analysis-worker's dedicated ``ai-council-analysis`` queue.
    temporal_host: str = "localhost:7233"
    temporal_namespace: str = "ai-council"
    # Name of record: `agent_job_contract.AGENT_JOB_QUEUE`. See the analysis-worker's
    # config for why a disagreeing default is invisible rather than loud (AF-250).
    task_queue: str = AGENT_JOB_QUEUE

    # HOST path of the clone volume the review material root lives under — the same
    # directory the stack sees as ``/clones``. MEASURED on the live stand: that mount is a
    # BIND (``source=/home/<user>/.ai-council/clones``), not a named volume, which is the
    # only reason a host process outside compose can reach a review checkout at all.
    #
    # Declared here rather than received in the payload because the two sides address the
    # same bytes by DIFFERENT paths: the orchestrator composing the job says ``/clones``.
    # The job therefore carries SEGMENTS and each side joins them onto its own root.
    clones_dir: str = str(Path.home() / ".ai-council" / "clones")

    # How to invoke the agent. ``claude`` must be installed on this host with a
    # live vendor OAuth login (same as the claude-bridge host).
    claude_binary: str = "claude"
    #: Empty means "the model the host's own Claude CLI is configured with"
    #: (``ANTHROPIC_MODEL`` in ``~/.claude/settings.json``), falling back to
    #: ``claude-sonnet-5`` when the CLI names none. Resolved ONCE at start-up
    #: (`main.resolve_claude_model`) and written back here, so every activity reads
    #: the same value. A non-empty value is the operator's explicit override and
    #: wins.
    claude_model: str = ""

    # NOTE: this worker holds NO Council secrets and needs no MCP config on the
    # host. The orchestrator mints the owner-scoped session token IN-STACK and
    # passes it in with the ingest task; the worker only renders the MCP config
    # from that token at a fixed local MCP URL (see agent_job_worker.ingest).

    # The api-gateway as reached FROM THIS HOST (its published port) — used to
    # stage a ticket's image attachments locally so the distill agent can Read
    # them (vision). Same host-reachable pattern as the fixed local MCP URL; the
    # owner-scoped token minted in-stack authorises the calls.
    gateway_url: str = "http://localhost:8000"

    # Per-document-batch ceilings.
    ingest_timeout_seconds: int = 900

    # Where Prometheus reads how this worker's `claude` runs ended (RN-1.0,
    # ``ai_council_shared.claude_cli_calls``) — System health draws "does the model answer
    # through the worker" from it. The stack's Prometheus reaches the host as
    # ``host.docker.internal`` and cannot reach a loopback-only listener, hence every address,
    # like claude-bridge's 9100. ``AI_COUNCIL_METRICS_PORT=0`` switches the listener off; the
    # screen then says "not measured".
    metrics_host: str = "0.0.0.0"  # noqa: S104 — reached from the stack's containers, see above
    metrics_port: int = 9102


settings = Settings()
