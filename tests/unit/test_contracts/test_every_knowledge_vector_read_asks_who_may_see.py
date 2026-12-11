"""Every read of the vector index that can return knowledge asks graph-service who may see it.

Qdrant holds a point for every knowledge entry — another user's draft, a deleted entry, an
unreviewed machine draft — and filters by `project_id` alone. Measured 2026-09-22: `ask_question`
answered with another user's private draft, body included, and five more readers handed their hits
on the same way (ADR-126). The rule lives in graph-service; a reader asks it through
`ai_council_shared.knowledge_visibility` (or the gateway's `keep_visible_knowledge`) before it hands
anything on.

The population is DERIVED, not listed: every `.search(...)` / `.text_search(...)` call carrying a
vector `SearchRequest` / `TextSearchRequest` in `services/*/src`, vector-service excepted (it IS the
index). A site whose collection resolves to a collection other than knowledge cannot return
knowledge and passes. Any other site — knowledge by name, or a collection only known at run time —
must sit in a function that asks, or in a helper every caller of which asks.

What this does NOT do: prove the answer is USED. A function that asks and then returns the unfiltered
rows passes here; that half is pinned per reader by behaviour tests. Nor does it see a reader that
reaches Qdrant another way (a bulk fetch by point id, like the curator's — which fetches only the
entries it already listed through the visibility predicate, so it learns of no other).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

from ai_council_shared import vector_collections

_ROOT = Path(__file__).resolve().parents[3]
_SERVICES = _ROOT / "services"
_INDEX_OWNER = "vector-service"

_SEARCH_METHODS = frozenset({"search", "text_search"})
_VECTOR_REQUESTS = frozenset({
    "SearchRequest", "TextSearchRequest", "VectorSearchRequest", "VectorTextSearchRequest",
})
#: The calls that ask graph-service who may see what a search found.
_ASKS = frozenset({"visible_knowledge_fqns", "keep_visible_knowledge", "_keep_visible_knowledge"})

#: Sites that read the index and hand on NO row, keyed (service, file, outermost function).
#: A decision, so it carries its reason where the next reader meets it.
_HANDS_ON_NO_ROW = {
    ("rag-service", "src/rag_service/grpc_server.py", "_lexical_coverage"): (
        "asks only WHETHER a term occurs in any name or title (limit=1), to say 'this word names "
        "nothing here'; no row, title or FQN leaves it. Known limit: a word found only in a hidden "
        "entry's title reads as present — one bit, and the safe direction of this signal"
    ),
}

#: Sites whose rows go to NOBODY but graph-service, which judges each one with the visibility rule
#: itself. A decision, so it carries its reason where the next reader meets it.
_THE_RECEIVER_JUDGES = {
    ("orchestrator", "src/orchestrator_service/activities/claim_review_sweep.py", "_neighbours"): (
        "the nearest neighbours of a new entry go only to graph-service's RaisePairReviews (KC-2.20), "
        "which keeps a candidate only when review covers it — the delivery predicate with no reader, "
        "so no draft, deleted, archived or provisional entry — and a reader of the entry's line sees "
        "it; asking first for a reader who does not exist here would be a second, weaker copy"
    ),
}


@dataclass(frozen=True)
class _Site:
    service: str
    file: str
    function: str
    line: int
    collection: str  # resolved name, or "" when only known at run time


def _collection_values() -> dict[str, str]:
    return {
        name: value for name, value in vars(vector_collections).items()
        if name.isupper() and isinstance(value, str)
    }


def _request_collection(call: ast.Call, constants: dict[str, str]) -> str:
    for kw in call.keywords:
        if kw.arg != "collection_name":
            continue
        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
        name = kw.value.id if isinstance(kw.value, ast.Name) else (
            kw.value.attr if isinstance(kw.value, ast.Attribute) else ""
        )
        return constants.get(name, "")
    return ""


def _called_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name):
                names.add(sub.func.id)
            elif isinstance(sub.func, ast.Attribute):
                names.add(sub.func.attr)
    return names


def _outermost_functions(tree: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    found: list[ast.FunctionDef | ast.AsyncFunctionDef] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append(node)
        elif isinstance(node, ast.ClassDef):
            found.extend(
                item for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            )
    return found


def _sites() -> tuple[list[_Site], dict[tuple[str, str], list[ast.FunctionDef | ast.AsyncFunctionDef]]]:
    constants = _collection_values()
    sites: list[_Site] = []
    functions: dict[tuple[str, str], list[ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for path in sorted(_SERVICES.glob("*/src/**/*.py")):
        service = path.relative_to(_SERVICES).parts[0]
        if service == _INDEX_OWNER:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        outer = _outermost_functions(tree)
        where = path.relative_to(_SERVICES / service).as_posix()
        functions[(service, where)] = outer
        for fn in outer:
            for call in ast.walk(fn):
                if not (
                    isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr in _SEARCH_METHODS
                ):
                    continue
                requests = [
                    arg for arg in (*call.args, *(kw.value for kw in call.keywords))
                    if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name)
                    and arg.func.id in _VECTOR_REQUESTS
                ]
                if requests:
                    sites.append(_Site(
                        service, where, fn.name, call.lineno,
                        _request_collection(requests[0], constants),
                    ))
    return sites, functions


def _asks(
    site: _Site,
    functions: dict[tuple[str, str], list[ast.FunctionDef | ast.AsyncFunctionDef]],
) -> bool:
    module = functions[(site.service, site.file)]
    home = next(fn for fn in module if fn.name == site.function)
    if _called_names(home) & _ASKS:
        return True
    callers = [fn for fn in module if fn is not home and site.function in _called_names(fn)]
    return bool(callers) and all(_called_names(fn) & _ASKS for fn in callers)


def test_the_population_is_found_rather_than_empty() -> None:
    # A walk that finds nothing passes everything below. Measured 2026-09-22: nine sites.
    sites, _ = _sites()
    assert len(sites) >= 8, sites
    by_file = {(s.service, s.file) for s in sites}
    assert ("rag-service", "src/rag_service/grpc_server.py") in by_file
    assert ("api-gateway", "src/api_gateway/routes/search.py") in by_file


def test_every_site_that_can_return_knowledge_asks_who_may_see_it() -> None:
    sites, functions = _sites()
    knowledge = vector_collections.KNOWLEDGE_COLLECTION
    unasked = [
        site for site in sites
        if site.collection in ("", knowledge)
        and (site.service, site.file, site.function) not in _HANDS_ON_NO_ROW
        and (site.service, site.file, site.function) not in _THE_RECEIVER_JUDGES
        and not _asks(site, functions)
    ]
    assert not unasked, (
        "a read of the vector index that can return knowledge entries hands them on without "
        "asking graph-service who may see them (ADR-126) — call "
        "ai_council_shared.knowledge_visibility.visible_knowledge_fqns (or the gateway's "
        "keep_visible_knowledge) before the rows leave the function: "
        + "; ".join(f"{s.service}/{s.file}:{s.line} in {s.function}" for s in unasked)
    )


def test_the_exemptions_name_sites_that_exist() -> None:
    sites, _ = _sites()
    present = {(s.service, s.file, s.function) for s in sites}
    stale = (set(_HANDS_ON_NO_ROW) | set(_THE_RECEIVER_JUDGES)) - present
    assert not stale, f"exempted but no longer a vector read: {sorted(stale)}"


def test_the_control_a_code_only_site_is_not_asked_to() -> None:
    # The resolver must tell collections apart, or the rule above would be satisfied by asking
    # everywhere and prove nothing about the sites that matter.
    sites, _ = _sites()
    code_only = [s for s in sites if s.collection == vector_collections.CODE_ELEMENTS]
    assert code_only, "no site resolved to code_elements — the collection resolver reads nothing"
