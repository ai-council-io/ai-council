"""The installation registers the local workspace agent itself, once, and keeps its token fresh (RN-5.2).

The helper (``scripts/local_agent.py``, which the installation runs once the stack answers) is run
for real, as a subprocess, against a stand-in for the api-gateway that keeps the same ledger rules
the product does: one
machine per enrolment, a renewal is a new token for the SAME machine and retires the old one,
a retired token is refused (401) by the gateway's authentication.

What it must never do — each a test below:
* enrol a second Council-server machine when one is already active (tasks hold ``vm_id``);
* replace the machine to renew its token (that would strand those tasks);
* keep a token the ledger no longer accepts because it still "looks" valid;
* put the administrator's session token on a command line;
* ask anyone for a password: the installation runs on the Council host and takes a session of the
  platform administrator from the stack itself (``api_gateway.operator_session``).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[3] / "scripts" / "local_agent.py"
SESSION = "session-token"
DAY = 86_400


def _jwt(claims: dict[str, object]) -> str:
    """An unsigned token of the gateway's shape; the helper reads claims, it does not verify."""
    def part(obj: dict[str, object]) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()
    return f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part(claims)}.signature"


@dataclass
class Gateway:
    """The ledger the api-gateway fronts, with the product's rules."""

    vms: dict[str, dict[str, object]] = field(default_factory=dict)
    live_jti: dict[str, str] = field(default_factory=dict)  # vm_id -> its one live jti
    calls: list[tuple[str, str]] = field(default_factory=list)
    bodies: list[dict[str, object]] = field(default_factory=list)
    # path -> how many more times the gateway answers 503: the service behind it is not up yet
    # (a deploy recreated it), so the call did not run.
    starting: dict[str, int] = field(default_factory=dict)
    # (method, path) whose call RUNS and is then answered 504: the caller cannot know it ran.
    late: set[tuple[str, str]] = field(default_factory=set)
    # (method, path) whose call RUNS and whose reply never comes: the connection is closed.
    dropped: set[tuple[str, str]] = field(default_factory=set)
    # the gateway answers 503 to an AGENT token's request, whatever it answers an administrator.
    agent_unanswered: bool = False

    def mint(self, vm_id: str, days: int) -> tuple[str, int]:
        jti = uuid.uuid4().hex
        self.live_jti[vm_id] = jti
        exp = int(time.time()) + days * DAY
        return _jwt({"sub": "admin-1", "type": "vm_agent", "vm_id": vm_id, "jti": jti, "exp": exp}), exp

    def enrol(self, *, placement: str, days: int = 365, revoked: bool = False) -> tuple[str, str]:
        vm_id = str(uuid.uuid4())
        self.vms[vm_id] = {
            "id": vm_id, "name": "council", "placement": placement,
            "revoked_at": 1 if revoked else 0, "created_at": int(time.time()) + len(self.vms),
        }
        token, _exp = self.mint(vm_id, days)
        return vm_id, token


class _Handler(BaseHTTPRequestHandler):
    gw: Gateway

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
        return

    def _still_starting(self) -> bool:
        """Answer 503 the way the gateway does while state-service is not listening yet."""
        left = self.gw.starting.get(self.path, 0)
        if left <= 0:
            return False
        self.gw.starting[self.path] = left - 1
        self._send(503, {"detail": "Service state could not be reached (ConnectionRefusedError)"})
        return True

    def _send(self, status: int, body: object) -> None:
        if status in (200, 201) and (self.command, self.path) in self.gw.dropped:
            self.close_connection = True
            return
        if status in (200, 201) and (self.command, self.path) in self.gw.late:
            status, body = 504, {"detail": "Service state did not answer in time"}
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> dict[str, object]:
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        self.gw.bodies.append(body)
        return body

    def _caller(self) -> str:
        """``admin`` for the session token, the vm_id for a live agent token, "" otherwise."""
        auth = self.headers.get("Authorization", "")
        if auth == f"Bearer {SESSION}":
            return "admin"
        try:
            claims = json.loads(base64.urlsafe_b64decode(auth.split(".")[1] + "=="))
        except (IndexError, ValueError):
            return ""
        vm_id = str(claims.get("vm_id", ""))
        return vm_id if self.gw.live_jti.get(vm_id) == claims.get("jti") else ""

    def do_POST(self) -> None:  # noqa: N802 — http.server's name
        self.gw.calls.append(("POST", self.path))
        body = self._body()
        if self._still_starting():
            return
        if self._caller() != "admin":
            self._send(401, {"detail": "no session"})
            return
        if self.path == "/api/v1/vms":
            vm_id, _ = self.gw.enrol(placement=str(body["placement"]))
            token, exp = self.gw.mint(vm_id, int(body["expires_days"]))  # type: ignore[arg-type]
            self._send(201, {"vm": self.gw.vms[vm_id], "token": token, "expires_at": exp})
            return
        vm_id = self.path.split("/")[4]
        token, exp = self.gw.mint(vm_id, int(body["expires_days"]))  # type: ignore[arg-type]
        self._send(201, {"vm": self.gw.vms[vm_id], "token": token, "expires_at": exp, "tokens_retired": 1})

    def do_GET(self) -> None:  # noqa: N802 — http.server's name
        self.gw.calls.append(("GET", self.path))
        if self._still_starting():
            return
        caller = self._caller()
        if self.gw.agent_unanswered and caller not in ("", "admin"):
            self._send(503, {"detail": "Service state could not be reached (ConnectionRefusedError)"})
            return
        if not caller:
            self._send(401, {"detail": "Token is not valid"})
            return
        self._send(200, {"vms": list(self.gw.vms.values())})


@pytest.fixture
def gateway() -> Iterator[tuple[Gateway, str]]:
    gw = Gateway()
    handler = type("H", (_Handler,), {"gw": gw})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield gw, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _register(
    api: str, env_file: Path, *extra: str, session: str | None = SESSION,
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "AIC_SESSION_TOKEN"}
    if session is not None:
        env["AIC_SESSION_TOKEN"] = session
    return subprocess.run(
        [sys.executable, str(HELPER), "register", "--api", api, "--env-file", str(env_file),
         "--name", "srv-council", *extra],
        env=env, capture_output=True, text=True, timeout=60, check=False,
    )


def _token(env_file: Path) -> str:
    for line in env_file.read_text().splitlines():
        if line.startswith("AI_COUNCIL_AGENT_JWT_TOKEN="):
            return line.split("=", 1)[1]
    return ""


def _vm_of(token: str) -> str:
    return str(json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))["vm_id"])


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / "council-agent.env"
    path.write_text("AI_COUNCIL_AGENT_COUNCIL_HOST=127.0.0.1:50100\nANTHROPIC_MODEL=m\n")
    path.chmod(0o600)
    return path


def test_a_fresh_install_enrols_the_council_server_once(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    gw, api = gateway

    first = _register(api, env_file)
    second = _register(api, env_file)

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert [v["placement"] for v in gw.vms.values()] == ["council_host"]
    enrol = next(b for b in gw.bodies if "placement" in b)
    assert enrol == {
        "name": "srv-council", "scopes": ["exec", "dev_server"], "expires_days": 365,
        "placement": "council_host",
    }
    assert _vm_of(_token(env_file)) in gw.vms
    assert "enrolled" in first.stdout and "kept" in second.stdout
    assert gw.calls.count(("POST", "/api/v1/vms")) == 1
    # The rest of the env file survives and stays private to root.
    assert "ANTHROPIC_MODEL=m" in env_file.read_text()
    assert env_file.stat().st_mode & 0o777 == 0o600


def test_a_token_near_its_end_is_renewed_for_the_same_machine(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    gw, api = gateway
    vm_id, token = gw.enrol(placement="council_host", days=10)
    env_file.write_text(env_file.read_text() + f"AI_COUNCIL_AGENT_JWT_TOKEN={token}\n")

    result = _register(api, env_file)

    assert result.returncode == 0, result.stderr
    assert "renewed" in result.stdout
    assert _vm_of(_token(env_file)) == vm_id
    assert _token(env_file) != token
    assert ("POST", f"/api/v1/vms/{vm_id}/token") in gw.calls
    assert gw.calls.count(("POST", "/api/v1/vms")) == 0


def test_a_token_the_ledger_retired_is_renewed_however_far_its_expiry(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    """Looking valid is not being accepted: the gateway's own answer decides."""
    gw, api = gateway
    vm_id, stale = gw.enrol(placement="council_host", days=300)
    gw.mint(vm_id, 300)  # somebody renewed it elsewhere: the token on disk is retired
    env_file.write_text(env_file.read_text() + f"AI_COUNCIL_AGENT_JWT_TOKEN={stale}\n")

    result = _register(api, env_file)

    assert result.returncode == 0, result.stderr
    assert "renewed" in result.stdout
    assert _vm_of(_token(env_file)) == vm_id


def test_a_revoked_council_server_machine_is_replaced_by_a_new_one(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    gw, api = gateway
    old_vm, token = gw.enrol(placement="council_host", revoked=True)
    gw.live_jti.pop(old_vm)
    gw.enrol(placement="vm")  # a developer's laptop is never taken for the server
    env_file.write_text(env_file.read_text() + f"AI_COUNCIL_AGENT_JWT_TOKEN={token}\n")

    result = _register(api, env_file)

    assert result.returncode == 0, result.stderr
    new_vm = _vm_of(_token(env_file))
    assert new_vm not in (old_vm,)
    assert gw.vms[new_vm]["placement"] == "council_host"


def test_a_refused_session_changes_nothing_and_says_so(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    gw, api = gateway
    before = env_file.read_text()

    result = _register(api, env_file, session="expired")

    assert result.returncode == 2
    assert "session token was refused" in result.stderr
    assert env_file.read_text() == before
    assert gw.calls == [("GET", "/api/v1/vms")]


def test_no_session_token_asks_nothing_of_council(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    gw, api = gateway

    result = _register(api, env_file, session=None)

    assert result.returncode == 2
    assert "AIC_SESSION_TOKEN" in result.stderr and "operator_session" in result.stderr
    assert gw.calls == []


def test_services_still_starting_behind_the_gateway_are_waited_for(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    """Measured 2026-10-29 on a real --upgrade: the gateway answered /health/ready while the
    recreated state-service was still migrating, and the first call got 503. That call did not run."""
    gw, api = gateway
    gw.starting = {"/api/v1/vms": 3}

    result = _register(api, env_file, "--ready-timeout", "60")

    assert result.returncode == 0, result.stderr
    assert "enrolled" in result.stdout
    assert [v["placement"] for v in gw.vms.values()] == ["council_host"]
    assert gw.calls.count(("GET", "/api/v1/vms")) == 4


def test_council_still_starting_past_the_budget_is_not_a_refused_session(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    """An unanswered call is not a refusal (2): the operator reads the gateway's own words."""
    gw, api = gateway
    gw.starting = {"/api/v1/vms": 10_000}
    before = env_file.read_text()

    result = _register(api, env_file, "--ready-timeout", "1")

    assert result.returncode == 3, result.stderr
    assert "Service state could not be reached" in result.stderr
    assert env_file.read_text() == before


@pytest.mark.parametrize("how", ["504", "no reply"])
def test_an_enrolment_that_may_have_run_is_not_sent_again(
    gateway: tuple[Gateway, str], env_file: Path, how: str,
) -> None:
    """A 504, or a reply that never came, means the machine may exist already: a second POST
    could make a second one. The next run finds it in the list and renews it instead."""
    gw, api = gateway
    getattr(gw, "late" if how == "504" else "dropped").add(("POST", "/api/v1/vms"))

    first = _register(api, env_file, "--ready-timeout", "60")
    gw.late, gw.dropped = set(), set()
    second = _register(api, env_file, "--ready-timeout", "60")

    assert first.returncode == 3, first.stderr
    assert gw.calls.count(("POST", "/api/v1/vms")) == 1
    assert second.returncode == 0, second.stderr
    assert "renewed" in second.stdout
    assert [v["placement"] for v in gw.vms.values()] == ["council_host"]


def test_an_agent_token_council_could_not_judge_is_not_kept(
    gateway: tuple[Gateway, str], env_file: Path,
) -> None:
    """Only the gateway's answer says a token is accepted; no answer is not acceptance."""
    gw, api = gateway
    _vm_id, token = gw.enrol(placement="council_host", days=300)
    env_file.write_text(env_file.read_text() + f"AI_COUNCIL_AGENT_JWT_TOKEN={token}\n")
    gw.agent_unanswered = True

    result = _register(api, env_file, "--ready-timeout", "1")

    assert result.returncode == 3, result.stdout + result.stderr
    assert "kept" not in result.stdout
    assert _token(env_file) == token


def test_the_session_never_rides_on_the_command_line() -> None:
    """argv is readable by every user on the host through /proc; the helper takes no such flag."""
    help_text = subprocess.run(
        [sys.executable, str(HELPER), "register", "--help"],
        capture_output=True, text=True, timeout=30, check=False,
    ).stdout
    options = {word for word in help_text.split() if word.startswith("--")}
    assert "--api" in options
    assert not {o for o in options if any(w in o for w in ("session", "token", "password"))}, options
