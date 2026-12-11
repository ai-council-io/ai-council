"""The gRPC servicers THIS build's graph-service serves — the population of the gates that judge servicers.

graph-service serves the open `GraphServiceImpl` and every servicer its build's extension hands over
(`main.grpc_services`, `GraphExtension.grpc_handlers`, ADR-230). A gate that reads its population off the open
servicer alone stops seeing a service the moment an extension carries it: the code is unchanged, and nothing judges
it any more. So the population is the build's, found the way the service finds it (`extension.build_extension`);
this module names no extension, and where none is installed the population is the open servicer alone.

What it does not see: a servicer an extension builds only when it is handed a working repository — the extension is
asked with a repository that refuses every call, and building a servicer must not reach the store.
"""

from __future__ import annotations

from typing import Any

from graph_service.extension import build_extension
from graph_service.servicer import GraphServiceImpl


class _NoStore:
    """A repository that refuses every call: building a servicer must not reach the store."""

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401 — whatever the servicer would reach for
        raise AssertionError(f"building a servicer reached the repository ({name})")


def extension_servicer_classes() -> tuple[type, ...]:
    """The class of each servicer the build's extension serves beside the open one."""
    return tuple(type(servicer) for servicer in build_extension().grpc_handlers(_NoStore()))  # type: ignore[arg-type]


def servicer_classes() -> tuple[type, ...]:
    """Every servicer class graph-service serves in this build: the open one first."""
    return (GraphServiceImpl, *extension_servicer_classes())
