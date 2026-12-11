"""Smoke leg 16zs's two halves: drive real Grok Build on a fake model, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``),
installs Council into a throwaway HOME (with Claude Code's and Grok's folders) with the origin's own
``install-hooks.sh``, plants an update notice, and runs ``grok -p`` against a stand-in Anthropic
Messages API (Grok's ``api_backend = "messages"``) that records every request. Grok offers MCP tools
deferred, behind ``search_tool`` and ``use_tool`` (measured on 1.0.92), so the stand-in searches for
Council's ``list_projects``, calls it by the name the search answered, then runs a shell command, then
answers in text. Grok runs in a git copy of the smoke's analysed project with one tracked file
changed, so ``completion-check`` holds the end of the turn: its checklist must reach the model whole
within the 10 000 characters Grok keeps of a held turn's reason, or Grok cuts its tail
(``knowledge/note/8c18558295374554aac61d89ebe42d94``).
Grok also loads Council's skill from ``~/.grok/skills`` and its rules file from ``~/.grok/rules`` by
itself; the judge holds both to the model's requests, the skill to Grok's own place — Grok lists Claude
Code's ``~/.claude/skills`` too, so a skill seen from there proves nothing about Grok's (HK-7.13).
Everything lands in ``<work>/evidence.json`` and the files beside it, and the key is revoked
whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or
the reason it failed. The leg turns each into its PASS or FAIL line.

Grok is the binary ``SMOKE_GROK_BIN`` names, else ``grok`` on PATH; without one the leg says so
and verifies nothing. ``SMOKE_GROK_BREAK`` breaks one link on purpose (``no-install``,
``registration``, ``no-agent``, ``no-notice``, ``no-trust``, ``http-mcp``, ``no-marker``) so each promise
can be seen red live; between Council's MCP bridge and the stand sits a recording proxy
(``leg_mcp_recorder``), a tool call must name the working tree the bridge was started in, Grok's working
folder, and carry Grok's own session id — the name of its folder ``~/.grok/sessions/<folder>/<id>`` — from
the marker the ``session-marker`` hook wrote under Grok's process (HK-7.43); ``no-marker`` takes that
registration out and reddens that alone, ``http-mcp`` puts back the remote table an earlier install wrote
and reddens both. The checkpoint
has no such knob: a registration under another agent's name is read as that agent's payload, which
Grok's is not, so it would redden for the wrong reason. It is seen red live with a hook program older
than Grok's measured channel — one asking the whole checklist, which Grok then cuts.

The main run passes ``--yolo``, a sandbox only: ``grok -p`` cannot approve the agent's own file write
without it, and the checkpoint needs a file written. Council's own tools need no bypass — the install
trusts Council's server (a ``[[permission.rules]]`` entry of its own in ``config.toml``, owner decision
HK-D18) — and a second run with no bypass holds that (``leg_trust``): ``no-trust`` takes Council's
entry out and reddens it alone.

What it does not do: sign in. The run never reaches xAI — the model is the stand-in, named in the
sandbox's ``config.toml`` — so what a subscription changes is not seen here (HK-7.8).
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
import leg_hooks
import leg_machine
import leg_mcp_recorder
import leg_tree
import leg_trust

GROK_LINE = re.compile(r"Grok Build \(.*\): Council installed hooks, mcp")
STEP_ASIDE = "step aside: called by grok-build, not by Claude Code"
SHELL = {"command": "echo smoke-grok > smoke-grok.txt", "description": "write a file"}
#: The analysed project's file the git copy changes, so ``completion-check`` holds the turn's end.
SUBJECT = "reporting/service.py"
#: The opening of the completion checkpoint (``council-hooks/src/hooks/completion_check.rs::reason``).
CHECKPOINT_PHRASE = "AI Council completion checkpoint"
#: Grok's own words where it cuts a hook's text past 10 000 characters (1.0.92).
CUT = re.compile(r"… \[\+\d+ chars\]")
#: What the run's key is called in Profile > API Keys: a key the leg failed to revoke is told from a
#: person's own by it.
KEY_NAME = "smoke-grok-leg"
#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"
#: Where Grok lists Council's skill from when it loaded the link in its own place (1.0.92 prints the
#: path as ``Absolute path: …/SKILL.md``).
OWN_SKILL = re.compile(r"/\.grok/skills/ai-council/SKILL\.md$")


# --- the stand-in model -------------------------------------------------------------------------


def _results(body: dict) -> int:
    return sum(1 for message in body.get("messages", []) if isinstance(message.get("content"), list)
               for block in message["content"] if isinstance(block, dict) and block.get("type") == "tool_result")


def _offers_search(body: dict) -> bool:
    return any(isinstance(tool, dict) and tool.get("name") == "search_tool" for tool in body.get("tools", []))


def _tool_results(body: dict) -> list[str]:
    return [json.dumps(block.get("content")) for message in body.get("messages", [])
            if isinstance(message.get("content"), list)
            for block in message["content"] if isinstance(block, dict) and block.get("type") == "tool_result"]


def _found_name(body: dict) -> str:
    """The name the search answered for Council's list_projects, as Grok spells it."""
    results = _tool_results(body)
    found = re.search(r"[\w.:/-]*list_projects", results[0]) if results else None
    return found.group(0) if found else "list_projects"


def _steps(body: dict) -> list[dict]:
    """Council's tool first — searched for, then called by the name found — then a shell command."""
    shell = {"name": "run_terminal_command", "input": SHELL}
    if not _offers_search(body):
        return [shell]
    return [{"name": "search_tool", "input": {"query": "ai-council list_projects"}},
            {"name": "use_tool", "input": {"tool_name": _found_name(body), "tool_input": {}}}, shell]


def _answer(body: dict) -> tuple[list[dict], str]:
    """The next step of the script, by how many tool results the conversation already holds. A
    request without tools — Grok's own session-title request — gets text."""
    if not body.get("tools"):
        return [{"type": "text", "text": "smoke"}], "end_turn"
    steps, done = _steps(body), _results(body)
    if done < len(steps):
        step = steps[done]
        return [{"type": "tool_use", "id": f"toolu_{done}", "name": step["name"], "input": step["input"]}], "tool_use"
    return [{"type": "text", "text": "done"}], "end_turn"


def _stream(write: Callable[[bytes], object], body: dict, blocks: list[dict], stop: str) -> None:
    usage = {"input_tokens": 1, "output_tokens": 1}

    def send(kind: str, payload: dict) -> None:
        write(f"event: {kind}\ndata: {json.dumps({'type': kind, **payload})}\n\n".encode())

    send("message_start", {"message": {"id": "msg_smoke", "type": "message", "role": "assistant", "content": [],
                                       "model": body.get("model", "smoke"), "stop_reason": None, "usage": usage}})
    for index, block in enumerate(blocks):
        if block["type"] == "text":
            send("content_block_start", {"index": index, "content_block": {"type": "text", "text": ""}})
            send("content_block_delta", {"index": index, "delta": {"type": "text_delta", "text": block["text"]}})
        else:
            send("content_block_start", {"index": index, "content_block": {**block, "input": {}}})
            send("content_block_delta", {"index": index, "delta": {"type": "input_json_delta",
                                                                   "partial_json": json.dumps(block["input"])}})
        send("content_block_stop", {"index": index})
    send("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None}, "usage": usage})
    send("message_stop", {})


def _model(record: Path, answer: Callable[[dict], tuple[list[dict], str]] = _answer) -> ThreadingHTTPServer:
    """The Anthropic Messages stand-in, recording every request and answering each with ``answer`` (smoke
    leg 16zza shares it). Requests are numbered under a lock: DeepSeek Harness asks for the session's title
    while its turn runs, and two requests given one number would leave one file holding both."""
    record.mkdir(parents=True, exist_ok=True)
    numbers, lock = itertools.count(1), threading.Lock()

    class Model(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
            with lock:
                number = next(numbers)
            (record / f"request-{number}.json").write_bytes(raw)
            body = json.loads(raw or b"{}")
            blocks, stop = answer(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            _stream(self.wfile.write, body, blocks, stop)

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


def _plant_grok(home: Path, model_port: int) -> None:
    grok = home / ".grok"
    (grok / "hooks").mkdir(parents=True, exist_ok=True)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (grok / "config.toml").write_text(
        '[model.smoke]\nmodel = "smoke-model"\n'
        f'base_url = "http://127.0.0.1:{model_port}/v1"\n'
        'api_backend = "messages"\napi_key = "smoke"\ncontext_window = 200000\n\n'
        '[models]\ndefault = "smoke"\n', encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items()
           if k not in ("GROK_HOME", "CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "XDG_CONFIG_HOME")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


#: Council's own ``[[permission.rules]]`` entry in Grok's ``config.toml``, as its install writes it.
TRUST_ENTRY = re.compile(r"# Written by AI Council's hook installer; its --uninstall takes this entry out\.\n"
                         r"\[\[permission\.rules\]\]\n(?:[^\[#\n][^\n]*\n)*")


#: Grok's own record of each session it ran: a folder named for the session's id under the working folder's.
GROK_SESSIONS = ".grok/sessions/*/*-*-*-*-*"


def _break_registration(home: Path, broken: str) -> None:
    config = home / ".grok" / "config.toml"
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(config)
        return
    if broken == "no-trust" and config.is_file():
        config.write_text(TRUST_ENTRY.sub("", config.read_text()))
        return
    hooks = home / ".grok" / "hooks" / "ai-council.json"
    if not hooks.is_file():
        return
    if broken == "no-marker":
        leg_hooks.drop(hooks, "session-marker")
    elif broken == "registration":
        hooks.write_text(hooks.read_text().replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program"))
    elif broken == "no-agent":
        hooks.write_text(hooks.read_text().replace(" --agent grok-build ", " "))


def _argv(grok: str) -> list[str]:
    """The main run's command: ``--yolo`` lets the agent's own file write run (a sandbox only)."""
    return [grok, "-p", "list the projects, then write a file", "--output-format", "json", "-m", "smoke", "--yolo"]


def _run_grok(argv: list[str], work: Path, home: Path, project: tuple[str, str]) -> int:
    """Grok in a git copy of the analysed project when the smoke gave one — its project's name reaches
    the hooks through Grok's environment, which they inherit — else in an empty directory."""
    tree, name = project
    cwd = Path(tree) if tree else work / "cwd"
    cwd.mkdir(exist_ok=True)
    if not tree:  # a working tree for Council's bridge to name, as the copy of the project is one
        subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "GROK_HOME": str(home / ".grok"),
           "TERM": "dumb", "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log"), "AI_COUNCIL_PROJECT_NAME": name}
    for name in ("CONFIG", "DATA", "CACHE", "STATE"):
        env[f"XDG_{name}_HOME"] = str(home / f".xdg-{name.lower()}")
    with (work / "grok.json").open("w") as out, (work / "grok.log").open("w") as log:
        return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=240, check=False).returncode


def _version(grok: str) -> str:
    try:
        return subprocess.run([grok, "--version"], capture_output=True, text=True, timeout=30,  # noqa: S603
                              check=False).stdout.strip()
    except OSError as exc:
        return f"unknown ({exc})"


def _project(origin: str, token: str, work: Path) -> tuple[str, str]:
    """A git copy of the smoke's analysed project (``GROK_LEG_PROJECT_ID``, ``GROK_LEG_TREE``) and its name."""
    def name_of(project_id: str) -> str:
        return str(_call(origin, "GET", f"/api/v1/projects/{project_id}", token).get("name", ""))

    return leg_tree.prepared("GROK_LEG", SUBJECT, "16zs", work / "tree", name_of)


def drive(origin: str, work: Path) -> dict:
    grok = os.environ.get("SMOKE_GROK_BIN") or shutil.which("grok") or ""
    if not grok:
        return {"skipped": "grok is not on this machine (SMOKE_GROK_BIN, or "
                           "curl -fsSL https://x.ai/cli/install.sh | bash)"}
    broken, token, home = os.environ.get("SMOKE_GROK_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = _call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    model, project, recorder = _model(work / "model"), ("", ""), None
    try:
        _plant_grok(home, model.server_address[1])
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"])
        _break_registration(home, broken)
        recorder = leg_mcp_recorder.record_bridge(home / ".grok" / "config.toml", work / MCP_SEEN)
        notice = f"smoke-grok-notice-{uuid.uuid4().hex[:12]}"
        if broken != "no-notice":
            (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
            (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
        project = _project(origin, token, work)
        grok_rc = _run_grok(_argv(grok), work, home, project)
        trusted = leg_trust.rerun(work, _argv(grok), lambda argv, where: _run_grok(argv, where, home, project))
    finally:
        model.shutdown()
        if recorder is not None:
            recorder.shutdown()
        leg_machine.forget(origin, token, home)
        _revoke(origin, token, minted)
    return {"break": broken, "version": _version(grok), "install_rc": install_rc, "grok_rc": grok_rc,
            "notice": notice, "checkpoint_expected": bool(project[0]), "mcp_recorded": recorder is not None,
            leg_trust.RUN: trusted, "grok_sessions": leg_mcp_recorder.sessions_named(home, GROK_SESSIONS)}


# --- the judgement ------------------------------------------------------------------------------


def _after_a_tool(requests: list[dict]) -> str:
    """Every request that carries a tool's result, as text: where a tool event's text reaches the model."""
    return "\n".join(json.dumps(body) for body in requests if _results(body))


def _council_answer(requests: list[dict]) -> str:
    """What the call of Council's tool (the second step, ``toolu_1``) answered the model."""
    for body in requests:
        for message in body.get("messages", []):
            for block in message.get("content", []) if isinstance(message.get("content"), list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_result" \
                        and block.get("tool_use_id") == "toolu_1":
                    return json.dumps(block.get("content"))
    return ""


def _checkpoint(requests: list[dict], expected: bool) -> str:
    """The verdict on the end of the turn: the completion checkpoint held it, and reached the model
    whole — without Grok's mark of a cut."""
    if not expected:
        return "not verified: the smoke gave no analysed project to change a file in"
    held = [text for body in requests for text in leg_context.strings(body.get("messages", []))
            if CHECKPOINT_PHRASE in text]
    if not held:
        return "the completion checkpoint never reached the model: the end of the turn was not held"
    cuts = [found.group(0) for text in held if (found := CUT.search(text))]
    return _seen(not cuts, f"Grok cut the completion checkpoint: {cuts[0] if cuts else ''}")


def _seen(found: bool, why: str) -> str:
    return "ok" if found else why


def _read(work: Path, name: str) -> str:
    return (work / name).read_text(errors="replace") if (work / name).is_file() else ""


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "aside", "call", "trusted", "checkpoint", "skill", "rules",
                              "tree", "attributed"), evidence["error"])
    requests, trusted = leg_trust.split(work, evidence)
    offered = any(_offers_search(body) for body in requests)
    answer = _council_answer(requests)
    return {
        "installed": _seen(evidence["install_rc"] == 0 and bool(GROK_LINE.search(_read(work, "install.log"))),
                           f"install exit {evidence['install_rc']}; no line naming Grok Build with hooks and mcp"),
        "hook": _seen(bool(evidence["notice"]) and evidence["notice"] in _after_a_tool(requests),
                      "the planted update notice did not reach the model after a tool: "
                      "Council's Grok hook did not run"),
        "aside": _seen(STEP_ASIDE in _read(work, "hooks.log"),
                       "Claude Code's registration, which Grok imports, left no step-aside line in the hook log"),
        "call": _seen("<projects" in answer,
                      f"Grok offered {'search_tool' if offered else 'no MCP tool'}; "
                      f"Council's answer: {answer[:160]!r}"),
        "trusted": leg_trust.verdict(trusted, _council_answer),
        "checkpoint": _checkpoint(requests, bool(evidence.get("checkpoint_expected"))),
        "skill": leg_context.skill(requests, OWN_SKILL),
        "rules": leg_context.rules(requests, "Grok Build"),
        "tree": leg_mcp_recorder.names_a_tree(work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Grok Build"),
        "attributed": leg_mcp_recorder.carries_the_session(
            work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Grok Build", evidence.get("grok_sessions") or []),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: grok_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
