"""Smoke leg 16zz: drive real Crush on a fake OpenAI-compatible model, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), sets Crush's
model to a stand-in in a throwaway HOME (with Claude Code's folder too), installs Council there with the
origin's own ``install-hooks.sh``, plants an update notice, and runs ``crush run`` against the
stand-in, which records every request (``hermes_leg._model``). The stand-in calls Council's
``list_projects`` by the name Crush lists it under (``mcp_ai-council_list_projects``), then a shell
command, then answers in text. Crush appends a tool hook's text to the tool's answer, so the update notice
must reach the model in a tool result. Crush loads Council's skill (``~/.config/crush/skills``) and its
block in ``~/.config/crush/CRUSH.md`` by itself; the judge holds both to the model's requests.
Everything lands in ``<work>/evidence.json`` and the files beside it, and the key is revoked whatever
happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

Crush is the program ``SMOKE_CRUSH_BIN`` names, else ``crush`` on PATH; without one the leg says so and
verifies nothing. ``SMOKE_CRUSH_BREAK`` breaks one link on purpose (``no-install``, ``registration``,
``no-agent``, ``no-notice``, ``http-mcp``, ``no-marker``) so each promise can be seen red live. Crush reaches
Council through the hook program's MCP bridge, which it starts in its working folder (measured on 0.104.0,
HK-7.43): a recording proxy stands between the bridge and the stand (``leg_mcp_recorder``), a tool call
must name the working tree Crush runs in — a git folder of its own — and carry Crush's own session id — one
of its ``sessions`` table in ``<folder>/.crush/crush.db`` — from the marker the ``session-marker`` hook wrote
under Crush's process; ``no-marker`` takes that registration out and reddens that alone, ``http-mcp`` puts
back the remote entry an earlier install wrote and reddens both.

What it does not do: hold the end of a turn or deliver rules with a prompt — Crush only observes both
(measured on 0.104.0, HK-7.17), so there is no marker to claim it; or sign in — the model is the
stand-in's. Nor skip Crush's permission prompts: ``crush run`` calls Council's tools without asking
(measured on 0.104.0, HK-7.26), so the leg runs it as a person does.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import urllib.request
import uuid
from contextlib import closing
from http.server import ThreadingHTTPServer
from pathlib import Path

import hermes_leg
import leg_context
import leg_evidence
import leg_hooks
import leg_machine
import leg_mcp_recorder

REPORTED = re.compile(r"(?m)^\s*- Crush \(.*\): Council installed hooks, mcp, skill, rules")
SHELL = {"command": "echo smoke-crush > smoke-crush.txt", "description": "smoke"}
KEY_NAME = "smoke-crush-leg"
#: Crush 0.104.0 lists a skill with ``<location>…/SKILL.md</location>``.
OWN_SKILL = re.compile(r"/\.config/crush/skills/ai-council/SKILL\.md")
RULES_NAME = "Crush"
MODEL = {"id": "smoke-model", "name": "smoke-model", "context_window": 128000, "default_max_tokens": 4096}


def _answer(body: dict) -> dict:
    """Council's tool by the name Crush lists, then a shell command, then text."""
    if not body.get("tools"):
        return {"role": "assistant", "content": "smoke"}
    council = next((name for name in hermes_leg._tool_names(body) if name.endswith("list_projects")), "")
    steps = ([(council, {})] if council else []) + [("bash", SHELL)]
    done = len(hermes_leg._results(body))
    if done >= len(steps):
        return {"role": "assistant", "content": "done"}
    name, args = steps[done]
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": f"call_{done}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def _plant(home: Path, port: int) -> None:
    """Crush's model, as the person would have set it up before Council came."""
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    config = home / ".config" / "crush" / "crush.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    provider = {"type": "openai-compat", "base_url": f"http://127.0.0.1:{port}/v1", "api_key": "smoke",
                "models": [MODEL]}
    config.write_text(json.dumps({
        "providers": {"smoke": provider},
        "models": {"large": {"model": "smoke-model", "provider": "smoke"},
                   "small": {"model": "smoke-model", "provider": "smoke"}},
        "options": {"disable_provider_auto_update": True},
    }, indent=2) + "\n", encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "XDG_CONFIG_HOME", "XDG_DATA_HOME")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    config = home / ".config" / "crush" / "crush.json"
    if broken == "no-marker" and config.is_file():
        leg_hooks.drop(config, "session-marker")
        return
    if broken not in ("registration", "no-agent") or not config.is_file():
        return
    text = config.read_text(encoding="utf-8")
    if broken == "registration":
        text = text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
    else:
        text = text.replace(" --agent crush ", " ")
    config.write_text(text, encoding="utf-8")


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-crush-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"


def _bridge(work: Path, home: Path, broken: str) -> ThreadingHTTPServer | None:
    config = home / ".config" / "crush" / "crush.json"
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(config, key="mcp", url_key="url", remote={"type": "http"})
    return leg_mcp_recorder.record_bridge(config, work / MCP_SEEN, key="mcp")


def _run_crush(crush: str, work: Path, home: Path) -> int:
    cwd = work / "cwd"
    cwd.mkdir(exist_ok=True)
    # a working tree for Council's bridge to name, as a person's project is one
    subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
           "CRUSH_CLIENT_SERVER": "0", "CRUSH_DISABLE_PROVIDER_AUTO_UPDATE": "1", "CRUSH_DISABLE_METRICS": "1",
           "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}
    argv = [crush, "run", "-q", "list the projects, then write a file"]
    with (work / "crush.out").open("w") as out, (work / "crush.log").open("w") as log:
        return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=300, check=False).returncode


def drive(origin: str, work: Path) -> dict:
    crush = os.environ.get("SMOKE_CRUSH_BIN") or shutil.which("crush") or ""
    if not crush:
        return {"skipped": "crush is not on this machine (SMOKE_CRUSH_BIN)"}
    broken, token, home = os.environ.get("SMOKE_CRUSH_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    model = hermes_leg._model(work / "model", _answer)
    try:
        _plant(home, model.server_address[1])
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"])
        _break_registration(home, broken)
        notice = _plant_notice(home, broken)
        recorder = _bridge(work, home, broken)
        try:
            crush_rc = _run_crush(crush, work, home)
        finally:
            if recorder:
                recorder.shutdown()
    finally:
        model.shutdown()
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": hermes_leg._version(crush), "install_rc": install_rc,
            "crush_rc": crush_rc, "notice": notice, "mcp_recorded": recorder is not None,
            "crush_sessions": _sessions(work / "cwd" / ".crush" / "crush.db")}


def _sessions(database: Path) -> list[str]:
    """Crush's own ids of the sessions it ran in its working folder: its ``sessions`` table."""
    if not database.is_file():
        return []
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:
        return sorted(row[0] for row in db.execute("SELECT id FROM sessions"))


def _requests(work: Path) -> list[dict]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}") for p in files]


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "call", "skill", "rules", "tree", "attributed"), evidence["error"])
    requests, log = _requests(work), hermes_leg._read(work, "install.log")
    answers = [result for body in requests for result in hermes_leg._results(body)]
    seen = hermes_leg._seen
    notice = evidence["notice"]
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)),
                          f"install exit {evidence['install_rc']}; no line naming Crush with hooks, mcp, skill, rules"),
        "hook": seen(bool(notice) and any(notice in answer for answer in answers),
                     "the planted update notice did not reach the model in a tool's answer: "
                     "Council's Crush hook did not run"),
        "call": seen(any("<projects" in answer for answer in answers),
                     f"Council's list_projects did not answer the model: {' | '.join(answers)[:160]!r}"),
        "skill": leg_context.skill(requests, OWN_SKILL),
        "rules": leg_context.rules(requests, RULES_NAME),
        "tree": leg_mcp_recorder.names_a_tree(work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Crush"),
        "attributed": leg_mcp_recorder.carries_the_session(
            work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Crush", evidence.get("crush_sessions") or []),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: crush_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
