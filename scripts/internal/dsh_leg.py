"""Smoke leg 16zza: drive real DeepSeek Harness on a fake Anthropic Messages model, and judge what it left.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), installs
Council into a throwaway HOME (with Claude Code's folder and ``~/.dsh``) with the origin's own
``install-hooks.sh``, plants an update notice, and runs ``dsh --profile headless --json`` against the
stand-in, which records every request (``grok_leg._model``). dsh reaches its model over Messages at
``DEEPSEEK_BASE_URL``. The stand-in calls Council's ``list_projects`` by the name dsh lists it under
(``mcp__ai-council__list_projects``), then a shell command, then answers in text. Council's plugin hands
the update notice to the model with the first step of the turn; dsh loads Council's skill
(``~/.dsh/skills``) and its block in ``~/.dsh/AGENTS.md`` by itself, and the judge holds both to the
model's requests. dsh starts Council's MCP bridge in its working folder (a git folder of its own): a
recording proxy stands between the bridge and the stand (``leg_mcp_recorder``, the bridge's address in
``~/.dsh/cordis.patch.yml``), and a tool call must name that tree and carry dsh's own session id (the name of
its session folder under ``~/.dsh/sessions``) from the marker the ``session-marker`` hook wrote under dsh's
process (HK-7.43). Then dsh runs once more with Council away (HK-7.44): the bridge's address is a gate
that accepts and never answers (``leg_mcp_recorder.gate``); the stand-in answers its first step, which
runs a slow shell command, and the gate opens to the stand as that step arrives — the turn's next step
must list Council's own tools again. That run lands in ``<work>/away/``. Everything lands in
``<work>/evidence.json`` and the files beside it, and the key is revoked whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

DeepSeek Harness is the program ``SMOKE_DSH_BIN`` names, else ``dsh`` on PATH; without one the leg says so
and verifies nothing. The npm build needs Node 24.9 or newer on the PATH it runs with: a wrapper script as
``SMOKE_DSH_BIN`` can put one there. ``SMOKE_DSH_BREAK`` breaks one link on purpose (``no-install``,
``registration``, ``no-agent``, ``no-notice``, ``no-marker``, ``never-back`` — the gate never opens) so
each promise can be seen red live; the start without Council is seen red on a bridge from before HK-7.44.

What it does not do: claim a completion checkpoint, rules with a prompt or the KB-first gate — Council
does not register them for this agent and says why (``council-hooks/src/adapters/dsh.rs``); or sign in —
the model is the stand-in's. Nor skip dsh's approvals: a headless run calls Council's tools and the
shell in its workspace without asking (measured on 0.2.2-rc.5), so the leg runs it as a person does.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

import grok_leg
import hermes_leg
import leg_context
import leg_evidence
import leg_machine
import leg_mcp_recorder

REPORTED = re.compile(r"(?m)^\s*- DeepSeek Harness \(.*\): Council installed hooks, mcp, skill, rules")
SHELL = {"description": "write a file", "command": "echo smoke-dsh > smoke-dsh.txt"}
KEY_NAME = "smoke-dsh-leg"
RULES_NAME = "DeepSeek Harness"
REGISTRATION = Path(".dsh") / "ai-council-hooks" / "ai-council" / "registration.json"
#: Where Council's installer registers its MCP bridge for dsh: a plugin entry of dsh's home patch.
PATCH = Path(".dsh") / "cordis.patch.yml"
#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"
#: The run with Council away, and how soon its first model request must come: the bridge's short limit
#: (5 s) and dsh's own start with room to spare — before HK-7.44 it came after 126 s (2026-12-08).
AWAY = "away"
AWAY_START_LIMIT_S = 20.0
#: The first step's slow shell command: long enough for the gate to open and the bridge's knock (every 5 s)
#: to find Council back before the turn's next step lists its tools.
AWAY_SHELL = {"description": "wait", "command": "sleep 15"}


def _tool_names(body: dict) -> list[str]:
    return [tool.get("name", "") for tool in body.get("tools", []) if isinstance(tool, dict)]


def _answer(body: dict) -> tuple[list[dict], str]:
    """Council's tool by the name dsh lists, then a shell command, then text. A request without tools —
    dsh's own session-title request — gets text."""
    if not body.get("tools"):
        return [{"type": "text", "text": "smoke"}], "end_turn"
    council = next((name for name in _tool_names(body) if name.endswith("list_projects")), "")
    steps = ([(council, {})] if council else []) + [("bash", SHELL)]
    done = grok_leg._results(body)
    if done >= len(steps):
        return [{"type": "text", "text": "done"}], "end_turn"
    name, arguments = steps[done]
    return [{"type": "tool_use", "id": f"toolu_{done}", "name": name, "input": arguments}], "tool_use"


def _away_answer(body: dict) -> tuple[list[dict], str]:
    """The slow shell command, then text; a request without tools — the session title — gets text."""
    if not body.get("tools") or grok_leg._results(body):
        return [{"type": "text", "text": "done"}], "end_turn"
    return [{"type": "tool_use", "id": "toolu_away", "name": "bash", "input": AWAY_SHELL}], "tool_use"


def _first_step(record: Path, timeout: float) -> float | None:
    """When the first model request that lists tools arrived (``time.time()``), waiting up to ``timeout``."""
    deadline = time.time() + timeout
    while True:
        for path in sorted(record.glob("request-*.json")):
            try:
                if json.loads(path.read_text(encoding="utf-8") or "{}").get("tools"):
                    return path.stat().st_mtime
            except ValueError:
                continue  # being written
        if time.time() >= deadline:
            return None
        time.sleep(0.2)


def _away(dsh: str, work: Path, home: Path, stand: str, broken: str) -> dict:
    """dsh with Council's bridge behind a gate that is closed at the start and opens at the first step."""
    away = work / AWAY
    away.mkdir(exist_ok=True)
    gated = leg_mcp_recorder.gate(stand, away / MCP_SEEN)
    leg_mcp_recorder.point_toml(home / PATCH, f"http://127.0.0.1:{gated.server_address[1]}/mcp")
    model = grok_leg._model(away / "model", _away_answer)
    started = time.time()
    opener = threading.Thread(target=lambda: _open_at_first_step(gated, away / "model", broken), daemon=True)
    opener.start()
    try:
        rc = _run_dsh(dsh, away, home, model.server_address[1])
    finally:
        model.shutdown()
        gated.opened.set()
        gated.shutdown()
    first = _first_step(away / "model", 0)
    return {"dsh_rc": rc, "first_step_s": None if first is None else round(first - started, 1)}


def _open_at_first_step(gated: leg_mcp_recorder.GatedServer, record: Path, broken: str) -> None:
    if _first_step(record, 300) is not None and broken != "never-back":
        gated.opened.set()


def _plant(home: Path) -> None:
    """A machine where DeepSeek Harness was used before Council came: its home, and Claude Code's."""
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".dsh").mkdir(parents=True, exist_ok=True)


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "DSH_HOME", "DSH_AGENTS_HOME")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    registration = home / REGISTRATION
    if broken not in ("registration", "no-agent", "no-marker") or not registration.is_file():
        return
    doc = json.loads(registration.read_text(encoding="utf-8"))
    if broken == "registration":
        doc["program"] = str(Path(doc["program"]).with_name("no-such-program"))
    elif broken == "no-marker":
        doc["hooks"] = {event: [hook for hook in hooks if hook != "session-marker"]
                        for event, hooks in doc.get("hooks", {}).items()}
    else:
        doc["agent"] = ""
    registration.write_text(json.dumps(doc), encoding="utf-8")


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-dsh-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


def _sessions(home: Path) -> list[str]:
    """dsh's own names of the sessions it ran: its session folders, one level under each project's."""
    return sorted({path.name for path in (home / ".dsh" / "sessions").glob("*/session-*") if path.is_dir()})


def _run_dsh(dsh: str, work: Path, home: Path, port: int) -> int:
    cwd = work / "cwd"
    cwd.mkdir(exist_ok=True)
    # a working tree for Council's bridge to name, as a person's project is one
    subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
           "DEEPSEEK_BASE_URL": f"http://127.0.0.1:{port}", "DEEPSEEK_API_KEY": "sk-smoke0000000000000000",
           "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}
    argv = [dsh, "--profile", "headless", "--json", "list the projects, then write a file"]
    with (work / "dsh.out").open("w") as out, (work / "dsh.log").open("w") as log:
        return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=300, check=False).returncode


def _version(dsh: str) -> str:
    try:
        done = subprocess.run([dsh, "--version"], capture_output=True, text=True, timeout=60,  # noqa: S603
                              check=False)
    except OSError as exc:
        return f"unknown ({exc})"
    return done.stdout.strip() or f"unknown (exit {done.returncode})"


def drive(origin: str, work: Path) -> dict:
    dsh = os.environ.get("SMOKE_DSH_BIN") or shutil.which("dsh") or ""
    if not dsh:
        return {"skipped": "dsh is not on this machine (SMOKE_DSH_BIN)"}
    broken, token, home = os.environ.get("SMOKE_DSH_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    model = grok_leg._model(work / "model", _answer)
    try:
        _plant(home)
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"])
        _break_registration(home, broken)
        notice = _plant_notice(home, broken)
        stand = leg_mcp_recorder.bridge_url(home / PATCH)
        recorder = leg_mcp_recorder.record_bridge(home / PATCH, work / MCP_SEEN)
        try:
            dsh_rc = _run_dsh(dsh, work, home, model.server_address[1])
        finally:
            if recorder:
                recorder.shutdown()
        away = _away(dsh, work, home, stand, broken) if stand else {"error": "the install named no bridge"}
    finally:
        model.shutdown()
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": _version(dsh), "install_rc": install_rc, "dsh_rc": dsh_rc,
            "notice": notice, "mcp_recorded": recorder is not None, "sessions": _sessions(home), AWAY: away}


def _requests(work: Path) -> list[dict]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}") for p in files]


def _said_to_the_model(requests: list[dict]) -> list[str]:
    """The text blocks the turn's user messages carry beside the person's prompt — where a plugin's
    message stands — and not the tools' answers."""
    return [block["text"] for body in requests if body.get("tools") for message in body.get("messages", [])
            if message.get("role") == "user" and isinstance(message.get("content"), list)
            for block in message["content"] if isinstance(block, dict) and block.get("type") == "text"]


def _tool_answers(requests: list[dict]) -> list[str]:
    return [json.dumps(block.get("content")) for body in requests for message in body.get("messages", [])
            if isinstance(message.get("content"), list)
            for block in message["content"] if isinstance(block, dict) and block.get("type") == "tool_result"]


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "call", "skill", "rules", "tree", "attributed", "away-start",
                              "away-back"), evidence["error"])
    requests, log = _requests(work), hermes_leg._read(work, "install.log")
    seen = hermes_leg._seen
    notice = evidence["notice"]
    answers = _tool_answers(requests)
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)),
                          f"install exit {evidence['install_rc']}; no line naming DeepSeek Harness with hooks, "
                          "mcp, skill, rules"),
        "hook": seen(bool(notice) and any(notice in text for text in _said_to_the_model(requests)),
                     "the planted update notice did not reach the model with a step of the turn: Council's "
                     "plugin did not run, or the program said nothing"),
        "call": seen(any("<projects" in answer for answer in answers),
                     f"Council's list_projects did not answer the model: {' | '.join(answers)[:160]!r}"),
        "skill": leg_context.skill(requests, None),
        "rules": leg_context.rules(requests, RULES_NAME),
        **_bridge_verdicts(work, evidence),
        **_away_verdicts(work, evidence.get(AWAY) or {"error": "the drive ran no step with Council away"}),
    }


def _away_verdicts(work: Path, away: dict) -> dict:
    """With Council away dsh took its first step in seconds and was told why Council's tools are missing; once
    Council answered, a later step of the same turn listed Council's own tools."""
    if "error" in away:
        return {"away-start": away["error"], "away-back": away["error"]}
    listed = [_tool_names(body) for body in _requests(work / AWAY) if body.get("tools")]
    first = listed[0] if listed else []
    seconds = away.get("first_step_s")
    start = hermes_leg._seen(
        seconds is not None and seconds <= AWAY_START_LIMIT_S and any(n.endswith("council_unreachable") for n in first),
        f"first step after {seconds} s (limit {AWAY_START_LIMIT_S}); its tools named no council_unreachable: "
        f"{[n for n in first if 'council' in n]}")
    back = hermes_leg._seen(
        any(n.endswith("list_projects") for names in listed[1:] for n in names),
        f"no step after the first listed Council's list_projects once the gate opened ({len(listed)} steps)")
    return {"away-start": start, "away-back": back}


def _bridge_verdicts(work: Path, evidence: dict) -> dict:
    """A tool call through Council's bridge named the tree dsh runs in, and carried dsh's session from the hook's
    marker."""
    recorded, seen = bool(evidence.get("mcp_recorded")), work / MCP_SEEN
    return {"tree": leg_mcp_recorder.names_a_tree(seen, recorded, RULES_NAME),
            "attributed": leg_mcp_recorder.carries_the_session(seen, recorded, RULES_NAME,
                                                                evidence.get("sessions") or [])}


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: dsh_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
