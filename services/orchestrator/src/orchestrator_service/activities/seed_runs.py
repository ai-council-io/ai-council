"""Which repositories still owe a knowledge seed, and the journal of what happened (AF-3).

The seed itself has existed since AM-11.3 and had no caller at all: registered in the worker,
startable only by hand in Temporal. Giving it one raised two questions this module answers.

## Where "have I done this yet" lives

Not in the analysis workflow — AM-11.3 rejected that, and rightly: a one-off gated inside a
recurring workflow drags its own bookkeeping into a place with no reason to know about it.
And not in a hook on the route that links a forge repository, because a project acquires
those by three different routes today and will acquire more; anything that must be remembered
at each of them is the hand-maintained registry this codebase has already been bitten by four
times.

It lives in a journal, read by a sweep. The sweep asks a durable question — "which forge
repositories have no successful seed?" — and cannot be forgotten, because forgetting would
require deleting it. It also covers every project that already exists, which no trigger bolted
onto a creation path ever would.

## Why the journal is also the operator's answer

The same rows are what the Knowledge screen reads. `history_truncated` was built so a
truncated sweep could not read as a complete one; that is worth nothing while the answer has
nowhere to go. One table, two readers, and neither of them is a log file.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from ai_council_proto.ai_council.state.v1 import (
    KnowledgeSeedRun,
    ListRepositoriesToSeedRequest,
    RecordKnowledgeSeedRunRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

__all__ = [
    "RepositorySeedTarget",
    "SeedRunReport",
    "list_repositories_to_seed",
    "record_seed_run",
]

logger = logging.getLogger(__name__)


@dataclass
class RepositorySeedTarget:
    """One repository the seed should walk, with the identity to walk it as.

    The identity is a FORGE identity and is needed only to list merge requests. A row without
    one is still a target: `history_lister_for` reads its commits instead.
    """

    project_id: str
    repository_id: str
    provider: str
    provider_repo_id: str
    repository_name: str = ""
    #: The project OWNER, and only the owner (ADR-024 §3). May be empty — see
    #: `list_repositories_to_seed` on why such a row is returned rather than filtered.
    owner_id: str = ""


@dataclass
class SeedRunReport:
    """What one repository's seed did, on its way to the journal."""

    project_id: str
    repository_id: str
    provider: str = ""
    provider_repo_id: str = ""
    status: str = "succeeded"
    captured: int = 0
    already_captured: int = 0
    failed_units: int = 0
    #: Did the cap cut this repository's history short? ``None`` — the default — means nobody
    #: could tell, which is the state a run that never reached the forge is in. Never widened
    #: to a count: see `seed_history_coverage`.
    history_truncated: bool | None = None
    reason: str = ""
    triggered_by: str = "sweep"
    started_at: str = ""
    finished_at: str = ""


@dataclass
class SeedTargets:
    """Activity result: the targets, and whether resolving them worked at all.

    ``resolved`` separates "this project has no repositories" from "state-service did
    not answer". Both give an empty list, and only one of them is an answer — the distinction
    this programme keeps having to add back.
    """

    targets: list[RepositorySeedTarget] = field(default_factory=list)
    resolved: bool = True
    error: str = ""


@activity.defn
async def list_repositories_to_seed(
    project_id: str = "",
    include_seeded: bool = False,
) -> SeedTargets:
    """Repositories that still owe a seed — every provider, not only the forges. Resolved LATE.

    Deliberately not at RPC time: `resolve_analyze_input` records why, after the 2026-07-09
    incident — a repository set read on the request boundary is a snapshot that the workflow
    then acts on minutes later, and the state it acts on must be the state at the moment it
    acts.

    Errors are data. A state-service blip must not fail the sweep for every project; the next
    fire retries from the same journal.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.list_repositories_to_seed(
            ListRepositoriesToSeedRequest(
                retry_after_hours=settings.knowledge_seed_retry_after_hours,
                project_id=project_id,
                include_seeded=include_seeded,
            ),
        )
    except Exception as exc:
        logger.warning(
            "Could not list repositories to seed (project=%r): %s",
            project_id or "<all>", exc, exc_info=True,
        )
        return SeedTargets(resolved=False, error=str(exc))
    finally:
        await close_channel_safely(channel)

    return SeedTargets(targets=[
        RepositorySeedTarget(
            project_id=r.project_id,
            repository_id=r.repository_id,
            provider=r.provider,
            provider_repo_id=r.provider_repo_id,
            repository_name=r.repository_name,
            owner_id=r.owner_id,
        )
        for r in resp.repositories
    ])


def _ts(value: str) -> object:
    """An ISO instant as the wire timestamp, or absent when the caller did not say."""
    from ai_council_proto.ai_council.common.v1 import Timestamp  # noqa: PLC0415

    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return Timestamp(seconds=int(moment.timestamp()), nanos=0)


@activity.defn
async def record_seed_run(report: SeedRunReport) -> bool:
    """Append one journal row. Returns whether it landed; never raises.

    A failed journal write must not fail the seed that already did its work — the drafts are
    in the graph either way, and the work-reference slot means the next run will not duplicate
    them. What is lost is the operator's record, which is worth a log line and a retry, not a
    rollback of real work.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.record_knowledge_seed_run(
            RecordKnowledgeSeedRunRequest(
                run=KnowledgeSeedRun(
                    project_id=report.project_id,
                    repository_id=report.repository_id,
                    provider=report.provider,
                    provider_repo_id=report.provider_repo_id,
                    status=report.status,
                    captured=report.captured,
                    already_captured=report.already_captured,
                    failed_units=report.failed_units,
                    history_truncated=report.history_truncated,
                    reason=report.reason,
                    triggered_by=report.triggered_by,
                    started_at=_ts(report.started_at),  # type: ignore[arg-type]
                    finished_at=_ts(report.finished_at),  # type: ignore[arg-type]
                ),
            ),
        )
    except Exception as exc:
        logger.warning(
            "Could not journal the knowledge seed run for repository %s: %s",
            report.repository_id, exc, exc_info=True,
        )
        return False
    finally:
        await close_channel_safely(channel)
    return True
