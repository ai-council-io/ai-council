"""An exact copy of a frozen project for one benchmark measurement, and its removal (owner decision 2026-10-28).

The measurement B runs on a copy of `keycloak-bench`, made for that measurement and deleted after its article
is written (`knowledge/decision/997d641bb20546a2b38aece08e82cedd`). "Exact" means: everything the source
holds, with only the project id and the repository ids replaced — and it is checked, not assumed:

* the graph through graph-service's own copy (`CopyProjectDataBatch`), judged by `DigestProjectDataBatch`
  read off both projects with the two ids as placeholders;
* the vectors read with `BulkFetchVectors` and written with their vectors as they are (`Upsert` with
  `embedding_model`), judged point by point: payload equal up to the ids, vector equal value for value;
* both searched for TRACES — the start of each source id in any value of the copy. The two checks above
  replace ids by the same rules the copy does, so a spelling of an id the copy was not taught passes them
  both; the first live copy (2026-10-28) held the source id in 6 881 cut texts and one package name, and
  both checks called it exact. The trace search shares no rule with the copy.
* the rows the copy needs to stay still: settings (scheduled analysis off, the bench mark), one finished
  knowledge-seed run per repository (the hourly seed sweep skips a seeded repository), the clone root.

A copy made with a tree of its own (`copy --tree`, `own_tree`) analyses that tree instead of its source's: its
repository's `local_path` names it and its clone root links to it. Only such a copy takes accepted results
(`accepted.advance`), and `drop` removes its tree when the project's mark and the tree's own agree.

What it does not copy: tasks, conversations, roles, ticket sources, analysis jobs — none of them is what an
agent on the copy reads. What it does not make equal, measured on the first copy: one semantic search gave the
same first four hits of five and a different fifth (0.734 vs 0.735). The copy's points are other nodes of the
same approximate index (Qdrant HNSW); that this is the cause is not verified. What it refuses: a source still
analysed on a schedule (it would move under the copy), a repository with no finished seed run (the sweep would
seed the copy from history).

A dropped copy goes through the product's own deletion (ADR-180) and is then checked empty; only a project
this tool marked can be dropped by it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import (
    CopyPhase,
    CopyProjectDataBatchRequest,
    DigestProjectDataBatchRequest,
)
from ai_council_proto.ai_council.orchestrator.v1 import PurgeProjectRequest
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectRequest,
    GetProjectRequest,
    KnowledgeSeedRun,
    ListKnowledgeSeedRunsRequest,
    Project,
    RecordKnowledgeSeedRunRequest,
    RepositorySpec,
    SetProjectLocalClonePathRequest,
    UpdateProjectSettingsRequest,
)
from ai_council_proto.ai_council.vector.v1 import (
    BulkFetchVectorsRequest,
    Embedding,
    ListPointHashesRequest,
    UpsertRequest,
    VectorPoint,
)
from ai_council_shared.embedding_text import EMBEDDING_MAX_CHARS
from ai_council_shared.grpc_client import is_upstream_fault_or_connection_error
from ai_council_shared.identifier_spellings import spelled_pairs
from ai_council_shared.identifier_tokens import SEARCH_PREFIXES_FIELD, SEARCH_TOKENS_FIELD, stamp_search_tokens
from ai_council_shared.knowledge_ids import knowledge_point_id
from ai_council_shared.point_hashes import point_hashes
from ai_council_shared.resilience import retry_with_backoff
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION, SEARCHABLE_COLLECTIONS
from ai_council_shared.vector_point_ids import analysis_point_id
from grpclib import GRPCError
from grpclib.const import Status

from ai_council_eval.dev_bench import own_tree

#: The settings section that marks a project this tool made; `drop` removes nothing without it.
COPY_MARK = "bench_copy"
#: Points per vector read and write: 256 x 1 024 floats of the knowledge collection is ~1 MB a call.
POINT_CHUNK = 256
_HASH_PAGE = 10_000
#: Payload fields vector-service derives from the rest on every write (`stamp_search_tokens`).
_SERVER_DERIVED = ("fqn", "text", "search_tokens", "search_prefixes")
#: A copy runs for minutes on a stand other sessions restart services on: each idempotent call rides out
#: a service that is coming back (measured 2026-10-28: graph-service listens again ~20 s after a restart).
#: 2 + 4 + 8 + 16 + 30 + 30 + 30 s of waiting before the call's own error stands.
_ATTEMPTS = 8
#: How much of a source id a trace is: the first group of a UUID, the same in every spelling of it. A
#: 64-hex content hash holds a given 8 hex digits by chance about once in 75 million.
TRACE_CHARS = 8
_MIN_WAIT = 2.0
_MAX_WAIT = 30.0


async def retried_call(method: Callable[[Any], Any], request: Any) -> Any:  # noqa: ANN401 — any stub method
    """``method(request)``, repeated with backoff while the service is down or restarting.

    Only for calls that are safe to send twice — a copy page (MERGE), a point upsert (by id), every read.
    A refusal of the copy itself (FAILED_PRECONDITION, INVALID_ARGUMENT) is not a fault of the service
    and is not repeated (`is_upstream_fault_or_connection_error`).
    """
    retrying = retry_with_backoff(max_attempts=_ATTEMPTS, min_wait=_MIN_WAIT, max_wait=_MAX_WAIT,
                                  retry_if=is_upstream_fault_or_connection_error)
    return await retrying(method)(request)


class CopyRefusedError(Exception):
    """The source is not something an exact copy can be made of, or the copy did not come out exact."""


class CloneRoot(Protocol):
    """Makes the copy's clone root beside the source's: the volume belongs to the orchestrator's container."""

    async def make(self, source_root: str, target_root: str, pairs: Mapping[str, str],
                   links: Mapping[str, str]) -> None: ...


#: Runs inside the container that owns `/clones`: the links stay links (never followed — the repository
#: they point at is shared by the source and the copy, or is the copy's own tree when `links` maps it, and
#: then every link must be mapped), the generated files are written with the pairs replaced, and an existing
#: target root is refused rather than merged into.
_MAKE_CLONE_ROOT = """
import json, os, sys
source, target, pairs, links = sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), json.loads(sys.argv[4])
os.mkdir(target)
for name in sorted(os.listdir(source)):
    a, b = os.path.join(source, name), os.path.join(target, name)
    if os.path.islink(a):
        points = os.readlink(a)
        if links and points not in links:
            sys.exit(a + " points at " + points + ", which is no repository the copy has a tree for")
        os.symlink(links.get(points, points), b)
    elif os.path.isfile(a):
        text = open(a, encoding="utf-8").read()
        for old, new in pairs.items():
            text = text.replace(old, new)
        open(b, "w", encoding="utf-8").write(text)
    else:
        sys.exit(a + " is neither a link nor a file; a clone root of a copy holds links and files only")
"""


@dataclass(frozen=True)
class DockerCloneRoot:
    """The clone root made by ``python`` inside ``container`` — the orchestrator's, which mounts `/clones`
    for writing (the host directory is root's)."""

    container: str
    timeout_s: float = 60.0

    async def make(self, source_root: str, target_root: str, pairs: Mapping[str, str],
                   links: Mapping[str, str]) -> None:
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", "-i", self.container, "python", "-", source_root, target_root, json.dumps(dict(pairs)),
            json.dumps(dict(links)),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        async with reaped(proc):
            _, err = await asyncio.wait_for(proc.communicate(_MAKE_CLONE_ROOT.encode()), timeout=self.timeout_s)
        if proc.returncode:
            msg = f"the clone root {target_root} was not made in {self.container}: {err.decode().strip()}"
            raise CopyRefusedError(msg)


@dataclass(frozen=True)
class Polling:
    """How long to wait on a change the product makes on its own, and how often to look."""

    wait_s: float
    poll_s: float
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep


@dataclass(frozen=True)
class CopyTarget:
    """What `copy` makes: the copy's name, and a tree of its own when asked for (`copy --tree`)."""

    name: str
    tree: own_tree.TreeRequest | None = None


@dataclass(frozen=True)
class Stubs:
    state: Any
    graph: Any
    vector: Any
    orchestrator: Any = None


def _settings(project: Project) -> dict[str, Any]:
    return json.loads(project.settings_json) if project.settings_json else {}


def copy_mark(project: Project) -> dict[str, Any]:
    """The bench mark of a project this tool made; empty for any other."""
    return _settings(project).get(COPY_MARK) or {}


async def read_project(state: Any, project_id: str) -> Project:  # noqa: ANN401 — a betterproto stub
    return (await state.get_project(GetProjectRequest(id=project_id))).project


def refuse_unmarked(project: Project, what: str) -> None:
    """Only a project this tool made is dropped by it, or opened to the bench user."""
    if COPY_MARK not in _settings(project):
        msg = f"{project.name} ({project.id}) is not a bench copy (no {COPY_MARK} in its settings); not {what}"
        raise CopyRefusedError(msg)


def refuse_unfrozen(source: Project) -> None:
    """A copy is exact only of a source that holds still while it is read and after."""
    section = _settings(source).get("scheduled_analysis") or {}
    if str(section.get("enabled")).lower() != "false":
        msg = (f"{source.name} ({source.id}) is still analysed on a schedule; switch scheduled analysis off "
               "(Settings → Scheduled analysis) before copying it, or the copy is of a moving target")
        raise CopyRefusedError(msg)


async def create_target(state: Any, source: Project, name: str,  # noqa: ANN401
                        tree: own_tree.OwnTree | None = None) -> Project:
    """The copy's row with the source's repositories under their own names — at the copy's own tree when it has
    one — then its settings, the source's, frozen, with the bench mark, before any data lands."""
    repos = [RepositorySpec(name=r.name, description=r.description, provider=r.provider or "local",
                            provider_repo_id=r.provider_repo_id, default_branch=r.default_branch,
                            local_path=tree.local_path if tree else r.local_path) for r in source.repositories]
    created = (await state.create_project(CreateProjectRequest(
        name=name, languages=list(source.languages), owner_id=source.owner_id, company_id=source.company_id,
        repos=repos, description=source.description,
    ))).project
    # The source's settings whole: `refuse_unfrozen` has already required its scheduled analysis to be off,
    # so the copy is frozen by the same section, and the mark is the one thing added.
    mark = {"source_project_id": source.id} | ({"tree": tree.mark()} if tree else {})
    settings = _settings(source) | {COPY_MARK: mark}
    await state.update_project_settings(UpdateProjectSettingsRequest(
        project_id=created.id, settings_json=json.dumps(settings)))
    return created


def repository_pairs(source: Project, target: Project) -> dict[str, str]:
    """Source repository id → the copy's, matched by repository name."""
    by_name = {r.name: r.id for r in target.repositories}
    missing = [r.name for r in source.repositories if r.name not in by_name]
    if missing:
        msg = f"the copy did not get the repositories {missing}"
        raise CopyRefusedError(msg)
    return {r.id: by_name[r.name] for r in source.repositories}


async def seeded_runs(state: Any, source: Project) -> dict[str, KnowledgeSeedRun]:  # noqa: ANN401
    """The source's finished seed run of each repository; a repository with none is refused — the hourly
    seed sweep takes it and would write drafts from its history into the copy."""
    runs = (await state.list_knowledge_seed_runs(ListKnowledgeSeedRunsRequest(project_id=source.id, limit=100))).runs
    seeded = {r.repository_id: r for r in runs if r.status == "succeeded"}
    if unseeded := [r.name for r in source.repositories if r.id not in seeded]:
        msg = f"repositories {unseeded} of {source.name} have no finished seed run; the sweep would seed the copy"
        raise CopyRefusedError(msg)
    return seeded


async def copy_seed_runs(state: Any, seeded: Mapping[str, KnowledgeSeedRun], target: Project,  # noqa: ANN401
                         repos: Mapping[str, str]) -> None:
    """Each source run recorded again for the copy's repository."""
    for repo_id, run in seeded.items():
        if repo_id in repos:
            copied = KnowledgeSeedRun().parse(bytes(run))
            copied.id, copied.project_id, copied.repository_id = "", target.id, repos[repo_id]
            await state.record_knowledge_seed_run(RecordKnowledgeSeedRunRequest(run=copied))


async def copy_graph(graph: Any, source: str, target: str, repos: Mapping[str, str], batch: int) -> dict[str, int]:  # noqa: ANN401
    """Every node, then every edge, page by page; graph-service refuses a page the target did not take."""
    moved: dict[str, int] = {}
    for phase, name in ((CopyPhase.NODES, "nodes"), (CopyPhase.EDGES, "edges")):
        after, total = "", 0
        while True:
            reply = await retried_call(graph.copy_project_data_batch, CopyProjectDataBatchRequest(
                source_project_id=source, target_project_id=target, phase=phase, after_fqn=after,
                batch_size=batch, rewrites=dict(repos)))
            total += reply.written_count
            after = reply.next_after_fqn
            if reply.done:
                break
        moved[name] = total
    return moved


@dataclass
class GraphDigest:
    total: int = 0
    nodes: int = 0
    edges: int = 0
    labels: Counter[str] = field(default_factory=Counter)
    types: Counter[str] = field(default_factory=Counter)
    traced: int = 0
    traced_examples: list[str] = field(default_factory=list)

    def described(self) -> dict[str, Any]:
        return {"nodes": self.nodes, "edges": self.edges, "digest": f"{self.total:064x}",
                "labels": dict(sorted(self.labels.items())), "types": dict(sorted(self.types.items())),
                "traced": self.traced, "traced_examples": self.traced_examples[:5]}


def placeholders(project_id: str, repos: Iterable[tuple[str, str]]) -> dict[str, str]:
    """What may differ between a source and its copy, by a name both sides share: the project id, and each
    repository id by its repository's name."""
    return {project_id: "<project>", **{repo_id: f"<repository:{name}>" for repo_id, name in repos}}


async def graph_digest(graph: Any, project_id: str, names: Mapping[str, str], batch: int,  # noqa: ANN401
                       traces: tuple[str, ...] = ()) -> GraphDigest:
    digest, after = GraphDigest(), ""
    while True:
        page = await retried_call(graph.digest_project_data_batch, DigestProjectDataBatchRequest(
            project_id=project_id, after_fqn=after, batch_size=batch, placeholders=dict(names),
            traces=list(traces)))
        digest.total = (digest.total + int(page.digest_sum or "0", 16)) % (1 << 256)
        digest.nodes += page.node_count
        digest.edges += page.edge_count
        digest.labels.update(page.nodes_by_label)
        digest.types.update(page.edges_by_type)
        digest.traced += page.traced_count
        digest.traced_examples += page.traced_examples
        after = page.next_after_fqn
        if page.done:
            return digest


async def point_ids(vector: Any, collection: str, project_id: str) -> list[str]:  # noqa: ANN401
    """Every point of the project in the collection, page by page (ADR-219's document of pairs)."""
    ids: list[str] = []
    offset = ""
    while True:
        reply = await retried_call(vector.list_point_hashes, ListPointHashesRequest(
            collection_name=collection, project_id=project_id, page_size=_HASH_PAGE, page_offset=offset))
        ids += list(point_hashes(reply))
        offset = reply.next_page_offset
        if not offset:
            return ids


def copy_point_id(collection: str, fqn: str, label: str) -> str:
    """The id the product gives a point of this fqn: the knowledge rule or the analysis rule, as stored."""
    if collection == KNOWLEDGE_COLLECTION:
        return knowledge_point_id(fqn)
    return str(uuid.UUID(analysis_point_id(fqn, label)))


def rewrite(text: str, pairs: Mapping[str, str]) -> str:
    """``text`` with each pair replaced in every spelling the product derives from an id
    (`ai_council_shared.identifier_spellings`) — the same rule graph-service rewrites the graph by."""
    for old, new in spelled_pairs(pairs.items()):
        text = text.replace(old, new)
    return text


def copied_text(text: str, fqn: str, pairs: Mapping[str, str]) -> str:
    """The stored text of a point's copy: what the product would store for the copy.

    The stored text is the embedding text cut at `EMBEDDING_MAX_CHARS`, the point's ``Label: fqn`` last
    (`analysis_worker.storage.node_to_text`). When the cut fell inside the fqn, the text ends with a piece
    of it — of the project id, mostly — that no whole-id replacement reaches. The copy's text ends with the
    copy's fqn cut at the same place. Measured on the first live copy (2026-10-28): 11 653 of 115 425
    points were cut inside their fqn, 6 881 of them inside the project id.
    """
    if len(text) == EMBEDDING_MAX_CHARS:
        for cut in range(min(len(fqn) - 1, len(text) - 2), 0, -1):
            if text.endswith(fqn[:cut]) and text[:-cut].endswith(": "):
                return (rewrite(text[:-cut], pairs) + rewrite(fqn, pairs))[:EMBEDDING_MAX_CHARS]
    return rewrite(text, pairs)


def copied_point(collection: str, fetched: Any, pairs: Mapping[str, str]) -> VectorPoint:  # noqa: ANN401
    """The copy of one fetched point: its id by the product's own rule, which must give the source's id back
    for the source's fqn — a point stored under another rule cannot be carried to the id the copy expects."""
    payload = dict(fetched.metadata)
    fqn, label = fetched.fqn.value or payload.get("fqn", ""), payload.get("label", "")
    if copy_point_id(collection, fqn, label) != fetched.id:
        msg = f"{collection} point {fetched.id} ({fqn}) is not stored under the id the product gives it"
        raise CopyRefusedError(msg)
    new = {key: rewrite(value, pairs) for key, value in payload.items()}
    text = copied_text(payload.get("text", ""), fqn, pairs)
    return VectorPoint(id=copy_point_id(collection, rewrite(fqn, pairs), label), fqn=Fqn(value=rewrite(fqn, pairs)),
                       text=text, embedding=Embedding(values=list(fetched.vector)),
                       metadata={k: v for k, v in new.items() if k not in _SERVER_DERIVED})


def _chunks(items: list[str], size: int) -> Iterable[list[str]]:
    return (items[i:i + size] for i in range(0, len(items), size))


async def copy_vectors(vector: Any, source: str, pairs: Mapping[str, str]) -> dict[str, int]:  # noqa: ANN401
    """Every point of the source in every searchable collection, written with its vector as it is."""
    copied: dict[str, int] = {}
    for collection in SEARCHABLE_COLLECTIONS:
        ids = await point_ids(vector, collection, source)
        for chunk in _chunks(ids, POINT_CHUNK):
            fetched = await retried_call(vector.bulk_fetch_vectors,
                                  BulkFetchVectorsRequest(collection_name=collection, point_ids=chunk))
            points = [copied_point(collection, f, pairs) for f in fetched.vectors]
            await retried_call(vector.upsert, UpsertRequest(collection_name=collection, points=points,
                                                     embedding_model=fetched.model))
        copied[collection] = len(ids)
    return copied


@dataclass
class VectorCheck:
    """One collection judged point by point: what the source holds, what the copy holds for it."""

    source_points: int = 0
    copy_points: int = 0
    missing: list[str] = field(default_factory=list)
    payload_differs: list[str] = field(default_factory=list)
    vector_differs: list[str] = field(default_factory=list)
    traced: list[str] = field(default_factory=list)
    max_delta: float = 0.0

    @property
    def exact(self) -> bool:
        differs = self.missing or self.payload_differs or self.vector_differs or self.traced
        return self.source_points == self.copy_points and not differs


async def _fetch(vector: Any, collection: str, ids: list[str]) -> dict[str, Any]:  # noqa: ANN401
    reply = await retried_call(vector.bulk_fetch_vectors,
                               BulkFetchVectorsRequest(collection_name=collection, point_ids=ids))
    return {v.id: v for v in reply.vectors}


def expected_payload(metadata: Mapping[str, str], pairs: Mapping[str, str]) -> dict[str, str]:
    """What the copy's point must carry: the source payload with the ids replaced, and the token fields as
    vector-service derives them from THAT payload on write (`stamp_search_tokens`).

    The tokens cannot be compared by replacing ids: a point named by its project id (the project's root)
    carries that id cut into tokens — ``ba39 dd43 4106 …`` — which no whole-string replacement reaches.
    Measured on the first live copy, 2026-10-28: 1 point of 115 425.
    """
    kept = {k: rewrite(v, pairs) for k, v in metadata.items() if k not in (SEARCH_TOKENS_FIELD, SEARCH_PREFIXES_FIELD)}
    if "text" in metadata:
        kept["text"] = copied_text(metadata["text"], metadata.get("fqn", ""), pairs)
    return dict(stamp_search_tokens(kept))


def _judge(check: VectorCheck, original: Any, copy: Any, pairs: Mapping[str, str],  # noqa: ANN401
           traces: tuple[str, ...]) -> None:
    if copy is None:
        check.missing.append(original.id)
        return
    if expected_payload(original.metadata, pairs) != dict(copy.metadata):
        check.payload_differs.append(original.id)
    if any(t in value for value in copy.metadata.values() for t in traces):
        check.traced.append(copy.id)
    deltas = [abs(a - b) for a, b in zip(original.vector, copy.vector, strict=False)]
    if len(original.vector) != len(copy.vector) or any(deltas):
        check.vector_differs.append(original.id)
    check.max_delta = max([check.max_delta, *deltas])


async def compare_vectors(vector: Any, source: str, target: str, pairs: Mapping[str, str],  # noqa: ANN401
                          traces: tuple[str, ...] = ()) -> dict[str, VectorCheck]:
    checks: dict[str, VectorCheck] = {}
    for collection in SEARCHABLE_COLLECTIONS:
        check = checks[collection] = VectorCheck()
        ids = await point_ids(vector, collection, source)
        check.source_points, check.copy_points = len(ids), len(await point_ids(vector, collection, target))
        for chunk in _chunks(ids, POINT_CHUNK):
            originals = await _fetch(vector, collection, chunk)
            mapped = {i: copy_point_id(collection, rewrite(o.fqn.value, pairs), o.metadata.get("label", ""))
                      for i, o in originals.items()}
            copies = await _fetch(vector, collection, list(mapped.values()))
            for point_id, original in originals.items():
                _judge(check, original, copies.get(mapped[point_id]), pairs, traces)
    return checks


def vector_fingerprint(points: Iterable[Any], names: Mapping[str, str]) -> int:  # noqa: ANN401
    """The sum of each point's hash — payload with ``names`` replaced, vector to the last bit — for an article
    to say which state a measurement ran on."""
    total = 0
    for p in points:
        body = json.dumps([{k: rewrite(v, names) for k, v in sorted(p.metadata.items())}, [repr(x) for x in p.vector]])
        total = (total + int.from_bytes(hashlib.sha256(body.encode()).digest(), "big")) % (1 << 256)
    return total


async def vector_digest(vector: Any, project_id: str, names: Mapping[str, str]) -> dict[str, dict[str, Any]]:  # noqa: ANN401
    out: dict[str, dict[str, Any]] = {}
    for collection in SEARCHABLE_COLLECTIONS:
        ids, total = await point_ids(vector, collection, project_id), 0
        for chunk in _chunks(ids, POINT_CHUNK):
            total = (total + vector_fingerprint((await _fetch(vector, collection, chunk)).values(), names)) % (1 << 256)
        out[collection] = {"points": len(ids), "digest": f"{total:064x}"}
    return out


@dataclass
class CopyReport:
    source_id: str
    target_id: str
    moved: dict[str, int]
    points: dict[str, int]
    source_graph: GraphDigest
    copy_graph: GraphDigest
    vectors: dict[str, VectorCheck]

    @property
    def exact(self) -> bool:
        same = (self.source_graph.total, self.source_graph.labels, self.source_graph.types) == (
            self.copy_graph.total, self.copy_graph.labels, self.copy_graph.types)
        return same and not self.copy_graph.traced and all(check.exact for check in self.vectors.values())


async def make_copy(stubs: Stubs, source_id: str, target: CopyTarget, clones: CloneRoot,
                    batch: int = 0) -> CopyReport:
    """Make the copy, then judge it; the report says whether it came out exact and, if not, where."""
    source = await read_project(stubs.state, source_id)
    refuse_unfrozen(source)
    if not source.local_clone_path:
        msg = f"{source.name} has no clone root to copy; analyse it once before it is frozen"
        raise CopyRefusedError(msg)
    seeded = await seeded_runs(stubs.state, source)
    made = await _create_with_tree(stubs.state, source, target)
    try:
        return await _fill(stubs, Made(source, made, repository_pairs(source, made)), seeded, clones, batch)
    except Exception as exc:
        msg = (f"the copy {made.id} ({target.name}) was left partial: {exc!r} — it carries the bench mark; "
               f"remove it with `python -m ai_council_eval.dev_bench drop --project {made.id} ...` and copy again")
        raise CopyRefusedError(msg) from exc


async def _create_with_tree(state: Any, source: Project, target: CopyTarget) -> Project:  # noqa: ANN401
    """The copy's row — and first, when asked for, its own tree, which goes again if the row is not made."""
    name, tree = target.name, target.tree
    if tree is None:
        return await create_target(state, source, name)
    if len(source.repositories) != 1:
        msg = (f"{source.name} has {len(source.repositories)} repositories; a copy's own tree is made for a "
               "source of one")
        raise CopyRefusedError(msg)
    made = await own_tree.make_tree(tree.projects, source.repositories[0].local_path, tree.name)
    try:
        return await create_target(state, source, name, made)
    except BaseException:
        own_tree.remove_tree(made)
        raise


def tree_links(source: Project, target: Project) -> dict[str, str]:
    """Source repository path → the copy's, for each repository the copy holds at a tree of its own."""
    paths = {r.name: r.local_path for r in target.repositories}
    return {r.local_path: paths[r.name] for r in source.repositories
            if paths.get(r.name, r.local_path) != r.local_path}


async def _fill(stubs: Stubs, made: Made, seeded: Mapping[str, KnowledgeSeedRun], clones: CloneRoot,
                batch: int) -> CopyReport:
    """Everything after the copy's row exists: the seed run, the clone root, the graph, the vectors."""
    source, target = made.source, made.target
    await copy_seed_runs(stubs.state, seeded, target, made.repos)
    if not target.local_clone_path:
        root = source.local_clone_path.replace(source.id, target.id)
        await clones.make(source.local_clone_path, root, {**dict(spelled_pairs([(source.id, target.id)])),
                                                          f"# Project: {source.name}": f"# Project: {target.name}"},
                          tree_links(source, target))
        await stubs.state.set_project_local_clone_path(SetProjectLocalClonePathRequest(project_id=target.id,
                                                                                       local_clone_path=root))
    made.moved = await copy_graph(stubs.graph, source.id, target.id, made.repos, batch)
    made.points = await copy_vectors(stubs.vector, source.id, made.pairs)
    return await judge_copy(stubs, made, batch)


async def resume_copy(stubs: Stubs, target_id: str, clones: CloneRoot, batch: int = 0) -> CopyReport:
    """Finish a copy a failed run left partial, then judge it.

    Every data step is idempotent, so the graph and the vectors are copied again from their start; the
    seed run and the clone root are made only where the copy has none. Only a project this tool marked
    can be resumed, and only from a source that is still frozen.
    """
    target = await read_project(stubs.state, target_id)
    mark = copy_mark(target)
    if not mark.get("source_project_id"):
        msg = f"{target.name} ({target_id}) is not a bench copy (no {COPY_MARK} in its settings); not resumed"
        raise CopyRefusedError(msg)
    source = await read_project(stubs.state, mark["source_project_id"])
    refuse_unfrozen(source)
    made = Made(source, target, repository_pairs(source, target))
    runs = (await stubs.state.list_knowledge_seed_runs(ListKnowledgeSeedRunsRequest(project_id=target_id))).runs
    have = {r.repository_id for r in runs if r.status == "succeeded"}
    seeded = {k: v for k, v in (await seeded_runs(stubs.state, source)).items() if made.repos.get(k) not in have}
    return await _fill(stubs, made, seeded, clones, batch)


async def check_copy(stubs: Stubs, target_id: str, batch: int = 0) -> CopyReport:
    """Judge a copy as it stands now against its source — after it was made, and again later to see that
    neither side moved. Reads only."""
    target = await read_project(stubs.state, target_id)
    mark = copy_mark(target)
    if not mark.get("source_project_id"):
        msg = f"{target.name} ({target_id}) is not a bench copy (no {COPY_MARK} in its settings)"
        raise CopyRefusedError(msg)
    source = await read_project(stubs.state, mark["source_project_id"])
    return await judge_copy(stubs, Made(source, target, repository_pairs(source, target)), batch)


@dataclass
class Made:
    """What a copy run made: the two projects, the repository ids it mapped, and what it moved."""

    source: Project
    target: Project
    repos: Mapping[str, str]
    moved: dict[str, int] = field(default_factory=dict)
    points: dict[str, int] = field(default_factory=dict)

    @property
    def pairs(self) -> dict[str, str]:
        return {self.source.id: self.target.id, **self.repos}

    @property
    def traces(self) -> tuple[str, ...]:
        """What of the source's ids the copy must not hold anywhere: the start of each."""
        return (self.source.id[:TRACE_CHARS], *(r.id[:TRACE_CHARS] for r in self.source.repositories))


async def judge_copy(stubs: Stubs, made: Made, batch: int) -> CopyReport:
    """Read both projects the same way and compare: the graph by digest, the vectors point by point."""
    names = {r.id: r.name for r in made.source.repositories}
    source_names = placeholders(made.source.id, names.items())
    copy_names = placeholders(made.target.id, ((made.repos[i], n) for i, n in names.items()))
    source_graph = await graph_digest(stubs.graph, made.source.id, source_names, batch)
    copy_graph_ = await graph_digest(stubs.graph, made.target.id, copy_names, batch, made.traces)
    vectors = await compare_vectors(stubs.vector, made.source.id, made.target.id, made.pairs, made.traces)
    return CopyReport(made.source.id, made.target.id, made.moved, made.points, source_graph, copy_graph_, vectors)


@dataclass
class DropReport:
    project_id: str
    graph_nodes: int
    points: dict[str, int]
    #: The copy's own tree: "removed", "absent" (its mark names one that was already gone), or "none".
    tree: str = "none"

    @property
    def empty(self) -> bool:
        return self.graph_nodes == 0 and not any(self.points.values())


async def _gone(state: Any, project_id: str) -> bool:  # noqa: ANN401
    try:
        await read_project(state, project_id)
    except GRPCError as exc:
        if exc.status == Status.NOT_FOUND:
            return True
        raise
    return False


#: A deletion of keycloak-bench's copy took 42 s on 2026-10-28; half an hour is a bound, not an estimate.
DROP_POLLING = Polling(wait_s=1_800.0, poll_s=10.0)


async def drop_copy(stubs: Stubs, project_id: str, *, projects: own_tree.ProjectsDir | None = None,
                    polling: Polling = DROP_POLLING) -> DropReport:
    """Delete a copy through the product's deletion (ADR-180), wait for its row to go, then check it left
    nothing in the graph or the vectors, and remove its own tree. A project this tool did not mark, and a tree
    whose own mark is not the copy's, are refused before anything runs."""
    project = await read_project(stubs.state, project_id)
    refuse_unmarked(project, "dropped")
    tree = own_tree.held_tree(projects, copy_mark(project))
    await stubs.orchestrator.purge_project(PurgeProjectRequest(project_id=project_id, kind="delete",
                                                               requested_by=project.owner_id))
    waited = 0.0
    while not await _gone(stubs.state, project_id):
        if waited >= polling.wait_s:
            msg = (f"the deletion of {project_id} did not finish in {polling.wait_s:.0f} s; its project page names "
                   "the step")
            raise CopyRefusedError(msg)
        await polling.sleep(polling.poll_s)
        waited += polling.poll_s
    left = await graph_digest(stubs.graph, project_id, {}, 0)
    points = {c: len(await point_ids(stubs.vector, c, project_id)) for c in SEARCHABLE_COLLECTIONS}
    return DropReport(project_id, left.nodes, points, _remove_held(tree))


def _remove_held(tree: own_tree.OwnTree | None) -> str:
    if tree is None:
        return "none"
    if not tree.path.exists():
        return "absent"
    own_tree.remove_tree(tree)
    return "removed"
