from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """review-service configuration.

    The service is STATELESS: review state lives in the branch overlay, written
    and read through graph-service. There is no database here and no store of
    its own, deliberately — a second answer to "is this line still alive" is the
    defect `_drop_overlays_of_vanished` already answers once (D3's shape).
    """

    service_name: str = "review-service"
    grpc_port: int = 50064
    http_port: int = 8014

    # graph-service holds the branch overlay: the review state, the unit ledger
    # and the findings all live there as overlay nodes.
    graph_service_host: str = "localhost"
    graph_service_port: int = 50052
    #: host:port, as every other forge-service client names it. The default is
    #: the compose service, so publishing works on the configuration the product
    #: ships without anyone setting it.
    forge_service_host: str = "forge-service:50059"
    #: host:port of state-service, which holds each project's settings — among them
    #: the model and language its review runs with (ADR-165). The default is the
    #: compose service, so the setting works on the configuration the product ships.
    state_service_host: str = "state-service:50054"
    #: The models a project may choose its reviewer from — ``id=Label`` entries,
    #: comma-separated, the FIRST being the default (ADR-166). LEFT EMPTY, review-service
    #: asks the host worker for the models the operator's own Claude CLI runs (the
    #: ``env`` block of the service user's ``~/.claude/settings.json``) and refreshes
    #: that list on a timer — see `host_models`. A NON-EMPTY value pins the list and
    #: disables the ask. FULL ids, exactly as the gateway names them. Read once at
    #: startup for the explicit value; a value that cannot be read stops the service
    #: with the variable's name.
    review_models: str = ""

    #: How often review-service asks the host worker which models its Claude CLI runs
    #: (the installation's list when `review_models` is empty). The host worker reads
    #: `~/.claude/settings.json`; a changed model reaches the project settings within
    #: this window, with no container restart. The ask is repeated on a timer, and a
    #: failed one keeps the last list.
    claude_models_refresh_seconds: int = 60

    # Temporal: this service is a CLIENT, never a worker. It starts
    # `ReviewGroupsWorkflow` by name on the orchestrator's queue and awaits the
    # judgements — the shape `graph_service.apoc_export` established, and the
    # reason `temporalio` is a DECLARED dependency here: a client-only import
    # still has to be declared, or the image crash-loops on a workspace venv that
    # happened to carry it (graph-service, 2026-07).
    #
    # This service does NOT override `env_prefix`, so these read from
    # `AI_COUNCIL_TEMPORAL_HOST` / `AI_COUNCIL_TEMPORAL_NAMESPACE` directly.
    # Three services in the tree do override it and would need a longer name.
    temporal_host: str = "temporal:7233"
    temporal_namespace: str = "ai-council"
    #: The ORCHESTRATOR's queue: that is where the workflow is registered. NOT
    #: `ai-council-agent-jobs` — the host worker runs the ACTIVITY, and a workflow
    #: sent there would be handed to a worker that has no such workflow.
    orchestrator_task_queue: str = "ai-council-orchestrator"


settings = Settings()
