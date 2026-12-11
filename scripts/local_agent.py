#!/usr/bin/env python3
"""Register the local workspace agent on the Council server and keep its token fresh (RN-5.2).

The installation runs this once the stack answers. It acts as the platform administrator, finds the
one machine placed on the Council server itself (``placement=council_host``) and does exactly
one of three things, printing which:

* ``kept``     — the agent's token belongs to that machine, the api-gateway still accepts it, and
                 it has more than ``--renew-days`` left;
* ``renewed``  — the machine is active but its token is near its end or no longer accepted: a
                 fresh token for the SAME machine (``POST /vms/{id}/token``). The tasks bound to
                 the machine hold its id, so replacing the machine would strand them;
* ``enrolled`` — there is no active Council-server machine: one is enrolled.

The token lands on the ``AI_COUNCIL_AGENT_JWT_TOKEN`` line of the agent's env file; every other
line is kept, and the file stays mode 600.

Run with the host's python3, beside the stack or from the offline bundle, so it uses the standard
library only. It asks nobody for a password: the installation runs on the Council host and takes
a session token of the platform administrator from the stack itself
(``docker compose exec -T api-gateway python -m api_gateway.operator_session``) — the same host
can read the signing key in the stack's .env, so a password protected nothing and broke the
upgrade of an installation whose administrator had changed it. The token comes in the environment
(``AIC_SESSION_TOKEN``), never on the command line: argv is readable by every user on the host.

Every call is repeated while Council answers that it has not started yet — the gateway refuses
the connection, or answers 503 because a service behind it is not listening (a deploy has just
recreated it). Neither ran the call, so asking again is safe, until ``--ready-timeout``. Nothing
else is repeated: a 504 or a reply that never came may have run (an enrolment sent twice could
make two machines), and the next run settles it by reading the list.

Exit codes: 0 done; 2 no session token, or Council refused it; 3 Council could not be reached
or refused a step.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TOKEN_KEY = "AI_COUNCIL_AGENT_JWT_TOKEN"
#: The environment variable the platform administrator's session token comes in (module docstring).
SESSION_KEY = "AIC_SESSION_TOKEN"
AGENT_SCOPES = ["exec", "dev_server"]
DAY = 86_400
#: The gateway's answer for a call that did not run because the service behind it is not up
#: (gRPC UNAVAILABLE, api_gateway/grpc_errors.py). 502 and 504 are not this: see the docstring.
NOT_STARTED = 503


class CouncilError(Exception):
    """A step Council refused or could not answer; ``code`` is the exit code it maps to.

    ``unsent`` — the request never reached the gateway (connection refused), so it did not run.
    """

    def __init__(self, message: str, code: int = 3, *, unsent: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.unsent = unsent


def call(api: str, method: str, path: str, *, token: str = "", body: object = None) -> tuple[int, Any]:
    """One JSON request; ``(status, parsed body)`` for any HTTP answer, CouncilError for none."""
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"{api}{path}", data=data, method=method)
    request.add_header("Content-Type", "application/json")
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 — operator's own API
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw or b"null")
        except ValueError:
            return exc.code, {"detail": raw.decode(errors="replace")[:300]}
    except urllib.error.URLError as exc:
        raise CouncilError(f"could not reach the Council API at {api}: {exc.reason}",
                           unsent=isinstance(exc.reason, ConnectionRefusedError)) from exc
    except OSError as exc:  # the request went out and no reply came: it may have run
        raise CouncilError(f"no reply from the Council API at {api}: {exc}") from exc


@dataclass(frozen=True)
class Council:
    """The api-gateway, asked again while it says the stack has not started (module docstring)."""

    api: str
    ready_by: float  # time.monotonic() after which a not-started answer is final

    def call(self, method: str, path: str, *, token: str = "", body: object = None) -> tuple[int, Any]:
        pause = 1.0
        while True:
            try:
                status, answer = call(self.api, method, path, token=token, body=body)
            except CouncilError as exc:
                if not exc.unsent or time.monotonic() >= self.ready_by:
                    raise
            else:
                if status != NOT_STARTED or time.monotonic() >= self.ready_by:
                    return status, answer
            time.sleep(min(pause, max(self.ready_by - time.monotonic(), 0.0)))
            pause = min(pause * 2, 5.0)


def detail(answer: Any) -> str:  # noqa: ANN401 — whatever JSON the gateway sent
    """The gateway's own words for a refusal."""
    return str(answer.get("detail", answer)) if isinstance(answer, dict) else str(answer)


def claims_of(token: str) -> dict[str, Any]:
    """The JWT's claims, unverified — the gateway verifies; this only reads which machine and when."""
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


def council_host(vms: list[dict[str, Any]], prefer: str) -> dict[str, Any] | None:
    """The active Council-server machine: the token's own when it is one, else the newest."""
    active = [v for v in vms if v.get("placement") == "council_host" and not v.get("revoked_at")]
    for vm in active:
        if vm.get("id") == prefer:
            return vm
    return max(active, key=lambda v: v.get("created_at", 0), default=None)


def still_good(council: Council, token: str, renew_days: int) -> bool:
    """The token has time left AND the gateway accepts it — its answer, not the claims, decides."""
    if int(claims_of(token).get("exp", 0)) - time.time() <= renew_days * DAY:
        return False
    status, answer = council.call("GET", "/api/v1/vms", token=token)
    if status >= 500:
        raise CouncilError(f"checking the agent token failed ({status}): {detail(answer)}")
    return status != 401


def created(step: str, status: int, answer: Any) -> str:  # noqa: ANN401 — the gateway's JSON
    """The token a create answered with, or CouncilError naming the step and the gateway's words."""
    if status != 201:
        raise CouncilError(f"{step} failed ({status}): {detail(answer)}")
    return str(answer["token"])


def obtain(council: Council, session: str, current: str, args: argparse.Namespace) -> tuple[str, str]:
    """``(outcome, token)`` — kept, renewed or enrolled; see the module docstring."""
    status, answer = council.call("GET", "/api/v1/vms", token=session)
    if status in (401, 403):
        raise CouncilError(f"the session token was refused ({status}): {detail(answer)}", code=2)
    if status != 200:
        raise CouncilError(f"listing machines failed ({status}): {detail(answer)}")
    held = str(claims_of(current).get("vm_id", ""))
    vm = council_host(answer.get("vms", []), held)
    if vm is not None and held == vm["id"] and still_good(council, current, args.renew_days):
        return "kept", current
    if vm is not None:
        status, answer = council.call("POST", f"/api/v1/vms/{vm['id']}/token", token=session,
                                      body={"expires_days": args.expires_days})
        return "renewed", created("renewing the agent token", status, answer)
    status, answer = council.call("POST", "/api/v1/vms", token=session, body={
        "name": args.name, "scopes": AGENT_SCOPES, "expires_days": args.expires_days,
        "placement": "council_host",
    })
    return "enrolled", created("enrolling the Council-server machine", status, answer)


def read_token(env_file: Path) -> str:
    """The agent's current token, "" when the file or the line is absent."""
    try:
        lines = env_file.read_text().splitlines()
    except OSError:
        return ""
    return next((ln.split("=", 1)[1] for ln in lines if ln.startswith(f"{TOKEN_KEY}=")), "")


def write_token(env_file: Path, token: str) -> None:
    """Replace the token line, keep every other one; atomic, and private to the owner (600)."""
    try:
        lines = [ln for ln in env_file.read_text().splitlines() if not ln.startswith(f"{TOKEN_KEY}=")]
    except OSError:
        lines = []
    fd, tmp = tempfile.mkstemp(dir=env_file.parent, prefix=f".{env_file.name}.")
    with os.fdopen(fd, "w") as out:
        out.write("\n".join([*lines, f"{TOKEN_KEY}={token}"]) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, env_file)


def register(args: argparse.Namespace) -> int:
    session = os.environ.get(SESSION_KEY, "")
    if not session:
        raise CouncilError(
            f"{SESSION_KEY} must hold a session token of the platform administrator — on the Council "
            "host: docker compose exec -T api-gateway python -m api_gateway.operator_session", code=2)
    council = Council(args.api, time.monotonic() + args.ready_timeout)
    current = read_token(args.env_file)
    outcome, token = obtain(council, session, current, args)
    if token != current:
        write_token(args.env_file, token)
    claims = claims_of(token)
    expires = time.strftime("%Y-%m-%d", time.gmtime(int(claims.get("exp", 0))))
    print(f"{outcome} {claims.get('vm_id', '?')} token valid until {expires}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Register the local workspace agent and keep its token fresh.")
    sub = parser.add_subparsers(dest="command", required=True)
    reg = sub.add_parser("register", help="enrol the Council-server machine or renew its token")
    reg.add_argument("--api", default="http://127.0.0.1:8000", help="the api-gateway base URL")
    reg.add_argument("--env-file", type=Path, required=True, help="the agent's env file (council-agent.env)")
    reg.add_argument("--name", required=True, help="machine name shown on the Developer VMs page")
    reg.add_argument("--expires-days", type=int, default=365, help="lifetime of a new token")
    reg.add_argument("--renew-days", type=int, default=30, help="renew when fewer days than this remain")
    reg.add_argument("--ready-timeout", type=float, default=300,
                     help="seconds to keep asking while Council answers that it has not started yet")
    args = parser.parse_args(argv)
    try:
        return register(args)
    except CouncilError as exc:
        print(f"local agent: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
