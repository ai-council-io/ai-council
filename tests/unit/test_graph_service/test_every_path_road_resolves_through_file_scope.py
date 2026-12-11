"""Every graph-service road that starts from a FILE PATH resolves it through `file_scope` (ADR-186).

The convention "A file path reaches graph entities only through file_scope" says nobody writes
their own Cypher that looks a file up by its path. Its existing gate,
`test_every_path_road_delivers_path_rules.py`, holds a STRONGER property (the rule arrives) for a
NARROWER population: the roads whose request message is `ConventionsForPathRequest` or its batch
form. `MapPathsToFqn` travels under a request type of its own, so it fell outside that population
BY CONSTRUCTION — and the road the task workspace reads its diff enrichment through spent months
looking a file up by exact path equality. On keycloak, where the graph stores
``keycloak/services/…`` and a task's machine sends ``services/…``, every changed file came back
"not in the graph": no rule, no problem, no reach, and a panel that read that as a clean bill
(`knowledge/note/bb491d8b23ec44d8966d571a0f038d57`).

Adding a third request type to that gate's tuple would have been the registry this project forbids
(`Correctness must not depend on a hand-maintained registry`): the next road under the next request
type would fall out the same way. So this gate derives its population from the CONTRACT instead —
every servicer method whose request message declares a path-shaped field, read off the generated
message's own fields through the servicer's route table. A road added tomorrow is held without its
author knowing this file exists.

The property is one sentence and the same for every road, so no road needs a decoder of its own:

* the road asks `file_scope`'s own resolution queries with the spelling the CALLER sent, and
* no other query binds that spelling.

The input is the discriminating one, and that is the whole point (`A check runs on an input where
the broken version can answer wrongly`): the double holds the file under
``<repo>/<path>`` while the caller asks for ``<path>``. A road that compares the caller's spelling
with `:File.path` finds nothing here, and a road that resolves first finds the file and then reads
by the STORED spelling — so the caller's spelling appearing in any non-resolver query is the
signature of the defect, not of a legitimate read.

What it does not see: Cypher assembled outside graph-service, a lookup by a file's NAME rather than
its path, and whether a road, having resolved the file, then uses the answer well — that is each
road's own test.
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any

import pytest
from graph_service.audit import NullAuditEmitter
from graph_service.domain import file_scope, repo_roots
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"
REPO = "keycloak"
#: The caller's spelling: from the repository root, which is what a task's machine and the host
#: hooks send. The graph stores the same file with its repository segment in front.
ASKED = "services/src/main/java/org/keycloak/encoding/GzipResourceEncodingProvider.java"
STORED = f"{REPO}/{ASKED}"
FILE_FQN = f"{PID}::java_file/{STORED}"
MODULE_FQN = f"{PID}::java_module/{STORED}"
CLASS_FQN = f"{PID}::java_class/org.keycloak.encoding.GzipResourceEncodingProvider"

#: The queries `file_scope` resolves a path with — the only ones allowed to bind the caller's own
#: spelling. Read off the module so a renamed or added resolution query travels here with it.
_RESOLVER_QUERIES = {
    file_scope.PATH_FILES_CYPHER,
    file_scope.PATH_SUFFIX_FILES_CYPHER,
}

#: A request field that names a file path. Not a free-text guess: each of these is a field of a
#: request message in `graph.proto` today, and the shape (`path`, `paths`, `file_path`,
#: `file_paths`, `existing_file_paths`) is what the proto uses for them.
_PATH_FIELD = re.compile(r"(^|_)(file_)?paths?$")

#: Roads that resolve a path to what the graph holds for it. Each is DRIVEN below.
RESOLUTION_ROADS = {
    "get_context_for_path",
    "get_conventions_for_path",
    "get_conventions_for_paths",
    "get_smells_for_paths",
    "map_paths_to_fqn",
    "resolve_file_paths",
    "resolve_location",
}

#: Roads that carry paths without resolving them, each with the reason in one sentence. A road
#: here is NOT driven — the claim is that it asks the graph no question about what a path names.
NOT_A_RESOLUTION = {
    "purge_orphaned_nodes": (
        "the filesystem scan's own inventory, already in the spelling the project stores, used to "
        "delete the nodes of files that are gone — it asks what a path names of nobody"
    ),
    "finish_overlay_recompute": (
        "a branch overlay's own bookkeeping: the paths are the ones this recompute wrote, kept so "
        "the prune can tell them from the nodes it must remove"
    ),
}


class _RecordingRepo:
    """Answers `file_scope`'s resolution queries as Neo4j would, and records every query.

    Everything else comes back empty: a road is judged on the questions it ASKS, which is the
    property the convention states, so an empty answer to the rest cannot make it pass.
    """

    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.asked.append((cypher, params))
        if cypher == file_scope.PATH_FILES_CYPHER:
            return [
                {"path": want["path"], "layer": PID, "fqn": FILE_FQN, "stored": STORED,
                 "modules": [MODULE_FQN]}
                for want in params["wanted"] if STORED in want["spellings"]
            ]
        if cypher == file_scope.PATH_SUFFIX_FILES_CYPHER:
            return [
                {"path": want["path"], "layer": PID, "fqn": FILE_FQN, "stored": STORED,
                 "modules": [MODULE_FQN]}
                for want in params["wanted"] if FILE_FQN.endswith(want["suffix"])
            ]
        if cypher in (file_scope.LAYER_CONTENTS_CYPHER, file_scope.CONTENTS_CYPHER):
            contained = sorted({MODULE_FQN, FILE_FQN, CLASS_FQN})
            if cypher == file_scope.CONTENTS_CYPHER:
                return [{"fqns": contained}]
            return [{"start": start, "fqns": contained} for start in params["fqns"]]
        return []

    def binders_of(self, spelling: str) -> list[str]:
        """The queries that bound ``spelling`` anywhere in their parameters."""
        return [cypher for cypher, params in self.asked if _mentions(params, spelling)]


def _mentions(value: Any, needle: str) -> bool:  # noqa: ANN401 - any parameter shape
    if isinstance(value, str):
        return value == needle
    if isinstance(value, dict):
        return any(_mentions(v, needle) for v in value.values())
    if isinstance(value, (list, tuple, set)):
        return any(_mentions(v, needle) for v in value)
    return False


def _path_roads() -> dict[str, dict[str, bool]]:
    """Servicer methods whose request message declares a path field: name -> {field: is_repeated}.

    Derived from the route table and the generated message's own fields, so the population follows
    `graph.proto` rather than a list somebody keeps.
    """
    servicer = GraphServiceImpl(repository=_RecordingRepo(), audit=NullAuditEmitter())  # type: ignore[arg-type]
    roads: dict[str, dict[str, bool]] = {}
    for route, handler in servicer.__mapping__().items():
        fields = {
            field.name: "List" in str(field.type)
            for field in dataclasses.fields(handler.request_type)
            if _PATH_FIELD.search(field.name)
        }
        if fields:
            roads[_snake(route.rsplit("/", 1)[-1])] = fields
    return roads


def _snake(camel: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", camel).lower()


_ROADS = _path_roads()
ROADS = sorted(_ROADS)
_DRIVEN = sorted(RESOLUTION_ROADS)


@pytest.fixture(autouse=True)
def _roots(monkeypatch: pytest.MonkeyPatch) -> None:
    """The project's repository roots, as state-service would name them.

    Answered for every test: a road that reads them is reading the project's own fact, and the
    point here is WHICH query carries the path, not whether state-service is up.
    """

    async def _lookup(_host: str, _project_id: str) -> tuple[str, ...]:
        return (REPO,)

    monkeypatch.setattr(repo_roots, "repo_roots", _lookup)


def test_every_path_road_is_classified() -> None:
    """A new road carrying a path fails here by name until somebody says which kind it is.

    This is the whole reason this file exists: the older gate's population was a tuple of two
    request types, and `MapPathsToFqn` — the longest-standing path road in the system — was never
    in it.
    """
    unclassified = set(ROADS) - RESOLUTION_ROADS - set(NOT_A_RESOLUTION)

    assert not unclassified, (
        f"these graph-service RPCs carry a file path and nobody said whether they resolve it: "
        f"{sorted(unclassified)}. A road that resolves a path belongs in RESOLUTION_ROADS and is "
        f"driven by the tests below; one that only carries paths belongs in NOT_A_RESOLUTION with "
        f"the reason in a sentence."
    )


def test_the_classification_names_no_road_that_is_gone() -> None:
    """The control for the test above: it passes trivially if the derivation returns nothing."""
    assert set(ROADS) >= RESOLUTION_ROADS | set(NOT_A_RESOLUTION), (
        f"classified roads that the route table no longer has: "
        f"{sorted((RESOLUTION_ROADS | set(NOT_A_RESOLUTION)) - set(ROADS))}"
    )


async def _drive(road: str, repo: _RecordingRepo, path: str) -> None:
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]
    handler = servicer.__mapping__()[next(
        route for route in servicer.__mapping__() if _snake(route.rsplit("/", 1)[-1]) == road
    )]
    kwargs: dict[str, Any] = {"project_id": PID}
    for field, repeated in _ROADS[road].items():
        kwargs[field] = [path] if repeated else path
    await getattr(servicer, road)(handler.request_type(**kwargs))


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _DRIVEN)
async def test_a_resolution_road_asks_the_one_resolver(road: str) -> None:
    """The road puts the caller's spelling to `file_scope`, and that is how it finds the file."""
    repo = _RecordingRepo()

    await _drive(road, repo, ASKED)

    assert file_scope.PATH_FILES_CYPHER in [cypher for cypher, _ in repo.asked], (
        f"{road} answered a path without asking file_scope's resolution query. Before ADR-186 "
        f"three roads each had a resolver of its own and each broke on a different language; "
        f"map_paths_to_fqn kept a fourth until 2026-10-16."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("road", _DRIVEN)
async def test_no_other_query_looks_a_file_up_by_the_caller_s_spelling(road: str) -> None:
    """Only the resolver may bind the spelling the caller sent.

    The file is stored WITH its repository segment and asked WITHOUT one, so a query binding the
    caller's spelling is comparing it with something the project does not store — the defect this
    gate exists for. A road that resolved first reads on by the stored spelling, which is a
    different string and does not trip this.
    """
    repo = _RecordingRepo()

    await _drive(road, repo, ASKED)

    trespassers = [cypher for cypher in repo.binders_of(ASKED) if cypher not in _RESOLVER_QUERIES]

    assert not trespassers, (
        f"{road} bound the caller's own spelling of the path into "
        f"{len(trespassers)} query(ies) that are not file_scope's: {trespassers}. "
        f"The project stores this file as {STORED!r}; comparing {ASKED!r} with what the graph "
        f"holds answers nothing, for every project that stores paths with a repository segment."
    )
