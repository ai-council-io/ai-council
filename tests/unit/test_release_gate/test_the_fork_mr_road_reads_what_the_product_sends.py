"""The keys the road of gate leg 17e reads are the keys the product sends (ADR-181, ADR-184).

``scripts/internal/fork-mr-road.sh`` judges the gateway's open-merge-request listing, graph-service's
branch listing, a review handle, a review run, and a line's review state with a person's request. Its
offline tests answer those calls with stubs — ``fork_road_product.py`` beside leg 17i's test on GitHub,
and the GitLab leg's own — so a stub answering with a key the product never sends would let the road
pass offline and fail live, or the other way round. These tests pin, from the PRODUCERS, every key the
road reads, and the rows ``fork_road_product.py`` builds, against the producer they stand in for. They
are about the road, not about a forge: whichever forge's leg leaves the open tree, they stay.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from tests.unit.test_release_gate.fork_road_product import _row

REPO = Path(__file__).resolve().parents[3]
ROAD = REPO / "scripts" / "internal" / "fork-mr-road.sh"
GATEWAY_FORGE_ROUTES = REPO / "services" / "api-gateway" / "src" / "api_gateway" / "routes" / "forge_oauth.py"
BRANCH_PRODUCER = REPO / "services" / "graph-service" / "src" / "graph_service" / "domain" / "branches.py"


def _dict_keys_in(path: Path, function: str) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name == function:
            return {
                key.value
                for sub in ast.walk(node) if isinstance(sub, ast.Dict)
                for key in sub.keys if isinstance(key, ast.Constant) and isinstance(key.value, str)
            }
    raise AssertionError(f"{function} is not in {path}")


def test_the_listing_keys_the_leg_reads_are_the_ones_the_gateway_sends() -> None:
    sent = _dict_keys_in(GATEWAY_FORGE_ROUTES, "list_open_merge_requests")
    assert {"merge_requests", "number", "head_sha", "line", "source_is_fork", "source_branch"} <= sent, sent


def test_the_branch_keys_the_leg_reads_are_the_ones_graph_service_sends() -> None:
    """The gateway hands graph-service's payload over as it is: the envelope is the servicer's,
    each row the domain's, and a row's overlay the one view both branch reads share."""
    from graph_service.servicer import GraphServiceImpl

    # The RPC lives in whichever mixin the servicer is assembled from; read the file it came from.
    answering = Path(inspect.getsourcefile(GraphServiceImpl.get_branches) or "")
    assert "branches" in _dict_keys_in(answering, "get_branches")
    sent = _dict_keys_in(BRANCH_PRODUCER, "list_project_branches")
    assert {"name", "tip_sha", "merge_request", "parent", "parent_inferred", "status",
            "repo_id", "overlay"} <= sent, sent
    overlay = _dict_keys_in(BRANCH_PRODUCER, "_overlay_view")
    assert {"computed_from", "base_computed_from", "reason"} <= overlay, overlay


def test_the_review_keys_the_leg_reads_are_declared_by_the_gateway() -> None:
    from api_gateway.routes.review import CoverageSchema, ReviewRunHandleSchema, ReviewRunResponse

    assert {"run_id", "not_started", "unavailable_reason"} <= set(ReviewRunHandleSchema.model_fields)
    assert {"state", "result", "failure_reason"} <= set(ReviewRunResponse.model_fields)
    assert {"reviewed_sha", "reviewed_from_sha", "selected", "failed", "reasons"} <= set(
        CoverageSchema.model_fields,
    )


def test_the_request_keys_the_leg_reads_are_declared_by_the_gateway() -> None:
    """`_fm_request` reads a person's request off the line's state (ADR-184): every key it asks for
    must be a field the gateway's schema sends, or the judge reads absences as answers."""
    from api_gateway.routes.review import ReviewStateResponse
    from api_gateway.routes.review_activity import ReviewActivitySchema, ReviewRequestSchema

    judge = ROAD.read_text(encoding="utf-8").split("_fm_request() {", 1)[1].split("\n}\n", 1)[0]
    assert "activity" in ReviewStateResponse.model_fields
    for key in ("request_unreadable_reason", "request"):
        assert f'"{key}"' in judge and key in ReviewActivitySchema.model_fields, key
    for key in ("state", "requested_by", "run_id"):
        assert f'"{key}"' in judge and key in ReviewRequestSchema.model_fields, key


def test_the_state_keys_the_leg_reads_are_declared_by_the_gateway() -> None:
    from api_gateway.routes.review import ReviewStateResponse

    assert {"coverage", "unavailable_reason"} <= set(ReviewStateResponse.model_fields)


def test_the_rows_the_github_stub_builds_are_rows_graph_service_sends() -> None:
    """``fork_road_product._row`` stands in for ``list_project_branches``: a key it invents would let
    the road judge a field no live listing carries."""
    sent = _dict_keys_in(BRANCH_PRODUCER, "list_project_branches")
    overlay = _dict_keys_in(BRANCH_PRODUCER, "_overlay_view")
    for row in (_row("main", "a" * 40, base_line=True), _row("pull/2", "b" * 40, parent="main", number=2)):
        assert set(row) <= sent, set(row) - sent
        assert set(row["overlay"]) <= overlay, set(row["overlay"]) - overlay
