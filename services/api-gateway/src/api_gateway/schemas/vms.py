"""Pydantic schemas for Developer VMs REST endpoints (T3.3.b, ADR-025)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

#: Where an agent runs (RN-5.2): a developer's machine, or the local agent the installation registers
#: on the Council server itself. Mirrors ``_VM_PLACEMENTS`` in state_service.servicer, which refuses
#: anything else.
Placement = Literal["vm", "council_host"]


class CreateVMRequest(BaseModel):
    """Input for the Add VM flow.

    Expiration is expressed in days rather than absolute epoch so the UI
    can show a friendly control ("30 days / 90 days / 365 days") without
    dealing with clock drift between browser and server. The api-gateway
    converts to epoch before forwarding to state-service.
    """

    name: str = Field(..., min_length=1, max_length=255)
    scopes: list[str] = Field(
        ..., min_length=1,
        description="Permissions granted to the agent token (e.g. ['exec', 'dev_server']).",
    )
    expires_days: int = Field(
        30,
        ge=1,
        le=365,
        description=(
            "Token TTL in whole days. Maxes out at one year; a fresh token for the "
            "same VM comes from POST /vms/{id}/token."
        ),
    )
    placement: Placement = Field(
        "vm",
        description=(
            "'council_host' marks the local agent the installation registers on the Council server "
            "(RN-5.2); only a platform admin may claim it. Everything a person enrols is 'vm'."
        ),
    )


class SetVMCompaniesRequest(BaseModel):
    """Input for PUT /api/v1/vms/{vm_id}/companies (RN-D21)."""

    company_ids: list[str] = Field(
        ...,
        max_length=1000,
        description=(
            "The companies whose members may run tasks on the VM — the whole set; [] closes it to "
            "every company. A caller who is not a platform admin names only companies they belong "
            "to, and the VM's other companies stay as they were."
        ),
    )


class IssueVMTokenRequest(BaseModel):
    """Input for POST /api/v1/vms/{vm_id}/token — the lifetime of the fresh token."""

    expires_days: int = Field(
        30, ge=1, le=365, description="Token TTL in whole days, as at enrolment.",
    )


class VMResponse(BaseModel):
    """Single developer_vm row. Matches proto DeveloperVm with friendlier names."""

    id: str
    may_manage: bool = Field(
        description=(
            "Whether the caller may act on this VM (set its host, update its toolkit, revoke "
            "or delete it). False for a VM listed only because `settings:vms:view` opens the "
            "company's fleet for reading (ADR-120)."
        ),
    )
    may_run_tasks: bool = Field(
        description=(
            "Whether the caller may run a task on this VM: whoever may manage it, and every member "
            "of a company it is open to (`shared_company_ids`, RN-D21). The New Task dialog offers "
            "a VM on this."
        ),
    )
    shared_company_ids: list[str] = Field(
        default_factory=list,
        description=(
            "The companies whose members may run tasks on the VM without a grant on it (RN-D21). "
            "The local agent starts open to the default company, a developer's VM to none."
        ),
    )
    user_id: str
    name: str
    enrollment_status: str
    first_connected_at: int = Field(
        0,
        description="Epoch seconds, 0 = never connected.",
    )
    last_seen_at: int = Field(0, description="Epoch seconds, 0 = never seen.")
    revoked_at: int = Field(
        0,
        description="Epoch seconds, 0 = still active.",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Agent-reported self-description (os, kernel, …).",
    )
    created_at: int
    placement: Placement = Field(
        "vm",
        description=(
            "Where the agent runs (RN-5.2): 'vm' — a developer's machine; 'council_host' — "
            "the local agent on the Council server, updated by upgrading AI Council rather "
            "than by a toolkit update."
        ),
    )
    vm_host: str = Field(
        "",
        description=(
            "Operator-managed network address the Council reaches the VM "
            "at for dev-server preview proxying (T10.4.c.0).  Empty string "
            "= unset; the dev-server flow fails fast with a helpful error "
            "until the operator populates it via PUT /vms/{id}/host or "
            "the agent's heartbeat self-reports it (T10.4.followup-b.2)."
        ),
    )
    # --- Toolkit version tracking (T-VMU) ---
    installed_bundle_id: str = Field(
        "",
        description=(
            "Content-derived bundle id the agent reports it is running. "
            "Empty = unknown (agent predates the feature or never "
            "connected).  Compared with ``latest_bundle_id`` to light the "
            "'update available' badge."
        ),
    )
    agent_version: str = Field(
        "", description="Human/git display string for the installed toolkit.",
    )
    update_status: str = Field(
        "",
        description=(
            "Lifecycle of the most recent remote update: ''/updating/"
            "succeeded/failed/rolled_back/timed_out/dispatch_failed."
        ),
    )
    update_error: str = Field(
        "", description="Human-readable failure reason for a failed/rolled-back update.",
    )
    toolkit_updated_at: int = Field(
        0, description="Epoch seconds of the last terminal update outcome; 0 = never.",
    )
    requested_bundle_id: str = Field(
        "", description="Bundle id the in-flight / most-recent update targeted.",
    )
    latest_bundle_id: str = Field(
        "",
        description=(
            "Latest available bundle id from the manifest.  Differs from "
            "``installed_bundle_id`` ⇒ an update is available.  Empty when "
            "the manifest is momentarily unreachable."
        ),
    )
    latest_display_version: str = Field(
        "", description="Human/git display string for the latest available toolkit.",
    )
    # --- Host resources, latest reading (2026-08-10) ---
    #
    # ``resources_at`` is the discriminator and the reason these are ints rather
    # than a nested object: 0 means this VM has never reported a reading — an
    # agent predating resource telemetry, or one that has not heartbeat since —
    # which is a DIFFERENT fact from "0 %" and must render as "unknown", never as
    # a measurement. A zero in any other field beside a non-zero
    # ``resources_at`` is genuine: an idle box really does report 0 % CPU.
    cpu_pct: float = Field(
        0.0,
        description=(
            "Busy percent over the interval since the agent's previous "
            "heartbeat, across all cores (0..100). iowait counts as idle, so a "
            "box blocked on storage does not read as busy. Meaningless unless "
            "``resources_at`` is non-zero."
        ),
    )
    mem_used_bytes: int = Field(
        0, description="MemTotal - MemAvailable (not - MemFree, which excludes cache).",
    )
    mem_total_bytes: int = Field(0, description="MemTotal in bytes.")
    disk_used_bytes: int = Field(
        0,
        description=(
            "Used bytes on the filesystem holding the agent's WORK DIR — where "
            "task stands live — not ``/``. That is the one that fills and wedges "
            "a task."
        ),
    )
    disk_total_bytes: int = Field(
        0, description="Total bytes of the work-dir filesystem.",
    )
    resources_at: int = Field(
        0,
        description=(
            "Epoch seconds of the reading above. 0 = this VM has never reported "
            "one, so every other resource field must be shown as unknown. A "
            "stale timestamp means the VM went quiet, NOT that it is idle."
        ),
    )


class ListVMsResponse(BaseModel):
    vms: list[VMResponse]


class ToolkitUpdateResponse(BaseModel):
    """Response from POST /api/v1/vms/{vm_id}/toolkit/update (T-VMU)."""

    workflow_id: str = Field(
        ..., description="Deterministic Temporal workflow id (toolkit-update-<vm_id>).",
    )
    target_bundle_id: str = Field(
        ..., description="The bundle id the update is driving toward (latest).",
    )


class SetVMHostRequest(BaseModel):
    """Input for PUT /api/v1/vms/{vm_id}/host (T10.4.followup-b.1).

    Empty string is valid and explicitly clears the column (the
    state-service servicer treats empty → NULL).  Scheme prefixes
    (``http://``, ``ssh://``, …) are rejected by state-service — this
    is a network address, not a URL.

    The state-service caps it at 255 chars; the api-gateway pins a
    looser ``max_length`` here so the 400 surfaces at the FastAPI
    validation layer with a friendly error instead of bubbling through
    a gRPC INVALID_ARGUMENT translation.
    """

    vm_host: str = Field(
        ...,
        max_length=255,
        description=(
            "Bare hostname / IPv4 / bracketed IPv6 the Caddy preview "
            "proxy will dial.  Empty string clears the column."
        ),
    )


class CreateVMResponse(BaseModel):
    """Response from the Add VM flow — the token is returned once.

    ``token`` is the encoded JWT the agent installs. The UI MUST show it
    exactly once and never persist it client-side; after the modal is
    closed it's gone. Re-issue requires a rotate (T3.3 follow-up).
    """

    vm: VMResponse
    token: str = Field(..., description="Agent JWT. One-shot; not re-retrievable.")
    expires_at: int = Field(..., description="Token expiry, epoch seconds.")
    install_command: str = Field(
        ...,
        description=(
            "Copy-paste bootstrap command for the developer's VM. Renders "
            "the AI_COUNCIL_API_TOKEN env var inline with the minted JWT."
        ),
    )


class IssueVMTokenResponse(BaseModel):
    """A fresh agent token for an existing VM (RN-5.2), returned once like the first one.

    The VM keeps its id, so the tasks bound to it stay bound; its earlier live tokens are
    revoked in the ledger, and agent-gateway and api-gateway refuse each of them the next time it
    authenticates. A control stream already open on an old token runs until it reconnects.
    """

    vm: VMResponse
    token: str = Field(..., description="Agent JWT. One-shot; not re-retrievable.")
    expires_at: int = Field(..., description="Token expiry, epoch seconds.")
    tokens_retired: int = Field(
        ..., description="Earlier live tokens of this VM the ledger now marks revoked.",
    )


class VMResourceSamplePoint(BaseModel):
    """One retained host reading.

    Unlike `VMResponse`, a zero here is a MEASURED zero: a sample exists only
    because a reading arrived, so there is no discriminator to carry.
    """

    sampled_at: int = Field(description="Epoch seconds of the reading.")
    cpu_pct: float = 0.0
    mem_used_bytes: int = 0
    mem_total_bytes: int = 0
    disk_used_bytes: int = 0
    disk_total_bytes: int = 0


class VMResourceHistoryResponse(BaseModel):
    """One hour of readings, one a minute, oldest first.

    The window is the retention, so there is nothing to page and no range to
    request: an empty list means this VM has no history — normal for an agent
    predating resource telemetry.
    """

    samples: list[VMResourceSamplePoint] = Field(default_factory=list)
