"""Smoke of a running stack: what a person does first — a user, a sign-in, a project.

Runs inside the api-gateway container, against the gateway on localhost:

    docker compose exec -T api-gateway python - < scripts/open_stack_smoke.py

Each check prints `PASS <check>` or `FAIL <check>: <what was answered>`; the first failure stops
the run, since every later check needs what it was to produce. Exit 0 when every check passed,
1 otherwise.

The run starts with the platform administrator's session, issued by the stack itself
(`python -m api_gateway.operator_session`), so it needs no password. It creates a user with a
password of its own, signs in as that user, creates a project as that user and finds it in the
list. Then the built-in roles (OC-5.1): a member of the project's company with no role cannot see
the project; with Viewer it reads the project and is refused a knowledge entry and a task; with
Developer it writes the entry, gets past the task's Code · Edit check to the VM check, and is
refused the company's roles (Users & Access). OPEN_STACK_API and OPEN_STACK_SESSION_COMMAND point
it elsewhere (its tests do).

OPEN_STACK_PROJECT_REPOSITORY names the ONE repository the project is made from, and has no
default: the right answer depends on the stack. The open-tree leg passes `/projects`, the copy it
mounted; on a working stand `/projects` is every project on the host, and a project made of it was
analysed for hours every night (knowledge/note/f0c96e89fc9240a8a69e84bb867c5341).

Whatever check stops the run, it takes back what it made: the project is deleted (its knowledge
is archived with it) and the two users are deactivated — the product deletes no user. Each prints
`RECLAIMED <what>` or `NOT RECLAIMED <what>: …`; a run that could not take something back fails.
OPEN_STACK_DISPOSABLE=1 says the caller takes the whole stack down with its volumes afterwards —
the open-tree leg does, and its stack has no orchestrator, which deleting a project needs: then
nothing is taken back and each thing made is named as `LEFT <what>`.

What this does not do: analyse the project, start a workflow or a task on a machine, or look at a
page of the UI.
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable

API = os.environ.get("OPEN_STACK_API", "http://localhost:8000/api/v1")
SESSION_COMMAND = os.environ.get(
    "OPEN_STACK_SESSION_COMMAND", f"{sys.executable} -m api_gateway.operator_session --ready-timeout 180"
)
# The project's repository. No default — see the module docstring.
PROJECT_REPOSITORY = os.environ.get("OPEN_STACK_PROJECT_REPOSITORY", "")
# How long a role assignment may take to reach the gateway's permission cache: the event that
# drops the cache is best-effort, and its TTL is 30 s.
GRANT_SETTLES_S = float(os.environ.get("OPEN_STACK_GRANT_SETTLES_S", "45"))
# The caller takes the stack down with its volumes — see the module docstring.
DISPOSABLE = os.environ.get("OPEN_STACK_DISPOSABLE", "") == "1"


class CheckFailedError(Exception):
    """A check saw an answer a working stack does not give."""


class Made:
    """What this run created, in order, so the end of the run can take it back."""

    def __init__(self) -> None:
        self.project: tuple[str, str] | None = None
        self.users: list[str] = []


def _call(method: str, path: str, body: object = None, token: str = "") -> tuple[int, object]:
    request = urllib.request.Request(  # noqa: S310 — the gateway's own address, from this file or its caller
        API + path,
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")[:300]


def _expect(check: str, answer: tuple[int, object], status: int) -> object:
    if answer[0] != status:
        raise CheckFailedError(f"{check}: expected {status}, answered {answer[0]} {answer[1]}")
    return answer[1]


def admin_session() -> str:
    done = subprocess.run(shlex.split(SESSION_COMMAND), capture_output=True, text=True, check=False, timeout=240)  # noqa: S603
    token = done.stdout.strip()
    if done.returncode != 0 or not token:
        raise CheckFailedError(f"admin session: exit {done.returncode}, {done.stderr.strip()[-300:] or 'no token'}")
    return token


def _settled(check: str, ask: Callable[[], tuple[int, object]], status: int) -> object:
    """The answer once a role change has reached the gateway: asked again until it is `status`."""
    deadline = time.monotonic() + GRANT_SETTLES_S
    answer = ask()
    while answer[0] != status and time.monotonic() < deadline:
        time.sleep(1)
        answer = ask()
    return _expect(check, answer, status)


def _builtin_role_ids(admin: str, company_id: str) -> dict[str, str]:
    listed = _expect("built-in roles", _call("GET", f"/admin/roles?company_id={company_id}", token=admin), 200)
    roles = listed.get("roles", []) if isinstance(listed, dict) else []
    ids = {r["name"]: r["id"] for r in roles if r.get("is_system")}
    if not {"Viewer", "Developer"} <= ids.keys():
        raise CheckFailedError(f"built-in roles: the company's system roles are {sorted(ids)}")
    print("PASS built-in roles", flush=True)
    return ids


def _member(admin: str, company_id: str, made: Made) -> tuple[str, str]:
    email, password = f"stack-member-{secrets.token_hex(4)}@ai-council.local", secrets.token_urlsafe(16)
    body = {"email": email, "name": "Stack member", "password": password}
    added = _expect("add member", _call("POST", f"/companies/{company_id}/members", body, admin), 201)
    if isinstance(added, dict) and added.get("user_id"):
        made.users.append(str(added["user_id"]))
    signed_in = _expect("member sign in", _call("POST", "/auth/login", {"email": email, "password": password}), 200)
    user_id = added.get("user_id", "") if isinstance(added, dict) else ""
    token = signed_in.get("access_token", "") if isinstance(signed_in, dict) else ""
    if not user_id or not token:
        raise CheckFailedError(f"add member: no user_id in {added} or no access_token in {signed_in}")
    print("PASS add member", flush=True)
    return user_id, token


def _assign(admin: str, company_id: str, role_id: str, user_id: str, role: str) -> None:
    path = f"/admin/roles/{role_id}/members?company_id={company_id}"
    _expect(f"assign {role}", _call("POST", path, {"user_id": user_id}, admin), 201)


def check_builtin_roles(admin: str, project_id: str, company_id: str, made: Made) -> None:
    roles = _builtin_role_ids(admin, company_id)
    user_id, member = _member(admin, company_id, made)
    project, entry = f"/projects/{project_id}", {"title": f"stack-smoke {secrets.token_hex(4)}", "content": "x"}
    task = {"project_id": project_id, "vm_id": str(uuid.uuid4()), "branch": "main"}
    _expect("no role sees no project", _call("GET", project, token=member), 404)
    print("PASS no role sees no project", flush=True)
    _assign(admin, company_id, roles["Viewer"], user_id, "Viewer")
    _settled("viewer reads the project", lambda: _call("GET", project, token=member), 200)
    _expect("viewer edits no knowledge", _call("POST", f"{project}/knowledge", entry, member), 403)
    _expect("viewer starts no task", _call("POST", "/tasks", task, member), 403)
    print("PASS viewer reads and changes nothing", flush=True)
    _assign(admin, company_id, roles["Developer"], user_id, "Developer")
    _settled("developer writes knowledge", lambda: _call("POST", f"{project}/knowledge", entry, member), 201)
    # Past Code · Edit, the task stops at the machine: this VM id names no machine at all.
    _expect("developer passes the task's code check", _call("POST", "/tasks", task, member), 404)
    _expect("developer manages no people", _call("GET", f"/admin/roles?company_id={company_id}", token=member), 403)
    print("PASS developer works and manages no people", flush=True)


def run_checks(admin: str, made: Made) -> None:
    email, password = f"stack-smoke-{secrets.token_hex(4)}@ai-council.local", secrets.token_urlsafe(16)
    user = {"email": email, "password": password, "name": "Stack smoke", "role": "admin"}
    created_user = _expect("create user", _call("POST", "/admin/users", user, admin), 201)
    if isinstance(created_user, dict) and created_user.get("id"):
        made.users.insert(0, str(created_user["id"]))
    print("PASS create user", flush=True)
    signed_in = _expect("sign in", _call("POST", "/auth/login", {"email": email, "password": password}), 200)
    token = signed_in.get("access_token", "") if isinstance(signed_in, dict) else ""
    if not token:
        raise CheckFailedError(f"sign in: no access_token in {signed_in}")
    print("PASS sign in", flush=True)
    name = f"stack-smoke-{secrets.token_hex(4)}"
    project = {"name": name, "repository_url": PROJECT_REPOSITORY, "language": "python"}
    created = _expect("create project", _call("POST", "/projects", project, token), 201)
    project_id = created.get("id") if isinstance(created, dict) else None
    if project_id:
        made.project = (str(project_id), name)
    print("PASS create project", flush=True)
    listed = _expect("list projects", _call("GET", "/projects", token=token), 200)
    ids = [item.get("id") for item in listed.get("projects", [])] if isinstance(listed, dict) else []
    if project_id not in ids:
        raise CheckFailedError(f"list projects: {project_id} is not among {ids}")
    print("PASS list projects", flush=True)
    company_id = created.get("company_id") if isinstance(created, dict) else None
    check_builtin_roles(admin, str(project_id), str(company_id or ""), made)


def _taken_back(what: str, answer: tuple[int, object], gone: tuple[int, ...]) -> bool:
    if answer[0] in gone:
        print(f"RECLAIMED {what}", flush=True)
        return True
    print(f"NOT RECLAIMED {what}: HTTP {answer[0]} {answer[1]} — remove it by hand", flush=True)
    return False


def take_back(admin: str, made: Made) -> bool:
    """Delete the project, deactivate the users; whether everything went. 404 is gone already."""
    if DISPOSABLE:
        left = [f"project {made.project[1]} ({made.project[0]})"] if made.project else []
        for what in [*left, *(f"user {user_id}" for user_id in made.users)]:
            print(f"LEFT {what} — the stack goes down with its volumes", flush=True)
        return True
    ok = True
    if made.project:
        project_id, name = made.project
        answer = _call("DELETE", f"/projects/{project_id}", {"confirm_name": name}, admin)
        ok &= _taken_back(f"project {name} ({project_id})", answer, (200, 202, 204, 404))
    for user_id in made.users:
        answer = _call("PATCH", f"/admin/users/{user_id}", {"is_active": False}, admin)
        ok &= _taken_back(f"user {user_id}", answer, (200, 404))
    return ok


def main() -> int:
    if not PROJECT_REPOSITORY:
        print(
            "FAIL project repository: set OPEN_STACK_PROJECT_REPOSITORY to ONE repository the stack can "
            "read — the open-tree leg passes /projects, its copy; on a working stand /projects is every "
            "project on the host. Nothing was created.",
            flush=True,
        )
        return 1
    made, passed = Made(), False
    try:
        admin = admin_session()
        print("PASS admin session", flush=True)
    except CheckFailedError as failure:
        print(f"FAIL {failure}", flush=True)
        return 1
    try:
        run_checks(admin, made)
        passed = True
    except CheckFailedError as failure:
        print(f"FAIL {failure}", flush=True)
    finally:
        reclaimed = take_back(admin, made)
    return 0 if passed and reclaimed else 1


if __name__ == "__main__":
    sys.exit(main())
