"""A refused knowledge write reaches the caller as a STATUS, and a no-op says it is one.

The twins of `test_a_delete_that_deleted_nothing_says_so.py` (conventions) and
`test_a_read_of_an_absent_entry_says_so.py` (reads), on the knowledge side. Until 2026-10-14 every
knowledge write refused with status OK and `{"error": ...}`; the gateway hands a payload back as a
200, so:

- `DELETE /knowledge/<fqn>` of an address nobody had answered 200, and the UI toasted "Knowledge
  entry deleted";
- the provenance hook (`knowledge-provenance.sh`) logged a success for an entry that did not exist;
- a SECOND delete of an entry already in the trash re-stamped its deletion time and answered
  `deleted: true` — under a dialog that promised "Delete permanently … cannot be undone" for a
  base that has no permanent delete;
- restore, merge, approve and update answered by the gateway matching "not found" in the sentence.

Now the domain marks each refusal (`not_found`, `forbidden`, `already_exists`, `conflict`, `race`,
`precondition`), the servicer's `_refuse` raises the status before any audit row, and the
gateway's one table renders it with the server's sentence. A delete of a deleted entry and a
restore of a live one are honest no-op receipts (`already_deleted`, `already_live`).

Driven in two halves: the real servicer over the real domain (only Neo4j is a double) produces the
status; the real gateway route renders it and decides what to do with the vector.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    DeleteConventionRequest,
    DomainJsonResponse,
    ProjectEntityRequest,
    RecordKnowledgeProvenanceRequest,
)
from fastapi import FastAPI, Request
from grpclib.const import Status
from grpclib.exceptions import GRPCError
from httpx import ASGITransport, AsyncClient

PID = "p1"
FQN = f"{PID}::knowledge/note/an-entry"
USER = "u-1"
OWNER = "u-owner"


class _Graph:
    """A graph holding one knowledge entry, or none, and remembering every write it was asked for."""

    def __init__(self, node: dict[str, Any] | None) -> None:
        self.node = node
        self.writes: list[str] = []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "SET k.deleted_at" in cypher or "REMOVE k.deleted_at" in cypher:
            self.writes.append(cypher)
        if self.node is None:
            return []
        if "RETURN k.is_draft AS is_draft" in cypher:
            return [self.node]
        deleted = bool(self.node.get("deleted_at"))
        if "SET k.deleted_at" in cypher:
            return [] if deleted else [{"fqn": FQN, "deleted_at": "2026-10-14T10:00:00+00:00"}]
        if "REMOVE k.deleted_at" in cypher:
            return [{"fqn": FQN, "title": "An entry", "type": "note", "content": "body"}] if deleted else []
        return []


class _Audit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def emit(self, **row: Any) -> None:  # noqa: ANN401
        self.rows.append(row)


def _service(graph: _Graph, audit: _Audit) -> Any:  # noqa: ANN401
    from graph_service.servicer import GraphServiceImpl

    return GraphServiceImpl(repository=graph, audit=audit)  # type: ignore[arg-type]


def _entity(caller: str = USER) -> DeleteConventionRequest:
    return DeleteConventionRequest(project_id=PID, fqn=FQN, caller_user_id=caller)


LIVE = {"is_draft": None, "draft_owner_id": None, "title": "An entry", "deleted_at": None}
TRASHED = {**LIVE, "deleted_at": "2026-10-01T09:00:00+00:00"}
SOMEONE_ELSES_DRAFT = {**LIVE, "is_draft": "true", "draft_owner_id": OWNER}


@pytest.mark.parametrize(
    ("node", "status"),
    [(None, Status.NOT_FOUND), (SOMEONE_ELSES_DRAFT, Status.PERMISSION_DENIED)],
    ids=["absent", "another-persons-draft"],
)
@pytest.mark.parametrize("rpc", ["delete_knowledge", "restore_knowledge"])
@pytest.mark.asyncio
async def test_a_refused_delete_or_restore_is_a_status_and_files_nothing(
    rpc: str, node: dict[str, Any] | None, status: Status,
) -> None:
    graph, audit = _Graph(node), _Audit()

    with pytest.raises(GRPCError) as caught:
        await getattr(_service(graph, audit), rpc)(_entity())

    assert caught.value.status is status, (
        f"{rpc} refused with status OK — the gateway turns that into a 200 and the UI toasts success"
    )
    assert FQN in str(caught.value.message), "the refusal does not name the address it refused"
    assert audit.rows == [], "a write that did nothing was filed in the audit trail"
    assert graph.writes == [], "a refused call still wrote"


@pytest.mark.asyncio
async def test_a_second_delete_changes_nothing_and_says_so() -> None:
    graph, audit = _Graph(TRASHED), _Audit()

    answer = await _service(graph, audit).delete_knowledge(_entity())

    result = json.loads(answer.json_payload)
    assert result["deleted"] is False
    assert result["already_deleted"] is True
    assert result["deleted_at"] == TRASHED["deleted_at"], "the original deletion time was not kept"
    assert graph.writes == [], "a delete of an entry in the trash re-stamped its deletion time"
    assert audit.rows == [], "a no-op was filed as a delete"


@pytest.mark.asyncio
async def test_a_restore_of_a_live_entry_changes_nothing_and_says_so() -> None:
    graph, audit = _Graph(LIVE), _Audit()

    answer = await _service(graph, audit).restore_knowledge(_entity())

    result = json.loads(answer.json_payload)
    assert result == {"fqn": FQN, "restored": False, "already_live": True, "title": "An entry"}
    assert audit.rows == []


@pytest.mark.asyncio
async def test_a_live_entry_is_still_deleted_and_a_trashed_one_restored() -> None:
    """The controls: the success paths keep their receipts and their audit rows."""
    graph, audit = _Graph(LIVE), _Audit()
    deleted = json.loads((await _service(graph, audit).delete_knowledge(_entity())).json_payload)
    assert deleted["deleted"] is True
    assert "already_deleted" not in deleted

    graph, restored_audit = _Graph(TRASHED), _Audit()
    restored = json.loads((await _service(graph, restored_audit).restore_knowledge(_entity())).json_payload)
    assert restored["restored"] is True
    assert [row["action"] for row in audit.rows + restored_audit.rows] == ["delete", "restore"]


@pytest.mark.asyncio
async def test_provenance_for_an_absent_entry_is_not_found() -> None:
    """The hook's write: it logged a success for an address nobody had."""
    with pytest.raises(GRPCError) as caught:
        await _service(_Graph(None), _Audit()).record_knowledge_provenance(
            RecordKnowledgeProvenanceRequest(project_id=PID, fqn=FQN, cited_files=json.dumps(["a.py"])),
        )
    assert caught.value.status is Status.NOT_FOUND
    assert FQN in str(caught.value.message)


@pytest.mark.asyncio
async def test_approving_an_entry_nobody_has_is_not_found() -> None:
    with pytest.raises(GRPCError) as caught:
        await _service(_Graph(None), _Audit()).approve_knowledge(
            ProjectEntityRequest(project_id=PID, fqn=FQN, caller_user_id=USER),
        )
    assert caught.value.status is Status.NOT_FOUND


# ---------------------------------------------------------------------------
# The gateway half: the real routes over a pool that answers the way graph-service now does
# ---------------------------------------------------------------------------


class _Rag:
    def __init__(self) -> None:
        self.removed: list[list[str]] = []
        self.indexed: list[str] = []
        self.entries: list[str] = []

    async def remove_knowledge_entries(self, request: Any, **_: Any) -> None:  # noqa: ANN401
        self.removed.append(list(request.fqns))

    async def index_knowledge_entry(self, request: Any, **_: Any) -> None:  # noqa: ANN401
        # The point's address: a revision's own when the write recorded one (BR-4.5), the entry's otherwise.
        self.indexed.append(request.revision or request.fqn)
        self.entries.append(request.fqn)


def _gateway(answer: dict[str, Any] | GRPCError) -> tuple[FastAPI, _Rag]:
    from api_gateway.routes import knowledge as routes

    app = FastAPI()

    @app.middleware("http")
    async def _who(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        return await call_next(request)

    async def _call(_request: Any, **_: Any) -> DomainJsonResponse:  # noqa: ANN401
        if isinstance(answer, GRPCError):
            raise answer
        return DomainJsonResponse(json_payload=json.dumps(answer))

    class _GraphStub:
        delete_knowledge = staticmethod(_call)
        restore_knowledge = staticmethod(_call)
        approve_knowledge = staticmethod(_call)
        record_knowledge_provenance = staticmethod(_call)
        merge_knowledge = staticmethod(_call)
        update_knowledge = staticmethod(_call)
        create_knowledge = staticmethod(_call)

    rag = _Rag()

    class _Pool:
        graph = _GraphStub()

    _Pool.rag = rag  # type: ignore[attr-defined]
    app.state.grpc_pool = _Pool()
    app.dependency_overrides[routes._edit.dependency] = lambda: None  # noqa: SLF001
    app.include_router(routes.router)
    return app, rag


async def _send(app: FastAPI, method: str, path: str, **kwargs: Any) -> Any:  # noqa: ANN401
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        return await client.request(method, f"/api/v1/projects/{PID}/knowledge/{FQN}{path}", **kwargs)


@pytest.mark.parametrize(
    ("status", "sentence", "expected"),
    [
        (Status.NOT_FOUND, f"Knowledge entry not found: {FQN}", 404),
        (Status.PERMISSION_DENIED, "Cannot delete another user's draft — only its author can", 403),
        (Status.ABORTED, "The entry was deleted or removed while this call ran — read it again", 409),
    ],
    ids=["not-found", "another-persons-draft", "race"],
)
@pytest.mark.asyncio
async def test_the_gateway_renders_a_refused_delete_as_its_status_and_keeps_the_vector(
    status: Status, sentence: str, expected: int,
) -> None:
    app, rag = _gateway(GRPCError(status, sentence))

    response = await _send(app, "DELETE", "")

    assert response.status_code == expected, response.text
    assert sentence in response.text, "the server's own sentence did not reach the caller"
    assert rag.removed == [], "a refused delete dropped the entry's vector"


@pytest.mark.asyncio
async def test_a_second_delete_is_a_two_hundred_that_drops_nothing() -> None:
    app, rag = _gateway({"fqn": FQN, "deleted": False, "already_deleted": True, "deleted_at": "x"})

    response = await _send(app, "DELETE", "")

    assert response.status_code == 200
    assert response.json()["already_deleted"] is True
    assert rag.removed == [], "a no-op delete asked rag to drop a vector again"


@pytest.mark.asyncio
async def test_a_real_delete_still_drops_the_vector() -> None:
    """The control for the two above."""
    app, rag = _gateway({"fqn": FQN, "deleted": True})

    response = await _send(app, "DELETE", "")

    assert response.status_code == 200
    assert rag.removed == [[FQN]]


@pytest.mark.asyncio
async def test_a_restore_of_a_live_entry_indexes_nothing() -> None:
    app, rag = _gateway({"fqn": FQN, "restored": False, "already_live": True, "title": "An entry"})

    response = await _send(app, "POST", "/restore")

    assert response.status_code == 200
    assert response.json()["already_live"] is True
    assert rag.indexed == []


@pytest.mark.asyncio
async def test_a_deletion_on_the_writer_s_branch_keeps_the_vector() -> None:
    """ADR-233 BR-4.3c: a tombstone of one branch leaves the entry's text to every other line, and its point with it —
    dropping it would take the entry out of search on ``main`` for a deletion ``main`` never saw."""
    app, rag = _gateway({"fqn": FQN, "deleted": True, "revision": f"{FQN}@2"})

    response = await _send(app, "DELETE", "")

    assert response.status_code == 200
    assert response.json()["revision"] == f"{FQN}@2"
    assert rag.removed == []


@pytest.mark.parametrize(
    ("answer", "indexed"),
    [
        ({"fqn": FQN, "restored": True, "title": "An entry", "content": "body", "revision": f"{FQN}@3"}, []),
        ({"fqn": FQN, "restored": True, "title": "An entry", "content": "body"}, [FQN]),
    ],
    ids=["on-the-writer-s-branch", "the-head-control"],
)
@pytest.mark.asyncio
async def test_a_restore_indexes_only_what_a_deletion_dropped(answer: dict[str, Any], indexed: list[str]) -> None:
    """A branch's deletion dropped no vector, so its restore has none to put back; the head's restore does."""
    app, rag = _gateway(answer)

    response = await _send(app, "POST", "/restore")

    assert response.status_code == 200
    assert rag.indexed == indexed


_SOURCE = f"{PID}::knowledge/note/the-source"


@pytest.mark.parametrize(
    ("answer", "indexed", "removed"),
    [
        (
            {"fqn": FQN, "title": "T", "content": "merged", "revision": f"{FQN}@4", "retired_for_everyone": [],
             "retired_on_your_branch": [f"{_SOURCE}@1"]},
            [f"{FQN}@4"], [],
        ),
        ({"fqn": FQN, "title": "T", "content": "merged", "retired_for_everyone": [_SOURCE]}, [FQN], [[_SOURCE]]),
    ],
    ids=["on-the-writer-s-branch", "the-head-control"],
)
@pytest.mark.asyncio
async def test_a_merge_reindexes_and_drops_only_what_every_reader_lost(
    answer: dict[str, Any], indexed: list[str], removed: list[list[str]],
) -> None:
    """ADR-233 BR-4.3c-2b: a merge recorded on the writer's branch leaves the target's text and the sources to every
    other line — re-indexing the target or dropping a source's vector would change search on ``main`` for a merge
    ``main`` never saw. The merged text is the revision's, and gets a point of its own (BR-4.5)."""
    app, rag = _gateway(answer)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        response = await client.post(
            f"/api/v1/projects/{PID}/knowledge/merge",
            json={"target_fqn": FQN, "source_fqns": [_SOURCE], "merged_content": "merged"},
        )

    assert response.status_code == 200, response.text
    assert (rag.indexed, rag.removed) == (indexed, removed)


_EDIT = {"fqn": FQN, "title": "T", "type": "note", "content": "the branch's text"}


@pytest.mark.parametrize(
    ("answer", "indexed"),
    [({**_EDIT, "revision": f"{FQN}@5"}, [f"{FQN}@5"]), (_EDIT, [FQN])],
    ids=["on-the-writer-s-branch", "the-head-control"],
)
@pytest.mark.asyncio
async def test_an_edit_indexes_the_text_it_wrote_and_never_the_head_with_a_branch_s_text(
    answer: dict[str, Any], indexed: list[str],
) -> None:
    """ADR-233 BR-4.5: an edit recorded on the writer's branch leaves the head's text to every other line. Indexing
    the revision's text under the head's point would hand the branch's text to every reader of the vector index —
    the leak AF-370 names, through the one store the graph's rule does not reach. The revision gets its own point;
    the entry's address rides on it."""
    app, rag = _gateway(answer)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
        updated = await client.put(f"/api/v1/projects/{PID}/knowledge/{FQN}", json={"content": "the branch's text"})
        stored = await client.post(
            f"/api/v1/projects/{PID}/knowledge",
            json={"title": "T", "type": "note", "content": "the branch's text", "upsert_by_title": True},
        )

    assert (updated.status_code, stored.status_code) == (200, 201), (updated.text, stored.text)
    assert rag.indexed == indexed * 2
    assert rag.entries == [FQN, FQN], "a revision's point carries the entry's address"


@pytest.mark.parametrize(
    ("path", "method", "kwargs"),
    [
        ("/restore", "POST", {}),
        ("/approve", "POST", {}),
        ("/provenance", "POST", {"json": {"cited_files": ["a.py"]}}),
    ],
    ids=["restore", "approve", "provenance"],
)
@pytest.mark.asyncio
async def test_the_other_writes_render_not_found_as_four_oh_four(
    path: str, method: str, kwargs: dict[str, Any],
) -> None:
    sentence = f"Knowledge entry not found: {FQN}"
    app, _rag = _gateway(GRPCError(Status.NOT_FOUND, sentence))

    response = await _send(app, method, path, **kwargs)

    assert response.status_code == 404, response.text
    assert sentence in response.text
