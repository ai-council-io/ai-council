from __future__ import annotations

from pathlib import Path

from ai_council_shared.agent_budgets import KNOWLEDGE_REVIEW_ENTRIES_PER_RUN
from ai_council_shared.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    """Configuration for orchestrator-service."""

    service_name: str = "orchestrator-service"
    grpc_port: int = 50055
    http_port: int = 8005

    # Temporal
    temporal_host: str = "localhost:7233"
    temporal_namespace: str = "ai-council"
    task_queue: str = "ai-council-orchestrator"

    # The deployment-wide JWT signing secret (the SAME one api-gateway signs
    # login tokens with — not a new value). Used in-stack to mint a short-lived
    # session token AS a document-source binding owner so the host ingest agent's
    # ``store_knowledge`` calls are attributed to that owner (ADR-055). The host
    # agent-job-worker never sees this secret — it receives the ready token.
    jwt_secret: str = ""

    # gRPC addresses of dependent services
    parser_service_host: str = "parser-service:50051"
    graph_service_host: str = "graph-service:50052"
    vector_service_host: str = "vector-service:50053"
    state_service_host: str = "state-service:50054"
    analysis_worker_host: str = "analysis-worker:50057"
    telemetry_service_host: str = "telemetry-service:50058"
    forge_service_host: str = "forge-service:50059"
    ticketing_service_host: str = "ticketing-service:50063"
    rag_service_host: str = "rag-service:50056"
    # A deleted project's roles are dropped by its purge (ADR-180).
    authz_service_host: str = "authz-service:50061"
    review_service_host: str = "review-service:50064"
    task_workspace_service_host: str = "task-workspace-service:50059"
    # agent-gateway internal port (ADR-025 Ingress topology): cluster-private
    # gRPC terminating ``AgentGatewayService.DispatchToAgent`` +
    # ``StreamExecLogs``.  NOT JWT-gated — the network boundary is the trust
    # boundary, so orchestrator must only reach it via in-cluster DNS.
    agent_gateway_host: str = "agent-gateway:50101"

    # NATS for events
    nats_url: str = "nats://localhost:4222"

    # APOC on-mutation export (ADR-023 durability layer 2, P0.3.d).
    # Uploaded per-mutation-burst via `upload_export_bundle` activity.
    # Empty bucket disables the activity — it will raise so a misconfiguration
    # surfaces immediately rather than silently dropping backups.
    # Credentials come from the standard AWS env (AWS_ACCESS_KEY_ID/SECRET or
    # IAM role) — not re-exposed here to avoid a second source of truth.
    apoc_export_bucket: str = ""
    apoc_export_region: str = "us-east-1"
    # Non-empty enables S3-compatible backends (MinIO, Backblaze B2, Cloudflare
    # R2, …). Boto3 treats it as the S3 endpoint override.
    apoc_export_endpoint_url: str = ""
    # Object-key prefix inside the bucket; keeps APOC bundles separable from
    # other artefacts a shared bucket might hold.
    apoc_export_key_prefix: str = "conventions-knowledge"
    #: Filesystem sink, used when no bucket is configured.
    #:
    #: ADR-023 layer 2 was built S3-only, and object storage is something an operator
    #: must provision. Measured on this install 2026-08-23: the bucket was empty, so the
    #: layer had never run once — 1 613 knowledge entries and 59 MUST conventions that
    #: exist nowhere else, with no copy anywhere, on an install four months old. The rule
    #: this breaks is the project's own: a capability must be reachable on the
    #: configuration the product SHIPS.
    #:
    #: A directory on the same host is NOT disaster recovery and must not be described as
    #: such — it dies with the host. It does survive the failure that actually happened
    #: here: an upsert overwrote a 3 726-byte entry with a 97-byte probe, and the body was
    #: recovered only because somebody thought to look in the author's transcript. Against
    #: that, a versioned copy beside the database is the difference between a `cp` and luck.
    apoc_export_local_dir: str = "/var/lib/ai-council/knowledge-exports"

    # Council-side clone root (T2.5.b/c, ADR-024).  The clone activity
    # (T2.5.c) writes one subdirectory per project — ``<clones_dir>/<project_id>``
    # — and parser-service + analysis-worker mount the same volume read-only.
    # Default matches the docker-compose ``clones:/clones`` mount.
    clones_dir: Path = Path("/clones")
    # Default shallow-clone depth.  50 leaves enough history for `git
    # blame` + recent-commit context without the bandwidth cost of a full
    # mirror; 0 means "no --depth flag" (full history).  Tunable per
    # deployment in case a forge has unusual rebase patterns.
    clone_depth: int = 50
    # Free space a branch-overlay export must leave on the clones filesystem (2026-10-08). The
    # hourly sweep writes a whole branch tree there for minutes — up to ~1.9 GiB measured on
    # production — and on a single-host install that is the disk every database writes to.
    # The export refuses, naming both numbers, when the tree would leave less than this.
    branch_overlay_min_free_gib: float = 10.0
    # Host-mounted root for ``provider=local`` projects (ADR-033).  The
    # workspace task path for local projects reads ``<projects_dir>/<name>``
    # to discover origin remotes and build git bundles.  Default matches
    # the docker-compose ``${AI_COUNCIL_PROJECTS_DIR:-..}:/projects:ro``
    # mount that parser-service / analysis-worker / rag-service already
    # see.  Mount is read-only so the orchestrator cannot mutate the
    # user's working tree by accident.
    projects_dir: Path = Path("/projects")

    # Path ON THE VM to the AI Council MCP config the workspace claude sessions
    # (worker AND mentor) use via ``--mcp-config``. Without it the bridge emits
    # ``--strict-mcp-config`` with no server list → ZERO MCP tools, so the agents
    # cannot reach conventions/knowledge and fall back to shelling out. The file
    # (written by install-council-agent.sh) declares the auth-open mcp-server
    # endpoint. Used as the default ``mcp_config_path`` for a task whose
    # ``backend_config`` does not specify one. Empty disables the default (back to
    # no-MCP behaviour). Must match the path the install script writes.
    workspace_mcp_config_path: str = "/var/lib/council-agent/mcp.json"

    # T10.1 / T10.4.c.1 preview-proxy admin endpoint.  Cluster-internal
    # only — port 2019 is NOT published in the compose stanza so this
    # MUST resolve via Docker DNS.  Override per deployment if a
    # second Caddy listener is added.
    caddy_admin_url: str = "http://caddy-preview:2019"

    # Operator-configured suffix for per-task preview hostnames.
    # Composed as ``<task_id>.{preview_domain}``; the wildcard cert
    # (T10.2, deferred) terminates the full domain.  Default matches
    # T10.1 Caddyfile default.  Production deployments override to
    # something like ``preview.example.com``.
    preview_domain: str = "preview.localhost"

    # Caddy forward_auth upstream for per-task preview auth gate (T10.3).
    # When set (e.g. ``api-gateway:8000``), every registered preview
    # route prepends a ``forward_auth`` handler that hits the
    # api-gateway's ``/api/v1/auth/preview-check`` endpoint to validate
    # the ``ai_council_access`` cookie BEFORE proxying to the dev server.
    # Empty (default) → foundation-only mode: routes go straight to the
    # dev server, no auth gate.  Multi-tenant deployments MUST set this;
    # single-tenant local-dev may leave empty.  Matches the same defer
    # pattern T10.3 followup-a tracks for per-task ownership.
    preview_auth_upstream: str = ""

    # URL scheme for composed preview URLs returned in
    # ``StartDevServerResult.preview_url``.  Default ``http`` matches
    # the T10.1 plain-HTTP listener; T10.2 will flip this to ``https``
    # once the wildcard cert lands.  Operator-overridable per
    # deployment so production stays on https even if T10.2 keeps the
    # http listener for in-cluster smoke tests.
    preview_scheme: str = "http"

    # Port appended to the composed preview URL. Empty in production (Caddy on
    # 80/443 behind the wildcard domain); local-dev compose sets 8081 (Caddy's
    # published HTTP port) so the URL reaches Caddy, not the UI on :80.
    preview_port: str = ""

    # Port pool for dev-server allocation (C-1 contract, T10.4.c.2).
    # Bounded range avoids collisions with system / ephemeral ports
    # while staying entirely in the IANA unassigned + non-ephemeral
    # zone (Linux ephemeral defaults to 32768..60999, so 30000..30999
    # is safely below).  Range tunable per deployment if 1000 slots
    # prove insufficient.
    dev_server_port_range_start: int = 30000
    dev_server_port_range_end: int = 30999

    # Periodic-sweep cadence for the C-4 reconciliation workflow
    # (T10.4.c.2.b).  Default 60s = max user-visible latency before a
    # stale ``running`` row flips to ``crashed`` when its agent
    # restarts.  Tunable down to a few seconds for tight-latency
    # deployments; up to several minutes if state-service load is the
    # bottleneck.  Setting <10s is wasteful — the typical agent
    # reconnect → reconciliation gap is dominated by agent restart
    # time, not by this interval.
    dev_server_reconciliation_interval_seconds: int = 60

    # MR-status poll sweep cadence (T1.9.b/c, ADR-024). Default 120s
    # matches the workflow's documented "2-min interval" intent; this
    # is the max time between a forge-side MR state change (e.g.
    # operator merged in GitLab) and the workspace UI reflecting it.
    # Tunable down to 30s for snappier UX; up to 600s if forge rate
    # limits are tight. Setting <15s is wasteful — GitLab caches the
    # MR state on the API surface for a few seconds anyway.
    task_mr_poll_interval_seconds: int = 120

    # Project main-branch commit-poll sweep cadence (T1.8, ADR-024 §5). Every
    # fire asks forge-service for commits newer than each project's
    # ``last_polled_sha`` watermark and triggers a HOT re-analysis on advance.
    # Default 300s (5 min) — this bounds the push → re-index latency of the
    # hot pipeline. Cheap when nothing changed: first observation only
    # baselines the watermark, forge failures degrade per-project.
    project_main_poll_interval_seconds: int = 300

    # Ticket-source poll sweep (ADR-056).
    # ON by default: the sweep is a cheap no-op when no bindings exist (it lists
    # enabled ticket sources and returns), so it is safe to always run, and the
    # feature then works the moment a user binds a Redmine project — no operator
    # flag to flip. Set ``AI_COUNCIL_TICKET_SOURCE_POLL_ENABLED=false`` to disable.
    # Interval defaults to 15 min.
    ticket_source_poll_enabled: bool = True
    ticket_source_poll_interval_seconds: int = 900

    # How many freshly-synced tickets one ``run_ticket_distill`` dispatch carries
    # into a single ``claude -p`` turn (ADR-056, phase 5). The sweep distills changed
    # tickets in batches of this size SEQUENTIALLY, advancing each batch's records
    # the moment it returns — so a 95-ticket initial backfill surfaces knowledge in
    # steady increments instead of one 95-ticket turn that over-researches, shows
    # nothing until the very end, and risks the 20-min distill timeout (which would
    # leave every ticket ``pending``). Small keeps each turn focused (the agent
    # reliably reaches ``store_knowledge`` per ticket) and gives visible progress;
    # too small just multiplies ``claude`` spawn overhead. 5 is a deliberate middle.
    ticket_distill_batch_size: int = 5

    # Knowledge seeding from repository history (AM-11.3, audit AF-3). The sweep is cheap by
    # construction: one state-service query per fire, and a project whose repositories all
    # carry a successful run drops out of the eligibility JOIN entirely, so a settled
    # deployment does no forge work at all. Always created, like the commit poll, so the
    # feature works the moment a repository is linked rather than when an operator remembers
    # a flag. Set ``AI_COUNCIL_KNOWLEDGE_SEED_ENABLED=false`` to stop it.
    knowledge_seed_enabled: bool = True
    # Hourly rather than the poll sweeps' 15 minutes: the answer changes when someone
    # connects a repository, not when someone pushes. A new project waits at most an hour
    # for a base that fills itself, and can be filled at once from the Knowledge screen.
    knowledge_seed_interval_seconds: int = 3600
    # How long a repository whose seed FAILED is left alone. A forge that is down stays
    # down, and re-walking it every fire spends an API budget to learn the same thing. A day
    # is long enough to cover an outage and short enough that a fixed credential takes
    # effect without anyone pressing anything.
    knowledge_seed_retry_after_hours: int = 24

    # Branch-overlay refresh sweep (audit AF-63). Before it, a branch overlay was
    # recomputed only when somebody pressed the button on the branches screen, so
    # everything a branch reader saw was as fresh as the last time a human looked
    # — and a base that moved under a branch made no difference at all (AF-66).
    #
    # This is the LATENCY knob, not the load knob: how much work a fire may do is
    # bounded in graph-service (activity window + per-project budget), so a
    # shorter interval refreshes sooner rather than analysing more. An hour is
    # the same cadence the search-followup rollup runs at, and it is well below
    # how often a branch is pushed and then read.
    branch_overlay_sweep_interval_seconds: int = 3600

    # Orphan task-analysis snapshot cleanup (T11.5.c.3.a). The
    # ``TaskAnalysisWorkflow`` stages a multi-MB work-tree tarball on the shared
    # ``/clones`` volume and removes it in a ``finally`` block — but that block
    # is skipped if the workflow is cancelled or the worker crashes between
    # snapshot-fetch and cleanup, leaving the tarball orphaned. A periodic sweep
    # deletes stragglers so the volume doesn't grow unbounded.
    #
    # Interval = how often the sweep runs. Default 30 min — orphans are rare
    # (only cancel/crash windows produce them) so a tight cadence buys nothing.
    task_snapshot_cleanup_interval_seconds: int = 1800

    # Max age before a staged snapshot is considered orphaned. MUST exceed the
    # longest legitimate snapshot lifetime: ``TaskAnalysisWorkflow`` holds a
    # tarball for at most the analyze step's 15-min start_to_close timeout (×2
    # retries) plus surrounding activities. 3600s (1h) is safely above that, so
    # the sweep can never delete a tarball belonging to an in-flight run.
    task_snapshot_orphan_max_age_seconds: int = 3600

    # Stale review-material cleanup. `ensure_material` stages a shallow clone at
    # ``<clones>/review-material/<project_id>/<repo_id>`` and REUSES it across
    # runs and attempts on purpose, so — unlike the snapshot above — nothing
    # here is ever orphaned by a crash and no ``finally`` may remove it. The
    # word is "stale" rather than "orphan" for that reason: this is a cache
    # eviction, and what makes a root garbage is that nobody has reviewed that
    # repository in a long time.
    #
    # Interval = how often the sweep runs. Hourly: a cache that nothing leaks
    # into has no urgency, and the pass is one stat per staged repository.
    review_material_cleanup_interval_seconds: int = 3600

    # How long a root may go unfetched before it is reclaimed. Two weeks — long
    # enough that a repository reviewed on any ordinary cadence keeps its clone
    # and never pays for the history twice.
    #
    # It is also FLOORED at runtime by ``review_run_budget_seconds`` (see
    # ``activities/review_material._min_safe_max_age``): the sweep cannot see
    # whether a reviewer is standing in a root right now, and a max age shorter
    # than a run would delete material out from under one. Lowering this below
    # the floor is honoured up to the floor and logged, never silently obeyed.
    review_material_stale_max_age_seconds: int = 1209600

    # Merge-request review sweep (step 6). One pass over every project whose
    # owner switched merge-request watching on, dispatching a review for each
    # open MR head nothing has reviewed yet.
    #
    # Five minutes: the sweep's cost on a quiet deployment is one state-service
    # listing that returns nothing, and its latency is what a person waits
    # after pushing to a watched merge request before a review starts. There is
    # no enable flag on purpose — the feature is switched on per project in the
    # UI, and a second deployment-wide switch would let that one be accepted
    # and do nothing. See ``ensure_mr_review_sweep_schedule``.
    mr_review_sweep_interval_seconds: int = 300

    # Orphan TaskLifecycleWorkflow reconciliation sweep (T14.3, KI-2).
    # Deleting a task row — through DELETE /tasks/{id}, or by cascade when its
    # PROJECT is deleted — does NOT terminate the owning ``task-lifecycle-<id>``
    # workflow, so it lingers in Temporal as ``Running`` forever. This sweep
    # lists Running TaskLifecycleWorkflows, and for each whose task row no
    # longer exists AND that is older than the orphan-age floor, terminates it.
    # It is the ONLY thing that ends such a workflow; `delete_task` names it as
    # the backstop.
    #
    # ON by default (ADR-145). It shipped off, "deploy-then-enable", and was
    # enabled on no install: measured 2026-09-23, 258 orphans on the local stand
    # (263 Running, 5 with a task row) and 1 on production, where the flag read
    # ``false``. A capability nobody switches on is not shipped (ADR-072). The
    # irreversibility is handled by the double gate, not by the switch: row
    # ABSENT (``NOT_FOUND``, never a guess) AND older than the floor below.
    # ``false`` remains an operator's emergency brake.
    task_lifecycle_reconciliation_enabled: bool = True

    # Sweep cadence. Hourly: orphans appear on every task delete and every
    # project delete, and one hour of a Running orphan costs nothing but a row
    # in Temporal visibility.
    task_lifecycle_reconciliation_interval_seconds: int = 3600

    # Min workflow age before an orphan is eligible for termination. Guards
    # the create-race: ``StartTaskLifecycle`` writes the task row within
    # seconds of starting the workflow, so a 1h floor guarantees a young
    # workflow whose row hasn't landed yet is never killed. Only workflows
    # older than this whose row is genuinely gone are terminated.
    task_lifecycle_orphan_min_age_seconds: int = 3600

    # --- Orphan analysis-queue reconciliation (ADR-164) -----------------
    #
    # Every project owns an immortal ``analysis-queue-<project_id>`` workflow
    # (ADR-052), and deleting the project never reaches Temporal: measured
    # 2026-09-24, 166 of 194 running queues on the local stand belonged to
    # projects that no longer existed. This hourly sweep terminates a queue
    # when its project row is ABSENT (``NOT_FOUND``, never a guess), the queue
    # is older than the floor below, and the queue itself says it holds no
    # job. ON by default — the lesson of ADR-145: a backstop nobody switches
    # on cleans nothing. ``false`` removes the schedule (the emergency brake).
    analysis_queue_reconciliation_enabled: bool = True
    analysis_queue_reconciliation_interval_seconds: int = 3600
    # Knowledge review (ADR-195, KC-2.3): every hour graph-service compares what each knowledge
    # position was checked on with what is there now, and raises one request per moved state. ON by
    # default (R-KR-37) — review is raised by this sweep and nothing else. ``false`` removes it.
    claim_review_sweep_enabled: bool = True
    claim_review_sweep_interval_seconds: int = 3600
    # How long an edited entry stays quiet before its request is taken: a series of edits is one
    # review (R-KR-01).
    claim_review_quiet_window_seconds: int = 600
    # And how long a task raised by a MOVE OF CODE waits after the commit that raised it (KR-6):
    # 6 h. stable's commits come in working-day groups and touch 22–67 % of the entries each, so
    # before this every commit of a group gave another review of the same entry — 30 % of five days'
    # answers were repeats and 43 % of the requests went obsolete before anybody answered
    # (measured 2026-10-20). Six hours glues a group into one review and does not push the answer
    # past where it already lands (p50 7,6 h, p90 19,3 h); a day was rejected — the answer is wanted
    # the same evening. 0 is the behaviour before KR-6: the task is taken as soon as it is raised.
    claim_review_code_quiet_window_seconds: int = 21600
    # How many days back the knowledge-review queue looks to see what the hook showed agents whole or
    # quoted (KR-9): requests about those entries go first, after what a person asked for. Measured
    # 2026-10-19 on stable over 14 days: agents were NAMED 2 192 entries and SHOWN 726 of them with
    # their body — that third is where a stale entry does harm. 0 reads the lifetime counts.
    claim_review_delivery_window_days: int = 14
    # Knowledge review runs (ADR-195, KC-2.4, KC-2.0): every interval the dispatch asks which
    # projects hold due review requests — most urgent first — and how many review runs are in
    # flight, and starts runs into the free slots, round the projects, up to `runs_in_flight`; it
    # does not wait for them. A run takes up to `entries_per_run` requests of one line to the
    # reviewer on the host agent-job-worker. ON by default (R-KR-37) — without it the requests only
    # accumulate. ``false`` removes the schedule.
    knowledge_review_dispatch_enabled: bool = True
    knowledge_review_dispatch_interval_seconds: int = 120
    # Measured 2026-10-01 (KC-2.0): 2 runs → 72 answers/h, 4 → 148/h, no vendor limit hit;
    # the largest project's inflow averaged ~120 events/h. Above 4 is not measured.
    knowledge_review_runs_in_flight: int = 4
    knowledge_review_entries_per_run: int = KNOWLEDGE_REVIEW_ENTRIES_PER_RUN
    # The second opinion's model is each project's setting since KC-2.18 (R-KR-38): no model the
    # work of a project spends is named only in the environment.
    # Create-race guard, as for the lifecycle sweep. A project's row is
    # written before anything can enqueue into its queue, so the floor only
    # has to outlast a delete racing an enqueue.
    analysis_queue_orphan_min_age_seconds: int = 3600

    # --- Orphan project data (ADR-180) ----------------------------------
    #
    # Graph data whose project no longer exists: measured 2026-09-28 on the stand,
    # 1.58 million nodes of 18 deleted projects, every one in a branch overlay the
    # delete of its day never reached. The sweep ONLY REPORTS — System Health shows
    # each scope with its verdict, and a purge is a person's click that re-checks
    # every condition. ON by default: a report nobody switches on reports nothing
    # (ADR-145). ``false`` removes the schedule.
    orphan_data_sweep_enabled: bool = True
    orphan_data_sweep_interval_seconds: int = 21600
    # A scope written to inside this window is never "purgeable": a project id with
    # no row may still be somebody's live experiment — measured on the stand the same
    # day, `058d2152…` had no row and 43 knowledge entries and conventions written
    # that afternoon.
    orphan_data_quiet_seconds: int = 7 * 24 * 3600

    # --- Vector index reconcile (ADR-191) --------------------------------
    #
    # Every stored point held against the node it names; a point whose source is gone —
    # twice confirmed, half a minute apart — is removed, and the pass is reported to
    # System Health. Measured 2026-09-30 on the stand: 38 of 383 530 points named no node,
    # and no writer would ever remove them. ON by default: an index nobody reconciles keeps
    # every orphan forever (ADR-145). ``false`` removes the schedule.
    vector_index_reconcile_enabled: bool = True
    vector_index_reconcile_interval_seconds: int = 3600

    # --- Analysis-job reconciliation (the other direction) --------------
    #
    # ON by default, like the lifecycle sweep above; what differs is the
    # action: this one never terminates anything. It writes a terminal
    # STATUS on a row whose workflow is demonstrably gone or demonstrably not
    # progressing — a reversible write, and one the workflow itself overwrites
    # if it later recovers and reports. Leaving it off would preserve exactly
    # the condition it exists to end: a stuck analysis and a running analysis
    # looking identical for as long as anyone cares to wait. Kill-switch:
    # ``AI_COUNCIL_ANALYSIS_JOB_RECONCILIATION_ENABLED=false``.
    analysis_job_reconciliation_enabled: bool = True

    # Sweep cadence. Tighter than the lifecycle sweep because the thing it
    # reports is a user-visible lie ("analysing…") rather than a stray
    # workflow, and because a stuck row holds a nightly-sweep concurrency slot.
    analysis_job_reconciliation_interval_seconds: int = 600

    # How old a row must be before the sweep will judge it at all. The
    # authority on "still queued" is the project queue's ``active_job_ids``
    # query, not age — a backlog outlasts any floor — so this is only a guard
    # for the seconds around start-up, where the queue itself may not answer
    # yet.
    analysis_job_orphan_min_age_seconds: int = 900

    # Consecutive workflow-task attempts that mark a live workflow as stalled.
    # Attempt resets to 1 whenever a workflow task completes, so this is not a
    # slowness threshold: it counts failures to execute a single step. A worker
    # restart costs attempt 2; 5 means the run has been failing through
    # exponential backoff and is not recovering on its own (2026-08-18 reached
    # attempts 15 to 44 before anyone noticed).
    analysis_job_stall_attempt_threshold: int = 5

    # Rows judged per sweep. Oldest first, so a backlog drains across sweeps
    # instead of starving its own tail.
    analysis_job_reconciliation_batch_limit: int = 200


settings = Settings()
