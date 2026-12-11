"""Smoke leg 16zx: drive real Antigravity CLI (``agy``) on a fake Gemini API, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), sets the agent's
model provider to the Gemini API in a throwaway HOME (with Claude Code's folder too), installs Council there
with the origin's own ``install-hooks.sh``, plants an update notice, and runs ``agy -p`` with
``GEMINI_API_KEY`` and ``GOOGLE_GEMINI_BASE_URL`` pointing at a stand-in Gemini API that records every request
(``gemini_model``). The stand-in calls Council's ``list_projects`` — through agy's lazy ``call_mcp_tool``,
reading the file agy saved a large answer to — then a shell command, then answers in text. agy loads
Council's skill and its block in ``~/.gemini/GEMINI.md`` by itself; the judge holds both to the model's
requests (HK-7.13). Everything lands in ``<work>/evidence.json`` and the files beside it, and the key is
revoked whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

Antigravity CLI is the program ``SMOKE_AGY_BIN`` names, else ``agy`` on PATH; without one the leg says so and
verifies nothing. ``SMOKE_AGY_BREAK`` breaks one link on purpose (``no-install``, ``registration``,
``no-agent``, ``no-notice``, ``no-trust``, ``http-mcp`` — Council's entry back in the remote form an earlier
install wrote, ``no-marker`` — the ``session-marker`` registration taken out) so each promise can be seen red
live.

Antigravity reaches Council through the hook program's MCP bridge, which it starts in its working folder
(HK-7.43): it runs in a git folder of its own, a recording proxy stands between the bridge and the stand
(``leg_mcp_recorder``), and a tool call must name the working tree and carry Antigravity's own conversation
id — the name of its record ``~/.gemini/antigravity-cli/conversations/<id>.db`` — from the marker the
``session-marker`` hook wrote under Antigravity's process.

The main run passes ``--dangerously-skip-permissions``, a sandbox only: ``agy -p`` denies the agent's
own shell command without it. Council's own tools need no bypass — the install trusts Council's server
(``mcp(ai-council/*)`` in ``permissions.allow``, owner decision HK-D18) — and a second run with no
bypass holds that (``leg_trust``): ``no-trust`` takes the item out and reddens it alone.

What it does not do: sign in — the Gemini API key and the model are the stand-in's — or run the
terminal interface.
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
from http.server import ThreadingHTTPServer
from pathlib import Path

import gemini_model
import hermes_leg
import leg_context
import leg_evidence
import leg_hooks
import leg_machine
import leg_mcp_recorder
import leg_trust

REPORTED = re.compile(r"(?m)^\s*- Antigravity \(.*\): Council installed hooks, mcp, skill, rules")
#: agy keeps a large tool answer in a file and hands the model its path; a model reads it next.
SAVED = re.compile(r"was saved to: file://([^\s\\\"]+)")
SHELL = {"CommandLine": "echo smoke-agy > smoke-agy.txt", "toolSummary": "smoke", "WaitMsBeforeAsync": 1000}
KEY_NAME = "smoke-antigravity-leg"
#: Where agy reads its permissions, and the item Council's install puts there (agents.json).
SETTINGS = Path(".gemini") / "antigravity-cli" / "settings.json"
TRUST = "mcp(ai-council/*)"
#: agy 1.5.20 lists a skill as ``- <name> (<path>/SKILL.md)``. It reads its own ``~/.gemini/config/skills``
#: and Gemini CLI's ``~/.gemini/skills``, and lists a name once — from Gemini CLI's place when both hold it;
#: Council puts the link in both, since a machine with agy has ``~/.gemini`` and so Gemini CLI's target.
OWN_SKILL = re.compile(r"/\.gemini/(?:config/)?skills/ai-council/SKILL\.md$")


def _council_step(body: dict) -> list[tuple[str, dict]]:
    """Council's list_projects as agy offers it: a tool by name, else its lazy ``call_mcp_tool`` — agy
    1.5.14 lists a server's tools in the system prompt (``# ai-council`` / ``Lazy:``) and calls them
    through that one tool."""
    names = gemini_model.tool_names(body)
    council = next((name for name in names if name.endswith("list_projects")), "")
    if council:
        return [(council, {})]
    if "call_mcp_tool" not in names:
        return []
    call = ("call_mcp_tool", {"ServerName": "ai-council", "ToolName": "list_projects", "Arguments": {}})
    saved = SAVED.search("\n".join(gemini_model.function_results(body)))
    return [call, ("read_file", {"Path": saved.group(1)})] if saved else [call]


def _answer(body: dict) -> list[dict]:
    """Council's tool, then a shell command, then text."""
    if not body.get("tools"):
        return [{"text": "smoke"}]
    steps = _council_step(body) + [("run_command", SHELL)]
    done = len(gemini_model.function_results(body))
    if done >= len(steps):
        return [{"text": "done"}]
    name, args = steps[done]
    return [{"functionCall": {"name": name, "args": args}}]


def _plant(home: Path) -> None:
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True, exist_ok=True)
    (home / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".gemini" / "antigravity-cli" / "settings.json").write_text('{"modelProvider": "gemini"}\n')


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    if broken == "no-trust" and (home / SETTINGS).is_file():
        doc = json.loads((home / SETTINGS).read_text(encoding="utf-8"))
        allow = doc.get("permissions", {}).get("allow", [])
        doc.setdefault("permissions", {})["allow"] = [item for item in allow if item != TRUST]
        (home / SETTINGS).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return
    hooks_file = home / ".gemini" / "config" / "hooks.json"
    if broken == "no-marker" and hooks_file.is_file():
        leg_hooks.drop(hooks_file, "session-marker", under=("ai-council",))
        return
    if broken not in ("registration", "no-agent") or not hooks_file.is_file():
        return
    text = hooks_file.read_text(encoding="utf-8")
    if broken == "registration":
        text = text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
    else:
        text = text.replace(" --agent antigravity ", " ")
    hooks_file.write_text(text, encoding="utf-8")


def _argv(agy: str) -> list[str]:
    """The main run's command: the bypass lets the agent's own shell command run (a sandbox only)."""
    return [agy, "-p", "list the projects, then write a file", "--dangerously-skip-permissions",
            "--output-format", "json"]


#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"


def _bridge(work: Path, home: Path, broken: str) -> ThreadingHTTPServer | None:
    config = home / ".gemini" / "config" / "mcp_config.json"
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(config, url_key="serverUrl")
    return leg_mcp_recorder.record_bridge(config, work / MCP_SEEN)


def _run_agy(argv: list[str], work: Path, home: Path, port: int) -> int:
    (work / "cwd").mkdir(exist_ok=True)
    # a working tree for Council's bridge to name, as a person's project is one
    subprocess.run(["git", "init", "-q", str(work / "cwd")], check=False)  # noqa: S603, S607
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
           "GEMINI_API_KEY": "smoke", "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{port}",
           "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}
    with (work / "agy.out").open("w") as out, (work / "agy.log").open("w") as log:
        return subprocess.run(argv, cwd=str(work / "cwd"), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=300, check=False).returncode


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-agy-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


def drive(origin: str, work: Path) -> dict:
    agy = os.environ.get("SMOKE_AGY_BIN") or shutil.which("agy") or ""
    if not agy:
        return {"skipped": "agy is not on this machine (SMOKE_AGY_BIN)"}
    broken, token, home = os.environ.get("SMOKE_AGY_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    model = gemini_model.serve(work / "model", _answer)
    try:
        _plant(home)
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"])
        _break_registration(home, broken)
        notice = _plant_notice(home, broken)
        port = model.server_address[1]
        recorder = _bridge(work, home, broken)
        try:
            agy_rc = _run_agy(_argv(agy), work, home, port)
            trusted = leg_trust.rerun(work, _argv(agy), lambda argv, where: _run_agy(argv, where, home, port))
        finally:
            if recorder:
                recorder.shutdown()
    finally:
        model.shutdown()
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": hermes_leg._version(agy), "install_rc": install_rc, "agy_rc": agy_rc,
            "notice": notice, leg_trust.RUN: trusted, "mcp_recorded": recorder is not None,
            "agy_sessions": leg_mcp_recorder.sessions_named(home, ".gemini/antigravity-cli/conversations/*.db")}


def _council_answer(requests: list[dict]) -> str:
    return "\n".join(result for body in requests for result in gemini_model.function_results(body))


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "call", "trusted", "skill", "rules", "tree", "attributed"),
                             evidence["error"])
    requests, trusted = leg_trust.split(work, evidence)
    log, answer = hermes_leg._read(work, "install.log"), _council_answer(requests)
    seen = hermes_leg._seen
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)),
                          f"install exit {evidence['install_rc']}; "
                          "no line naming Antigravity with hooks, mcp, skill, rules"),
        "hook": seen(bool(evidence["notice"]) and any(evidence["notice"] in json.dumps(body) for body in requests),
                     "the planted update notice did not reach the model: Council's Antigravity hook did not run"),
        "call": seen("<projects" in answer, f"Council's list_projects did not answer the model: {answer[:160]!r}"),
        "trusted": leg_trust.verdict(trusted, _council_answer),
        "skill": leg_context.skill(requests, OWN_SKILL),
        "rules": leg_context.rules(requests, "Gemini CLI and Antigravity"),
        "tree": leg_mcp_recorder.names_a_tree(work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Antigravity"),
        "attributed": leg_mcp_recorder.carries_the_session(
            work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Antigravity", evidence.get("agy_sessions") or []),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: antigravity_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
