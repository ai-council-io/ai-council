"""Temporal activity: hand a freshly-cloned stand its deployment environment.

Runs immediately after CloneRepo. Reads the project's deployment bundle from
state-service (manifest + secret VALUES) and dispatches a ``ProvisionDeployment``
op to the VM agent, which writes the files, reports the variables to export, and
protects everything it placed from commit and from the diff.

Why the values travel through here rather than being fetched by the worker: the
worker must never have an API that returns a secret. A worker that reads an
injected instruction in a code comment would call one in good faith; with no such
call available there is nothing to exfiltrate through. Council pushes, the stand
receives, the model is never in the path.

Errors-as-data: a project with no deployment configuration is the common case and
returns an empty result. A genuine failure is reported so the workflow can log it
WITHOUT failing the task — a task that cannot deploy is degraded, not dead, and
killing the clone over it would be worse than the problem.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from ai_council_proto.ai_council.agent.v1 import (
    DeploymentItem,
    ProvisionDeploymentRequest,
    RpcRequest,
)
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetProjectDeploymentBundleRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

# Generous: writing a handful of small files. Its own budget, so the transport
# deadline downstream is derived from it rather than racing it.
PROVISION_TIMEOUT_SECONDS = 120


@dataclass
class ProvisionDeploymentResult:
    """What the stand ended up with. Never carries a secret VALUE."""

    placed_paths: list[str] = field(default_factory=list)
    staged_names: list[str] = field(default_factory=list)
    exported_variables: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)
    # Non-empty when provisioning could not run at all. The task continues.
    error: str = ""


@activity.defn
async def provision_task_deployment(
    task_id: str,
    project_id: str,
    vm_id: str,
) -> ProvisionDeploymentResult:
    """Fetch the project's deployment bundle and materialise it into the stand."""
    if not task_id or not project_id or not vm_id:
        return ProvisionDeploymentResult(
            error="task_id, project_id and vm_id are required",
        )

    # Under the same allowance as the dispatch below: this read runs inside the activity
    # Temporal gives PROVISION_TIMEOUT_SECONDS plus a margin, so the generic default must
    # not be the cap that fires first.
    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(PROVISION_TIMEOUT_SECONDS),
    )
    try:
        bundle = await stub.get_project_deployment_bundle(
            GetProjectDeploymentBundleRequest(project_id=project_id),
        )
    except Exception as exc:  # noqa: BLE001 — degraded, never fatal to the task
        logger.warning(
            "provision: could not read the deployment bundle for project %s",
            project_id, exc_info=True,
        )
        return ProvisionDeploymentResult(error=f"deployment bundle unavailable: {exc}")
    finally:
        await close_channel_safely(channel)

    # A recorded recipe is the signal that this project is MEANT to be brought up
    # here, so the stand can start warming its stack at clone time instead of
    # leaving the worker to discover, on its own turn, that a cold stack takes
    # longer than a turn. Projects nobody has described stay untouched — 33
    # containers per task that never needs them is not a saving.
    warm = bool(bundle.manifest.strip())

    if not bundle.secrets and not warm:
        # Nothing configured for this project — the common case, not a failure.
        return ProvisionDeploymentResult()

    # The dispatch happens INSIDE this activity, not in the workflow, because
    # Temporal persists activity arguments in workflow history and renders them
    # in its UI. A secret that crosses the workflow boundary is a secret in
    # Temporal's database.
    request = RpcRequest(
        request_id=uuid.uuid4().hex,
        provision_deployment=ProvisionDeploymentRequest(
            task_id=task_id,
            warm_stack=warm,
            items=[
                DeploymentItem(
                    kind=s.kind,
                    name=s.name,
                    target_path=s.target_path,
                    value=s.value,
                )
                for s in bundle.secrets
            ],
        ),
    )

    agent_stub, agent_channel = create_stub(
        AgentGatewayServiceStub, settings.agent_gateway_host,
        timeout=deadline_for_budget(PROVISION_TIMEOUT_SECONDS),
    )
    try:
        dispatch = await agent_stub.dispatch_to_agent(
            DispatchToAgentRequest(
                vm_id=vm_id,
                rpc_request=request,
                timeout_seconds=PROVISION_TIMEOUT_SECONDS,
            ),
            # The request carries its own budget, so the transport deadline is
            # derived from it — otherwise the two race and the transport's
            # generic error replaces agent-gateway's specific one.
            timeout=deadline_for_budget(PROVISION_TIMEOUT_SECONDS),
        )
    except Exception as exc:  # noqa: BLE001 — degraded, never fatal to the task
        logger.warning(
            "provision: dispatch to vm %s failed for task %s",
            vm_id, task_id, exc_info=True,
        )
        return ProvisionDeploymentResult(error=f"agent dispatch failed: {exc}")
    finally:
        await close_channel_safely(agent_channel)

    response = dispatch.rpc_response
    if response.error:
        return ProvisionDeploymentResult(error=response.error)
    placed = response.provision_deployment
    if placed is None:
        # The agent answered a different op than we asked for — a version skew
        # between Council and the VM toolkit. Say so instead of crashing on an
        # attribute the caller cannot see is missing.
        return ProvisionDeploymentResult(
            error=(
                "agent returned no provision_deployment payload — the VM "
                "toolkit predates this op; update it from Settings → VMs"
            ),
        )
    return ProvisionDeploymentResult(
        placed_paths=list(placed.placed_paths),
        staged_names=list(placed.staged_names),
        exported_variables=list(placed.exported_variables),
        refusals=list(placed.refusals),
    )
