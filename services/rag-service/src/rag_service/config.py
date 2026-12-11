from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings
from ai_council_shared.retrieval_floors import INTENT_CONFLICT_FLOOR


class Settings(BaseServiceSettings):
    """Configuration for rag-service."""

    service_name: str = "rag-service"
    grpc_port: int = 50056
    http_port: int = 8006

    # Redis (response cache)
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 3600  # 1 hour

    max_context_tokens: int = 8192

    # gRPC addresses of dependent services
    graph_service_host: str = "graph-service:50052"
    vector_service_host: str = "vector-service:50053"

    # Minimum cosine similarity between the stated intent and a
    # must-convention fragment to emit an intent-conflict warning (M9).
    intent_conflict_threshold: float = INTENT_CONFLICT_FLOOR
    # state-service gRPC port — used by the push audit writer
    # (T8.3.4.c.1) to call ``RecordAudit`` for every push attempt
    # (allow + block + confirmations-missing + dispatch-failure paths
    # all audited).  Best-effort: state-service outages must never
    # block the push flow.
    state_service_host: str = "state-service:50054"
    # AM-2.3.b-2: the knowledge-access report joins telemetry counts with graph
    # titles. rag-service owns that composition because "No smart API gateway"
    # keeps business logic out of the gateway, and telemetry-service calls neither
    # of them, so no dependency cycle appears.
    telemetry_service_host: str = "telemetry-service:50058"
    # agent-gateway internal port — cluster-private per ADR-025 §Ingress
    # topology (50100 = public bidi stream from VM agents, 50101 =
    # internal Council-to-agent dispatch). rag-service uses this port
    # for the SuggestCommitMessage round-trip (T8.2.b.2).
    agent_gateway_host: str = "agent-gateway:50101"
    # forge-service gRPC port — used by the policy-aware push pipeline
    # (T8.3.4.b.2.a) to fetch fresh branch-protection state on every
    # PushForTask attempt. NO cache on this path (T8.3 architecture §E):
    # protection rules are security-critical and must be re-evaluated
    # at push time.
    forge_service_host: str = "forge-service:50059"
    # task-workspace-service gRPC port (T-WD-005, ADR-034).  Used by
    # ``suggest_commit_message_for_task`` (T-WD-011) to fetch the diff
    # via the cached + identity-aware ``GetTaskDiff`` instead of
    # round-tripping the agent on every operator click.
    task_workspace_service_host: str = "task-workspace-service:50059"
    # orchestrator gRPC port — used by ``create_mr_for_task`` (T8.5) to
    # fire the ``SignalMrCreated`` RPC after a successful forge
    # ``CreateMR`` + state writes. Best-effort: orchestrator outages
    # must never block the MR flow (the persisted task row keeps
    # ``status='submitted'`` regardless of workflow health).
    orchestrator_host: str = "orchestrator:50055"


settings = Settings()
