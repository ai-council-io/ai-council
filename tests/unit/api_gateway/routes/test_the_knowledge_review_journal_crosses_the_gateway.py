"""The knowledge review journal and the verdicts not applied on a line, through the gateway
(ADR-195 §6, KC-2.7, KC-2.19, KR-32, R-KR-27, R-KR-44).

graph-service decides and journals; the gateway is a thin proxy. What a thin proxy gets wrong here:
a field the journal row carries dropped by the response model (a lost ``undone_at`` offers an undo
of what is undone, a lost ``held_because`` shows a held verdict with no reason), ``has_more`` lost
(the feed says it is whole when it is not), the person who undid not sent, a refusal's reason thrown
away, why a verdict is not applied or which pair it is about dropped, the wrong grant — and, since
KR-32, a road the screen no longer has still answering: nothing applies a held verdict, and the
Marks catalogue is gone.

The journal rows fed to the routes are built by graph-service's OWN wire mapper (`_claim_delta_row`)
from the shapes its domain returns, never typed as messages here.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ClaimDeltaRow,
    ClaimState,
    KnowledgeReviewProposal,
    ListClaimDeltasResponse,
    ListKnowledgeReviewProposalsResponse,
    UndoClaimDeltaRequest,
    UndoClaimDeltaResponse,
)
from ai_council_proto.ai_council.state.v1 import GetUserResponse, UserInfo
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes import knowledge_review as route
from api_gateway.schemas.knowledge_review import ClaimDeltaView, ClaimStateView, ProposalView
from fastapi import FastAPI, Request
from graph_service.claim_review_rpcs import _claim_delta_row
from graph_service.domain.claim_journal import JOURNAL_OP_HELD
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

pytestmark = pytest.mark.requirement("R-KR-27", "R-KR-44")

PID = "11111111-1111-1111-1111-111111111111"
BASE = f"/api/v1/projects/{PID}/knowledge-review"
STATE = {
    "kind": "code_description", "verified_commit": "c9",
    "diverges_since": "c9", "divergence": "`f` keeps them", "measured_at": "",
    "code_committed_at": "2026-10-01T05:00:00+00:00", "written_at": "2026-09-29T00:00:00+00:00",
    "archived_at": "", "archive_reason": "", "model": "claude-sonnet-5", "review_run": "run-1",
}
#: A code task's verdict as the run stores it (`knowledge_review.verdict_json`).
VERDICT = {
    "form": "code", "entry_fqn": f"{PID}::knowledge/note/e", "other_entry_fqn": "", "task": "1",
    "outcome": "reviewed", "kind": "code_description", "still_holds": "no",
    "divergence": "direct_contradiction", "what": "`f` keeps them",
}
#: A journal row as the domain reads it off a :ClaimDelta — an add, then the undo of it.
ADD = _claim_delta_row({
    "fqn": f"{PID}::claim-delta/a", "op": "add", "entry_fqn": f"{PID}::knowledge/note/e",
    "entry_title": "How f hashes", "line_fqn": f"{PID}::branch/r/main", "repo_id": "r",
    "branch": "main", "claim_fqn": f"{PID}::claim/x/y", "before": "", "after": json.dumps(STATE),
    "verdict": json.dumps(VERDICT), "request_fqn": f"{PID}::claim-review/1",
    "applied_at": "2026-10-01T06:00:00+00:00", "applied_by": "user-7", "undoes": "",
    "undone_at": "2026-10-01T07:00:00+00:00", "undone_by": f"{PID}::claim-delta/b",
})
UNDO = _claim_delta_row({
    "fqn": f"{PID}::claim-delta/b", "op": "undo", "entry_fqn": f"{PID}::knowledge/note/e",
    "before": json.dumps(STATE), "after": "", "verdict": "{}", "applied_by": "",
    "undoes": f"{PID}::claim-delta/a", "applied_at": "2026-10-01T07:00:00+00:00",
})
#: A journal row as the domain reads it off a held :ClaimReviewRequest (KR-32) — no position changed.
HELD = _claim_delta_row({
    "fqn": f"{PID}::claim-review/3", "op": JOURNAL_OP_HELD, "entry_fqn": f"{PID}::knowledge/note/h",
    "entry_title": "Held note", "line_fqn": f"{PID}::branch/r/main", "repo_id": "r", "branch": "main",
    "claim_fqn": "", "before": "", "after": "", "verdict": json.dumps(VERDICT),
    "request_fqn": f"{PID}::claim-review/3", "applied_at": "2026-10-01T08:00:00+00:00", "applied_by": "",
    "undoes": "", "undone_at": "", "undone_by": "", "tier": "short",
    "held_because": ["the second opinion disagreed — claude-opus-5-5: nothing"],
})


class _Graph:
    def __init__(self) -> None:
        self.undone: list[UndoClaimDeltaRequest] = []
        self.undo_answer = UndoClaimDeltaResponse(undone_by=f"{PID}::claim-delta/c")

    async def list_claim_deltas(self, request: Any) -> ListClaimDeltasResponse:  # noqa: ANN401
        return ListClaimDeltasResponse(deltas=[HELD, UNDO, ADD], total=7, has_more=True)

    async def list_knowledge_review_proposals(self, request: Any) -> ListKnowledgeReviewProposalsResponse:  # noqa: ANN401
        return ListKnowledgeReviewProposalsResponse(
            proposals=[KnowledgeReviewProposal(
                request_fqn=f"{PID}::claim-review/2", entry_fqn=f"{PID}::knowledge/note/e",
                entry_title="How f hashes", line_fqn=f"{PID}::branch/r/main", repo_id="r", branch="main",
                verdict_json='{"form": "pair", "relation": "replaced_by"}', answered_at="2026-10-01T06:00:00+00:00",
                model="claude-sonnet-5", confirmed_by=["claude-opus-5"], checked_sha="c9",
                application="held", held_because=["the second opinion disagreed"],
                task="pair", other_entry_fqn=f"{PID}::knowledge/note/n", other_entry_title="Newer note",
                tier="short",
            )],
            total=1, has_more=False,
        )

    async def undo_claim_delta(self, request: UndoClaimDeltaRequest) -> UndoClaimDeltaResponse:
        self.undone.append(request)
        return self.undo_answer


@pytest.fixture
def graph(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Graph]:
    stub_permissions(monkeypatch, allow=[("project_feature", "knowledge")])
    yield _Graph()


def _app(graph: _Graph) -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.graph = graph
    pool.state = AsyncMock()
    pool.state.get_user.return_value = GetUserResponse(user=UserInfo(id="user-7", email="u7@x", name="Ann"))
    # The project, in the caller's company: the knowledge grant is checked on it.
    pool.state.get_project.return_value = SimpleNamespace(project=SimpleNamespace(
        id=PID, owner_id="someone-else", company_id="co-1",
    ))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = "user-7"
        request.state.user_role = "member"
        request.state.company_id = "co-1"
        return await call_next(request)

    app.include_router(route.router)
    return app


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://gw")


def _fields(message: type) -> set[str]:
    return set(message.__dataclass_fields__)  # type: ignore[attr-defined]


def test_every_field_graph_service_sends_is_declared() -> None:
    """Read off the generated messages: a field added to the proto and not to the view fails here.
    The verdict travels parsed, under its own name."""
    assert _fields(ClaimDeltaRow) - {"verdict_json"} | {"verdict"} == set(ClaimDeltaView.model_fields)
    assert _fields(ClaimState) == set(ClaimStateView.model_fields)
    assert _fields(KnowledgeReviewProposal) - {"verdict_json"} | {"verdict"} == set(ProposalView.model_fields)


def test_every_field_the_view_declares_is_carried_by_the_route_s_own_mapper() -> None:
    """The schema is not the only filter: the route builds each row by hand, and a key it does not
    write reaches the reader as the schema's default — `[]` reads as «nothing holds it», which is how
    `checked_symbols` and `grounds` were lost live on 2026-10-22 (KR-12)."""
    assert set(route._delta(ADD, {})) == set(ClaimDeltaView.model_fields)  # noqa: SLF001 — the mapper itself


@pytest.mark.asyncio
async def test_the_journal_arrives_with_its_values_who_applied_and_that_more_follows(graph: _Graph) -> None:
    async with _client(_app(graph)) as client:
        response = await client.get(f"{BASE}/journal", params={"line_fqn": f"{PID}::branch/r/main", "offset": 2})

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["total"], body["has_more"], body["offset"]) == (7, True, 2)
    _held, undo, add = body["deltas"]
    assert add["before"] is None and add["after"] == STATE
    assert add["applied_by"] == {"id": "user-7", "email": "u7@x", "name": "Ann"}
    assert (add["undone_at"], add["undone_by"]) == ("2026-10-01T07:00:00+00:00", f"{PID}::claim-delta/b")
    assert add["verdict"] == VERDICT
    assert "text" not in add["after"], "a mark restates nothing of the entry"
    assert undo["applied_by"] is None, "the applier on its own is nobody to name"
    assert (undo["op"], undo["undoes"], undo["after"], undo["verdict"]) == ("undo", f"{PID}::claim-delta/a", None, {})


@pytest.mark.asyncio
async def test_a_held_verdict_reaches_the_journal_with_what_holds_it(graph: _Graph) -> None:
    """KR-32: a verdict the second opinion did not confirm is a row of the journal — with its reason,
    and with nothing to undo. Every hop between graph-service and the page is a filter; the reason
    lost on one of them reads as a verdict held for nothing."""
    async with _client(_app(graph)) as client:
        body = (await client.get(f"{BASE}/journal")).json()

    held = body["deltas"][0]
    assert (held["op"], held["request_fqn"]) == (JOURNAL_OP_HELD, f"{PID}::claim-review/3")
    assert held["held_because"] == ["the second opinion disagreed — claude-opus-5-5: nothing"]
    assert (held["before"], held["after"], held["applied_by"], held["undone_at"]) == (None, None, None, "")
    assert held["verdict"] == VERDICT
    assert held["tier"] == "short"
    assert [d["held_because"] for d in body["deltas"][1:]] == [[], []], "an applied row is held by nothing"


@pytest.mark.asyncio
async def test_each_verdict_not_applied_says_what_holds_it_and_which_pair_it_is_about(graph: _Graph) -> None:
    """The road the branch panel reads (R-KR-44) — it stays when the Proposals tab goes (KR-32)."""
    async with _client(_app(graph)) as client:
        body = (await client.get(f"{BASE}/proposals")).json()
    assert "held_because" not in body, "nothing holds a whole project's verdicts since KC-2.19"
    [proposal] = body["proposals"]
    assert proposal["held_because"] == ["the second opinion disagreed"]
    assert proposal["verdict"] == {"form": "pair", "relation": "replaced_by"}
    assert (proposal["task"], proposal["other_entry_fqn"], proposal["other_entry_title"]) == (
        "pair", f"{PID}::knowledge/note/n", "Newer note",
    )
    assert (proposal["application"], proposal["confirmed_by"]) == ("held", ["claude-opus-5"])
    # Which of the review's two tiers answered (KR-8): the field is declared by the gate above,
    # and this is the hop that actually carries it.
    assert proposal["tier"] == "short"


@pytest.mark.asyncio
async def test_no_road_applies_a_held_verdict_and_the_marks_catalogue_is_gone(graph: _Graph) -> None:
    """KR-32: Apply was a person confirming the system's verdict — the form the owner rejected on
    2026-10-14 — and the Marks tab was a catalogue nothing read as a whole. Neither route answers."""
    async with _client(_app(graph)) as client:
        applied = await client.post(f"{BASE}/proposals/apply", json={"request_fqn": f"{PID}::claim-review/2"})
        claims = await client.get(f"{BASE}/claims", params={"repo_id": "r", "branch": "main"})

    assert (applied.status_code, claims.status_code) == (404, 404)
    assert not hasattr(graph, "apply_knowledge_review_proposal")


@pytest.mark.asyncio
async def test_an_undo_is_signed_and_a_refused_one_says_what_to_undo_first(graph: _Graph) -> None:
    async with _client(_app(graph)) as client:
        done = await client.post(f"{BASE}/journal/undo", json={"delta_fqn": f"{PID}::claim-delta/a"})
        graph.undo_answer = UndoClaimDeltaResponse(
            refused="claim_changed_since", refusal="a later change stands on it — undo that one first",
        )
        refused = await client.post(f"{BASE}/journal/undo", json={"delta_fqn": f"{PID}::claim-delta/a"})

    assert done.status_code == 200 and done.json() == {"undone_by": f"{PID}::claim-delta/c"}
    assert graph.undone[0].actor == "user-7"
    assert refused.status_code == 409
    assert refused.json()["detail"] == {
        "refused": "claim_changed_since", "reason": "a later change stands on it — undo that one first",
    }


@pytest.mark.asyncio
async def test_reading_needs_knowledge_view_and_changing_needs_knowledge_edit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub_permissions(monkeypatch, grants=())  # nothing granted: every gate asks the lattice and is denied
    graph = _Graph()
    async with _client(_app(graph)) as client:
        for method, path, body in (
            ("GET", "/journal", None), ("GET", "/proposals", None),
            ("POST", "/journal/undo", {"delta_fqn": "x"}),
        ):
            response = await client.request(method, f"{BASE}{path}", json=body)
            assert response.status_code == 403, (method, path, response.status_code)
    assert graph.undone == []
    assert route._view.dependency is not route._edit.dependency  # noqa: SLF001
