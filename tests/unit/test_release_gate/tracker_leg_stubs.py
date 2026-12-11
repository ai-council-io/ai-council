"""The offline stand a tracker leg (17g GitHub, 17h Jira) is driven against.

A tracker leg is ``source``-d under the smoke's ``set -euo pipefail`` against two stubs that stand
in for the TRANSPORT and the containers only:

* a stub API (each leg's test brings its own) that reads the leg's scripted tracker through the
  PRODUCT's adapter, ``build_adapter`` and its outbound guard included;
* the stub ``docker`` here, which keeps ticketing-service's state — its allowlist, its configuration
  hash, its container id — in a file, so recreating it with a value is what changes that value, and
  the stub API's guard refuses the scripted tracker until the leg has opened it. Its answer to
  ``temporal workflow result`` asks the stub API to sync the binding the workflow input names.

The worlds a ``mode`` breaks the stand in, shared by both legs: ``old-orchestrator`` (the sweep
takes no named bindings), ``sweep-fails``, ``open-refused`` / ``open-not-taken`` (the first recreate),
``restore-fails`` / ``restore-not-taken`` (the second). Everything else is the stub API's.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import textwrap
import time
from hashlib import sha256
from pathlib import Path
from typing import Any

from tests.free_port import free_port

REPO = Path(__file__).resolve().parents[3]
OPERATOR = "operator-token"
VAR = "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"

STUB_DOCKER = r'''#!/usr/bin/env python3
import hashlib, json, os, sys, urllib.request

STATE = os.environ["STUB_DOCKER_STATE"]
MODE = os.environ["STUB_MODE"]
VAR = "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"
args = sys.argv[1:]
with open(STATE) as fh:
    state = json.load(fh)


def save():
    with open(STATE, "w") as fh:
        json.dump(state, fh)


def config_hash(env):
    return hashlib.sha256(("ticketing|" + env).encode()).hexdigest()


record = list(args)
if args[:1] == ["compose"]:
    record.append(f"{VAR}={os.environ.get(VAR, '<unset>')}")
state["calls"].append(record)
save()
ticketing = state["containers"].get("ticketing-service", "")

if args[:1] == ["ps"]:
    wanted = next((a.rsplit("=", 1)[1] for a in args if a.startswith("label=com.docker.compose.service=")), "")
    print(state["containers"].get(wanted, ""))
elif args[:1] == ["exec"]:
    cid, command = args[1], args[2:]
    if command[:2] == ["getent", "hosts"]:
        if cid not in state["resolves"]:
            sys.exit(2)
        print("172.30.0.1       host.docker.internal")
    elif command[:1] == ["printenv"]:
        if cid != ticketing or state["ticketing_env"] is None:
            sys.exit(1)
        print(state["ticketing_env"])
    elif command[:2] == ["python", "-c"]:
        print("ai-council-orchestrator " + ("False" if MODE == "old-orchestrator" else "True"))
    elif command[:1] == ["temporal"] and "start" in command:
        workflow_id = command[command.index("--workflow-id") + 1]
        state.setdefault("workflow_inputs", {})[workflow_id] = json.loads(command[command.index("--input") + 1])
        state["workflow_input"] = state["workflow_inputs"][workflow_id]
        state["workflow_id"] = workflow_id
        save()
        print("Running execution: " + workflow_id)
    elif command[:1] == ["temporal"] and "result" in command:
        if MODE == "sweep-fails":
            print(json.dumps({"status": "FAILED", "closeEvent": {"workflowExecutionFailedEventAttributes": {
                "failure": {"message": "ticket-source binding has no owner to read the tracker as"}}}}))
            sys.exit(1)
        workflow_id = command[command.index("--workflow-id") + 1]
        request = urllib.request.Request(
            os.environ["STUB_API"] + "/_stub/sweep", method="POST",
            data=json.dumps(state["workflow_inputs"][workflow_id]).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=60) as answer:
            print(json.dumps({"status": "COMPLETED", "result": json.loads(answer.read())}))
    else:
        sys.exit(2)
elif args[:1] == ["inspect"]:
    template = args[args.index("-f") + 1]
    labels = {
        "com.docker.compose.project": "ai-council",
        "com.docker.compose.project.config_files": (
            "/stub/infrastructure/docker-compose.yml,/stub/infrastructure/docker-compose.override.yml"
        ),
        "com.docker.compose.project.working_dir": "/stub/infrastructure",
        "com.docker.compose.config-hash": state["label_hash"],
    }
    label = next((key for key in labels if f'"{key}"' in template), None)
    if label:
        print(labels[label])
    elif "NetworkSettings" in template:
        print("172.30.0.9 ")
    elif template == "{{.Image}}":
        print(state["image"])
    elif template == "{{.Config.Image}}":
        print("ai-council-ticketing-service")
    else:
        sys.exit(2)
elif args[:2] == ["image", "inspect"]:
    print(state["tagged"])
elif args[:1] == ["compose"]:
    env = os.environ.get(VAR, "")
    if "config" in args and "--hash" in args:
        print("ticketing-service " + config_hash(env))
    elif "up" in args:
        state["ups"] += 1
        save()
        if (MODE == "open-refused" and state["ups"] == 1) or (MODE == "restore-fails" and state["ups"] == 2):
            print("Error response from daemon: scripted refusal", file=sys.stderr)
            sys.exit(1)
        new = f"tick-{state['ups']}"
        state["containers"]["ticketing-service"] = new
        state["resolves"].append(new)
        if not ((MODE == "open-not-taken" and state["ups"] == 1)
                or (MODE == "restore-not-taken" and state["ups"] == 2)):
            state["ticketing_env"] = env
            state["label_hash"] = config_hash(env)
        save()
        print(" Container ai-council-ticketing-service-1  Recreated", file=sys.stderr)
    else:
        sys.exit(2)
elif args[:1] == ["logs"]:
    print("INFO:ai_council_shared.grpc_server:gRPC server started on 0.0.0.0:50063")
else:
    sys.exit(2)
'''


def config_hash(env: str) -> str:
    return sha256(("ticketing|" + env).encode()).hexdigest()


class TrackerWorld:
    """One offline stand: the stub API on a free port, the stub docker first on PATH.

    ``leg`` is the leg file, ``call`` its function, ``settings`` the variables the smoke would set
    for it (timeouts, the scripted tracker's port — ``fake_port`` is free and named here).
    """

    def __init__(  # noqa: PLR0913 — one stand, described once
        self, root: Path, mode: str, *, stub_api: str, leg: Path, call: str,
        settings: dict[str, str], prior: str | None = "", **state: Any,  # noqa: ANN401
    ) -> None:
        self.root = root
        self.leg = leg
        self.call = call
        self.calls = root / "calls.jsonl"
        self.docker_state = root / "docker.json"
        self.api_port = free_port()
        self.fake_port = free_port()
        self.settings = {k: v.format(fake_port=self.fake_port) for k, v in settings.items()}
        self.docker_state.write_text(json.dumps({
            "ticketing_env": prior,
            "label_hash": config_hash(prior or ""),
            "image": "sha256:" + "a" * 64,
            "tagged": "sha256:" + "a" * 64,
            "containers": {"ticketing-service": "tick-0", "orchestrator": "orch-0", "temporal": "temporal-0"},
            "resolves": ["tick-0"],
            "ups": 0,
            "calls": [],
            **state,
        }))
        (root / "stub_api.py").write_text(stub_api)
        self.env = {
            **os.environ,
            "STUB_MODE": mode,
            "STUB_CALLS": str(self.calls),
            "STUB_DOCKER_STATE": str(self.docker_state),
            "STUB_API": f"http://127.0.0.1:{self.api_port}",
        }
        self.api = subprocess.Popen(  # noqa: S603 — fixed argv
            [sys.executable, str(root / "stub_api.py"), str(self.api_port)],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        assert self.api.stdout is not None
        assert self.api.stdout.readline().strip() == "listening"
        bin_dir = root / "bin"
        bin_dir.mkdir()
        docker = bin_dir / "docker"
        docker.write_text(STUB_DOCKER)
        docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
        self.env["PATH"] = f"{bin_dir}{os.pathsep}{os.environ['PATH']}"

    def run(self, **overrides: str) -> str:
        settings = "\n".join(f"{k}={v}" for k, v in self.settings.items())
        driver = self.root / "driver.sh"
        driver.write_text(textwrap.dedent(f"""\
            set -euo pipefail
            PASS=0; FAIL=0; WARN=0; ERRORS=""
            SCRIPT_DIR={REPO / "scripts" / "internal"}
            BASE=http://127.0.0.1:{self.api_port}
            AUTH="Authorization: Bearer {OPERATOR}"
            SMOKE_POLL_INTERVAL=0
        """) + settings + textwrap.dedent(f"""
            c() {{ shift; echo "$*"; }}
            warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
            smoke_curl() {{ curl -H "$AUTH" "$@"; }}
            source {self.leg}
            {self.call}
            echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
        """))
        env = {**self.env, **overrides}
        proc = subprocess.run(  # noqa: S603 — fixed argv
            ["/bin/bash", str(driver)], capture_output=True, text=True, timeout=240,
            check=False, env=env,
        )
        return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"

    def recorded(self) -> list[dict[str, Any]]:
        if not self.calls.exists():
            return []
        return [json.loads(line) for line in self.calls.read_text().splitlines()]

    def docker(self) -> dict[str, Any]:
        state: dict[str, Any] = json.loads(self.docker_state.read_text())
        return state

    def ups(self) -> list[str]:
        """The allowlist each ``docker compose … up`` was given, in order."""
        return [
            str(call[-1]).partition("=")[2] for call in self.docker()["calls"]
            if call[:1] == ["compose"] and "up" in call
        ]

    def close(self) -> None:
        self.api.terminate()
        self.api.wait(timeout=10)


def fake_is_down(port: int) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) != 0:
                return True
        time.sleep(0.1)
    return False
