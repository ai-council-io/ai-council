"""What a build may add to state-service (ADR-230): a check before a user or a project is created,
and gRPC services of its own.

`StateExtension`'s own methods are the open behaviour: nothing is refused and no service is added.
`main.grpc_services` asks `ai_council_shared.extensions.load_extension` for the build's extension — an
instance of a subclass — once: the servicer calls it right before it writes the user or the project,
and its `grpc_handlers` are served beside the open servicer. A refusal is a raised
`grpclib.GRPCError`, which reaches the caller as it is.

What this does not do: it counts nothing itself. Counts are handed over as coroutine functions,
so the open behaviour asks the database nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from state_service.crypto import SystemConfigCipher
    from state_service.repository import StateRepository

Count = Callable[[], Awaitable[int]]


class StateExtension:
    """The contract a build's extension keeps; built with no arguments."""

    async def admit_user(self, *, users: Count) -> None:
        """Return to let a user be created; raise a `grpclib.GRPCError` to refuse it."""
        del users

    async def admit_project(self, company_id: str, *, projects: Count) -> None:
        """Return to let a project of the company be created; raise a `grpclib.GRPCError` to refuse it.

        `company_id` is empty for a company-less project; `projects` counts the company's projects.
        """
        del company_id, projects

    def grpc_handlers(self, repository: StateRepository, cipher: SystemConfigCipher | None) -> Sequence[object]:
        """gRPC servicers served beside the open one, on the same port and under the same wrappers.

        ``cipher`` is the one ``system_config`` values are stored under — None when the installation
        has no encryption keys — for a service that stores a secret of its own.
        """
        del repository, cipher
        return ()
