"""Smoke leg 16zzk: drive real Cline CLI on a fake OpenAI-compatible model, and judge what it left.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``) and makes a
throwaway HOME. ``cline auth -p openai-compatible`` gives Cline the stand-in as its provider there — no
sign-in — and Cline's first run in that HOME writes the state the installer finds Cline by
(``~/.cline/data/{db,sessions,logs}``). Council is installed with the origin's own ``install-hooks.sh``,
Cline's directory on PATH as a person's would be; an update notice is planted and ``cline --json`` runs.
The stand-in records every request (``hermes_leg._model``), calls Council's ``list_projects`` by its
name, loads Council's skill through Cline's ``skills`` tool, and submits with ``submit_and_exit`` — Cline
asks again until that tool is called. Cline hands the model a PostToolUse hook's ``contextModification``
as a ``<hook_context>`` message after the tool's answer, so the update notice must reach the model
there. Council's rules (``~/Documents/Cline/Rules/ai-council.md``) are in Cline's system prompt. After
the run the drive waits for the self-update hook's status: the task's start checks the install against
the origin it was just taken from, so the verdict is known in advance — ``up-to-date``. Everything lands
in ``<work>/evidence.json`` and the files beside it, and the key is revoked whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

Cline is the program ``SMOKE_CLINE_BIN`` names, else ``cline`` on PATH (its launcher needs Node on
PATH); without one the leg says so and verifies nothing. ``SMOKE_CLINE_BREAK`` breaks one link on purpose
(``no-install``, ``registration``, ``no-agent``, ``no-notice``) so each promise can be seen red live.

What it does not do: pass ``-y`` — Cline runs a prompt with its tools approved by default (``cline
--help``, 3.0.76), so the run is the one a person gets; hold the end of a turn — Cline runs TaskComplete
detached; or sign in — the model is the stand-in.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import uuid
from pathlib import Path

import hermes_leg
import leg_context
import leg_evidence
import leg_machine

REPORTED = re.compile(r"(?m)^\s*- Cline \(.*\): Council installed hooks, mcp, skill, rules")
KEY_NAME = "smoke-cline-leg"
RULES_NAME = "Cline"
PROMPT = "list the projects"
COUNCIL_TOOL = "ai-council__list_projects"
#: Where Council's hook files go — one per event, ``#!<program> hook-file`` and the registration.
HOOKS = Path("Documents") / "Cline" / "Hooks"
#: How Cline brings a PostToolUse hook's text to the model.
HOOK_CONTEXT = '<hook_context source="PostToolUse"'


def _plan(body: dict) -> list[tuple[str, dict]]:
    """Council's tool when offered, Council's skill when listed, then the submission Cline waits for."""
    names = hermes_leg._tool_names(body)
    skills = next((t["function"].get("description", "") for t in body.get("tools", [])
                   if t.get("function", {}).get("name") == "skills"), "")
    return ([(COUNCIL_TOOL, {})] if COUNCIL_TOOL in names else []) + (
        [("skills", {"skill": "ai-council", "args": None})] if "ai-council" in skills else []) + [
        ("submit_and_exit", {"summary": "listed the projects through Council", "verified": True})]


def _answer(body: dict) -> dict:
    """The next step of the plan, by how many tool results the conversation holds."""
    if not body.get("tools"):
        return {"role": "assistant", "content": "smoke"}
    plan, done = _plan(body), len(hermes_leg._results(body))
    if done >= len(plan):
        return {"role": "assistant", "content": "done"}
    name, args = plan[done]
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": f"call_{done}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def _env(cline: str, home: Path, work: Path) -> dict[str, str]:
    path = os.pathsep.join([str(Path(cline).parent), os.environ.get("PATH", "/usr/bin:/bin")])
    return {"PATH": path, "HOME": str(home), "TERM": "dumb", "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}


def _sign_in(cline: str, work: Path, home: Path, port: int) -> int:
    """The stand-in as Cline's provider, the way a person points Cline at a model of their own."""
    cwd = work / "cwd"
    cwd.mkdir(parents=True, exist_ok=True)
    with (work / "cline-auth.log").open("w") as log:
        return subprocess.run([cline, "auth", "-p", "openai-compatible", "-k", "smoke", "-m", "smoke-model",  # noqa: S603
                               "-b", f"http://127.0.0.1:{port}/v1"], cwd=str(cwd), env=_env(cline, home, work),
                              stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=120,
                              check=False).returncode


def _install(origin: str, cline: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "CLINE_DIR", "XDG_CONFIG_HOME")}
    env.update(HOME=str(home), PATH=_env(cline, home, work)["PATH"], AI_COUNCIL_URL=origin,
               AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    if broken not in ("registration", "no-agent") or not (home / HOOKS).is_dir():
        return
    for path in (home / HOOKS).iterdir():
        text = path.read_text(encoding="utf-8")
        if broken == "registration":
            text = text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
        else:
            text = text.replace('"agent": "cline"', '"agent": ""')
        path.write_text(text, encoding="utf-8")


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-cline-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


def _run_cline(cline: str, work: Path, home: Path) -> int:
    with (work / "cline.out").open("w") as out, (work / "cline.log").open("w") as log:
        return subprocess.run([cline, "--json", PROMPT], cwd=str(work / "cwd"),  # noqa: S603
                              env=_env(cline, home, work), stdin=subprocess.DEVNULL, stdout=out, stderr=log,
                              timeout=300, check=False).returncode


def drive(origin: str, work: Path) -> dict:
    cline = os.environ.get("SMOKE_CLINE_BIN") or shutil.which("cline") or ""
    if not cline:
        return {"skipped": "cline is not on this machine (SMOKE_CLINE_BIN)"}
    broken, token, home = os.environ.get("SMOKE_CLINE_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    model = hermes_leg._model(work / "model", _answer)
    try:
        auth_rc = _sign_in(cline, work, home, model.server_address[1])
        install_rc = 0 if broken == "no-install" else _install(origin, cline, work, home, minted["raw_key"])
        _break_registration(home, broken)
        notice = _plant_notice(home, broken)
        cline_rc = _run_cline(cline, work, home)
        self_update = hermes_leg.self_update_status(home)
    finally:
        model.shutdown()
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": hermes_leg._version(cline), "auth_rc": auth_rc,
            "install_rc": install_rc, "cline_rc": cline_rc, "notice": notice, "self_update": self_update}


def _requests(work: Path) -> list[dict]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}") for p in files]


def _said_by(requests: list[dict], role: str) -> list[str]:
    """Every string of the requests' messages of ``role``."""
    return [text for body in requests for message in body.get("messages", []) if message.get("role") == role
            for text in leg_context.strings(message.get("content"))]


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "call", "self_update", "skill", "rules"), evidence["error"])
    requests, log = _requests(work), hermes_leg._read(work, "install.log")
    answers, seen, notice = _said_by(requests, "tool"), hermes_leg._seen, evidence["notice"]
    hook_context = [text for text in _said_by(requests, "user") if HOOK_CONTEXT in text]
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)),
                          f"install exit {evidence['install_rc']}; no line naming Cline with hooks, mcp, "
                          "skill, rules"),
        "hook": seen(bool(notice) and any(notice in text for text in hook_context),
                     "the planted update notice did not reach the model in a PostToolUse hook context: "
                     "Council's Cline hook did not run"),
        "call": seen(any("<projects" in answer for answer in answers),
                     f"Council's list_projects did not answer the model: {' | '.join(answers)[:160]!r}"),
        "self_update": hermes_leg.self_update_verdict(evidence),
        "skill": leg_context.skill(requests, None),
        "rules": leg_context.rules(requests, RULES_NAME),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: cline_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
