"""Capture knowledge from a task whose MR has merged (AM-11.2).

The forward trigger of AM-11: a completed unit of work produces a knowledge DRAFT, so the
record does not depend on whether the agent remembered to call `store_knowledge`. Our own
CLAUDE.md admits the problem — the `doc-reminder` hook exists because agents forget.

## Where this is called from, and why that is the correctness

`task_mr_poll` observes the merge and signals `TaskLifecycleWorkflow.mr_merged`. Temporal
signals are at-least-once, and that sweep deliberately re-signals after a crash between the
signal and its watermark write; the lifecycle's flag is sticky so re-signalling is a no-op.

Hanging capture off the SIGNAL would therefore write a draft per redelivery. It is called
after the `submitted → completed` state transition instead, a point `run()` reaches exactly
once. That also respects the sweep's own documented division of labour: the lifecycle state
machine owns transitions, the sweep only observes.

## Capture never costs the task

A task that shipped has shipped. Forge unreachable, graph busy, extractor confused — the merge
still happened and the workflow must still advance to `archived`. So this never raises: every
failure becomes a report the caller can log. `gather` and `write` are injected, which is what
makes that testable without Temporal, a forge or a graph.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from ai_council_shared.knowledge_source_key import ticket_ref_tags
from ai_council_shared.work_extractor import (
    WorkUnit,
    assess_work_unit,
    build_draft_proposal,
    extract_ticket_refs,
    mr_work_ref,
)
from temporalio import activity

from orchestrator_service.activities.ticket_lookup import resolve_ticket_material

__all__ = ["CaptureInput", "capture_task_knowledge"]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CaptureInput:
    """Which task merged, and in which project its knowledge belongs."""

    task_id: str
    project_id: str
    # Forge coordinates, exactly as `task_mr_poll` carries them.
    user_id: str = ""
    provider: str = ""
    provider_repo_id: str = ""
    mr_provider_id: str = ""


#: How long one knowledge capture may take after a merge, in seconds: two forge reads, the
#: task diff and one graph write. Every stub the capture opens derives its deadline from it,
#: and ``TaskLifecycleWorkflow`` builds its ``start_to_close`` from it — one allowance, two
#: uses, so the generic 120 s transport default is never the cap that fires first.
CAPTURE_KNOWLEDGE_BUDGET_S = 120


class _WorkData(Protocol):
    """What the data step must supply — the material AM-11.1 needs.

    A Protocol rather than a concrete class so the forge/diff plumbing can evolve without
    this module or its tests following it around.
    """

    title: str
    description: str
    changed_files: tuple[str, ...]
    commit_sha: str
    discussion: tuple[str, ...]
    tickets: tuple[str, ...]
    #: AF-160. Declared here as well as on `GatheredWork`, because this Protocol IS a hop: it
    #: states what the activity may read, so a field the producer carries and this does not
    #: declare cannot cross. pyright named it; nothing at runtime would have.
    ticket_refs: tuple[str, ...]
    mr_ref: str


async def capture_task_knowledge(
    inp: CaptureInput,
    gather: Callable[[CaptureInput], Awaitable[_WorkData]],
    write: Callable[..., Awaitable[Any]],
) -> dict[str, Any]:
    """Extract a draft from a merged task. Never raises.

    Returns a report: ``captured`` plus a ``reason`` when nothing was written. A silent skip
    would be indistinguishable from the trigger never firing, which is the failure mode that
    makes an automatic capture impossible to trust or debug.
    """
    try:
        data = await gather(inp)
    except Exception as exc:
        logger.warning(
            "Knowledge capture skipped for task %s: could not gather work data: %s",
            inp.task_id, exc,
        )
        return {"captured": False, "reason": f"could not gather work data: {exc}"}

    unit = WorkUnit(
        source="mr",
        identifier=data.mr_ref,
        title=data.title,
        description=data.description,
        changed_files=list(data.changed_files),
        commit_sha=data.commit_sha,
        discussion=list(data.discussion),
        tickets=list(data.tickets),
    )
    proposal = build_draft_proposal(unit)
    if proposal is None:
        # The gate refused it — a dependency bump, or a merge with no explanation. Reported in
        # the gate's own words rather than silently, so "nothing worth capturing" stays
        # distinguishable from "the trigger is broken".
        reason = assess_work_unit(unit).reason
        logger.info("Nothing worth capturing from task %s: %s", inp.task_id, reason)
        return {"captured": False, "reason": reason}

    try:
        await write(
            project_id=inp.project_id,
            title=proposal["title"],
            # The body is the rationale as written by humans, plus the reference back to the
            # work. Nothing is paraphrased here — see AM-11.1 on why summarising is L11.
            content=(
                f"{proposal['rationale']}\n\n"
                f"Captured from {proposal['work_ref']} at commit {proposal['commit_sha']}."
            ),
            provisional=True,
            provenance_source=proposal["provenance_source"],
            cited_files=proposal["cited_files"],
            work_ref=proposal["work_ref"],
            ticket_refs=data.ticket_refs,
        )
    except Exception as exc:
        logger.warning(
            "Knowledge capture failed to write a draft for task %s: %s", inp.task_id, exc,
        )
        return {"captured": False, "reason": f"could not write the draft: {exc}"}

    return {"captured": True, "work_ref": proposal["work_ref"]}


# ---------------------------------------------------------------------------
# The real data step and the activity Temporal registers
# ---------------------------------------------------------------------------


@dataclass
class GatheredWork:
    """Work data assembled from the forge and the task stand."""

    title: str = ""
    description: str = ""
    changed_files: tuple[str, ...] = ()
    commit_sha: str = ""
    discussion: tuple[str, ...] = ()
    tickets: tuple[str, ...] = ()
    #: External ids of the tickets `tickets` was built from — the LINK, kept beside the prose
    #: rather than recomputed from it (AF-160). Deriving it back out of the material would be
    #: a parser over text this module formatted, which is the shape this repository keeps
    #: measuring as a false zero.
    ticket_refs: tuple[str, ...] = ()
    mr_ref: str = ""


async def gather_from_forge_and_stand(inp: CaptureInput) -> GatheredWork:
    """Fetch the merged MR and the files it touched.

    The MR supplies the rationale (`description`) and the commit (`merge_commit_sha`) — the
    two things AM-10.1 needs recorded exactly, which is why provenance had to land first.

    The file list is **best-effort**: `GetTaskDiff` reads the task's working stand, and after
    completion that stand may already be cleaned up. An empty list is not papered over — the
    extractor's gate refuses a unit with no substantive files, so a capture with no evidence
    produces no draft rather than a draft asserting the change touched nothing.
    """
    from ai_council_proto.ai_council.forge.v1 import (  # noqa: PLC0415
        ForgeServiceStub,
        GetMrStateRequest,
        ListMrNotesRequest,
    )
    from ai_council_proto.ai_council.task_workspace.v1 import (  # noqa: PLC0415
        GetTaskDiffRequest,
        TaskWorkspaceServiceStub,
    )
    from ai_council_shared.grpc_client import (  # noqa: PLC0415
        close_channel_safely,
        create_stub,
        deadline_for_budget,
    )

    from orchestrator_service.config import settings  # noqa: PLC0415

    deadline = deadline_for_budget(CAPTURE_KNOWLEDGE_BUDGET_S)
    mr_stub, mr_channel = create_stub(
        ForgeServiceStub, settings.forge_service_host, timeout=deadline,
    )
    try:
        mr_resp = await mr_stub.get_mr_state(
            GetMrStateRequest(
                user_id=inp.user_id,
                provider=inp.provider,
                provider_repo_id=inp.provider_repo_id,
                provider_mr_id=inp.mr_provider_id,
            ),
        )
    finally:
        await close_channel_safely(mr_channel)

    mr = mr_resp.mr

    # Review discussion is rationale too, and often the ONLY rationale: plenty of merges
    # carry a one-line description and the actual reasoning in the comments. Without this
    # the gate would refuse exactly those, which is the opposite of the intent.
    discussion: tuple[str, ...] = ()
    notes_stub, notes_channel = create_stub(
        ForgeServiceStub, settings.forge_service_host, timeout=deadline,
    )
    try:
        notes_resp = await notes_stub.list_mr_notes(
            ListMrNotesRequest(
                user_id=inp.user_id,
                provider=inp.provider,
                provider_repo_id=inp.provider_repo_id,
                provider_mr_id=inp.mr_provider_id,
            ),
        )
        discussion = tuple(
            body for n in (notes_resp.notes or [])
            if (body := str(getattr(n, "body", "") or "").strip())
        )
    except Exception as exc:
        # Best-effort like the diff: no notes is a weaker draft, not a failed capture.
        logger.info("No MR notes for task %s (%s)", inp.task_id, exc)
    finally:
        await close_channel_safely(notes_channel)

    files: tuple[str, ...] = ()
    diff_stub, diff_channel = create_stub(
        TaskWorkspaceServiceStub, settings.task_workspace_service_host, timeout=deadline,
    )
    try:
        diff = await diff_stub.get_task_diff(GetTaskDiffRequest(task_id=inp.task_id))
        files = tuple(str(getattr(f, "path", "") or "") for f in (diff.files or []))
        files = tuple(p for p in files if p)
    except Exception as exc:
        # Best-effort by design: the stand is often gone by now. Logged, never fatal.
        logger.info(
            "No diff available for task %s at capture time (%s); the gate will decide",
            inp.task_id, exc,
        )
    finally:
        await close_channel_safely(diff_channel)

    # AF-4: the extractor's third input, which no caller filled until now — `tickets` was
    # declared, gated on, and always empty here, so the forward trigger and the seed were
    # handing ONE extractor two different shapes of input. Resolved against the project's own
    # ticket projection, so an unanswered reference contributes nothing.
    title = str(mr.title or "")
    description = str(mr.description or "")
    resolved = await resolve_ticket_material(
        inp.project_id, extract_ticket_refs(title, description),
    )

    return GatheredWork(
        title=title,
        description=description,
        changed_files=files,
        commit_sha=str(mr.merge_commit_sha or ""),
        # The web URL is the reference a human can follow; the numeric id alone is not.
        # One shape for both producers — see ``mr_work_ref`` (AF-122).
        discussion=discussion,
        tickets=resolved.material,
        ticket_refs=resolved.external_ids,
        mr_ref=mr_work_ref(mr.web_url, mr.provider_mr_id),
    )


@activity.defn
async def capture_knowledge_after_merge(inp: CaptureInput) -> dict[str, Any]:
    """Activity Temporal will call once the task reaches ``completed`` (AM-11.2).

    A thin wrapper binding the real data step and the real write to the pure logic above, so
    the decision-making stays testable without Temporal, a forge or a graph.

    Called from `TaskLifecycleWorkflow` right after the `submitted → completed` transition —
    a point `run()` reaches exactly once, unlike the at-least-once `mr_merged` signal.
    """
    return await capture_task_knowledge(
        inp, gather=gather_from_forge_and_stand, write=_write_provisional_entry,
    )


async def _write_provisional_entry(
    *,
    project_id: str,
    title: str,
    content: str,
    provisional: bool,
    provenance_source: str,
    cited_files: list[str],
    work_ref: str,
    ticket_refs: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Write the draft through graph-service, in the provisional layer (AM-6.1).

    Spelled out rather than `**kwargs` so the contract with `capture_task_knowledge` is
    checkable: a renamed field becomes a type error instead of a silently dropped argument.
    """

    from ai_council_proto.ai_council.graph.v1 import (  # noqa: PLC0415
        CreateKnowledgeRequest,
        GraphServiceStub,
    )
    from ai_council_shared.grpc_client import (  # noqa: PLC0415
        close_channel_safely,
        create_stub,
        deadline_for_budget,
    )

    from orchestrator_service.config import settings  # noqa: PLC0415

    # The draft write's own budget — the capture's, and also what one entry of the historical
    # seed's loop gets, where stretching one write to the seed's whole allowance would let a
    # hung write eat every other merge request's turn.
    stub, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(CAPTURE_KNOWLEDGE_BUDGET_S),
    )
    try:
        resp = await stub.create_knowledge(
            CreateKnowledgeRequest(
                project_id=project_id,
                type="changelog",
                title=title,
                content=content,
                format="markdown",
                # The whole point of the trigger: a machine-assembled entry lands in the
                # provisional layer, carrying where it came from (AM-6.1 / AM-10.1).
                provisional=provisional,
                provenance_source=provenance_source,
                cited_files=json.dumps(cited_files),
                # The slot: one unit of work gets at most one draft (AM-11.3), so the
                # merge trigger is safe to re-fire and the historical seed safe to re-run.
                provenance_work_ref=work_ref,
                # AF-160: the tickets this unit of work NAMED, in their own tag vocabulary.
                # `ticket_ref=` deliberately is not `ticket_id=`: the latter is an upsert SLOT,
                # so spelling a reference that way would let a ticket's distillation overwrite
                # this draft. Empty stays empty rather than becoming `[]` — a blank tag list is
                # the same "shared slot" mistake the work reference avoids one field up.
                tags=json.dumps(ticket_ref_tags(ticket_refs)) if ticket_refs else "",
            ),
        )
        # Returned, not discarded: the graph reports `already_captured` when the work's slot
        # was taken, and a caller that ignores it counts a skip as a capture. A re-run then
        # reports the same number as the first run while writing nothing — a metric that
        # cannot be told apart from the feature working.
        return dict(json.loads(resp.json_payload))
    finally:
        await close_channel_safely(channel)
