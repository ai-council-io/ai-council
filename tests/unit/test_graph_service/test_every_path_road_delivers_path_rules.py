"""Every graph-service road that answers "which rules reach this PATH" delivers path rules (ADR-111).

ADR-111 added `scope="path"` and put its collection inside `get_conventions_for_path`. That RPC
serves the review runner and task-workspace's diff enrichment. The roads an AUTHORING agent reads
— the Read/Edit hook (`context.sh` → `/context-for-path`) and `check_conventions_before_editing`
(rag-service `_check_path`) — both go through `GetContextForPath`, which collected entity-bound
rules only and returned before any rule for a file the graph had never seen. Measured live
2026-09-23 on the first path rule this project ever held: on the same path, GetConventionsForPath
delivered it and GetContextForPath did not, for an existing file and a new one alike, while the
create answer promised "delivered for any file whose path matches … including files that do not
exist yet".

The population is DERIVED: every servicer RPC whose request is `ConventionsForPathRequest` or its
batch form `ConventionsForPathsRequest` (ADR-169), read off the servicer's own route table. A road
taking a path is held here without its author knowing this file exists — the batch road was, the
day it was added. A batch road is asked about the one path and its answer decoded the way its
reader decodes it (`pack_rules_by_path`'s shape: rules once, references per path). Each road
is driven with a repository double that resolves no entity
unless a test gives it one — "the rule arrived" then means "it arrived by the path alone", which
is what reaches a file about to be created.

Each road also reads a glob from the repository root (ADR-148): a task stand sends the path from
the PROJECT root (`<repo>/services/…`), and the road must hand the rule to it too, with the roots
it asks state-service for. The control keeps that honest — with no roots known, the same spelling
is not reached, so a road that ignored the roots would fail here rather than pass by accident.

What it does not see: a road that takes a path under another request type. That hole was not
hypothetical — `MapPathsToFqn`, the road the workspace diff enrichment reads through, travels under
a request type of its own and spent months looking a file up by exact path equality while this file
stayed green. Its sibling gate,
`test_every_path_road_resolves_through_file_scope.py`, derives its population from the path FIELDS
of every request message instead, and holds the weaker property that fits every such road (the
caller's spelling reaches `file_scope` and nothing else binds it). Both are needed: that one says
every road resolves through the resolver, this one that a RULE then arrives. Also outside: a road
that takes no path at all (brief_me_on asks by entity FQN, through `ProjectEntityRequest`).
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathRequest,
    ConventionsForPathsRequest,
)
from graph_service.audit import NullAuditEmitter
from graph_service.domain import file_scope, repo_roots
from graph_service.domain.conventions import (
    _PARENT_CHAIN_CYPHER,
    PATH_CONVENTIONS_CYPHER,
)
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"
RULE = "tool-contract-reaches-the-client"
GLOBS = ["services/mcp-server/src/mcp_server/tools/**"]
#: A file no analysis has seen: a road that needs an entity cannot reach it.
NEW_FILE = "services/mcp-server/src/mcp_server/tools/a_tool_not_written_yet.py"
#: The known-answer rows of the derivation below. If the route table stops yielding them, the
#: parametrised tests would pass over an empty population — the failure that looks like health.
KNOWN_ROADS = {"get_conventions_for_path", "get_context_for_path", "get_conventions_for_paths"}


def _path_rule(name: str = RULE, globs: list[str] | None = None) -> dict[str, Any]:
    """A row as `PATH_CONVENTIONS_CYPHER` projects it — `path_globs` is the stored JSON string."""
    return {
        "fqn": f"{PID}::convention/{name}",
        "name": name,
        "description": f"body of {name}",
        "severity": "must",
        "category": "code",
        "author_ids": "[]",
        "path_globs": json.dumps(GLOBS if globs is None else globs),
        "content_hash": "h" * 64,
    }


class _Repo:
    """Answers the path query, and — only when a test hands them over — one File node and the
    entity rules bound to it. Every other query comes back empty.

    The file is found only through `file_scope`'s two resolution queries, answered as Neo4j would
    answer them: by a stored spelling of the path, or — the fallback — by the FQN's suffix. A road
    that resolved a path any other way would find no file here, and the entity rule would not
    arrive (ADR-186: three resolvers became one, and this is what keeps them one).
    """

    def __init__(
        self,
        path_rules: list[dict[str, Any]],
        *,
        file_node: dict[str, Any] | None = None,
        entity_rules: list[dict[str, Any]] | None = None,
    ) -> None:
        self.path_rules = path_rules
        self.file_node = file_node
        self.entity_rules = entity_rules or []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == PATH_CONVENTIONS_CYPHER:
            return self.path_rules
        if cypher in (file_scope.PATH_FILES_CYPHER, file_scope.PATH_SUFFIX_FILES_CYPHER) and self.file_node:
            return [
                {"path": want["path"], "layer": PID, "fqn": self.file_node["fqn"],
                 "stored": self.file_node["path"], "modules": []}
                for want in params["wanted"]
                if (
                    self.file_node["path"] in want["spellings"]
                    if cypher == file_scope.PATH_FILES_CYPHER
                    else self.file_node["fqn"].endswith(want["suffix"])
                )
            ]
        if cypher == _PARENT_CHAIN_CYPHER and self.file_node:
            return [
                {**rule, "at": self.file_node["fqn"], "rank": 1}
                for rule in self.entity_rules if self.file_node["fqn"] in params["fqns"]
            ]
        return []


def _snake(camel: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", camel).lower()


_PATH_REQUESTS = (ConventionsForPathRequest, ConventionsForPathsRequest)


def _path_roads() -> dict[str, type]:
    """Servicer methods whose request message names a path, with that message type."""
    servicer = GraphServiceImpl(repository=_Repo([]), audit=NullAuditEmitter())  # type: ignore[arg-type]
    return {
        _snake(route.rsplit("/", 1)[-1]): handler.request_type
        for route, handler in servicer.__mapping__().items()
        if handler.request_type in _PATH_REQUESTS
    }


_REQUEST_OF = _path_roads()
ROADS = sorted(_REQUEST_OF)


async def _delivered(road: str, repo: _Repo, path: str) -> list[dict[str, Any]]:
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]
    if _REQUEST_OF[road] is ConventionsForPathsRequest:
        response = await getattr(servicer, road)(
            ConventionsForPathsRequest(project_id=PID, file_paths=[path]),
        )
        batch = json.loads(response.json_payload)
        return [{**batch["rules"][index], "scope": scope} for index, scope in batch["paths"][path]]
    response = await getattr(servicer, road)(ConventionsForPathRequest(project_id=PID, file_path=path))
    payload = json.loads(response.json_payload)
    return payload if isinstance(payload, list) else list(payload.get("conventions", []))


def test_the_population_holds_the_roads_known_to_take_a_path() -> None:
    assert set(ROADS) >= KNOWN_ROADS, ROADS


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_a_path_rule_reaches_a_file_the_graph_has_never_seen(road: str) -> None:
    rules = await _delivered(road, _Repo([_path_rule()]), NEW_FILE)

    assert RULE in [r.get("name") for r in rules], (road, rules)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_a_path_rule_stays_away_from_a_path_it_does_not_name(road: str) -> None:
    """The control: without it the test above passes on a road that hands every path rule to
    every file — which looks exactly like the feature working."""
    rules = await _delivered(road, _Repo([_path_rule()]), "services/mcp-server/src/mcp_server/server.py")

    assert RULE not in [r.get("name") for r in rules], (road, rules)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_every_path_road_finds_the_file_through_the_one_resolver(road: str) -> None:
    """A file the graph knows, whose rule is bound to what speaks for it: every road delivers it.

    The double answers only `file_scope`'s resolution queries (see `_Repo`), so a road that grew
    its own resolver again — the state before ADR-186, when the hook's road guessed a
    ``python_module`` and the review road built candidate FQNs — finds no file and loses the rule.
    """
    path = "services/auth/src/main/java/org/acme/Gzip.java"
    repo = _Repo(
        [],
        file_node={"fqn": f"{PID}::file/ai-council/{path}", "path": f"ai-council/{path}"},
        entity_rules=[{
            "fqn": f"{PID}::convention/bound-to-the-class", "name": "bound-to-the-class",
            "description": "entity rule", "severity": "must", "category": "architecture",
            "content_hash": "c" * 64,
        }],
    )

    rules = await _delivered(road, repo, path)

    assert "bound-to-the-class" in [r.get("name") for r in rules], (road, rules)


@pytest.mark.asyncio
async def test_the_context_road_keeps_entity_rules_beside_the_path_rule() -> None:
    """A file the graph knows: its entity-bound rule still arrives, the path rule joins it once,
    and both in the shape the hook and check_conventions read."""
    path = "services/mcp-server/src/mcp_server/tools/run.sh"
    repo = _Repo(
        [_path_rule()],
        file_node={"fqn": f"{PID}::file/ai-council/{path}", "path": f"ai-council/{path}"},
        entity_rules=[{
            "fqn": f"{PID}::convention/bound-by-condition", "name": "bound-by-condition",
            "description": "entity rule", "severity": "should", "category": "architecture",
            "content_hash": "e" * 64,
        }],
    )

    rules = await _delivered("get_context_for_path", repo, path)

    assert [r["name"] for r in rules] == ["bound-by-condition", RULE]
    assert all(set(r) == {"fqn", "name", "description", "severity", "category"} for r in rules), rules


@pytest.mark.asyncio
async def test_a_rule_reached_by_both_roads_arrives_once() -> None:
    """A rule moved from `entity` to `path` can keep the APPLIES_TO edges its old conditions
    made, and then both queries return it. The reader gets one copy, as from
    `get_conventions_for_path`, which dedups on the same key."""
    path = "services/mcp-server/src/mcp_server/tools/run.sh"
    repo = _Repo(
        [_path_rule()],
        file_node={"fqn": f"{PID}::file/ai-council/{path}", "path": f"ai-council/{path}"},
        entity_rules=[_path_rule()],
    )

    rules = await _delivered("get_context_for_path", repo, path)

    assert [r["name"] for r in rules] == [RULE]


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_two_distinct_path_rules_sharing_a_name_both_arrive(road: str) -> None:
    """ADR-141 makes this a designed outcome, not a legacy accident: a rule created while another
    user's draft holds the name gets `<fqn>-N`, and the draft's author reads both."""
    twin = {**_path_rule(), "fqn": f"{PID}::convention/{RULE}-2"}

    rules = await _delivered(road, _Repo([_path_rule(), twin]), NEW_FILE)

    assert sorted(r["fqn"] for r in rules) == sorted([_path_rule()["fqn"], twin["fqn"]]), (road, rules)


@pytest.mark.asyncio
async def test_two_distinct_rules_sharing_a_name_both_arrive() -> None:
    """The key is the rule's identity, not its name: a draft beside a published rule, or two
    rules created before ADR-141 refused duplicates, are two rules and both must be read."""
    path = "services/mcp-server/src/mcp_server/tools/run.sh"
    twin = {**_path_rule(), "fqn": f"{PID}::convention/{RULE}-bound"}
    repo = _Repo(
        [_path_rule()],
        file_node={"fqn": f"{PID}::file/ai-council/{path}", "path": f"ai-council/{path}"},
        entity_rules=[twin],
    )

    rules = await _delivered("get_context_for_path", repo, path)

    assert sorted(r["fqn"] for r in rules) == sorted([twin["fqn"], _path_rule()["fqn"]])


#: The spelling a task stand sends: its working directory is the project root, where every
#: repository is a subdirectory named after it.
STAND_SPELLING = f"ai-council/{NEW_FILE}"


def _roots(monkeypatch: pytest.MonkeyPatch, roots: tuple[str, ...]) -> list[str]:
    """Answer the state-service lookup with ``roots`` and record which project it was asked for."""
    asked: list[str] = []

    async def _lookup(_host: str, project_id: str) -> tuple[str, ...]:
        asked.append(project_id)
        return roots

    monkeypatch.setattr(repo_roots, "repo_roots", _lookup)
    return asked


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_a_path_spelled_from_the_project_root_is_reached(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _roots(monkeypatch, ("ai-council",))

    rules = await _delivered(road, _Repo([_path_rule()]), STAND_SPELLING)

    assert RULE in [r.get("name") for r in rules], (road, rules)
    assert asked == [PID], "the road must ask for the roots of the project it serves"


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_without_the_roots_that_spelling_is_not_reached(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: the roots, not some looser match, are what reached the rule above."""
    _roots(monkeypatch, ())

    rules = await _delivered(road, _Repo([_path_rule()]), STAND_SPELLING)

    assert RULE not in [r.get("name") for r in rules], (road, rules)


@pytest.mark.asyncio
async def test_the_path_road_says_how_each_rule_binds() -> None:
    """`brief_me_on` reads this road for a file the graph has never seen and, under
    `entity_conventions_only`, drops rows tagged "project" (ADR-148). The tag is the PRODUCER's —
    a test double of this road that sets it would prove nothing about the road."""
    from graph_service.domain.conventions import PROJECT_CONVENTIONS_CYPHER

    project_rule = {**_path_rule("kb-first"), "path_globs": ""}

    class _WithProjectRule(_Repo):
        async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
            if cypher == PROJECT_CONVENTIONS_CYPHER:
                return [project_rule]
            return await super().query(cypher, **params)

    rules = await _delivered("get_conventions_for_path", _WithProjectRule([_path_rule()]), NEW_FILE)

    assert {r["name"]: r.get("scope") for r in rules} == {RULE: "path", "kb-first": "project"}


#: A developer's checkout. Its directory is the developer's choice and is not named after the
#: repository — this repository is `ai-council` and lives in `…/ai_council` — so the tail after it
#: names the file only once a repository root is put in front of it (ADR-186, amended 2026-09-30).
CHECKOUT = "/home/dev/projects/ai_council"
KNOWN = "services/mcp-server/src/mcp_server/tools/run.sh"
BOUND = {
    "fqn": f"{PID}::convention/bound-to-the-file", "name": "bound-to-the-file",
    "description": "entity rule", "severity": "must", "category": "architecture",
    "content_hash": "b" * 64,
}


def _checked_out_repo() -> _Repo:
    """The project as analysed: one known file under the tools directory, a rule bound to it."""
    return _Repo(
        [_path_rule()],
        file_node={"fqn": f"{PID}::file/ai-council/{KNOWN}", "path": f"ai-council/{KNOWN}"},
        entity_rules=[BOUND],
    )


#: A rule whose glob matches any Markdown file, wherever it lies: `**` is any number of directories.
EVERY_MD = "every-markdown-file"


def _rooted_project() -> _Repo:
    """A project with one rule for any Markdown file and nothing else."""
    return _Repo([_path_rule(EVERY_MD, ["**/*.md"])])


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
@pytest.mark.parametrize("path", [
    pytest.param(f"{CHECKOUT}/{KNOWN}", id="a-checkout-under-another-name"),
    pytest.param(f"/home/dev/projects/ai-council/{KNOWN}", id="a-checkout-named-after-the-repository"),
    pytest.param(f"/home/dev/projects/keycloak/{KNOWN}", id="a-foreign-tree-with-the-same-names"),
    pytest.param(f"{CHECKOUT}/{NEW_FILE}", id="a-new-file-in-a-known-directory"),
])
async def test_an_absolute_path_reaches_nothing_by_what_its_end_looks_like(
    road: str, path: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The end of a path does not say whose file it is: `keycloak/.gitignore` got ai_council's entries
    (`knowledge/note/620c5d5d4a3a41b987b3235681e7b473`). What says it is git on the caller's machine,
    so the hook and `mcp_server.caller_paths` send a path from a repository's root, or nothing."""
    _roots(monkeypatch, ("ai-council",))

    rules = await _delivered(road, _checked_out_repo(), path)

    assert rules == [], (road, path, rules)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
@pytest.mark.parametrize(
    "path", ["/opt/nowhere/notes.md", "/tmp/x/scratchpad/adr205.md", "/home/dev/ai-council/notes.md"],
)
async def test_an_absolute_path_is_not_read_against_a_glob(
    road: str, path: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measured 2026-10-28: as written, `/opt/nowhere/notes.md` matches `**/*.md`."""
    _roots(monkeypatch, ("ai-council",))

    assert await _delivered(road, _rooted_project(), path) == [], (road, path)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
@pytest.mark.parametrize("path", ["notes.md", "ai-council/notes.md"])
async def test_a_new_file_at_the_top_named_from_the_repository_reaches_its_rules(
    road: str, path: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the hook and `mcp_server.caller_paths` send for a file git placed at the repository's top."""
    _roots(monkeypatch, ("ai-council",))

    rules = await _delivered(road, _rooted_project(), path)

    assert [r.get("name") for r in rules] == [EVERY_MD], (road, rules)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
@pytest.mark.parametrize("path", [
    pytest.param(KNOWN, id="known-from-the-root"),
    pytest.param(f"ai-council/{KNOWN}", id="known-under-its-repository"),
])
async def test_the_same_file_named_from_the_root_reaches_its_rules(
    road: str, path: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CONTROL: the rules and the file are fine; only the absolute spelling got nothing above."""
    _roots(monkeypatch, ("ai-council",))

    rules = await _delivered(road, _checked_out_repo(), path)

    assert {"bound-to-the-file", RULE} <= {r.get("name") for r in rules}, (road, rules)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
@pytest.mark.parametrize("path", [NEW_FILE, f"ai-council/{NEW_FILE}"])
async def test_a_new_file_named_from_the_root_reaches_the_rules_of_its_place(
    road: str, path: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CONTROL: a file nobody has analysed has no node, and its path says where it will lie."""
    _roots(monkeypatch, ("ai-council",))

    rules = await _delivered(road, _checked_out_repo(), path)

    assert [r.get("name") for r in rules] == [RULE], (road, rules)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_a_rule_written_for_one_repository_reaches_a_caller_who_left_the_repository_out(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the stored spelling is for: with the roots unknown only it carries the repository segment."""
    _roots(monkeypatch, ())
    repo = _Repo(
        [_path_rule("only-this-repository", ["ai-council/services/**"])],
        file_node={"fqn": f"{PID}::file/ai-council/{KNOWN}", "path": f"ai-council/{KNOWN}"},
    )

    rules = await _delivered(road, repo, KNOWN)

    assert [r.get("name") for r in rules] == ["only-this-repository"], (road, rules)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_a_known_file_keeps_its_path_rules_when_the_roots_cannot_be_read(
    road: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The project stores the file with its repository segment (`ai-council/services/…`), and only
    the roots strip it. With state-service unable to list them, the caller's spelling from the
    repository root is what a glob still reads: a road matching only the stored spelling lost
    every path rule of every analysed file for as long as state-service was away."""
    _roots(monkeypatch, ())

    rules = await _delivered(road, _checked_out_repo(), KNOWN)

    assert {"bound-to-the-file", RULE} <= {r.get("name") for r in rules}, (road, rules)
