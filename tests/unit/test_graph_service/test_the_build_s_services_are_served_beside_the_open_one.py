"""graph-service serves a build's own gRPC services beside the open servicer, on one port (ADR-230, `GraphExtension`).

`main.grpc_services` is the list `serve_grpc` receives, so a service the extension hands over gets the same
wrappers as the open one (tracing, posture, the Neo4j error mapper). The open build hands over none, and its
judgement of tags refuses nothing.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from unittest.mock import patch

from graph_service import extension, main
from graph_service.extension import GraphExtension, build_tags_refusal


class _Servicer:
    """Stands in for a servicer: `grpc_services` only places it in the list."""


class _WithAService(GraphExtension):
    def __init__(self) -> None:
        self.service = _Servicer()
        self.given: object = None

    def grpc_handlers(self, repository: Any) -> Sequence[object]:  # noqa: ANN401 — the repository is opaque here
        self.given = repository
        return (self.service,)


def test_a_build_s_service_is_served_after_the_open_one_and_is_handed_the_repository() -> None:
    build, open_servicer, repository = _WithAService(), object(), object()
    with patch.object(main, "build_extension", return_value=build):
        services = main.grpc_services(open_servicer, repository)  # type: ignore[arg-type]

    assert services == [open_servicer, build.service]
    assert build.given is repository


def test_the_open_build_serves_the_open_servicer_alone() -> None:
    open_servicer = object()
    with patch.object(main, "build_extension", return_value=GraphExtension()):
        assert main.grpc_services(open_servicer, object()) == [open_servicer]  # type: ignore[arg-type]


def test_the_open_build_refuses_no_tags() -> None:
    with patch.object(extension, "build_extension", return_value=GraphExtension()):
        assert build_tags_refusal(["defect", "anything"], title="A title", stored=None) is None


def test_the_build_is_loaded_through_the_shared_finder_once() -> None:
    extension.build_extension.cache_clear()
    try:
        with patch.object(extension, "load_extension", return_value=GraphExtension()) as finder:
            first, second = extension.build_extension(), extension.build_extension()
        assert first is second
        finder.assert_called_once_with("graph_service", GraphExtension)
    finally:
        extension.build_extension.cache_clear()
