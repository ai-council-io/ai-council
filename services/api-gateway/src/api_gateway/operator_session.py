"""A session token of the platform administrator, for the operator on the Council host (RN-5.2).

What it does NOT do: ask for a password. Its trust is where it runs — inside the api-gateway
container, reached only by ``docker compose exec``, which takes root or the docker group on the
Council host: the same hands that can read the signing key in the stack's ``.env`` and mint any
token they like. A password asked of that operator protected nothing, and it broke the one road
that needed it: once the administrator's password had been changed in the UI, an upgrade
of the installation could no longer register the local workspace agent (owner, 2026-10-31).

What it does: picks the platform administrator — the one ``--email`` names when that is an active
administrator, else the only active one; several and no matching name is refused with their
addresses, never guessed — and prints the access token a sign-in hands that person
(:func:`api_gateway.routes.auth.access_token_for`): same claims, same active company, same
lifetime (``jwt_expiration_minutes``). stdout carries the token and nothing else.

Reading the users waits while state-service is not up — a deploy has just recreated it — until
``--ready-timeout``: ListUsers is a read, so asking again is safe. The calls go through the
gateway's own pool, with its breakers and deadlines.

Usage on the Council host::

    docker compose exec -T api-gateway python -m api_gateway.operator_session [--email ADDRESS]

Exit codes: 0 printed; 2 no platform administrator can be chosen; 3 Council did not answer.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections.abc import Sequence
from typing import Any

from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.state.v1 import ListUsersRequest, ListUsersResponse, UserInfo
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.grpc_clients import GRPCClientPool, UpstreamUnavailableError
from api_gateway.routes.auth import access_token_for

PAGE_SIZE = 200
PLATFORM_ADMIN_ROLE = "admin"


class NoAdministratorError(Exception):
    """No single active platform administrator can be chosen (exit 2)."""


class CouncilNotReadyError(Exception):
    """state-service did not answer within the budget (exit 3)."""


def _not_started(exc: Exception) -> bool:
    """The call did not run because state-service is not up — safe to ask again."""
    if isinstance(exc, UpstreamUnavailableError):
        return True
    return isinstance(exc, GRPCError) and exc.status == GRPCStatus.UNAVAILABLE


async def _list_page(pool: Any, page: int, ready_by: float, pause: float) -> ListUsersResponse:  # noqa: ANN401
    """One page of users, asked again while state-service has not started."""
    while True:
        try:
            return await pool.state.list_users(
                ListUsersRequest(pagination=Pagination(page=page, page_size=PAGE_SIZE)),
            )
        except (UpstreamUnavailableError, GRPCError) as exc:
            if not _not_started(exc):
                raise
            if time.monotonic() >= ready_by:
                raise CouncilNotReadyError(f"state-service did not answer: {exc}") from exc
        await asyncio.sleep(pause)


async def _all_users(pool: Any, ready_by: float, pause: float) -> list[UserInfo]:  # noqa: ANN401 — the pool
    users: list[UserInfo] = []
    page = 1
    while True:
        resp = await _list_page(pool, page, ready_by, pause)
        users.extend(resp.users)
        if not resp.users or len(users) >= resp.pagination.total:
            return users
        page += 1


async def platform_administrator(
    pool: Any, email: str, *, ready_by: float, pause: float = 2.0,  # noqa: ANN401 — the pool
) -> UserInfo:
    """The administrator the token is for — the choice is in the module docstring."""
    admins = [u for u in await _all_users(pool, ready_by, pause)
              if u.is_active and u.role == PLATFORM_ADMIN_ROLE]
    named = [u for u in admins if email and u.email.lower() == email.lower()]
    if named:
        return named[0]
    if len(admins) == 1:
        return admins[0]
    if not admins:
        raise NoAdministratorError("there is no active platform administrator to act as")
    listed = ", ".join(sorted(u.email for u in admins))
    raise NoAdministratorError(f"several platform administrators ({listed}); name one with --email")


async def operator_token(
    pool: Any, email: str, *, ready_by: float, pause: float = 2.0,  # noqa: ANN401 — the pool
) -> str:
    admin = await platform_administrator(pool, email, ready_by=ready_by, pause=pause)
    return await access_token_for(pool, admin)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m api_gateway.operator_session",
        description="Print a session token of the platform administrator (operator on the Council host).",
    )
    parser.add_argument("--email", default="", help="the administrator to act as, when there are several")
    parser.add_argument("--ready-timeout", type=float, default=300,
                        help="seconds to keep asking while state-service has not started")
    return parser


async def run(argv: Sequence[str], pool: Any) -> int:  # noqa: ANN401 — the pool
    args = _parser().parse_args(list(argv))
    try:
        token = await operator_token(pool, args.email, ready_by=time.monotonic() + args.ready_timeout)
    except NoAdministratorError as exc:
        print(f"operator session: {exc}", file=sys.stderr)
        return 2
    except (CouncilNotReadyError, UpstreamUnavailableError, GRPCError) as exc:
        print(f"operator session: Council did not answer: {exc}", file=sys.stderr)
        return 3
    print(token)
    return 0


async def _main(argv: Sequence[str]) -> int:
    pool = GRPCClientPool()
    try:
        return await run(argv, pool)
    finally:
        await pool.close_all()


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_main(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    sys.exit(main())
