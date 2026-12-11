"""A layer at ten times the largest read back, as graph-service would page it — built in a process of its own.

For `tests/unit/test_analysis_worker/test_a_layer_read_at_ten_times_the_largest_never_holds_the_loop.py`.
The layer is ten times `LARGEST_LAYER_READ_BACK` (keycloak's L3) in the stored shape, generated row by row
from the index of a node, never held: a Function's ~33 properties as text, an edge's 6, a twin of one fqn
every `TWIN_EVERY` nodes, and a source with the widest fan-out measured every `HUB_EVERY`.

`page` answers one page as the page's Cypher does on Neo4j (`graph_query_doubles.keyset_page`'s shape) and
returns the reply's bytes. It runs in another process because graph-service does: building and encoding a
page is graph-service's work, and done in the reader's loop it is charged to the reader — a third of every
page, measured 2026-10-24, enough to put the read over its bound without the read doing anything wrong.
"""

from __future__ import annotations

from typing import Any

from ai_council_proto.ai_council.graph.v1 import QueryResponse
from ai_council_shared.graph_query import encode_rows

from tests.scale_profile import HEADROOM, LARGEST_LAYER_READ_BACK

PID = "x10-layer"
NODES = HEADROOM * LARGEST_LAYER_READ_BACK.nodes
EDGES = HEADROOM * LARGEST_LAYER_READ_BACK.edges
WIDEST = LARGEST_LAYER_READ_BACK.widest_source
#: Most sources call three others; one in every HUB_EVERY calls WIDEST — enough of them that the edges
#: reach ten times the profile.
CALLS = 3
HUB_EVERY = NODES * (WIDEST - CALLS) // (EDGES - CALLS * NODES)
TWIN_EVERY = 4_999

#: A Function as the stand stores it (keycloak, 2026-10-24): every value text, as the writer stringifies it.
_NODE_PROPS = {
    "is_private": "false", "calls_resolved": "0", "loc": "3", "params_count": "1",
    "signature": "HttpClientAdapterException(String message)", "start_line": "25", "language": "java",
    "return_type_annotated": "true", "end_line": "27", "updated_at": "2026-10-23T20:06:26.921000+00:00",
    "is_static": "false", "project_id": PID, "is_async": "false", "cyclomatic_complexity": "1",
    "naming_compliant": "false", "naming_style": "PascalCase", "visibility": "public", "has_docstring": "false",
    "has_type_hints": "true", "docstring_format": "none", "ast_fingerprint": "a64e25fa44f632bc941c7aba161188ce",
    "is_abstract": "false", "cognitive_complexity": "0", "call_coverage": "exact", "is_method": "true",
    "call_sites": "0", "is_accessor": "false", "type_hint_coverage": "1.0", "written_by": "analysis",
    "layer_store": "b8853b8959a24a9a8c9fff94cb14ef09",
}
_EDGE_PROPS = {
    "provenance": "EXTRACTED", "updated_at": "2026-10-23T20:05:37.291000+00:00", "resolution": "typed",
    "confidence": "1.0", "layer_store": "b8853b8959a24a9a8c9fff94cb14ef09",
}


def fqn(i: int) -> str:
    # Zero-padded, so the index's order (`ORDER BY n.project_id, n.fqn`) is the order of i.
    return f"{PID}::java_function/org.acme.C{i // 40:06d}.m{i:07d}"


def _index(of: str) -> int:
    return int(of.rsplit(".m", 1)[1])


def calls(i: int) -> int:
    return WIDEST if i % HUB_EVERY == 0 else CALLS


def _node_rows(i: int) -> list[dict[str, Any]]:
    name = fqn(i)
    props = {**_NODE_PROPS, "fqn": name, "name": f"m{i}", "file_path": f"src/org/acme/C{i // 40}.java"}
    rows = [{"fqn": name, "label": "Function", "props": props}]
    if i % TWIN_EVERY == 0:
        rows.append({"fqn": name, "label": "Class", "props": props})
    return rows


def _edge_rows(i: int) -> list[dict[str, Any]]:
    source = fqn(i)
    return [
        {"source_fqn": source, "target_fqn": fqn((i + k + 1) % NODES), "edge_type": "CALLS",
         "props": {**_EDGE_PROPS, "line": str(k)}}
        for k in range(calls(i))
    ]


def page(half: str, after: str, limit: int) -> tuple[bytes, int]:
    """The reply to the *half* ("nodes" or "edges") page past *after*: its bytes, and how many rows it carries.

    The keys of the first *limit* rows, then every row of those keys.
    """
    rows_of = _node_rows if half == "nodes" else _edge_rows
    key = _index(after) + 1 if after else 0
    rows: list[dict[str, Any]] = []
    while len(rows) < limit and key < NODES:
        rows += rows_of(key)
        key += 1
    reply = QueryResponse(rows=encode_rows(rows), columns=list(rows[0]) if rows else [])
    return bytes(reply), len(rows)
