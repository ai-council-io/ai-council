"""The gateway calls of the pre-commit and supplied-diff reviews (`AsyncHTTPClient` mixes them in).

Kept apart from `gateway_client` so that module stops growing: it is past the file size limit.
"""

from __future__ import annotations

from typing import Any

from ai_council_shared.grpc_client import deadline_for_budget
from ai_council_shared.review_material import resolve_bases_wait_seconds

from mcp_server.model_run import starts_a_model_run

#: How long this client waits for the pre-commit review's base check: ONE rung above
#: the gateway's own transport deadline for it (`routes/review.py`,
#: ``deadline_for_budget(resolve_bases_wait_seconds())``), which sits above the
#: orchestrator's wait, which sits above the fetch. The check fetches and deepens a
#: clone, so it may legitimately run minutes — measured 2026-09-22, a connect to the
#: forge that took 134 s made a healthy check answer at 141 s. Under
#: :data:`DEFAULT_TIMEOUT` that answer arrived after this client had given up, and the
#: tool reported a transport timeout instead of the reason the orchestrator had
#: composed. Derived, never written: a literal here is a second cap that drifts.
BASES_READ_TIMEOUT_SECONDS = deadline_for_budget(
    deadline_for_budget(resolve_bases_wait_seconds()),
)


class ReviewMixin:
    """The calls a local pre-commit review makes (source I5).

    Three POSTs and one GET, and the split is the whole shape of this road. The
    POSTs are not retried here: one can cost a fetch of a repository's history,
    another spends model time, and a repeat rescues nothing anyway because these
    roads report their failures as REASONS rather than as errors. The gateway
    makes the same choice at the same places for the same reason.

    `get_review_run` is the opposite and deliberately so: it is a map lookup, a
    repeat costs one round trip, and repeating it IS the mechanism — a run is
    dispatched by `run_review` and then read back until it stops running. That is
    what keeps every request on this road short while the run behind it has no
    ceiling (`review_run_budget_seconds` grows with the change, and even the smallest
    possible run is tens of minutes against this client's 60 s default — read the
    function rather than a formula copied here; one copied here went stale twice).
    """

    _request: Any

    async def resolve_review_bases(
        self,
        project_id: str,
        repo_id: str,
        *,
        wanted: list[str],
    ) -> dict[str, Any]:
        """Which of `wanted` Council can resolve in the review's own clone.

        No remote travels: where the repository lives is the row Council keeps, and
        the orchestrator reads it (ADR-129).
        """
        response = await self._request(
            "POST",
            f"/api/v1/projects/{project_id}/repos/{repo_id}/review-bases",
            json={"wanted": wanted},
            timeout=BASES_READ_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()

    @starts_a_model_run
    async def run_review(
        self,
        project_id: str,
        repo_id: str,
        branch: str,
        *,
        base_sha: str,
        files: list[dict[str, Any]],
        hunks: list[dict[str, Any]],
        truncated: str = "",
    ) -> dict[str, Any]:
        """DISPATCH a review of this line, and get back the handle to collect it.

        `base_sha` is the commit the diff applies to — where the reviewer stands. No
        model: who reviews is the project's setting, and the gateway refuses a body that
        names one (ADR-165).

        The answer is NOT here. What comes back is
        ``{run_id, state, unavailable_reason}``: the id to read the run under, the
        state it is in right now, and — when the run could not be started at all
        — the reason, with `run_id` left empty so a caller cannot poll for a run
        that does not exist. `get_review_run` collects the rest.

        An `unavailable_reason` here means the run never started; a run that
        started and broke says so through the READ, as `FAILED` plus its own
        `failure_reason`. The two send a reader to different places, which is why
        they are two fields on two messages rather than one string.
        """
        response = await self._request(
            "POST",
            f"/api/v1/projects/{project_id}/repos/{repo_id}"
            f"/branches/{branch}/review-run",
            json={
                "base_sha": base_sha,
                "files": files,
                "hunks": hunks,
                "truncated": truncated,
            },
        )
        response.raise_for_status()
        return response.json()

    async def get_review_run(self, project_id: str, run_id: str) -> dict[str, Any]:
        """Read a dispatched run back: where it stands, and its answer once it has one.

        Cheap by construction — a lookup in review-service's own registry — which
        is what makes polling the shape of this road rather than a workaround.

        Four states, not a boolean: ``RUNNING`` (ask again), ``COMPLETED``
        (`result` carries the review), ``FAILED`` (`failure_reason` says what
        stopped it), and ``UNKNOWN`` — this deployment has no record of the id.
        The last is not "it never started": the work may have been done and its
        answer put out of reach, and a caller that reads the two as one pays for a
        whole review again.

        Addressed by project rather than by branch because that is the address
        review-service uses; a repo and a branch in the path would be an address
        it does not read, and one a caller could get wrong while still being
        handed the right run.
        """
        response = await self._request(
            "GET",
            f"/api/v1/projects/{project_id}/review-runs/{run_id}",
        )
        response.raise_for_status()
        return response.json()

    @starts_a_model_run
    async def review_supplied_diff(
        self,
        project_id: str,
        *,
        files: list[dict[str, Any]],
        hunks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Review a diff the CALLER composed, against no line of development.

        A different route from `run_review` rather than the same one with a flag:
        there is no repository and no branch here, and a route cannot be left
        unset the way a discriminator field can. Nothing is stored and coverage
        comes back unmeasurable — see the route's own docstring.
        """
        response = await self._request(
            "POST",
            f"/api/v1/projects/{project_id}/review-supplied-diff",
            json={"files": files, "hunks": hunks},
        )
        response.raise_for_status()
        return response.json()
