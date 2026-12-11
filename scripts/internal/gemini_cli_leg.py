"""Smoke leg 16zy: drive real Gemini CLI on a fake Gemini API, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), sets Gemini
CLI's authentication to a Gemini API key in a throwaway HOME (with Claude Code's folder too), installs
Council there with the origin's own ``install-hooks.sh``, plants an update notice, and runs ``gemini -p``
with ``GEMINI_API_KEY`` and ``GOOGLE_GEMINI_BASE_URL`` pointing at a stand-in Gemini API that records every
request (``gemini_model``). The stand-in calls Council's ``list_projects`` by the name Gemini lists it
under, then a shell command, then answers in text. Gemini runs in a git copy of the smoke's analysed
project with a file the run created left untracked there, so ``completion-check`` holds the end of
the turn: the checklist
must reach the model whole. Gemini loads Council's skill (``~/.gemini/skills``) and its block in
``~/.gemini/GEMINI.md`` by itself; the judge holds both to the model's requests (HK-7.13).
Everything lands in ``<work>/evidence.json`` and the files beside it, and
the key is revoked whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

Gemini CLI is the program ``SMOKE_GEMINI_BIN`` names, else ``gemini`` on PATH (it needs Node 20 or later
on PATH); without one the leg says so and verifies nothing. ``SMOKE_GEMINI_BREAK`` breaks one link on
purpose (``no-install``, ``registration``, ``no-agent``, ``no-notice``, ``no-trust``, ``http-mcp``,
``no-marker``) so each promise can be seen red live; ``registration`` and ``no-agent`` redden the checkpoint
too, since ``completion-check`` is one of the hooks they break. Between Council's MCP bridge and the stand
sits a recording proxy (``leg_mcp_recorder``): a tool call must name the working tree the bridge was started
in, Gemini's working folder, and carry Gemini's own session id — the ``sessionId`` its record
``~/.gemini/tmp/<folder>/chats/session-*.jsonl`` opens with — from the marker the ``session-marker`` hook
wrote under Gemini's process (HK-7.43); ``no-marker`` takes that registration out and reddens that alone;
``http-mcp`` puts back the remote entry an earlier install wrote and reddens both.

The main run passes ``--yolo``, a sandbox only: in ``gemini -p`` the agent's own shell command is not
offered without it, and the checkpoint needs a file written. Council's own tools need no bypass — the
install trusts Council's server (``trust: true``, owner decision HK-D18) — and a second run with no
bypass holds that (``leg_trust``): ``no-trust`` takes the trust out and reddens it alone.

What it does not do: sign in — the API key and the model are the stand-in's — or trust a folder for the
person: both runs pass ``--skip-trust``, a sandbox only.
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

import gemini_model
import hermes_leg
import leg_context
import leg_evidence
import leg_hooks
import leg_machine
import leg_mcp_recorder
import leg_tree
import leg_trust

REPORTED = re.compile(r"(?m)^\s*- Gemini CLI \(.*\): Council installed hooks, mcp, skill, rules")
SHELL = {"command": "echo smoke-gemini > smoke-gemini.txt", "description": "smoke"}
KEY_NAME = "smoke-gemini-cli-leg"
#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"
#: Gemini CLI 0.70.0 lists a skill with ``<location>…/SKILL.md</location>``.
OWN_SKILL = re.compile(r"/\.gemini/skills/ai-council/SKILL\.md$")
#: The agent Council's block in the GEMINI.md Gemini CLI shares with Antigravity names (agents.json).
RULES_NAME = "Gemini CLI and Antigravity"
#: The analysed project's file the git copy changes, so ``completion-check`` holds the turn's end.
SUBJECT = "reporting/service.py"
#: The opening of the completion checkpoint (``council-hooks/src/hooks/completion_check.rs::reason``).
CHECKPOINT_PHRASE = "AI Council completion checkpoint"
#: The hook's own record of the checklist it got from Council, before it held the turn with it.
RECEIVED = re.compile(r"\[completion-check:\d+\] STEP: checklist received \((\d+) bytes\)")


def _answer(body: dict) -> list[dict]:
    """Council's tool by the name Gemini lists, then a shell command, then text."""
    if not body.get("tools"):
        return [{"text": "smoke"}]
    council = next((name for name in gemini_model.tool_names(body) if name.endswith("list_projects")), "")
    steps = ([(council, {})] if council else []) + [("run_shell_command", SHELL)]
    done = len(gemini_model.function_results(body))
    if done >= len(steps):
        return [{"text": "done"}]
    name, args = steps[done]
    return [{"functionCall": {"name": name, "args": args}}]


def _plant(home: Path) -> None:
    (home / ".gemini").mkdir(parents=True, exist_ok=True)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".gemini" / "settings.json").write_text(
        json.dumps({"security": {"auth": {"selectedType": "gemini-api-key"}}}, indent=2) + "\n")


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
    settings = home / ".gemini" / "settings.json"
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(settings)
        return
    if broken == "no-marker" and settings.is_file():
        leg_hooks.drop(settings, "session-marker")
        return
    if broken == "no-trust" and settings.is_file():
        doc = json.loads(settings.read_text(encoding="utf-8"))
        doc.get("mcpServers", {}).get("ai-council", {}).pop("trust", None)
        settings.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        return
    if broken not in ("registration", "no-agent") or not settings.is_file():
        return
    text = settings.read_text(encoding="utf-8")
    if broken == "registration":
        text = text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
    else:
        text = text.replace(" --agent gemini-cli ", " ")
    settings.write_text(text, encoding="utf-8")


def _argv(gemini: str) -> list[str]:
    """The main run's command: ``--yolo`` lets the agent's own shell command run (a sandbox only)."""
    return [gemini, "-p", "list the projects, then write a file", "--output-format", "json", "--yolo",
            "--skip-trust"]


def _run_gemini(argv: list[str], work: Path, home: Path, port: int, project: tuple[str, str]) -> int:
    """Gemini CLI in a git copy of the analysed project when the smoke gave one — its project's name
    reaches the hooks through Gemini's environment, which they inherit — else in an empty directory."""
    tree, name = project
    cwd = Path(tree) if tree else work / "cwd"
    cwd.mkdir(exist_ok=True)
    if not tree:  # a working tree for Council's bridge to name, as the copy of the project is one
        subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    (work / "tmp").mkdir(exist_ok=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
           "TMPDIR": str(work / "tmp"), "GEMINI_API_KEY": "smoke", "AI_COUNCIL_PROJECT_NAME": name,
           "GOOGLE_GEMINI_BASE_URL": f"http://127.0.0.1:{port}", "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}
    with (work / "gemini.out").open("w") as out, (work / "gemini.log").open("w") as log:
        return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=300, check=False).returncode


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-gemini-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


def drive(origin: str, work: Path) -> dict:
    gemini = os.environ.get("SMOKE_GEMINI_BIN") or shutil.which("gemini") or ""
    if not gemini:
        return {"skipped": "gemini is not on this machine (SMOKE_GEMINI_BIN)"}
    broken, token, home = os.environ.get("SMOKE_GEMINI_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    model, project, recorder = gemini_model.serve(work / "model", _answer), ("", ""), None
    try:
        _plant(home)
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"])
        _break_registration(home, broken)
        recorder = leg_mcp_recorder.record_bridge(home / ".gemini" / "settings.json", work / MCP_SEEN)
        notice = _plant_notice(home, broken)
        project = leg_tree.prepared("GEMINI_LEG", SUBJECT, "16zy", work / "tree", lambda project_id: str(
            hermes_leg._call(origin, "GET", f"/api/v1/projects/{project_id}", token).get("name", "")))
        port = model.server_address[1]
        gemini_rc = _run_gemini(_argv(gemini), work, home, port, project)
        trusted = leg_trust.rerun(work, _argv(gemini), lambda argv, where: _run_gemini(
            argv, where, home, port, project))
    finally:
        model.shutdown()
        if recorder is not None:
            recorder.shutdown()
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": hermes_leg._version(gemini), "install_rc": install_rc,
            "gemini_rc": gemini_rc, "notice": notice, "checkpoint_expected": bool(project[0]),
            "mcp_recorded": recorder is not None, leg_trust.RUN: trusted, "gemini_sessions": _sessions(home)}


def _sessions(home: Path) -> list[str]:
    """Gemini's own ids of the sessions it ran: the ``sessionId`` each record under ``~/.gemini/tmp`` opens
    with (its file name carries only the first eight characters)."""
    ids = set()
    for record in home.glob(".gemini/tmp/*/chats/session-*.jsonl"):
        with record.open(encoding="utf-8") as lines:
            try:
                ids.add(json.loads(lines.readline()).get("sessionId", ""))
            except ValueError:
                continue
    return sorted(ids - {""})


def _checkpoint(requests: list[dict], work: Path, expected: bool) -> str:
    """The verdict on the end of the turn: the completion checkpoint held it, and the model got no less
    of it than the hook got from Council — Gemini CLI carried 1 500 018 characters whole, so the whole
    checklist is the reason (``knowledge/note/8c18558295374554aac61d89ebe42d94``).

    Blind to a cut shorter than the reason's own words around the checklist (about 140 bytes): the
    sizes compared are the checklist the hook got and the whole reason the model got."""
    if not expected:
        return "not verified: the smoke gave no analysed project to change a file in"
    received = [int(n) for n in RECEIVED.findall(hermes_leg._read(work, "hooks.log"))]
    if not received:
        return "the hook log records no checklist received: completion-check did not hold the end of the turn"
    held = [text for body in requests for text in leg_context.strings(body.get("contents", []))
            if CHECKPOINT_PHRASE in text]
    if not held:
        return "the completion checkpoint never reached the model: the end of the turn was not held"
    longest = max(len(text.encode()) for text in held)
    return hermes_leg._seen(longest >= received[0],
                            f"the model got {longest} bytes of a {received[0]}-byte checklist")


def _council_answer(requests: list[dict]) -> str:
    return "\n".join(result for body in requests for result in gemini_model.function_results(body))


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "call", "trusted", "checkpoint", "skill", "rules", "tree",
                              "attributed"), evidence["error"])
    requests, trusted = leg_trust.split(work, evidence)
    log, answer = hermes_leg._read(work, "install.log"), _council_answer(requests)
    seen = hermes_leg._seen
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)),
                          f"install exit {evidence['install_rc']}; "
                          "no line naming Gemini CLI with hooks, mcp, skill, rules"),
        "hook": seen(bool(evidence["notice"]) and any(evidence["notice"] in json.dumps(body) for body in requests),
                     "the planted update notice did not reach the model: Council's Gemini CLI hook did not run"),
        "call": seen("<projects" in answer, f"Council's list_projects did not answer the model: {answer[:160]!r}"),
        "trusted": leg_trust.verdict(trusted, _council_answer),
        "checkpoint": _checkpoint(requests, work, bool(evidence.get("checkpoint_expected"))),
        "skill": leg_context.skill(requests, OWN_SKILL),
        "rules": leg_context.rules(requests, RULES_NAME),
        "tree": leg_mcp_recorder.names_a_tree(work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Gemini CLI"),
        "attributed": leg_mcp_recorder.carries_the_session(
            work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Gemini CLI", evidence.get("gemini_sessions") or []),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: gemini_cli_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
