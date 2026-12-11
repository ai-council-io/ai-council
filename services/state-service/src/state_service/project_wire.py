"""A project and its repositories on the wire: the converters to the ``Project`` and ``Repository`` messages."""

from __future__ import annotations

import json
from datetime import datetime

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from ai_council_proto.ai_council.state.v1 import (
    ProjectClearOutcome,
    ProjectPurge,
)
from ai_council_proto.ai_council.state.v1 import (
    Repository as ProtoRepository,
)
from ai_council_shared.forge_providers import (
    PROJECT_PROVIDER_KEYS,
)

from state_service.models import (
    Project,
    Repository,
)


def _repository_to_proto(r: Repository) -> ProtoRepository:
    return ProtoRepository(
        id=r.id,
        project_id=r.project_id,
        name=r.name,
        description=r.description or "",
        provider=r.provider or "local",
        canonical_url=r.canonical_url or "",
        provider_repo_id=r.provider_repo_id or "",
        default_branch=r.default_branch or "",
        local_path=r.local_path or "",
        last_polled_sha=r.last_polled_sha or "",
        last_batch_sha=r.last_batch_sha or "",
        poll_consecutive_failures=r.poll_consecutive_failures or 0,
        # Absent (seconds=0) means "due now", which is what a NULL column and a
        # successful poll both mean. Declared here as well as on the row because
        # the sweep decides the skip from the PROTO, and a field this mapper
        # forgot would silently restore the every-five-minutes behaviour with
        # every test still green.
        poll_next_at=Timestamp(
            seconds=int(r.poll_next_at.timestamp()) if r.poll_next_at else 0,
        ),
        poll_last_error=r.poll_last_error or "",
        created_at=Timestamp(
            seconds=int(r.created_at.timestamp()) if r.created_at else 0,
        ),
        updated_at=Timestamp(
            seconds=int(r.updated_at.timestamp()) if r.updated_at else 0,
        ),
    )


def _project_to_proto(p: Project) -> ProtoProject:
    ts = Timestamp(
        seconds=int(p.created_at.timestamp()) if p.created_at else 0,
    )
    # ADR-046: populate ``repositories`` only when the relationship was
    # eagerly loaded (get_project / list_projects use selectinload). Reading
    # the instance dict avoids triggering lazy IO outside the session, so
    # callers holding a detached / partially-loaded row still convert fine
    # (they just emit an empty list).
    loaded_repos: list[Repository] = p.__dict__.get("repositories") or []
    # ADR-046 (M8.1): the wire-level legacy identity fields are DERIVED
    # from the FIRST repository — the mirror columns were dropped in
    # migration 036; the repository set is the only source of identity.
    first = loaded_repos[0] if loaded_repos else None
    if first is not None:
        d_provider = first.provider or "local"
        d_canonical = (
            first.canonical_url
            if d_provider != "local"
            else f"local://{p.id}"
        )
        d_provider_project_id = first.provider_repo_id or ""
        d_default_branch = first.default_branch or ""
        d_last_polled = first.last_polled_sha or ""
        d_path = p.local_clone_path or first.local_path or ""
    else:
        # Loaded-and-empty (code-less project) — and, after M8.1.b dropped
        # the mirror columns, also the only remaining shape for rows
        # converted without the relationship: synthetic local identity.
        d_provider = "local"
        d_canonical = f"local://{p.id}"
        d_provider_project_id = ""
        d_default_branch = ""
        d_last_polled = ""
        d_path = p.local_clone_path or ""
    return ProtoProject(
        id=p.id,
        name=p.name,
        path=d_path,
        languages=list(p.languages) if p.languages else [],
        created_at=ts,
        updated_at=ts,
        canonical_url=d_canonical,
        provider=d_provider,
        provider_project_id=d_provider_project_id,
        default_branch=d_default_branch,
        owner_id=p.owner_id or "",
        last_polled_sha=d_last_polled,
        local_clone_path=p.local_clone_path or "",
        last_batch_sha=p.last_batch_sha or "",
        last_batch_at=Timestamp(
            seconds=int(p.last_batch_at.timestamp()),
        ) if p.last_batch_at else Timestamp(),
        settings_json=json.dumps(p.settings or {}),
        company_id=p.company_id or "",
        # 0 means nobody asked for this project's merge requests to be
        # reviewed. It is the same absence the column carries, not a moment.
        mr_watch_enabled_at=(
            int(p.mr_watch_enabled_at.timestamp()) if p.mr_watch_enabled_at else 0
        ),
        repositories=[_repository_to_proto(r) for r in loaded_repos],
        description=p.description or "",
        purge=_purge_to_proto(p),
        last_clear=_last_clear_to_proto(p),
    )


def _purge_to_proto(p: Project) -> ProjectPurge:
    """The purge under way (ADR-180); an empty ``kind`` says there is none."""
    if not p.purge_kind:
        return ProjectPurge()
    return ProjectPurge(
        kind=p.purge_kind,
        requested_at=int(p.purge_requested_at.timestamp()) if p.purge_requested_at else 0,
        requested_by=p.purge_requested_by or "",
        error=p.purge_error or "",
    )


#: The measured counts a finished clear carries; ``finished_at`` is the server's to stamp.
_CLEAR_COUNTS = ("nodes_deleted", "nodes_kept", "nodes_kept_authored", "points_deleted")


def _last_clear_to_proto(p: Project) -> ProjectClearOutcome:
    """The last finished clear; ``finished_at`` 0 says the project was never cleared."""
    last = p.last_clear
    if not last:
        return ProjectClearOutcome()
    return ProjectClearOutcome(
        finished_at=int(datetime.fromisoformat(last["finished_at"]).timestamp()),
        requested_by=last.get("requested_by", ""),
        **{name: int(last.get(name, 0)) for name in _CLEAR_COUNTS},
    )


# The shared lists themselves, not copies of them (ADR-213) — see
# tests/unit/test_shared/test_forge_providers_are_one_list.py.
_PROJECT_PROVIDERS = PROJECT_PROVIDER_KEYS
