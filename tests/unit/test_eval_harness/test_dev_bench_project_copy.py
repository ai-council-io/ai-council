"""The bench copy tool: an exact copy of a frozen project, judged, and its removal (2026-10-28).

The services are doubles answering with the REAL wire messages (`ai_council_proto`), and the vector double
stamps the search tokens with the producer's own `stamp_search_tokens`, so the copy is judged against what
vector-service would store, not against what this test believes it stores. What graph-service makes of the
copy is held on a real Neo4j in `tests/integration/test_a_project_copy_is_exact_neo4j.py`.
"""

from __future__ import annotations

import json
import math
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval.dev_bench import own_tree, project_copy
from ai_council_eval.dev_bench.own_tree import ProjectsDir, TreeRefusedError, TreeRequest
from ai_council_eval.dev_bench.project_copy import (
    COPY_MARK,
    CopyRefusedError,
    CopyTarget,
    Polling,
    Stubs,
    copied_point,
    copy_graph,
    drop_copy,
    make_copy,
)
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import (
    CopyPhase,
    CopyProjectDataBatchResponse,
    DigestProjectDataBatchResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectResponse,
    GetProjectResponse,
    KnowledgeSeedRun,
    ListKnowledgeSeedRunsResponse,
    Project,
    Repository,
)
from ai_council_proto.ai_council.vector.v1 import (
    BulkFetchVectorsResponse,
    FetchedVector,
    ListPointHashesResponse,
)
from ai_council_shared.embedding_text import EMBEDDING_MAX_CHARS
from ai_council_shared.identifier_tokens import stamp_search_tokens
from ai_council_shared.knowledge_ids import knowledge_point_id
from ai_council_shared.point_hashes import encode_point_hashes
from ai_council_shared.vector_collections import CODE_ELEMENTS, KNOWLEDGE_COLLECTION
from ai_council_shared.vector_point_ids import analysis_point_id
from grpclib import GRPCError
from grpclib.const import Status

from tests.scale_profile import HEADROOM, LARGEST_PROJECT_GRAPH_NODES

SRC = "11111111-1111-4111-8111-111111111111"
DST = "22222222-2222-4222-8222-222222222222"
SRC_REPO = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DST_REPO = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
MODEL = "intfloat/multilingual-e5-large"


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """The retries keep their count and lose their pauses: a test waits on nothing."""
    monkeypatch.setattr(project_copy, "_MIN_WAIT", 0.0)
    monkeypatch.setattr(project_copy, "_MAX_WAIT", 0.0)


def _frozen(**settings: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"scheduled_analysis": {"enabled": False}, "knowledge_review": {"enabled": False}} | settings


class _State:
    def __init__(self, *, settings: dict[str, Any] | None = None, seeded: bool = True) -> None:
        self.calls: list[str] = []
        self.projects = {SRC: Project(
            id=SRC, name="keycloak-bench", owner_id="u-1", company_id="c-1", languages=["java"],
            local_clone_path=f"/clones/{SRC}", settings_json=json.dumps(_frozen() if settings is None else settings),
            repositories=[Repository(id=SRC_REPO, name="keycloak-bench", provider="local",
                                     local_path="/projects/keycloak-bench", default_branch="main")])}
        self.seeded = seeded
        self.recorded: list[KnowledgeSeedRun] = []
        self.created: Any = None

    async def get_project(self, request: Any) -> GetProjectResponse:  # noqa: ANN401
        if request.id not in self.projects:
            raise GRPCError(Status.NOT_FOUND, f"Project not found: {request.id}")
        return GetProjectResponse(project=self.projects[request.id])

    async def create_project(self, request: Any) -> CreateProjectResponse:  # noqa: ANN401
        self.calls.append("create")
        self.created = request
        self.projects[DST] = Project(id=DST, name=request.name, owner_id=request.owner_id, repositories=[
            Repository(id=DST_REPO, name=r.name, local_path=r.local_path) for r in request.repos])
        return CreateProjectResponse(project=self.projects[DST])

    async def update_project_settings(self, request: Any) -> None:  # noqa: ANN401
        self.calls.append("settings")
        self.projects[request.project_id].settings_json = request.settings_json

    async def list_knowledge_seed_runs(self, request: Any) -> ListKnowledgeSeedRunsResponse:  # noqa: ANN401
        runs = [KnowledgeSeedRun(id="r-1", project_id=SRC, repository_id=SRC_REPO, status="succeeded",
                                 captured=100, history_truncated=True)] if self.seeded else []
        return ListKnowledgeSeedRunsResponse(runs=runs)

    async def record_knowledge_seed_run(self, request: Any) -> None:  # noqa: ANN401
        self.calls.append("seed")
        self.recorded.append(request.run)

    async def set_project_local_clone_path(self, request: Any) -> None:  # noqa: ANN401
        self.calls.append(f"clone-path {request.local_clone_path}")


class _Graph:
    def __init__(self, *, copy_differs: bool = False, traced: int = 0) -> None:
        self.calls: list[str] = []
        self.copy_differs = copy_differs
        self.traced = traced
        self.traces: dict[str, list[str]] = {}

    async def copy_project_data_batch(self, request: Any) -> CopyProjectDataBatchResponse:  # noqa: ANN401
        self.calls.append(f"copy {CopyPhase(request.phase).name} {dict(request.rewrites)}")
        return CopyProjectDataBatchResponse(read_count=3, written_count=3, next_after_fqn="z", done=True)

    async def digest_project_data_batch(self, request: Any) -> DigestProjectDataBatchResponse:  # noqa: ANN401
        self.calls.append(f"digest {request.project_id} {sorted(request.placeholders.values())}")
        self.traces[request.project_id] = list(request.traces)
        total = "2" if self.copy_differs and request.project_id == DST else "1"
        traced = self.traced if request.traces else 0
        return DigestProjectDataBatchResponse(node_count=3, edge_count=2, nodes_by_label={"Entity": 3},
                                              edges_by_type={"CALLS": 2}, digest_sum=total, done=True,
                                              traced_count=traced,
                                              traced_examples=[f"{DST}::c/A · text"] if traced else [])


class _Vectors:
    """vector-service as far as the copy uses it, with the producer's own token stamping on write."""

    def __init__(self) -> None:
        self.points: dict[str, dict[str, tuple[list[float], dict[str, str]]]] = {
            CODE_ELEMENTS: {}, KNOWLEDGE_COLLECTION: {}}
        self.models: list[str] = []

    def plant(self, collection: str, point_id: str, vector: list[float], payload: dict[str, str]) -> None:
        self.points[collection][point_id] = (vector, dict(stamp_search_tokens(dict(payload))))

    async def list_point_hashes(self, request: Any) -> ListPointHashesResponse:  # noqa: ANN401
        found = {i: "h" for i, (_, p) in self.points.get(request.collection_name, {}).items()
                 if p.get("project_id") == request.project_id}
        return ListPointHashesResponse(hashes=encode_point_hashes(found), next_page_offset="")

    async def bulk_fetch_vectors(self, request: Any) -> BulkFetchVectorsResponse:  # noqa: ANN401
        stored = self.points.get(request.collection_name, {})
        return BulkFetchVectorsResponse(model=MODEL, vectors=[
            FetchedVector(id=i, fqn=Fqn(value=stored[i][1]["fqn"]), vector=stored[i][0], metadata=stored[i][1])
            for i in request.point_ids if i in stored])

    async def upsert(self, request: Any) -> None:  # noqa: ANN401
        self.models.append(request.embedding_model)
        for p in request.points:
            self.plant(request.collection_name, p.id, list(p.embedding.values),
                       {**p.metadata, "fqn": p.fqn.value, "text": p.text})


class _Clones:
    def __init__(self) -> None:
        self.made: list[tuple[str, str, dict[str, str], dict[str, str]]] = []

    async def make(self, source_root: str, target_root: str, pairs: Any, links: Any) -> None:  # noqa: ANN401
        self.made.append((source_root, target_root, dict(pairs), dict(links)))


def _vectors_with_source_points() -> _Vectors:
    vectors = _Vectors()
    code_fqn = f"{SRC}::java_class/org.keycloak.UserResource"
    vectors.plant(CODE_ELEMENTS, str(uuid.UUID(analysis_point_id(code_fqn, "Class"))), [0.1, -0.25, 0.5],
                  {"fqn": code_fqn, "text": f"Class: {code_fqn}", "project_id": SRC, "label": "Class",
                   "name": "UserResource"})
    entry = f"{SRC}::knowledge/note/n1"
    vectors.plant(KNOWLEDGE_COLLECTION, knowledge_point_id(entry), [0.3, 0.3, 0.4],
                  {"fqn": entry, "text": "Users are read through UserResource", "project_id": SRC,
                   "title": "How users are read"})
    return vectors


@pytest.mark.asyncio
class TestMakeCopy:
    async def test_the_copy_is_made_in_order_frozen_marked_seeded_and_judged_exact(self) -> None:
        state, graph, vectors, clones = _State(), _Graph(), _vectors_with_source_points(), _Clones()
        report = await make_copy(Stubs(state, graph, vectors), SRC, CopyTarget("keycloak-bench-b1"), clones)

        assert state.calls[:3] == ["create", "settings", "seed"], "frozen and seeded before any data lands"
        settings = json.loads(state.projects[DST].settings_json)
        assert settings["scheduled_analysis"] == {"enabled": False}
        assert settings[COPY_MARK] == {"source_project_id": SRC}
        assert settings["knowledge_review"] == {"enabled": False}, "the source's own sections travel"
        assert [(r.project_id, r.repository_id, r.status, r.captured) for r in state.recorded] == [
            (DST, DST_REPO, "succeeded", 100)]
        assert clones.made == [(f"/clones/{SRC}", f"/clones/{DST}",
                                {SRC: DST, SRC.replace("-", "_"): DST.replace("-", "_"),
                                 "# Project: keycloak-bench": "# Project: keycloak-bench-b1"},
                                {})], "a copy with no tree of its own links to its source's tree"
        assert state.calls[-1] == f"clone-path /clones/{DST}"
        assert [c.split()[1] for c in graph.calls if c.startswith("copy")] == ["NODES", "EDGES"]
        assert all(f"'{SRC_REPO}': '{DST_REPO}'" in c for c in graph.calls if c.startswith("copy"))
        assert vectors.models == [MODEL, MODEL], "each collection's vectors are written as the model they are"
        assert report.exact, report

    async def test_a_point_lands_under_the_id_the_product_gives_the_copy(self) -> None:
        vectors = _vectors_with_source_points()
        await make_copy(Stubs(_State(), _Graph(), vectors), SRC, CopyTarget("copy"), _Clones())
        copy_fqn = f"{DST}::java_class/org.keycloak.UserResource"
        copied = vectors.points[CODE_ELEMENTS][str(uuid.UUID(analysis_point_id(copy_fqn, "Class")))]
        assert copied[0] == [pytest.approx(0.1), -0.25, 0.5] and copied[1]["project_id"] == DST
        assert knowledge_point_id(f"{DST}::knowledge/note/n1") in vectors.points[KNOWLEDGE_COLLECTION]

    async def test_a_graph_that_did_not_come_out_the_same_is_reported_not_exact(self) -> None:
        report = await make_copy(Stubs(_State(), _Graph(copy_differs=True), _vectors_with_source_points()),
                                 SRC, CopyTarget("copy"), _Clones())
        assert not report.exact

    async def test_a_vector_changed_by_one_ulp_is_named(self) -> None:
        vectors = _vectors_with_source_points()
        stubs = Stubs(_State(), _Graph(), vectors)
        report = await make_copy(stubs, SRC, CopyTarget("copy"), _Clones())
        copy_fqn = f"{DST}::java_class/org.keycloak.UserResource"
        point_id = str(uuid.UUID(analysis_point_id(copy_fqn, "Class")))
        vector, payload = vectors.points[CODE_ELEMENTS][point_id]
        vectors.points[CODE_ELEMENTS][point_id] = ([math.nextafter(vector[0], 1.0), *vector[1:]], payload)
        source, target = stubs.state.projects[SRC], stubs.state.projects[DST]
        made = project_copy.Made(source, target, {SRC_REPO: DST_REPO}, moved=report.moved, points=report.points)
        judged = await project_copy.judge_copy(stubs, made, 0)
        assert judged.vectors[CODE_ELEMENTS].vector_differs and not judged.exact

    @pytest.mark.parametrize(("state", "says"), [
        (_State(settings={"knowledge_review": {"enabled": False}}), "analysed on a schedule"),
        (_State(seeded=False), "no finished seed run"),
    ])
    async def test_a_source_the_copy_cannot_be_exact_of_is_refused_before_its_data_moves(
        self, state: _State, says: str,
    ) -> None:
        graph = _Graph()
        with pytest.raises(CopyRefusedError, match=says):
            await make_copy(Stubs(state, graph, _vectors_with_source_points()), SRC, CopyTarget("copy"), _Clones())
        assert graph.calls == []
        assert "create" not in state.calls, "a refusable source leaves no partial copy behind"


@pytest.mark.asyncio
async def test_a_copy_that_failed_after_its_row_existed_names_itself_and_how_to_drop_it() -> None:
    class _Down(_Graph):
        async def copy_project_data_batch(self, request: Any) -> CopyProjectDataBatchResponse:  # noqa: ANN401
            raise ConnectionRefusedError(111, "Connect call failed")

    with pytest.raises(CopyRefusedError, match=f"copy {DST} .* left partial.*drop --project {DST}"):
        await make_copy(Stubs(_State(), _Down(), _vectors_with_source_points()), SRC, CopyTarget("copy"), _Clones())


@pytest.mark.asyncio
async def test_a_point_named_by_its_project_id_is_judged_by_the_tokens_the_service_derives() -> None:
    """The project's root node is named by the project id; vector-service cuts the id into tokens
    (`ba39 dd43 …`). Replacing the id as a whole string cannot reach them — the first live copy reported
    this one point as different. The copy is judged by what the service derives from the copy's payload."""
    vectors = _vectors_with_source_points()
    root = f"{SRC}::directory/{SRC}"
    vectors.plant(CODE_ELEMENTS, str(uuid.UUID(analysis_point_id(root, "Directory"))), [0.2, 0.2, 0.6],
                  {"fqn": root, "text": f"Directory: {root}", "project_id": SRC, "label": "Directory", "name": SRC})
    report = await make_copy(Stubs(_State(), _Graph(), vectors), SRC, CopyTarget("copy"), _Clones())
    assert report.vectors[CODE_ELEMENTS].payload_differs == [] and report.exact


def _cut(*parts: str) -> str:
    """The text `node_to_text` stores: the parts joined, the locator last, cut at the embedder's cap."""
    return " | ".join(parts)[:EMBEDDING_MAX_CHARS]


def _plant_cut_inside_its_fqn(vectors: _Vectors) -> tuple[str, str]:
    """A point whose stored text was cut twelve characters into its own fqn — inside the project id."""
    fqn = f"{SRC}::java_class/org.keycloak.PKCEEnforcerExecutor"
    head = "name: PKCEEnforcerExecutor"
    path = "file_path: " + "p" * (EMBEDDING_MAX_CHARS - 12 - len(head) - len(" | ") * 2 - len("file_path: ")
                                  - len("Class: "))
    text = _cut(head, path, f"Class: {fqn}")
    assert text.endswith(f"Class: {SRC[:12]}"), text
    vectors.plant(CODE_ELEMENTS, str(uuid.UUID(analysis_point_id(fqn, "Class"))), [0.4, 0.1, 0.5],
                  {"fqn": fqn, "text": text, "project_id": SRC, "label": "Class", "name": "PKCEEnforcerExecutor"})
    return head, path


@pytest.mark.asyncio
async def test_a_text_cut_inside_its_fqn_carries_the_copys_fqn_cut_at_the_same_place() -> None:
    """The stored text is the embedding text cut at 160 characters, and the fqn comes last
    (`node_to_text`). Cut inside the project id, it holds a piece of the id no whole-id replacement
    reaches — 6 881 points of the first live copy, 2026-10-28. The copy holds what the product would
    store for the copy: its own fqn, cut at the same place."""
    vectors = _vectors_with_source_points()
    head, path = _plant_cut_inside_its_fqn(vectors)
    report = await make_copy(Stubs(_State(), _Graph(), vectors), SRC, CopyTarget("copy"), _Clones())
    copy_fqn = f"{DST}::java_class/org.keycloak.PKCEEnforcerExecutor"
    _, payload = vectors.points[CODE_ELEMENTS][str(uuid.UUID(analysis_point_id(copy_fqn, "Class")))]
    assert payload["text"] == _cut(head, path, f"Class: {copy_fqn}")
    assert report.exact, report


@pytest.mark.asyncio
async def test_an_id_the_product_spelled_with_underscores_is_replaced_too() -> None:
    """The TypeScript package of the clone root `/clones/<project id>/` is named by the id with "_" for "-"."""
    vectors = _vectors_with_source_points()
    fqn = f"{SRC}::ts_package/{SRC.replace('-', '_')}"
    vectors.plant(CODE_ELEMENTS, str(uuid.UUID(analysis_point_id(fqn, "TSPackage"))), [0.5, 0.5, 0.0],
                  {"fqn": fqn, "text": f"TSPackage: {fqn}", "project_id": SRC, "label": "TSPackage",
                   "name": SRC.replace("-", "_")})
    report = await make_copy(Stubs(_State(), _Graph(), vectors), SRC, CopyTarget("copy"), _Clones())
    copy_fqn = f"{DST}::ts_package/{DST.replace('-', '_')}"
    _, payload = vectors.points[CODE_ELEMENTS][str(uuid.UUID(analysis_point_id(copy_fqn, "TSPackage")))]
    assert (payload["fqn"], payload["name"]) == (copy_fqn, DST.replace("-", "_"))
    assert report.exact, report


@pytest.mark.asyncio
async def test_a_copy_still_holding_the_start_of_a_source_id_is_not_exact() -> None:
    """A spelling the copy was never taught: the copy and its comparison share the replacements, so the
    payload comparison calls it equal. The trace search shares nothing with them and names it."""
    vectors = _vectors_with_source_points()
    fqn = f"{SRC}::java_class/org.keycloak.Odd"
    vectors.plant(CODE_ELEMENTS, str(uuid.UUID(analysis_point_id(fqn, "Class"))), [0.6, 0.2, 0.2],
                  {"fqn": fqn, "text": f"Class: {fqn}", "project_id": SRC, "label": "Class",
                   "name": f"made under {SRC.replace('-', '')}"})
    report = await make_copy(Stubs(_State(), _Graph(), vectors), SRC, CopyTarget("copy"), _Clones())
    check = report.vectors[CODE_ELEMENTS]
    assert check.payload_differs == [], "the comparison shares the copy's rules and cannot see it"
    assert len(check.traced) == 1 and not report.exact


@pytest.mark.asyncio
async def test_a_graph_still_holding_the_start_of_a_source_id_is_not_exact() -> None:
    graph = _Graph(traced=2)
    report = await make_copy(Stubs(_State(), graph, _vectors_with_source_points()), SRC, CopyTarget("copy"), _Clones())
    assert graph.traces == {SRC: [], DST: [SRC[:8], SRC_REPO[:8]]}, "only the copy is searched, for each source id"
    assert report.copy_graph.traced == 2 and report.copy_graph.traced_examples and not report.exact


def test_a_point_stored_under_another_rule_is_refused() -> None:
    fetched = FetchedVector(id=str(uuid.uuid4()), fqn=Fqn(value=f"{SRC}::java_class/a.B"), vector=[0.1],
                            metadata={"fqn": f"{SRC}::java_class/a.B", "label": "Class"})
    with pytest.raises(CopyRefusedError, match="not stored under the id"):
        copied_point(CODE_ELEMENTS, fetched, {SRC: DST})


@pytest.fixture
def projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectsDir:
    """`/projects` on the host holding the source's tree, a real git repository at one commit."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    source = tmp_path / "projects" / "keycloak-bench"
    source.mkdir(parents=True)
    (source / "A.java").write_text("class A {}\n")
    for args in (["init", "-q", "-b", "main"], ["add", "A.java"],
                 ["-c", "user.name=b", "-c", "user.email=b@b.invalid", "commit", "-q", "-m", "base"]):
        subprocess.run(["git", "-C", str(source), *args], check=True, capture_output=True)
    return ProjectsDir(tmp_path / "projects")


@pytest.mark.asyncio
class TestACopyWithItsOwnTree:
    """A copy that takes accepted results analyses a tree of its own, set when its row is made (2026-10-29)."""

    async def test_the_copy_analyses_its_own_tree_and_both_marks_name_it(self, projects: ProjectsDir) -> None:
        state, clones = _State(), _Clones()
        report = await make_copy(Stubs(state, _Graph(), _vectors_with_source_points()), SRC,
                                 CopyTarget("kc-b", TreeRequest(projects, "kc-b")), clones)

        assert [r.local_path for r in state.created.repos] == ["/projects/kc-b"]
        tree_mark = json.loads(state.projects[DST].settings_json)[COPY_MARK]["tree"]
        assert tree_mark["name"] == "kc-b"
        assert (projects.host / "kc-b" / ".git" / own_tree.MARK_FILE).read_text().strip() == tree_mark["token"]
        assert clones.made[0][3] == {"/projects/keycloak-bench": "/projects/kc-b"}, "its clone root links its tree"
        assert report.exact

    async def test_a_copy_whose_row_was_never_made_leaves_no_tree(self, projects: ProjectsDir) -> None:
        class _Refusing(_State):
            async def create_project(self, request: Any) -> CreateProjectResponse:  # noqa: ANN401
                raise GRPCError(Status.INVALID_ARGUMENT, "owner_id is required")

        with pytest.raises(GRPCError, match="owner_id"):
            await make_copy(Stubs(_Refusing(), _Graph(), _vectors_with_source_points()), SRC,
                            CopyTarget("kc-b", TreeRequest(projects, "kc-b")), _Clones())
        assert not (projects.host / "kc-b").exists()

    async def test_a_source_of_several_repositories_gets_no_tree_and_no_row(self, projects: ProjectsDir) -> None:
        state = _State()
        state.projects[SRC].repositories.append(Repository(id="r-2", name="docs", local_path="/projects/docs"))

        async def both_seeded(request: Any) -> ListKnowledgeSeedRunsResponse:  # noqa: ANN401
            return ListKnowledgeSeedRunsResponse(runs=[KnowledgeSeedRun(repository_id=r, status="succeeded")
                                                       for r in (SRC_REPO, "r-2")])

        state.list_knowledge_seed_runs = both_seeded  # type: ignore[method-assign]
        with pytest.raises(CopyRefusedError, match="2 repositories"):
            await make_copy(Stubs(state, _Graph(), _vectors_with_source_points()), SRC,
                            CopyTarget("kc-b", TreeRequest(projects, "kc-b")), _Clones())
        assert "create" not in state.calls and not (projects.host / "kc-b").exists()


def _copy_holding(state: _State, tree: own_tree.OwnTree) -> None:
    state.projects[DST] = Project(id=DST, name="copy", owner_id="u-1", settings_json=json.dumps(
        {COPY_MARK: {"source_project_id": SRC, "tree": tree.mark()}}))


class _Purges:
    def __init__(self, state: _State) -> None:
        self.asked: list[Any] = []
        self.state = state

    async def purge_project(self, request: Any) -> None:  # noqa: ANN401
        self.asked.append(request)

    async def deleted(self, _: float) -> None:
        self.state.projects.pop(DST, None)


@pytest.mark.asyncio
class TestDropATree:
    async def test_the_tree_goes_after_the_row_when_both_marks_name_this_copy(self, projects: ProjectsDir) -> None:
        tree = await own_tree.make_tree(projects, "/projects/keycloak-bench", "kc-b")
        state = _State()
        _copy_holding(state, tree)
        purges = _Purges(state)

        report = await drop_copy(Stubs(state, _Graph(), _Vectors(), purges), DST, projects=projects,
                                 polling=Polling(1_800.0, 1, purges.deleted))

        assert report.tree == "removed" and not tree.path.exists()
        assert (projects.host / "keycloak-bench" / "A.java").exists(), "the source's tree stays"

    async def test_a_tree_whose_mark_is_another_s_stops_the_drop_before_anything_is_deleted(
        self, projects: ProjectsDir,
    ) -> None:
        tree = await own_tree.make_tree(projects, "/projects/keycloak-bench", "kc-b")
        (tree.path / ".git" / own_tree.MARK_FILE).write_text("another copy\n")
        state = _State()
        _copy_holding(state, tree)
        purges = _Purges(state)

        # No waiting: were the refusal to miss, the drop would wait for a deletion and must fail at once.
        with pytest.raises(TreeRefusedError, match="not this copy's tree"):
            await drop_copy(Stubs(state, _Graph(), _Vectors(), purges), DST, projects=projects,
                            polling=Polling(0, 0, purges.deleted))
        assert purges.asked == [] and tree.path.exists() and DST in state.projects

    async def test_a_copy_whose_tree_is_already_gone_is_dropped_and_says_so(self, projects: ProjectsDir) -> None:
        tree = await own_tree.make_tree(projects, "/projects/keycloak-bench", "kc-b")
        own_tree.remove_tree(tree)
        state = _State()
        _copy_holding(state, tree)
        purges = _Purges(state)

        report = await drop_copy(Stubs(state, _Graph(), _Vectors(), purges), DST, projects=projects,
                                 polling=Polling(1_800.0, 1, purges.deleted))
        assert report.tree == "absent" and [r.project_id for r in purges.asked] == [DST]


@pytest.mark.asyncio
class TestDrop:
    async def test_a_project_without_the_mark_is_never_dropped(self) -> None:
        orchestrator = type("O", (), {"purge_project": None})()
        with pytest.raises(CopyRefusedError, match="not a bench copy"):
            await drop_copy(Stubs(_State(), _Graph(), _Vectors(), orchestrator), SRC)

    async def test_a_marked_copy_is_deleted_through_the_product_and_checked_empty(self) -> None:
        state = _State()
        state.projects[DST] = Project(id=DST, name="copy", owner_id="u-1",
                                      settings_json=json.dumps({COPY_MARK: {"source_project_id": SRC}}))
        asked: list[Any] = []

        class _Orchestrator:
            async def purge_project(self, request: Any) -> None:  # noqa: ANN401
                asked.append(request)

        async def _deleted_after_one_poll(_: float) -> None:
            state.projects.pop(DST, None)

        report = await drop_copy(Stubs(state, _Graph(), _Vectors(), _Orchestrator()), DST,
                                 polling=Polling(1_800.0, 1, _deleted_after_one_poll))
        assert [(r.project_id, r.kind, r.requested_by) for r in asked] == [(DST, "delete", "u-1")]
        assert report.points == {c: 0 for c in report.points}


@pytest.mark.asyncio
async def test_the_graph_loop_at_ten_times_the_largest_project_is_one_call_per_page() -> None:
    """The tool holds nothing per node: a project of 5.3 M nodes is ceil(N / page) calls a phase."""
    nodes, page = LARGEST_PROJECT_GRAPH_NODES * HEADROOM, 5_000
    calls: list[tuple[int, str]] = []

    class _Pages:
        async def copy_project_data_batch(self, request: Any) -> CopyProjectDataBatchResponse:  # noqa: ANN401
            done = int(request.after_fqn or 0) + page
            calls.append((request.phase, request.after_fqn))
            return CopyProjectDataBatchResponse(read_count=page, written_count=page, next_after_fqn=str(done),
                                                done=done >= nodes)

    moved = await copy_graph(_Pages(), SRC, DST, {}, page)
    assert len(calls) == 2 * math.ceil(nodes / page)
    assert calls[0] == (CopyPhase.NODES, "") and calls[-1][0] == CopyPhase.EDGES
    assert moved["nodes"] == math.ceil(nodes / page) * page


@pytest.mark.asyncio
class TestASharedStand:
    """Other sessions restart services while a copy runs (2026-10-28: graph-service was restarted 109 of ~138
    edge pages into the first live copy). Each idempotent call rides that out; a refusal is not retried; a
    copy left partial is finished, not made again."""

    async def test_a_restarting_service_is_waited_out(self) -> None:
        class _Restarting(_Graph):
            refused = 0

            async def copy_project_data_batch(self, request: Any) -> CopyProjectDataBatchResponse:  # noqa: ANN401
                if self.refused < 3:
                    self.refused += 1
                    raise ConnectionRefusedError(111, "Connect call failed")
                return await super().copy_project_data_batch(request)

        graph = _Restarting()
        report = await make_copy(Stubs(_State(), graph, _vectors_with_source_points()), SRC, CopyTarget("copy"),
                                 _Clones())
        assert graph.refused == 3 and report.exact

    async def test_a_refusal_of_the_copy_is_not_repeated(self) -> None:
        class _Refusing(_Graph):
            asked = 0

            async def copy_project_data_batch(self, request: Any) -> CopyProjectDataBatchResponse:  # noqa: ANN401
                self.asked += 1
                raise GRPCError(Status.FAILED_PRECONDITION, "project has branch overlays")

        graph = _Refusing()
        with pytest.raises(CopyRefusedError, match="branch overlays"):
            await make_copy(Stubs(_State(), graph, _vectors_with_source_points()), SRC, CopyTarget("copy"), _Clones())
        assert graph.asked == 1

    async def test_a_partial_copy_is_finished_without_a_second_row_seed_run_or_clone_root(self) -> None:
        state, clones = _State(), _Clones()
        vectors = _vectors_with_source_points()
        state.projects[DST] = Project(
            id=DST, name="copy", owner_id="u-1", local_clone_path=f"/clones/{DST}",
            settings_json=json.dumps(_frozen() | {COPY_MARK: {"source_project_id": SRC}}),
            repositories=[Repository(id=DST_REPO, name="keycloak-bench")])
        seeded_copy = ListKnowledgeSeedRunsResponse(runs=[KnowledgeSeedRun(repository_id=DST_REPO, status="succeeded")])
        source_runs = state.list_knowledge_seed_runs

        async def runs(request: Any) -> ListKnowledgeSeedRunsResponse:  # noqa: ANN401
            return seeded_copy if request.project_id == DST else await source_runs(request)

        state.list_knowledge_seed_runs = runs  # type: ignore[method-assign]
        report = await project_copy.resume_copy(Stubs(state, _Graph(), vectors), DST, clones)

        assert "create" not in state.calls and state.recorded == [] and clones.made == []
        assert report.exact and report.target_id == DST

    async def test_an_unmarked_project_is_never_resumed(self) -> None:
        with pytest.raises(CopyRefusedError, match="not a bench copy"):
            await project_copy.resume_copy(Stubs(_State(), _Graph(), _Vectors()), SRC, _Clones())
