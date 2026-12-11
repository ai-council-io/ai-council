"""Smoke leg 16zt's two halves: drive real Hermes Agent on a fake model, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), plants a
Hermes ``config.yaml`` naming a stand-in model, installs Council into that throwaway HOME (with Claude
Code's folder too) with the origin's own ``install-hooks.sh``, plants an update notice, and runs
``hermes --accept-hooks chat -q … --oneshot`` against a stand-in OpenAI Chat Completions API that
records every request. The stand-in calls Council's ``list_projects`` — directly when Hermes lists it,
else through ``tool_search`` and ``tool_call``, as Hermes offers tools it loads on demand — then a shell
command, then answers in text. Hermes lists Council's skill (``~/.hermes/skills``) to the model by
itself; the judge holds it to the requests. Hermes reads no rules file Council could write — its one
user-level file, ``SOUL.md``, is the agent's identity — so there is no rules marker (HK-7.13).
After the run the drive waits for the self-update hook's status: the session's start checks the install
against the origin it was just taken from, so the verdict is known in advance — ``up-to-date`` (HK-7.34).
Everything lands in ``<work>/evidence.json`` and the files beside it, and the key is revoked whatever
happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

Hermes is the program ``SMOKE_HERMES_BIN`` names, else ``hermes`` on PATH; without one the leg says so
and verifies nothing. ``SMOKE_HERMES_BREAK`` breaks one link on purpose (``no-install``,
``registration``, ``no-agent``, ``no-notice``) so each promise can be seen red live.

What it does not do: approve the hook the way a person does. Hermes runs a new hook only once a person
approves it; the run passes ``--accept-hooks`` — a sandbox only, never on a person's machine — and the
leg checks instead that the installer SAID the approval is needed. Nor sign in: the model is the stand-in.
Tool calls are not approved for it: ``hermes chat -q`` calls Council's tools without asking (measured on
0.23.3, HK-7.26), so the leg runs it as a person does.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import leg_context
import leg_evidence
import leg_machine

HERMES_LINE = re.compile(r"Hermes Agent \(.*\): Council installed hooks, mcp, skill")
APPROVAL = "Hermes runs each of them only once you approve it"
SHELL = {"command": "echo smoke-hermes > smoke-hermes.txt"}
#: What the run's key is called in Profile > API Keys: a key the leg failed to revoke is told from a
#: person's own by it.
KEY_NAME = "smoke-hermes-leg"
#: Where the self-update hook writes its verdict, under the run's HOME, and how long its detached check
#: is waited for: the hook leaves at once and the copy writes the status afterwards (HK-7.34).
SELF_UPDATE_STATUS = Path(".claude") / "hooks" / ".self-update-status"
SELF_UPDATE_WAIT_S = 15


# --- the stand-in model -------------------------------------------------------------------------


def _tool_names(body: dict) -> list[str]:
    return [str(tool.get("function", {}).get("name", "")) for tool in body.get("tools", []) if isinstance(tool, dict)]


def _results(body: dict) -> list[str]:
    return [str(m.get("content")) for m in body.get("messages", []) if m.get("role") == "tool"]


def _found_name(body: dict) -> str:
    found = re.search(r"[\w.:/-]*list_projects", _results(body)[0]) if _results(body) else None
    return found.group(0) if found else "list_projects"


def _steps(body: dict) -> list[dict]:
    """Council's tool first — called directly, or searched for and called by the name found — then a
    shell command."""
    shell = {"name": "terminal", "input": SHELL}
    direct = next((name for name in _tool_names(body) if name.endswith("list_projects")), "")
    if direct:
        return [{"name": direct, "input": {}}, shell]
    if "tool_search" not in _tool_names(body):
        return [shell]
    return [{"name": "tool_search", "input": {"queries": ["ai-council list projects"]}},
            {"name": "tool_call", "input": {"calls": [{"name": _found_name(body), "arguments": {}}]}}, shell]


def _answer(body: dict) -> dict:
    """The next step, by how many tool results the conversation holds; text for a request without tools."""
    if not body.get("tools"):
        return {"role": "assistant", "content": "smoke"}
    steps, done = _steps(body), len(_results(body))
    if done >= len(steps):
        return {"role": "assistant", "content": "done"}
    step = steps[done]
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": f"call_{done}", "type": "function",
        "function": {"name": step["name"], "arguments": json.dumps(step["input"])}}]}


def _stream(write: Callable[[bytes], object], body: dict, message: dict) -> None:
    def chunk(delta: dict, finish: str | None = None) -> None:
        payload = {"id": "chatcmpl-smoke", "object": "chat.completion.chunk", "created": int(time.time()),
                   "model": body.get("model", "smoke"),
                   "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        if finish:
            payload["usage"] = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        write(f"data: {json.dumps(payload)}\n\n".encode())

    if "tool_calls" in message:
        call = message["tool_calls"][0]
        if message.get("content"):
            chunk({"role": "assistant", "content": message["content"]})
        chunk({"role": "assistant", "tool_calls": [{"index": 0, "id": call["id"], "type": "function",
                                                    "function": {"name": call["function"]["name"], "arguments": ""}}]})
        chunk({"tool_calls": [{"index": 0, "function": {"arguments": call["function"]["arguments"]}}]})
        chunk({}, "tool_calls")
    else:
        chunk({"role": "assistant", "content": message["content"]})
        chunk({}, "stop")
    write(b"data: [DONE]\n\n")


def _send_json(handler: BaseHTTPRequestHandler, doc: dict) -> None:
    data = json.dumps(doc).encode()
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def _completion(body: dict, message: dict) -> dict:
    """The whole answer, for a request that did not ask for a stream."""
    return {"id": "chatcmpl-smoke", "object": "chat.completion", "created": int(time.time()),
            "model": body.get("model", "smoke"),
            "choices": [{"index": 0, "message": message,
                         "finish_reason": "tool_calls" if "tool_calls" in message else "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


#: What the stand-in answers a request for its models with, unless a leg names its own listing.
MODEL_LISTING = {"object": "list", "data": [{"id": "smoke-model", "object": "model"}]}


def _model(record: Path, answer: Callable[[dict], dict] = _answer,
           listing: dict = MODEL_LISTING) -> ThreadingHTTPServer:
    """The stand-in, recording every request and answering each with ``answer`` (smoke leg 16zu shares it),
    and any request for its models with ``listing``.

    Requests are numbered under a lock: an agent that asks the model several things at once (oh-my-pi does)
    would otherwise get two requests one number, and one file would hold both.
    """
    record.mkdir(parents=True, exist_ok=True)
    numbers, lock = itertools.count(1), threading.Lock()

    class Model(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — the stdlib's name; model listings
            _send_json(self, listing)

        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
            with lock:
                number = next(numbers)
            (record / f"request-{number}.json").write_bytes(raw)
            body = json.loads(raw or b"{}")
            message = answer(body)
            if not body.get("stream"):
                _send_json(self, _completion(body, message))
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            _stream(self.wfile.write, body, message)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's own parameter name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# --- the origin ---------------------------------------------------------------------------------


def _call(origin: str, method: str, path: str, token: str) -> dict:
    request = urllib.request.Request(f"{origin}{path}", method=method, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310 — the smoke's own origin
        text = answer.read().decode()
    return json.loads(text) if text else {}


def _revoke(origin: str, token: str, key: dict) -> None:
    """Revoke the run's key, asking again while the stand answers 5xx; a key still active after that
    is named in the error rather than left behind silently."""
    for attempt in range(6):
        try:
            _call(origin, "DELETE", f"/api/v1/profile/api-keys/{key['id']}", token)
            return
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 5:
                raise RuntimeError(f"the key {key.get('key_prefix', key['id'])} minted for this run is still "
                                   f"active: revoking it answered {exc.code}") from exc
        time.sleep(5)


# --- the drive ----------------------------------------------------------------------------------


def _plant_hermes(home: Path, model_port: int) -> None:
    (home / ".hermes").mkdir(parents=True, exist_ok=True)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".hermes" / "config.yaml").write_text(
        f'model:\n  provider: custom\n  base_url: "http://127.0.0.1:{model_port}/v1"\n'
        '  default: smoke-model\n  api_key: smoke\n', encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items() if k not in ("HERMES_HOME", "CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    config = home / ".hermes" / "config.yaml"
    if not config.is_file():
        return
    if broken == "registration":
        text = config.read_text()
        config.write_text(text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program"))
    elif broken == "no-agent":
        config.write_text(config.read_text().replace(" --agent hermes ", " "))


def _run_hermes(hermes: str, work: Path, home: Path) -> int:
    (work / "cwd").mkdir(exist_ok=True)
    path = f"{Path(hermes).parent}:{os.environ.get('PATH', '/usr/bin:/bin')}"
    env = {"PATH": path, "HOME": str(home), "TERM": "dumb", "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}
    argv = [hermes, "--accept-hooks", "chat", "-q", "list the projects, then write a file", "--oneshot", "-Q"]
    with (work / "hermes.out").open("w") as out, (work / "hermes.log").open("w") as log:
        return subprocess.run(argv, cwd=str(work / "cwd"), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=300, check=False).returncode


def self_update_status(home: Path) -> str:
    """The self-update verdict line the run left, waited for: a detached copy writes it after the hook."""
    status = home / SELF_UPDATE_STATUS
    deadline = time.monotonic() + SELF_UPDATE_WAIT_S
    while time.monotonic() < deadline:
        said = status.read_text(errors="replace") if status.is_file() else ""
        if "verdict=" in said:
            return said.strip()
        time.sleep(0.2)
    return ""


def self_update_verdict(evidence: dict) -> str:
    """``ok`` when the agent's session start checked the install against the stand it came from."""
    said = str(evidence.get("self_update", ""))
    return _seen("verdict=up-to-date" in said,
                 f"the install was not checked for a newer version at the session's start: {said or 'no status'!r}")


def _version(hermes: str) -> str:
    try:
        out = subprocess.run([hermes, "--version"], capture_output=True, text=True, timeout=60,  # noqa: S603
                             check=False).stdout
        return out.splitlines()[0].strip() if out.strip() else "unknown"
    except OSError as exc:
        return f"unknown ({exc})"


def drive(origin: str, work: Path) -> dict:
    hermes = os.environ.get("SMOKE_HERMES_BIN") or shutil.which("hermes") or ""
    if not hermes:
        return {"skipped": "hermes is not on this machine (SMOKE_HERMES_BIN)"}
    broken, token, home = os.environ.get("SMOKE_HERMES_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = _call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    model = _model(work / "model")
    try:
        _plant_hermes(home, model.server_address[1])
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"])
        _break_registration(home, broken)
        notice = f"smoke-hermes-notice-{uuid.uuid4().hex[:12]}"
        if broken != "no-notice":
            (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
            (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
        hermes_rc = _run_hermes(hermes, work, home)
        self_update = self_update_status(home)
    finally:
        model.shutdown()
        leg_machine.forget(origin, token, home)
        _revoke(origin, token, minted)
    return {"break": broken, "version": _version(hermes), "install_rc": install_rc, "hermes_rc": hermes_rc,
            "notice": notice, "self_update": self_update}


# --- the judgement ------------------------------------------------------------------------------


def _requests(work: Path) -> list[dict]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}") for p in files]


def _seen(found: bool, why: str) -> str:
    return "ok" if found else why


def _read(work: Path, name: str) -> str:
    return (work / name).read_text(errors="replace") if (work / name).is_file() else ""


def _council_answer(requests: list[dict]) -> str:
    """Every tool result the model was handed, joined: Council's answer is among them when it ran."""
    return "\n".join(result for body in requests for result in _results(body))


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "approval", "hook", "call", "skill", "self_update"), evidence["error"])
    requests, log = _requests(work), _read(work, "install.log")
    answer = _council_answer(requests)
    return {
        "installed": _seen(evidence["install_rc"] == 0 and bool(HERMES_LINE.search(log)),
                           f"install exit {evidence['install_rc']}; "
                           "no line naming Hermes Agent with hooks, mcp, skill"),
        "approval": _seen(APPROVAL in log, "the install did not say that Hermes asks the person to approve its hooks"),
        "hook": _seen(bool(evidence["notice"]) and any(evidence["notice"] in json.dumps(body) for body in requests),
                      "the planted update notice did not reach the model: Council's Hermes hook did not run"),
        "call": _seen("<projects" in answer, f"Council's list_projects did not answer the model: {answer[:160]!r}"),
        "skill": leg_context.skill(requests, None),
        "self_update": self_update_verdict(evidence),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: hermes_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
