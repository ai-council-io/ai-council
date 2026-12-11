#!/usr/bin/env python3
"""Whether the Claude Code on the Council host is wired to Council, and the key that wiring needs.

An installation that runs Council's host processes as a service user runs this as root, with the
host's python3, so it uses the standard library only.

* ``ensure-key``    prints the ``aic_`` key the service user's hooks and MCP should hold: the stored
                    one while the gateway accepts it, otherwise a new one of the platform
                    administrator, minted with ``AIC_SESSION_TOKEN``. Never ``api-keys/regenerate``:
                    that revokes every key the administrator holds.
* ``check-service`` names what is not wired for the service user (``ai-council``).
* ``check-agent``   names what is not in place for the workspace agent (``council-agent``), whose
                    hooks are registered per task and which owns the package itself.

Both checks also require the hook program (``council-hooks/``, HK-2) in the package and answering
``version``. The Council host is Linux with glibc, for which every release carries a build, so a
host without it has a broken delivery, though no hook runs on the program yet.

Each check asks the same door the working path uses. The package is compared with the digest
Council serves; the key is judged by the gateway. ``initialize`` on ``/mcp`` proves only that the
address answers: it returned 200 with no key at all when measured on 2026-11-03, so the key in the
MCP registration is judged by the gateway too, which is who mcp-server forwards it to.

A token that is not an ``aic_`` key is replaced even while it works: it is a chat's short-lived token
that reached the settings, and it stops working within hours.

Exit codes: 0 done or nothing wrong; 1 ``check-*`` found problems, each on one stdout line, with no
secret in them; 2 no session token and a key must be minted; 3 Council could not be reached or
refused a step.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from local_agent import SESSION_KEY, Council, CouncilError, detail

KEY_PREFIX = "aic_"
KEY_NAME = "council-server-claude"
#: The local-agent's record of the package it unpacked. `council_agent.hooks_package` writes it;
#: a test holds the two spellings equal.
AGENT_PACKAGE_MARKER = ".ai-council-hooks-package"
STATE_FILE = ".ai-council-hooks-state.json"
CONVENTIONS = "ai-council-conventions"
#: Where both installers of the package put the hook program (`install-hooks.sh`,
#: `council_agent.hooks_package`); a test holds the spellings equal.
PROGRAM = Path("ai-council-bin") / "council-hooks"
PROGRAM_ANSWER_S = 10
#: The hooks whose absence means the delivery does not exist, named as the table names them —
#: ``council-hooks <subcommand>``, all on the program since HK-3.3. Each is held to `hook-registrations.json` by a
#: test, so a rename fails there rather than reading as "not wired" everywhere.
REQUIRED_HOOKS = (
    ("UserPromptSubmit", "council-hooks project-conventions"),
    ("PreToolUse", "council-hooks context"),
    ("PreToolUse", "council-hooks deliver-to-agent"),
)
DIGEST_PATH = "/agent/ai-council-hooks.tar.gz.sha256"
PROBE_PATH = "/api/v1/projects"
INITIALIZE = {
    "jsonrpc": "2.0", "id": 0, "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "claude-wiring", "version": "0"},
    },
}
HTTP_OK = 200


def _read_json(path: Path) -> dict[str, Any]:
    """The file's object, {} when it is missing or is not one: both read as "nothing wired"."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _object_at(doc: dict[str, Any], key: str) -> dict[str, Any]:
    value = doc.get(key)
    return value if isinstance(value, dict) else {}


def _settings(home: Path) -> dict[str, Any]:
    return _read_json(home / ".claude" / "settings.json")


def stored_key(home: Path) -> str:
    env = _settings(home).get("env")
    token = env.get("AI_COUNCIL_API_TOKEN") if isinstance(env, dict) else ""
    return token if isinstance(token, str) else ""


def _judged_by_gateway(council: Council, token: str) -> bool:
    """Whether the gateway takes this token. A 5xx is no verdict, and is said to be none."""
    status, answer = council.call("GET", PROBE_PATH, token=token)
    if status >= 500:
        raise CouncilError(f"the gateway could not judge the key ({status}): {detail(answer)}")
    return status not in (401, 403)


def obtain_key(council: Council, home: Path, session: str) -> tuple[str, str]:
    """``(outcome, key)``: the stored key while it is good, otherwise a new one."""
    current = stored_key(home)
    if current.startswith(KEY_PREFIX) and _judged_by_gateway(council, current):
        return "kept", current
    if not session:
        raise CouncilError(
            f"{SESSION_KEY} must hold a session token of the platform administrator to mint an API "
            "key — on the Council host: docker compose exec -T api-gateway python -m "
            "api_gateway.operator_session", code=2)
    status, answer = council.call("POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token=session)
    if status != 201:
        raise CouncilError(f"minting the API key failed ({status}): {detail(answer)}")
    return "minted", str(answer["raw_key"])


def ensure_key(args: argparse.Namespace) -> int:
    council = Council(args.council, time.monotonic() + args.ready_timeout)
    outcome, key = obtain_key(council, args.home, os.environ.get(SESSION_KEY, ""))
    print(f"API key for the service user: {outcome}", file=sys.stderr)
    print(key)
    return 0


def _get_text(url: str) -> str:
    with urllib.request.urlopen(url, timeout=15) as response:  # noqa: S310 — the operator's own Council
        return response.read().decode("utf-8", "replace").strip()


def served_digest(origin: str) -> tuple[str, str]:
    """``(digest, problem)``: what Council serves, or why that could not be read."""
    try:
        digest = _get_text(f"{origin}{DIGEST_PATH}")
    except (urllib.error.URLError, OSError) as exc:
        return "", f"cannot read the hook package Council serves at {origin}{DIGEST_PATH}: {exc}"
    return digest, "" if digest else f"Council serves an empty digest at {origin}{DIGEST_PATH}"


def _package_problems(home: Path, origin: str) -> list[str]:
    digest, problem = served_digest(origin)
    if problem:
        return [problem]
    state = _read_json(home / ".claude" / "hooks" / STATE_FILE)
    version = state.get("version")
    if not version:
        return [f"no hook package installed under {home}/.claude/hooks"]
    if version != digest:
        return [f"hook package {str(version)[:12]} is installed, Council serves {digest[:12]}"]
    return program_problems(home / ".claude" / "hooks", _why_no_program(state))


def program_problems(root: Path, why_absent: str) -> list[str]:
    """The hook program under the package `root`: in place, and answering `version`."""
    program = root / PROGRAM
    if not program.is_file():
        return [f"the hook program is not in place at {program}: {why_absent}"]
    try:
        answer = subprocess.run(  # noqa: S603 — the package's own program
            [str(program), "version"], capture_output=True, text=True, check=False, timeout=PROGRAM_ANSWER_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [f"the hook program at {program} does not answer 'version': {exc}"]
    if answer.returncode != 0:
        said = (answer.stdout + answer.stderr).strip()
        return [f"the hook program at {program} answered 'version' with exit {answer.returncode}: {said}"]
    return []


def _why_no_program(state: dict[str, Any]) -> str:
    """What `install-hooks.sh` recorded about the program: a platform, or `unavailable: <why>`."""
    recorded = str(state.get("program") or "")
    if not recorded:
        return "the install recorded nothing about it (an installer from before HK-2)"
    if recorded.startswith("unavailable: "):
        return recorded.removeprefix("unavailable: ")
    return f"the install put the {recorded} build there, and it is gone"


def _hook_commands(hooks: dict[str, Any], event: str) -> list[str]:
    """Each registration at ``event`` as one line: ``command``, then ``args`` where it has them — the
    form a hook on the program is registered in, run without a shell (HK-D7)."""
    groups = hooks.get(event)
    commands = []
    for group in groups if isinstance(groups, list) else []:
        members = group.get("hooks") if isinstance(group, dict) else None
        for hook in members if isinstance(members, list) else []:
            if isinstance(hook, dict):
                args = hook.get("args")
                words = [str(hook.get("command", "")), *(args if isinstance(args, list) else [])]
                commands.append(" ".join(str(word) for word in words))
    return commands


def _hook_problems(home: Path) -> list[str]:
    """The required hooks not registered. Each is on the program — its subcommand after `--agent
    claude-code`; whether the program is there and runs is `program_problems`'s question."""
    hooks = _object_at(_settings(home), "hooks")
    problems = []
    for event, name in REQUIRED_HOOKS:
        tail = f"/{PROGRAM.as_posix()} --agent claude-code {name.removeprefix(PROGRAM.name + ' ')}"
        if not any(command.endswith(tail) for command in _hook_commands(hooks, event)):
            problems.append(f"{name} is not registered for {event} in {home}/.claude/settings.json")
    return problems


def _mcp_entry(home: Path) -> tuple[str, str]:
    """``(url, Authorization)`` of the ai-council registration, stdio bridge or plain HTTP."""
    servers = _read_json(home / ".claude.json").get("mcpServers")
    entry = servers.get("ai-council") if isinstance(servers, dict) else None
    if not isinstance(entry, dict):
        return "", ""
    env = _object_at(entry, "env")
    headers = _object_at(entry, "headers")
    url = env.get("AI_COUNCIL_MCP_URL") or entry.get("url") or ""
    return str(url), str(env.get("AI_COUNCIL_MCP_TOKEN") or headers.get("Authorization") or "")


def _initialize_answers(url: str) -> str:
    """"" when the address answers MCP, otherwise what it did. Says nothing about the key."""
    request = urllib.request.Request(url, data=json.dumps(INITIALIZE).encode(), method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("Accept", "application/json, text/event-stream")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 — the operator's own Council
            body = response.read(65_536)
            return "" if response.status == HTTP_OK and b'"result"' in body else f"answered {response.status}"
    except (urllib.error.URLError, OSError) as exc:
        return str(exc)


def _credential_problems(council: Council, home: Path) -> list[str]:
    problems = []
    key = stored_key(home)
    if not key:
        problems.append(f"no API key in {home}/.claude/settings.json")
    elif not key.startswith(KEY_PREFIX):
        problems.append(f"the token in {home}/.claude/settings.json is not an API key")
    elif not _judged_by_gateway(council, key):
        problems.append(f"the gateway refused the API key in {home}/.claude/settings.json")
    url, auth = _mcp_entry(home)
    if not url:
        problems.append(f"the ai-council MCP server is not registered in {home}/.claude.json")
        return problems
    answered = _initialize_answers(url)
    if answered:
        problems.append(f"the ai-council MCP server at {url} did not answer: {answered}")
    token = auth.removeprefix("Bearer ").strip()
    if not token.startswith(KEY_PREFIX):
        problems.append(f"the token of the ai-council MCP registration in {home}/.claude.json is not an API key")
    elif not _judged_by_gateway(council, token):
        problems.append(f"the gateway refused the key of the ai-council MCP registration in {home}/.claude.json")
    return problems


def service_problems(args: argparse.Namespace) -> list[str]:
    council = Council(args.council, time.monotonic() + args.ready_timeout)
    problems = _package_problems(args.home, args.council) + _hook_problems(args.home)
    try:
        return problems + _credential_problems(council, args.home)
    except CouncilError as exc:
        return [*problems, str(exc)]


def agent_problems(args: argparse.Namespace) -> list[str]:
    root = args.home / ".claude" / "hooks"
    problems = []
    digest, problem = served_digest(args.council)
    try:
        held = (root / AGENT_PACKAGE_MARKER).read_text(encoding="utf-8").strip()
    except OSError:
        held = ""
    if problem:
        problems.append(problem)
    elif held != digest or not (root / CONVENTIONS).is_dir():
        problems.append(
            f"the agent's hook package under {root} is {held[:12] or 'absent'}, Council serves {digest[:12]}",
        )
    else:
        problems += program_problems(root, "the agent's log says why ('hook program not installed')")
    servers = _read_json(args.home / "mcp.json").get("mcpServers")
    entry = servers.get("ai-council") if isinstance(servers, dict) else None
    headers = entry.get("headers") if isinstance(entry, dict) else None
    if not isinstance(headers, dict) or not headers.get("Authorization"):
        problems.append(f"the ai-council MCP server has no credential in {args.home}/mcp.json")
    return problems


def report(problems_of: Any, args: argparse.Namespace) -> int:  # noqa: ANN401 — one of the two checks above
    """Print the problems; with ``--wait``, only those still there when the wait ends."""
    deadline = time.monotonic() + args.wait
    problems = problems_of(args)
    while problems and time.monotonic() < deadline:
        time.sleep(min(2.0, max(deadline - time.monotonic(), 0.0)))
        problems = problems_of(args)
    for problem in problems:
        print(problem)
    return 1 if problems else 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Claude Code on the Council host, wired to Council.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("ensure-key", "check-service", "check-agent"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--home", type=Path, required=True, help="the home of the user running claude")
        cmd.add_argument("--council", default="http://127.0.0.1", help="the Council origin, as its nginx serves it")
        cmd.add_argument("--ready-timeout", type=float, default=300 if name == "ensure-key" else 0,
                         help="seconds to keep asking while Council answers that it has not started yet")
        cmd.add_argument("--wait", type=float, default=0, help="seconds a check keeps looking before it reports")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "ensure-key":
            return ensure_key(args)
        return report(service_problems if args.command == "check-service" else agent_problems, args)
    except CouncilError as exc:
        print(f"claude wiring: {exc}", file=sys.stderr)
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
