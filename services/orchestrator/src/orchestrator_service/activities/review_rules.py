"""Staging the bodies of the rules a review dispatch names, where the host reviewer reads them
(ADR-169).

Since contract v10 a review group NAMES the rules it is judged against
(`ReviewGroupInput.rule_refs`) instead of carrying their bodies. Production, 2026-09-25: one
review of 270 files started its workflow with 12 939 026 bytes, mostly rule bodies copied into
every call that needed them, and Temporal's gRPC frontend refused it at 4 MiB — nothing was
reviewed. The bodies now live once, in the ``review-rules`` staging area of the shared clones
volume, under a name derived from each rule's identity (`staging.staged_rule_name`), and no
Temporal message carries them.

Here, in the orchestrator, because it is the one service that both reads graph-service and holds
``/clones`` read-write; review-service has no such mount, and the host worker that READS the
bodies has no graph access.

**What this does NOT do.** It cannot turn a name back into a rule — a name is a digest — so a
name the project's rulebook no longer carries (a rule edited or deleted after the review was
planned, or one with no body) is handed back as MISSING, and the workflow refuses the groups
naming it; this never stages the current body under an old name, which would review a unit
against a rule its fingerprint does not sign. And it reclaims nothing: names age out with the
review material (`review_material.sweep_stale_review_material`), which is why a body found
already staged is touched rather than skipped.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, ProjectRequest
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from ai_council_shared.staging import (
    REVIEW_RULES_AREA,
    StagingArea,
    staged_rule_name,
    staged_rule_text,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: Temporal's allowance for one staging: at most one read of the project's rulebook and a file
#: per missing rule. The workflow dispatches under this, and the stub's transport deadline derives
#: from it (`deadline_for_budget`, case 4 of the budgeted-RPC rule), so the two cannot drift. The
#: read is a listing — seconds on the largest rulebook measured (big-crm, 142 rules) — so the number
#: is a liveness bound, not an expectation.
STAGE_REVIEW_RULES_START_TO_CLOSE_SECONDS = 90


@activity.defn(name="stage_review_rules")
async def stage_review_rules(project_id: str, names: list[str]) -> dict[str, Any]:
    """Make every body *names* asks for readable in the ``review-rules`` area; say what could not be.

    ``{"staged": written, "kept": already_there, "missing": [name, ...]}``. A name already staged
    costs no read at all, so every dispatch of a run after the first reads nothing from the graph.
    The rest come from ONE read of the project's rulebook, each body written whole.

    A read or a write that fails RAISES: this runs under a retry policy, and a reason returned as
    data would silently delete the retry a graph-service restart needs. The workflow turns the
    exhausted retry into a refusal of every group of the dispatch, by name.
    """
    area = StagingArea(Path(settings.clones_dir), REVIEW_RULES_AREA)
    area.root.mkdir(parents=True, exist_ok=True)
    needed: set[str] = set()
    kept = 0
    for name in sorted(set(names)):
        target = area.path(name)
        if target.is_file():
            # The same name is the same body. Touched, so the sweep ages it by use.
            target.touch()
            kept += 1
        else:
            needed.add(name)
    written = 0
    if needed:
        written = await _stage_from_the_rulebook(project_id, area, needed)
    missing = sorted(needed)
    logger.info(
        "stage_review_rules: project %s — %d rule body(ies) written, %d already staged, "
        "%d named and not in the rulebook", project_id, written, kept, len(missing),
    )
    return {"staged": written, "kept": kept, "missing": missing}


async def _stage_from_the_rulebook(project_id: str, area: StagingArea, needed: set[str]) -> int:
    """Write the body of every rule whose name is in *needed*; remove each written name from it."""
    stub, channel = create_stub(
        GraphServiceStub,
        settings.graph_service_host,
        timeout=deadline_for_budget(STAGE_REVIEW_RULES_START_TO_CLOSE_SECONDS),
    )
    try:
        response = await stub.get_conventions(ProjectRequest(project_id=project_id))
    finally:
        await close_channel_safely(channel)
    listing = json.loads(response.json_payload or "{}")
    rules = listing.get("conventions") if isinstance(listing, dict) else None
    if not isinstance(rules, list):
        msg = (
            "graph-service answered the rulebook listing in a shape without `conventions`; "
            "the listing contract changed and no rule could be staged"
        )
        raise TypeError(msg)

    written = 0
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        body = str(rule.get("description") or "")
        name = staged_rule_name(str(rule.get("fqn") or ""), str(rule.get("content_hash") or ""))
        if name not in needed or not body.strip():
            # Not asked for — or asked for and bodiless, which stays missing: an empty file
            # would read as a rule and review against nothing while looking like a review.
            continue
        target = area.path(name)
        # Whole, then renamed into place: a worker reading this name sees the old state or
        # the complete body, never half of one.
        incoming = target.with_name(f".incoming-{os.getpid()}-{target.name}")
        incoming.write_text(staged_rule_text(str(rule.get("name") or ""), body), encoding="utf-8")
        incoming.replace(target)
        needed.discard(name)
        written += 1
    return written


__all__ = ["STAGE_REVIEW_RULES_START_TO_CLOSE_SECONDS", "stage_review_rules"]
