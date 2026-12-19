"""Project resolved gRPC routes onto service roots in a services/ workspace."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from ai_council_shared.testness import is_test_path

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext, AnalysisResult


def package_dependencies(l2: AnalysisResult) -> dict[str, set[str]]:
    adjacency: dict[str, set[str]] = {}
    for edge in l2.edges:
        if edge.edge_type == "DEPENDS_ON":
            adjacency.setdefault(edge.source_fqn, set()).add(edge.target_fqn)
            adjacency.setdefault(edge.target_fqn, set())
    return adjacency


def _service_root(path: str) -> str:
    parts = PurePosixPath(path).parts
    for index, part in enumerate(parts[:-2]):
        if part == "services":
            return "/".join(parts[:index + 2])
    return ""


def grpc_service_dependencies(context: AnalysisContext) -> dict[str, set[str]]:
    """Use the service directories containing each side of a resolved route."""
    l3 = context.previous_results.get("L3_metrics")
    if not l3:
        return {}
    services = {}
    for node in l3.nodes:
        if node.label != "Endpoint" or node.properties.get("protocol") != "grpc":
            continue
        path = str(node.properties.get("file_path", ""))
        root = _service_root(path)
        if root and not is_test_path(path):
            services[node.fqn] = f"{context.project_id}::directory/{root}"

    adjacency: dict[str, set[str]] = {}
    for route in l3.edges:
        if route.edge_type != "ROUTES_TO":
            continue
        caller = services.get(route.source_fqn)
        handler = services.get(route.target_fqn)
        if caller and handler and caller != handler:
            adjacency.setdefault(caller, set()).add(handler)
    return adjacency
