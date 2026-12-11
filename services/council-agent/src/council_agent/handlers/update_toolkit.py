"""``UpdateToolkit`` op handler (T-VMU, remote toolkit self-update).

Council dispatches this when an operator clicks "Update" on a VM in the
Settings → Developer VMs page.  The agent is sandboxed (non-root,
``NoNewPrivileges``, venv read-only) and CANNOT update its own venv or
restart itself, so all this handler does is atomically drop an
update-request file into the agent's one writable directory
(``<update_dir>/request.json``).  A root-owned ``council-agent-update.path``
systemd unit watches that file and runs the privileged updater (fetch +
sha256-verify wheels against the manifest, blue/green venv build, atomic
swap, restart, auto-rollback on failure).

Because the real install happens out-of-process and ends in an agent
restart, the terminal ``RpcResponse`` can only confirm the request was
SCHEDULED — Council's durable success signal is the post-restart
``AgentHello.bundle_id``.  The ``target_bundle_id`` is an UNTRUSTED hint
for VM-side logging only; the root updater installs whatever the manifest
at the configured COUNCIL_HOST advertises and verifies it by sha256.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    UpdateToolkitRequest,
    UpdateToolkitResponse,
)

from council_agent.toolkit_update import write_update_request

logger = structlog.get_logger(__name__)


@dataclass
class UpdateToolkitOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: UpdateToolkitResponse
    error: str = ""


async def update_toolkit(
    request: UpdateToolkitRequest,
    *,
    update_dir: Path,
    current_bundle_id: str,
) -> UpdateToolkitOutcome:
    """Schedule a toolkit update by dropping the request file for the updater.

    Returns ``scheduled=False`` + an error string if the file write fails
    (e.g. the update dir is not writable — a misconfigured sandbox); the
    workflow surfaces that as a clean ``dispatch_failed`` rather than
    hanging.
    """
    try:
        write_update_request(update_dir, target_bundle_id=request.target_bundle_id)
    except OSError as exc:
        logger.error(
            "UpdateToolkit: failed to write update request",
            update_dir=str(update_dir),
            error=str(exc),
        )
        return UpdateToolkitOutcome(
            UpdateToolkitResponse(scheduled=False, current_bundle_id=current_bundle_id),
            error=f"failed to schedule toolkit update: {exc}",
        )

    logger.info(
        "UpdateToolkit: scheduled",
        current_bundle_id=current_bundle_id or "(unknown)",
        target_bundle_id=request.target_bundle_id or "(unset)",
    )
    return UpdateToolkitOutcome(
        UpdateToolkitResponse(scheduled=True, current_bundle_id=current_bundle_id),
    )


__all__ = [
    "UpdateToolkitOutcome",
    "update_toolkit",
]
