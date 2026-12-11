"""The open stack's smoke answers for what a person does first: a user, a sign-in, a project —
and for the built-in roles a member of the project's company is given (OC-5.1).

`scripts/open_stack_smoke.py` runs as a process against a gateway played here by a small HTTP
server on a free port, with the stack's session command replaced by `echo`. Each case changes one
answer of that gateway and expects the smoke to name the check that saw it; the first case is the
control, where every answer is the one a working stack gives.

What this does not exercise: a real gateway. The real one is asked by the open-tree leg, which
runs this script inside the gateway container of a stack started from the open tree.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tests.free_port import free_port

SMOKE = Path(__file__).resolve().parents[3] / "scripts" / "open_stack_smoke.py"


class _Gateway(BaseHTTPRequestHandler):
    """What a working open stack answers; a case overrides one answer.

    `answers` replaces one route's status. `grants` is what each built-in role lets its holder
    do — a case widens or narrows one; `system_roles` is what the company's role list names.
    `posted` and `reclaimed` record what the smoke asked to create and to take back;
    `refuse_reclaim` answers 500 to the reclaims of the routes it names.
    """

    answers: dict[str, int] = {}
    users: dict[str, str] = {}
    hide_project = False
    system_roles: tuple[str, ...] = ("Viewer", "Developer", "Full Access")
    grants: dict[str, set[str]] = {}
    held: set[str] = set()
    posted: list[str] = []
    projects: dict[str, str] = {}
    reclaimed: list[tuple[str, str, object]] = []
    refuse_reclaim: set[str] = set()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base class's name
        return

    def _reply(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> dict[str, str]:
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")

    def _member_may(self, what: str) -> bool:
        return any(what in self.grants[role] for role in self.held)

    def do_POST(self) -> None:  # noqa: N802 — the name http.server dispatches to
        route, query = (self.path.removeprefix("/api/v1").split("?", 1) + [""])[:2]
        body = self._body()
        self.posted.append(route)
        if route in self.answers:
            return self._reply(self.answers[route], {"detail": f"refused by the case: {route}"})
        token = self.headers.get("Authorization", "")
        if token == "Bearer admin-token":
            return self._admin_post(route, body)
        if route == "/auth/login" and self.users.get(body.get("email", "")) == body.get("password"):
            who = "member-token" if body["email"].startswith("stack-member-") else "user-token"
            return self._reply(200, {"access_token": who, "token_type": "bearer"})
        if route == "/projects" and token == "Bearer user-token":
            self.projects["project-1"] = body["name"]
            return self._reply(201, {"id": "project-1", "name": body["name"], "company_id": "company-1"})
        if token == "Bearer member-token" and route == "/projects/project-1/knowledge":
            return self._reply(201 if self._member_may("knowledge:edit") else 403, {})
        if token == "Bearer member-token" and route == "/tasks":
            return self._reply(404 if self._member_may("code:edit") else 403, {})
        return self._reply(401, {"detail": "Invalid email or password"})

    def _admin_post(self, route: str, body: dict[str, str]) -> None:
        if route == "/admin/users" or route == "/companies/company-1/members":
            self.users[body["email"]] = body["password"]
            return self._reply(201, {"id": "user-1", "user_id": "member-1", "email": body["email"]})
        if route.startswith("/admin/roles/") and route.endswith("/members"):
            self.held.add(route.split("/")[3])
            return self._reply(201, {"user_id": body["user_id"]})
        return self._reply(404, {"detail": f"no route {route}"})

    def _reclaim(self, method: str) -> None:
        route = self.path.removeprefix("/api/v1").split("?", 1)[0]
        body = self._body()
        if self.headers.get("Authorization", "") != "Bearer admin-token":
            return self._reply(401, {"detail": "Missing Authorization header"})
        if route in self.refuse_reclaim:
            return self._reply(500, {"detail": f"refused by the case: {route}"})
        self.reclaimed.append((method, route, body))
        if method == "DELETE":
            name_ok = self.projects.get(route.removeprefix("/projects/")) == body.get("confirm_name")
            return self._reply(202 if name_ok else 400, {"kind": "delete", "started": name_ok})
        return self._reply(200, {"id": route.rsplit("/", 1)[-1], "is_active": body.get("is_active")})

    def do_DELETE(self) -> None:  # noqa: N802
        self._reclaim("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._reclaim("PATCH")

    def do_GET(self) -> None:  # noqa: N802
        route = self.path.removeprefix("/api/v1").split("?", 1)[0]
        token = self.headers.get("Authorization", "")
        if route == "/projects" and token == "Bearer user-token":
            return self._reply(200, {"projects": [] if self.hide_project else [{"id": "project-1"}]})
        if route == "/admin/roles" and token == "Bearer admin-token":
            roles = [{"id": name, "name": name, "is_system": True} for name in self.system_roles]
            return self._reply(200, {"roles": roles})
        if route == "/admin/roles" and token == "Bearer member-token":
            return self._reply(200 if self._member_may("people") else 403, {"roles": []})
        if route == "/projects/project-1" and token == "Bearer member-token":
            return self._reply(200 if self._member_may("project:view") else 404, {"id": "project-1"})
        return self._reply(401, {"detail": "Missing Authorization header"})


def _grants() -> dict[str, set[str]]:
    viewer = {"project:view"}
    developer = viewer | {"knowledge:edit", "code:edit"}
    return {"Viewer": viewer, "Developer": developer, "Full Access": developer | {"people"}}


@pytest.fixture
def gateway() -> Iterator[type[_Gateway]]:
    handler = type(
        "Gateway", (_Gateway,), {
            "answers": {}, "users": {}, "hide_project": False, "grants": _grants(), "held": set(),
            "posted": [], "projects": {}, "reclaimed": [], "refuse_reclaim": set(),
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", free_port()), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    handler.url = f"http://127.0.0.1:{server.server_address[1]}/api/v1"  # type: ignore[attr-defined]
    try:
        yield handler
    finally:
        server.shutdown()


def _smoke(
    gateway: type[_Gateway], session: str = "echo admin-token", repository: str | None = "/projects/one-repo",
    disposable: bool = False,
) -> subprocess.CompletedProcess[str]:
    env = dict(
        os.environ, OPEN_STACK_API=gateway.url, OPEN_STACK_SESSION_COMMAND=session,  # type: ignore[attr-defined]
        OPEN_STACK_GRANT_SETTLES_S="0",
    )
    env.pop("OPEN_STACK_PROJECT_REPOSITORY", None)
    env.pop("OPEN_STACK_DISPOSABLE", None)
    if repository is not None:
        env["OPEN_STACK_PROJECT_REPOSITORY"] = repository
    if disposable:
        env["OPEN_STACK_DISPOSABLE"] = "1"
    return subprocess.run([sys.executable, str(SMOKE)], env=env, capture_output=True, text=True, timeout=60)


def _lines(done: subprocess.CompletedProcess[str], verdict: str) -> list[str]:
    lines = done.stdout.splitlines()
    return [line.split(" ", 1)[1].split(":", 1)[0] for line in lines if line.startswith(f"{verdict} ")]


def test_a_working_stack_passes_every_check(gateway: type[_Gateway]) -> None:
    done = _smoke(gateway)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _lines(done, "PASS") == [
        "admin session", "create user", "sign in", "create project", "list projects",
        "built-in roles", "add member", "no role sees no project",
        "viewer reads and changes nothing", "developer works and manages no people",
    ]
    assert _lines(done, "FAIL") == []


def test_a_sign_in_the_stack_refuses_is_named_and_stops_the_smoke(gateway: type[_Gateway]) -> None:
    gateway.answers["/auth/login"] = 402

    done = _smoke(gateway)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == ["sign in"]
    assert "402" in done.stdout
    assert "create project" not in _lines(done, "PASS"), "a check after the failed one ran"


def test_a_project_the_list_does_not_hold_is_named(gateway: type[_Gateway]) -> None:
    gateway.hide_project = True

    done = _smoke(gateway)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == ["list projects"]


def test_no_session_from_the_stack_is_named(gateway: type[_Gateway]) -> None:
    done = _smoke(gateway, session="false")

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == ["admin session"]


def test_a_company_without_the_builtin_roles_is_named(gateway: type[_Gateway]) -> None:
    gateway.system_roles = ("Full Access",)

    done = _smoke(gateway)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == ["built-in roles"]


@pytest.mark.parametrize(
    ("role", "grant", "check"),
    [
        ("Viewer", "knowledge:edit", "viewer edits no knowledge"),
        ("Viewer", "code:edit", "viewer starts no task"),
        ("Developer", "people", "developer manages no people"),
    ],
)
def test_a_role_that_allows_too_much_is_named(gateway: type[_Gateway], role: str, grant: str, check: str) -> None:
    gateway.grants[role].add(grant)

    done = _smoke(gateway)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == [check]


@pytest.mark.parametrize(
    ("role", "grant", "check"),
    [
        ("Viewer", "project:view", "viewer reads the project"),
        ("Developer", "knowledge:edit", "developer writes knowledge"),
        ("Developer", "code:edit", "developer passes the task's code check"),
    ],
)
def test_a_role_that_allows_too_little_is_named(gateway: type[_Gateway], role: str, grant: str, check: str) -> None:
    gateway.grants[role].discard(grant)
    if role == "Viewer":
        gateway.grants["Developer"].discard(grant)

    done = _smoke(gateway)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == [check]


def test_a_member_without_a_role_who_sees_the_project_is_named(gateway: type[_Gateway]) -> None:
    gateway.grants[""] = {"project:view"}
    gateway.held.add("")

    done = _smoke(gateway)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == ["no role sees no project"]


# --- What the smoke takes back -----------------------------------------------------------------
# A smoke run on a working stand left two projects on the host's whole `/projects`, three users and
# their entries (2026-11-25; knowledge/note/f0c96e89fc9240a8a69e84bb867c5341). It now names the one
# repository it may use, and takes back everything it made, whatever check stopped it.

_EVERYTHING_RECLAIMED = [
    ("DELETE", "/projects/project-1"),
    ("PATCH", "/admin/users/user-1"),
    ("PATCH", "/admin/users/member-1"),
]


def _reclaims(gateway: type[_Gateway]) -> list[tuple[str, str]]:
    return [(method, route) for method, route, _body in gateway.reclaimed]


def test_without_a_repository_named_nothing_is_created(gateway: type[_Gateway]) -> None:
    done = _smoke(gateway, repository=None)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == ["project repository"]
    assert "OPEN_STACK_PROJECT_REPOSITORY" in done.stdout
    assert gateway.posted == [], "the smoke created something before it knew where its project lives"


def test_a_working_run_takes_back_everything_it_made(gateway: type[_Gateway]) -> None:
    done = _smoke(gateway)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _reclaims(gateway) == _EVERYTHING_RECLAIMED
    delete_body = gateway.reclaimed[0][2]
    assert delete_body == {"confirm_name": gateway.projects["project-1"]}
    assert all(body == {"is_active": False} for method, _route, body in gateway.reclaimed if method == "PATCH")
    assert len(_lines(done, "RECLAIMED")) == 3
    assert _lines(done, "NOT") == []


@pytest.mark.parametrize(
    ("break_it", "reclaimed"),
    [
        (lambda g: g.answers.__setitem__("/auth/login", 402), [("PATCH", "/admin/users/user-1")]),
        (lambda g: g.grants["Developer"].discard("knowledge:edit"), _EVERYTHING_RECLAIMED),
    ],
    ids=["stopped-before-the-project", "stopped-after-the-member"],
)
def test_a_stopped_run_takes_back_what_it_had_made(
    gateway: type[_Gateway], break_it: object, reclaimed: list[tuple[str, str]],
) -> None:
    break_it(gateway)  # type: ignore[operator]

    done = _smoke(gateway)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _reclaims(gateway) == reclaimed


def test_on_a_disposable_stack_nothing_is_taken_back_and_what_is_left_is_named(gateway: type[_Gateway]) -> None:
    # The open-tree leg takes its stack down with its volumes; deleting a project needs the
    # orchestrator, which that stack does not carry (OC-6.16).
    gateway.refuse_reclaim.add("/projects/project-1")

    done = _smoke(gateway, disposable=True)

    assert done.returncode == 0, done.stdout + done.stderr
    assert _reclaims(gateway) == [], "the smoke asked a disposable stack to take things back"
    assert len(_lines(done, "LEFT")) == 3
    assert _lines(done, "NOT") == []


def test_a_disposable_stack_does_not_hide_a_failed_check(gateway: type[_Gateway]) -> None:
    gateway.grants["Developer"].discard("knowledge:edit")

    done = _smoke(gateway, disposable=True)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == ["developer writes knowledge"]


def test_a_reclaim_the_stack_refuses_is_named_and_fails_the_run(gateway: type[_Gateway]) -> None:
    gateway.refuse_reclaim.add("/projects/project-1")

    done = _smoke(gateway)

    assert done.returncode == 1, done.stdout + done.stderr
    assert _lines(done, "FAIL") == []
    assert any(line.startswith("NOT RECLAIMED project") and "500" in line for line in done.stdout.splitlines())
    assert _reclaims(gateway) == _EVERYTHING_RECLAIMED[1:], "the users were left active after the project"
