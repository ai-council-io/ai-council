"""Serialization helpers for converting pluggy AnalysisResult to Temporal-safe dicts."""

from __future__ import annotations

import json
from typing import Any

from ai_council_plugins.context import AnalysisResult, EdgeData, NodeData


def stringify_properties(properties: dict[str, Any] | None) -> dict[str, str]:
    """Convert property values to strings for proto map<string, string>.

    - str: passthrough
    - int/float: str()
    - bool/list/dict/other: json.dumps()
    - None: LEFT OUT. `None` is not a value: `json.dumps(None)` is the four-character string
      "null", which every reader takes for one. A node's absent keys travel separately
      (`absent_keys` -> `UpsertNodeRequest.absent_properties`), and the store removes them.

    The only implementation: `storage` carried a second copy of this rule until 2026-09-23.
    """
    if not properties:
        return {}
    result: dict[str, str] = {}
    for key, value in properties.items():
        if value is None:
            continue
        if isinstance(value, str):
            result[key] = value
        elif isinstance(value, bool):
            result[key] = json.dumps(value)
        elif isinstance(value, (int, float)):
            result[key] = str(value)
        else:
            result[key] = json.dumps(value, default=str)
    return result


def absent_keys(properties: dict[str, Any] | None) -> list[str]:
    """The keys a producer states are ABSENT (value `None`), sorted so the request is stable."""
    return sorted(key for key, value in (properties or {}).items() if value is None)


def serialize_node(node: NodeData) -> dict[str, Any]:
    """Serialize a NodeData to a plain dict.

    Args:
        node: NodeData dataclass with fqn, label, properties.

    Returns:
        Dict with fqn, label, properties keys.
    """
    return {
        "fqn": node.fqn,
        "label": node.label,
        "properties": dict(node.properties),
    }


def serialize_edge(edge: EdgeData) -> dict[str, Any]:
    """Serialize an EdgeData to a plain dict.

    Args:
        edge: EdgeData dataclass with source_fqn, target_fqn, edge_type, properties.

    Returns:
        Dict with source_fqn, target_fqn, edge_type, properties keys.
    """
    return {
        "source_fqn": edge.source_fqn,
        "target_fqn": edge.target_fqn,
        "edge_type": edge.edge_type,
        "properties": dict(edge.properties),
    }


def serialize_results(results: dict[str, AnalysisResult]) -> dict[str, Any]:
    """Flatten all layer AnalysisResults into a single serializable dict.

    Args:
        results: Dict mapping layer name to AnalysisResult.

    Returns:
        Dict with nodes, edges, layers_completed, errors, metadata keys.
    """
    all_nodes: list[dict[str, Any]] = []
    all_edges: list[dict[str, Any]] = []
    all_errors: list[str] = []
    all_metadata: dict[str, Any] = {}
    layers_completed: list[str] = []

    for layer_name, result in results.items():
        layers_completed.append(layer_name)

        for node in result.nodes:
            all_nodes.append(serialize_node(node))

        for edge in result.edges:
            all_edges.append(serialize_edge(edge))

        if result.errors:
            all_errors.extend(result.errors)

        if result.metadata:
            all_metadata[layer_name] = result.metadata

    return {
        "nodes": all_nodes,
        "edges": all_edges,
        "layers_completed": layers_completed,
        "errors": all_errors,
        "metadata": all_metadata,
    }
