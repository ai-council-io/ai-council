"""A review dispatch stages the bodies its groups name before any group goes out (ADR-169).

Groups name their rules (`ReviewGroupInput.rule_refs`, contract v10); the bodies are written to
the ``review-rules`` staging area by `stage_review_rules`, under names derived from each rule's
identity. What this file holds:

* the activity is handed the NAMES the dispatch needs. What is already staged is kept (touched,
  so the sweep ages it by use) and costs no read at all — the second and every later dispatch
  of a run reads nothing from the graph. What is missing comes from ONE read of the project's
  rulebook, written WHOLE; a name the rulebook no longer carries — a rule edited or deleted
  after the review was planned, or one with no body — is handed back as missing. A failed read
  RAISES, so Temporal's retry gets its chance: a reason returned as data would silently delete
  that retry;
* the workflow runs it FIRST, before the tree and the graph, and only for an input that asks
  (``rules_project_id``) and names at least one rule: a history recorded before this change has
  no such field and replays with no new command (ADR-047 rule 1);
* a staging that failed refuses every group of the dispatch by name, and nothing reaches the
  host queue; a group naming a MISSING rule is refused alone, before the host worker is asked,
  and the groups beside it are judged;
* ``checkout_name`` names the tree every dispatch of one run stands in; without it the tree is
  named after the execution, as before.

The listing the fake graph-service answers with is built by graph-service's OWN shaper
(`_row_to_convention`), so a field the activity reads that the listing stopped carrying fails
here rather than in production.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse, ProjectRequest
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_QUEUE,
    ReviewGroupInput,
    ReviewUnitInput,
)
from ai_council_shared.staging import REVIEW_RULES_AREA, staged_rule_name, staged_rule_text
from ai_council_shared.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from graph_service.domain.conventions import LIST_CONVENTIONS_CYPHER, _row_to_convention
from orchestrator_service.activities import review_rules
from orchestrator_service.workflows.review_groups import ReviewGroupsWorkflow
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

PID = "11111111-1111-1111-1111-111111111111"


def _listing(*rules: tuple[str, str, str]) -> str:
    """``(name, body, content_hash)`` rows, shaped by graph-service's own `_row_to_convention`."""
    rows = [
        _row_to_convention({
            "fqn": f"{PID}::convention/{name}", "name": name, "description": body,
            "severity": "must", "category": "code", "scope": "project", "enabled": "true",
            "content_hash": content_hash, "author_ids": "[]",
        }, {})
        for name, body, content_hash in rules
    ]
    return json.dumps({"conventions": rows})


def test_the_listing_projects_what_the_activity_reads() -> None:
    """The fixture above is the shaper's; this pins that the QUERY asks for those fields."""
    for column in ("c.fqn AS fqn", "c.description AS description", "c.content_hash AS content_hash"):
        assert column in LIST_CONVENTIONS_CYPHER, column


class _Graph:
    def __init__(self, payload: str | Exception) -> None:
        self.payload = payload
        self.asked: list[ProjectRequest] = []

    async def get_conventions(self, request: ProjectRequest) -> DomainJsonResponse:
        self.asked.append(request)
        if isinstance(self.payload, Exception):
            raise self.payload
        return DomainJsonResponse(json_payload=self.payload)


class _Channel:
    def close(self) -> None:
        return None


class _GraphThatMustNotBeAsked(_Graph):
    def __init__(self) -> None:
        super().__init__(AssertionError("the rulebook was read though every body was staged"))


def _name(rule: str, content_hash: str) -> str:
    return staged_rule_name(f"{PID}::convention/{rule}", content_hash)


async def _stage(graph: _Graph, clones: Path, names: list[str]) -> dict[str, Any]:
    with (
        patch.object(review_rules, "create_stub", lambda *_a, **_k: (graph, _Channel())),
        patch.object(review_rules.settings, "clones_dir", str(clones)),
    ):
        return await review_rules.stage_review_rules(PID, names)


class TestTheActivity:
    @pytest.mark.asyncio
    async def test_the_names_a_dispatch_needs_are_staged_whole(self, tmp_path: Path) -> None:
        body = "Правило: сервисный слой не вызывает репозиторий напрямую.\n\n" * 40
        graph = _Graph(_listing(("thin", body, "h1"), ("other", "Another rule.", "h2")))

        answer = await _stage(graph, tmp_path, [_name("thin", "h1")])

        staged = tmp_path / REVIEW_RULES_AREA / _name("thin", "h1")
        # The whole body, headed by the rule's name: the reviewer names a broken rule by copying
        # the header (defect b23c7fb8), and the body under it is never cut.
        assert staged.read_text(encoding="utf-8") == staged_rule_text("thin", body), (
            "a staged rule must be its name and the whole body"
        )
        assert not (tmp_path / REVIEW_RULES_AREA / _name("other", "h2")).exists(), (
            "a rule no group named was written"
        )
        assert (answer["staged"], answer["missing"]) == (1, [])
        assert graph.asked[0].project_id == PID

    @pytest.mark.asyncio
    async def test_a_dispatch_whose_names_are_all_staged_reads_nothing(
        self, tmp_path: Path,
    ) -> None:
        """The second and every later dispatch of a run: the bodies are there, so the graph is
        not asked — a run of a thousand calls reads the rulebook once, not sixty times."""
        await _stage(_Graph(_listing(("thin", "A rule.", "h1"))), tmp_path, [_name("thin", "h1")])

        again = await _stage(_GraphThatMustNotBeAsked(), tmp_path, [_name("thin", "h1")])

        assert (again["staged"], again["kept"], again["missing"]) == (0, 1, [])

    @pytest.mark.asyncio
    async def test_a_rule_edited_after_planning_is_handed_back_missing(
        self, tmp_path: Path,
    ) -> None:
        """The group was planned against ``thin@old``; the rulebook now holds ``thin@new``. The
        old body is gone, and staging the new one under the old name would review the unit
        against a rule its fingerprint does not sign — so the name comes back missing."""
        graph = _Graph(_listing(("thin", "The rule, edited.", "new")))

        answer = await _stage(graph, tmp_path, [_name("thin", "old")])

        assert answer["missing"] == [_name("thin", "old")]
        assert answer["staged"] == 0
        assert not any((tmp_path / REVIEW_RULES_AREA).glob("*.md"))

    @pytest.mark.asyncio
    async def test_a_rule_with_no_body_is_not_staged_and_stays_missing(
        self, tmp_path: Path,
    ) -> None:
        graph = _Graph(_listing(("empty", "   ", "h1")))

        answer = await _stage(graph, tmp_path, [_name("empty", "h1")])

        assert answer["missing"] == [_name("empty", "h1")]
        assert not any((tmp_path / REVIEW_RULES_AREA).glob("*.md"))

    @pytest.mark.asyncio
    async def test_a_failed_read_raises_so_temporal_can_retry(self, tmp_path: Path) -> None:
        with pytest.raises(ConnectionRefusedError):
            await _stage(
                _Graph(ConnectionRefusedError("graph-service is down")), tmp_path,
                [_name("thin", "h1")],
            )


# --- the workflow -------------------------------------------------------------

QUEUE = "test-review-rules-staged-first"
_CALLED: list[tuple[str, tuple[Any, ...]]] = []
_STAGE_FAILS: list[str] = []
_MISSING: list[str] = []
_DISPATCHED: list[ReviewGroupInput] = []


@activity.defn(name="stage_review_rules")
async def mock_stage_review_rules(project_id: str, names: list[str]) -> dict[str, Any]:
    _CALLED.append(("stage_review_rules", (project_id, tuple(names))))
    if _STAGE_FAILS:
        raise ApplicationError(_STAGE_FAILS[0], non_retryable=True)
    missing = sorted(set(names) & set(_MISSING))
    return {"staged": len(names) - len(missing), "kept": 0, "missing": missing}


@activity.defn(name="resolve_review_identity")
async def mock_resolve_review_identity(project_id: str, repo_id: str) -> dict[str, str]:
    _CALLED.append(("resolve_review_identity", (project_id,)))
    return {
        "remote": "https://forge.example/acme/web.git", "remote_reason": "",
        "owner_id": "owner-1", "owner_role": "admin", "company_id": "co-1",
        "provider": "gitlab", "provider_repo_id": "42", "unknown_reason": "",
    }


@activity.defn(name="resolve_review_bases")
async def mock_resolve_review_bases(
    project_id: str, repo_id: str, remote: str, wanted: list[str], owner_id: str = "",
    provider: str = "", provider_repo_id: str = "",
) -> dict[str, Any]:
    _CALLED.append(("resolve_review_bases", (project_id,)))
    return {
        "resolvable": list(wanted), "unresolved_reason": "", "unreadable_reason": "",
        "credential_reason": "", "deepened": False,
    }


@activity.defn(name="stand_up_review_checkout")
async def mock_stand_up_review_checkout(
    project_id: str, repo_id: str, sha: str, name: str, hold_seconds: float,
) -> dict[str, str]:
    _CALLED.append(("stand_up_review_checkout", (name,)))
    return {"reason": ""}


@activity.defn(name="mint_ingest_token")
async def mock_mint_ingest_token(
    owner_id: str, owner_role: str, company_id: str, ttl_seconds: int = 0,
) -> str:
    _CALLED.append(("mint_ingest_token", ()))
    return "a-token"


@activity.defn(name="run_review_group")
async def mock_run_review_group(job: ReviewGroupInput) -> str:
    _DISPATCHED.append(job)
    return f"reply for {job.anchor}"


@pytest.fixture(autouse=True)
def _reset() -> None:
    _CALLED.clear()
    _STAGE_FAILS.clear()
    _MISSING.clear()
    _DISPATCHED.clear()


def _groups(n: int = 2, *, rules: bool = True) -> list[ReviewGroupInput]:
    """Group ``i`` names the shared rule ``r`` and its own rule ``own{i}``."""
    return [
        ReviewGroupInput(
            anchor=f"d{i}",
            units=[ReviewUnitInput(path=f"d{i}/a.py", operation="modified")],
            rule_refs=[_name("r", "h"), _name(f"own{i}", "h")] if rules else [],
        )
        for i in range(n)
    ]


_SIGHTED = ReviewMaterialAddress(
    project_id=PID, repo_id="rid", base_sha="base-sha", head_sha="head-sha",
)


async def _run(inp: ReviewGroupsInput, *, case: str) -> list[ReviewGroupOutcome]:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        orchestrator = Worker(
            env.client, task_queue=QUEUE, workflows=[ReviewGroupsWorkflow],
            activities=[
                mock_stage_review_rules, mock_resolve_review_identity,
                mock_resolve_review_bases, mock_stand_up_review_checkout,
                mock_mint_ingest_token,
            ],
        )
        host = Worker(env.client, task_queue=AGENT_JOB_QUEUE, activities=[mock_run_review_group])
        tasks = [asyncio.create_task(_serve(w)) for w in (orchestrator, host)]
        try:
            return await env.client.execute_workflow(
                ReviewGroupsWorkflow.run, inp, id=f"test-review-rules-{case}", task_queue=QUEUE,
            )
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class TestTheWorkflow:
    @pytest.mark.asyncio
    async def test_the_rules_are_staged_before_anything_else(self) -> None:
        outcomes = await _run(
            ReviewGroupsInput(groups=_groups(), address=_SIGHTED, rules_project_id=PID),
            case="a",
        )

        wanted = tuple(sorted({_name("r", "h"), _name("own0", "h"), _name("own1", "h")}))
        assert _CALLED[0] == ("stage_review_rules", (PID, wanted)), (
            "the staging must be asked for every name the dispatch's groups carry, once each"
        )
        assert [o.reason for o in outcomes] == ["", ""]
        assert len(_DISPATCHED) == 2  # noqa: PLR2004

    @pytest.mark.asyncio
    async def test_a_blind_dispatch_stages_its_rules_too(self) -> None:
        await _run(
            ReviewGroupsInput(groups=_groups(), rules_project_id=PID), case="b",
        )

        assert [name for name, _ in _CALLED] == ["stage_review_rules"]

    @pytest.mark.asyncio
    async def test_a_failed_staging_refuses_every_group_and_dispatches_none(self) -> None:
        _STAGE_FAILS.append("graph-service did not answer")

        outcomes = await _run(
            ReviewGroupsInput(groups=_groups(), address=_SIGHTED, rules_project_id=PID),
            case="c",
        )

        assert _DISPATCHED == []
        assert all("graph-service did not answer" in o.reason for o in outcomes)
        assert all("Nothing was reviewed" in o.reason for o in outcomes)
        assert [name for name, _ in _CALLED] == ["stage_review_rules"]

    @pytest.mark.asyncio
    async def test_a_group_naming_a_rule_that_changed_is_refused_alone(self) -> None:
        """Group 1 names ``own1@h``, which the rulebook no longer carries. It is refused by
        cause before the host worker is asked — a worker would refuse it too, but only after
        a round trip — and group 0 beside it is judged, in its place."""
        _MISSING.append(_name("own1", "h"))

        outcomes = await _run(
            ReviewGroupsInput(groups=_groups(3), address=_SIGHTED, rules_project_id=PID),
            case="f",
        )

        # A wave runs its groups together, so the order they reach the host queue is not asserted.
        assert sorted(job.anchor for job in _DISPATCHED) == ["d0", "d2"]
        assert [o.anchor for o in outcomes] == ["d0", "d1", "d2"]
        assert outcomes[0].reply and outcomes[2].reply
        assert "changed or was deleted after this review was planned" in outcomes[1].reason
        assert "Nothing was reviewed" in outcomes[1].reason

    @pytest.mark.asyncio
    async def test_a_dispatch_naming_no_rule_stages_nothing(self) -> None:
        await _run(
            ReviewGroupsInput(groups=_groups(rules=False), rules_project_id=PID), case="g",
        )

        assert "stage_review_rules" not in [name for name, _ in _CALLED]

    @pytest.mark.asyncio
    async def test_an_input_that_does_not_ask_stages_nothing(self) -> None:
        await _run(ReviewGroupsInput(groups=_groups(), address=_SIGHTED), case="d")

        assert "stage_review_rules" not in [name for name, _ in _CALLED]

    @pytest.mark.asyncio
    async def test_the_run_names_the_tree_every_dispatch_stands_in(self) -> None:
        await _run(
            ReviewGroupsInput(
                groups=_groups(), address=_SIGHTED, rules_project_id=PID,
                checkout_name="run-7f3a",
            ),
            case="e",
        )

        assert ("stand_up_review_checkout", ("run-7f3a",)) in _CALLED
