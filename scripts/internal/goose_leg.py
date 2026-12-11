"""Smoke leg 16zzf: drive real Goose on a fake OpenAI-compatible model, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), plants a
Goose ``config.yaml`` naming the stand-in as its ``openai`` provider (Goose needs no sign-in for one,
measured on 1.61.1), installs Council into that throwaway HOME with the origin's own
``install-hooks.sh``, plants an update notice and runs Goose twice:

- ``goose run -t …`` — the stand-in records every request, calls Council's ``list_projects`` by the
  name Goose lists it under (``ai-council__list_projects``), then answers in text. Goose lists Council's
  skill (``~/.agents/skills``) and reads its block in ``~/.config/goose/.goosehints`` by itself; the
  judge holds both to the requests. Goose fires the session's start before the prompt and reads nothing
  a hook prints there, so the notice must survive this run;
- ``goose session`` in a pseudo-terminal, closed with ``/exit`` before any prompt — Goose shows the
  banners its session-start hooks print when a window opens, so the notice must reach the person there.

After the runs the drive waits for the self-update hook's status: the session's start checks the install
against the origin it was just taken from, so the verdict is known in advance — ``up-to-date``.
Everything lands in ``<work>/evidence.json`` and the files beside it, and the key is revoked whatever
happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

Goose is the program ``SMOKE_GOOSE_BIN`` names, else ``goose`` on PATH; without one the leg says so and
verifies nothing. ``SMOKE_GOOSE_BREAK`` breaks one link on purpose (``no-install``, ``registration``,
``no-agent``, ``no-notice``, ``http-mcp``, ``no-marker``) so each promise can be seen red live. Goose reaches
Council through the hook program's MCP bridge, a stdio extension it starts in its working folder (measured on
1.61.1, HK-7.43): a recording proxy stands between the bridge and the stand (``leg_mcp_recorder``), a tool
call must name the working tree Goose runs in — a git folder of its own — and carry Goose's own session —
an id of its ``sessions`` table, keyed with the install's mark as Council's hooks key every Goose session —
from the marker the ``session-marker`` hook wrote under Goose's process; ``no-marker`` takes that
registration out and reddens that alone, ``http-mcp`` puts back the remote extension an earlier install
wrote and reddens both.

What it does not do: hold the turn's end — the checklist needs a project of Council's with changes,
which the leg's directory is not; nor approve anything — Goose's own default mode (``auto``) runs
Council's tools without asking, as it does for a person; nor sign in — the model is the stand-in.
"""
from __future__ import annotations

import json
import os
import pty
import re
import select
import shutil
import sqlite3
import subprocess
import sys
import time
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

REPORTED = re.compile(r"(?m)^\s*- Goose \(.*\): Council installed hooks, mcp, skill, rules")
KEY_NAME = "smoke-goose-leg"
RULES_NAME = "Goose"
PROMPT = "list the projects"
COUNCIL_TOOL = "list_projects"
HOOKS = Path(".agents") / "plugins" / "ai-council" / "hooks" / "hooks.json"
#: How long the window is given to show its banners, and to close after ``/exit``.
WINDOW_S = 20
#: Terminal escape sequences, taken out of what the window printed before it is judged.
ESCAPES = re.compile(r"\x1b(\[[0-9;?]*[A-Za-z]|\][^\x07\x1b]*(\x07|\x1b\\)|[78=>])")


def _answer(body: dict) -> dict:
    """Council's ``list_projects`` by the name Goose lists it under, then text."""
    if not body.get("tools"):
        return {"role": "assistant", "content": "smoke"}
    done = len(hermes_leg._results(body))
    council = next((name for name in hermes_leg._tool_names(body) if name.endswith(f"__{COUNCIL_TOOL}")), "")
    if done or not council:
        return {"role": "assistant", "content": "done"}
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": "call_0", "type": "function", "function": {"name": council, "arguments": "{}"}}]}


def _plant_config(home: Path, port: int) -> None:
    """The stand-in as Goose's ``openai`` provider: Goose's own file, which Council writes its extension into."""
    config = home / ".config" / "goose" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"GOOSE_PROVIDER: openai\nGOOSE_MODEL: smoke-model\nOPENAI_HOST: http://127.0.0.1:{port}\n"
                      "GOOSE_TELEMETRY_ENABLED: false\n", encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "XDG_CONFIG_HOME", "GOOSE_PATH_ROOT")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    hooks = home / HOOKS
    if broken == "no-marker" and hooks.is_file():
        leg_hooks.drop(hooks, "session-marker")
        return
    if broken not in ("registration", "no-agent") or not hooks.is_file():
        return
    text = hooks.read_text(encoding="utf-8")
    if broken == "registration":
        text = text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
    else:
        text = text.replace(" --agent goose ", " ")
    hooks.write_text(text, encoding="utf-8")


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-goose-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


def _env(work: Path, home: Path) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "LANG": "C.UTF-8",
            "OPENAI_API_KEY": "sk-smoke", "GOOSE_DISABLE_KEYRING": "1",
            "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}


def _cwd(work: Path) -> Path:
    cwd = work / "cwd"
    if not cwd.exists():
        cwd.mkdir()
        # a working tree for Council's bridge to name, as a person's project is one
        subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    return cwd


#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"


def _bridge(work: Path, home: Path, broken: str) -> ThreadingHTTPServer | None:
    config = home / ".config" / "goose" / "config.yaml"
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(config)
    return leg_mcp_recorder.record_bridge(config, work / MCP_SEEN)


def _run_goose(goose: str, work: Path, home: Path) -> int:
    env = {**_env(work, home), "TERM": "dumb"}
    with (work / "goose.out").open("w") as out, (work / "goose.log").open("w") as log:
        return subprocess.run([goose, "run", "-t", PROMPT], cwd=str(_cwd(work)), env=env,  # noqa: S603
                              stdin=subprocess.DEVNULL, stdout=out, stderr=log, timeout=300,
                              check=False).returncode


def _open_window(goose: str, work: Path, home: Path, notice: str) -> str:
    """What ``goose session`` showed in a terminal before ``/exit``, escapes taken out."""
    env = {**_env(work, home), "TERM": "xterm"}
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(_cwd(work))
        os.execve(goose, [goose, "session"], env)  # noqa: S606 — the child of the fork, nothing else runs
    shown, closing, deadline = b"", False, time.monotonic() + WINDOW_S
    while time.monotonic() < deadline:
        if select.select([fd], [], [], 0.5)[0]:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            shown += chunk
        if not closing and (b"goose is ready" in shown or notice.encode() in shown):
            time.sleep(1)
            os.write(fd, b"/exit\r")
            closing = True
    os.waitpid(pid, os.WNOHANG)
    text = ESCAPES.sub("", shown.decode("utf-8", "replace"))
    (work / "window.txt").write_text(text, encoding="utf-8")
    return text


def drive(origin: str, work: Path) -> dict:
    goose = os.environ.get("SMOKE_GOOSE_BIN") or shutil.which("goose") or ""
    if not goose:
        return {"skipped": "goose is not on this machine (SMOKE_GOOSE_BIN)"}
    broken, token, home = os.environ.get("SMOKE_GOOSE_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    model = hermes_leg._model(work / "model", _answer)
    try:
        _plant_config(home, model.server_address[1])
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"])
        _break_registration(home, broken)
        notice = _plant_notice(home, broken)
        recorder = _bridge(work, home, broken)
        try:
            goose_rc = _run_goose(goose, work, home)
            kept = (home / ".claude" / "hooks" / ".ai-council-update-notice").is_file()
            window = _open_window(goose, work, home, notice)
        finally:
            if recorder:
                recorder.shutdown()
        self_update = hermes_leg.self_update_status(home)
        sessions = _sessions(home)
    finally:
        model.shutdown()
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": hermes_leg._version(goose), "install_rc": install_rc,
            "goose_rc": goose_rc, "notice": notice, "kept_through_the_run": kept,
            "notice_in_the_window": bool(notice) and notice in window, "self_update": self_update,
            "mcp_recorded": recorder is not None, "goose_sessions": sessions}


def _sessions(home: Path) -> list[str]:
    """Goose's sessions as Council's hooks name them: each id of its own ``sessions`` table, keyed
    ``goose-<mark>-<id>`` with the install's mark — the first twelve hex digits of the computer's id
    beside the program (``Dialect::local_sessions``; Goose numbers sessions by day, the same in every
    home)."""
    database = home / ".local" / "share" / "goose" / "sessions" / "sessions.db"
    machine = home / ".claude" / "hooks" / ".ai-council-machine-id"
    if not database.is_file() or not machine.is_file():
        return []
    mark = machine.read_text(encoding="utf-8").strip().replace("-", "")[:12]
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:
        return sorted(f"goose-{mark}-{row[0]}" for row in db.execute("SELECT id FROM sessions"))


def _requests(work: Path) -> list[dict]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}") for p in files]


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        keys = ("installed", "banner", "call", "self_update", "skill", "rules", "tree", "attributed")
        return dict.fromkeys(keys, evidence["error"])
    requests, log, seen = _requests(work), hermes_leg._read(work, "install.log"), hermes_leg._seen
    answers = [text for body in requests for message in body.get("messages", []) if message.get("role") == "tool"
               for text in leg_context.strings(message.get("content"))]
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)),
                          f"install exit {evidence['install_rc']}; no line naming Goose with hooks, mcp, skill, rules"),
        "banner": seen(evidence["notice_in_the_window"] and evidence.get("kept_through_the_run", False),
                       "the planted update notice did not reach the person as a banner when goose session opened"
                       if not evidence["notice_in_the_window"] else
                       "the notice was taken by goose run, which shows the person nothing a session-start hook prints"),
        "call": seen(any("<projects" in answer for answer in answers),
                     f"Council's list_projects did not answer the model: {' | '.join(answers)[:160]!r}"),
        "self_update": hermes_leg.self_update_verdict(evidence),
        "skill": leg_context.skill(requests, None),
        "rules": leg_context.rules(requests, RULES_NAME),
        "tree": leg_mcp_recorder.names_a_tree(work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Goose"),
        "attributed": leg_mcp_recorder.carries_the_session(
            work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Goose", evidence.get("goose_sessions") or []),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: goose_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
