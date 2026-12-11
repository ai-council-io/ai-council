"""Smoke leg 16zzo: Council's MCP bridge in Cursor, Amp and Devin, agents that take no turn without an account.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``) and makes one
throwaway HOME in which each agent is found by its own folder (``~/.cursor``, ``~/.config/amp``,
``~/.config/devin``); Council is installed there with the origin's own ``install-hooks.sh``. Then, for each
agent whose program is on this machine, a recording proxy is put between Council's bridge and the stand
(``leg_mcp_recorder``) and the agent's own command that starts its MCP servers without signing in runs in a
git folder of its own:

- Cursor: ``cursor-agent mcp list-tools ai-council`` (measured on CLI 2026.12.02);
- Amp: ``amp mcp doctor``, with ``AMP_URL`` at a closed local port and a stand-in ``AMP_API_KEY`` so nothing
  goes to Amp's servers (measured on 0.0.1796227245; with no key at all it waits for a sign-in);
- Devin: ``devin acp`` with a new session — Devin connects its servers in the background, on the first
  session of a fresh HOME, lists their prompts (its slash commands; tools only when a turn needs them) and
  leaves when its input closes, so the input stays open until the proxy has seen ``prompts/list`` (measured
  on CLI 3000.16.11).

Everything lands in ``<work>/evidence.json`` and the files beside it, and the key is revoked and the
computer forgotten whatever happened.

Two of Council's hooks run with no account, and the session they publish for the bridge is judged too:

- Devin: ``devin acp`` runs its SessionStart hooks on the new session, and ``session-marker`` publishes the
  session under the ``devin`` process the bridge is a child of (measured on 3000.16.11);
- Amp: ``amp plugins exec <Council's plugin> session.start`` runs Council's plugin in Amp's own plugin
  runtime, a helper process of the ``amp`` program under the main one — the one that starts the bridge —
  and the marker must name the main process, not the helper (measured on 0.0.1796227245).

Markers go to ``<work>/markers`` (``AI_COUNCIL_SESSION_MARKER_DIR``), where the bridge reads them too.

``judge <work>`` prints one JSON object, a verdict per ``<agent>_<promise>``: ``installed`` — the installer
named the agent with its MCP level; ``reaches`` — the agent itself said Council's server answered it (Cursor
and Amp name Council's tools); ``tree`` — the request the agent sends once connected (``tools/list``; Devin's
``prompts/list``) went through the bridge and named the working tree; ``attributed`` (Devin, Amp) — Devin's
``prompts/list`` carried the session ``session/new`` answered, from the hook's marker; Amp's marker for the
thread its plugin was handed sits under the main ``amp`` process, and under no other.

An agent's program is ``SMOKE_CURSOR_BIN`` / ``SMOKE_AMP_BIN`` / ``SMOKE_DEVIN_BIN``, else ``cursor-agent`` /
``amp`` / ``devin`` on PATH; an agent missing from the machine is named in ``skipped`` and judged by nobody.
``SMOKE_SIGNIN_AGENTS_BREAK`` breaks one link on purpose: ``no-install`` (every marker), ``http-mcp``
(Council's entries back in the remote form an earlier install wrote: each ``tree`` and Devin's
``attributed``) or ``no-marker`` (``session-marker`` taken out of Devin's and Amp's registrations: each
``attributed`` only).

What it does not do: take a turn — none of the three does one without an account (HK-D14, HK-D22, HK-D24),
so no tool is called, and of Council's hooks only Devin's session start and Amp's ``session.start`` run here
(Cursor runs none before a sign-in); or sign in.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path

import hermes_leg
import leg_evidence
import leg_hooks
import leg_machine
import leg_mcp_recorder

KEY_NAME = "smoke-signin-agents-leg"
#: How long Devin's input stays open waiting for its servers to be listed.
DEVIN_WAIT_S = 45.0


@dataclass(frozen=True)
class Agent:
    id: str
    name: str
    program: str
    found_by: str
    mcp: str
    key: str
    #: What the agent's own command prints once Council's server answered it (Cursor and Amp: Council's tools).
    connected: str
    #: The request the agent sends once connected, judged for the tree: Cursor and Amp list the tools, Devin
    #: lists only the prompts (its slash commands) and the tools when a turn needs them.
    asks: str = "tools/list"
    #: The fields of the remote entry an earlier install wrote, besides ``url`` and ``headers``.
    remote: tuple[tuple[str, str], ...] = ()


AGENTS = (
    Agent("cursor", "Cursor", "cursor-agent", ".cursor", ".cursor/mcp.json", "mcpServers", "list_projects"),
    Agent("amp", "Amp", "amp", ".config/amp", ".config/amp/settings.json", "amp.mcpServers",
          "ai-council (user settings): connected"),
    Agent("devin", "Devin (Desktop, formerly Windsurf, and CLI)", "devin", ".config/devin",
          ".config/devin/mcp_config.json", "mcpServers", "MCP server 'ai-council' connected successfully",
          "prompts/list", (("transport", "http"),)),
)
PROMISES = ("installed", "reaches", "tree")
#: The agents whose session the leg judges, and the thread Amp's plugin is handed.
ATTRIBUTED = ("amp", "devin")
AMP_THREAD = "T-smoke-signin-0001"


def _binary(agent: Agent) -> str:
    return os.environ.get(f"SMOKE_{agent.id.upper()}_BIN") or shutil.which(agent.program) or ""


def _env(home: Path, work: Path) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
            "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log"),
            "AI_COUNCIL_SESSION_MARKER_DIR": str(work / "markers")}


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    for agent in AGENTS:
        (home / agent.found_by).mkdir(parents=True, exist_ok=True)
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    unset = ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "XDG_CONFIG_HOME")
    env = {k: v for k, v in os.environ.items() if k not in unset}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _unmark(home: Path) -> None:
    """``no-marker``: ``session-marker`` out of Devin's hooks and Amp's plugin registration."""
    leg_hooks.drop(home / ".config/devin/config.json", "session-marker")
    leg_hooks.drop(home / ".config/amp/plugins/ai-council.json", "session-marker")


def _seen_log(work: Path, agent: Agent) -> Path:
    return work / f"mcp-seen-{agent.id}.jsonl"


def _bridge(work: Path, home: Path, agent: Agent, broken: str) -> ThreadingHTTPServer | None:
    config = home / agent.mcp
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(config, key=agent.key, url_key="url", remote=dict(agent.remote))
    return leg_mcp_recorder.record_bridge(config, _seen_log(work, agent), key=agent.key)


def _cwd(work: Path, agent: Agent) -> Path:
    """A git folder of the agent's own to start in, as a person's project is one."""
    cwd = work / f"cwd-{agent.id}"
    subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    return cwd


def _run_cursor(cursor: str, work: Path, home: Path) -> int:
    agent = AGENTS[0]
    with (work / "cursor.out").open("w") as out:
        return subprocess.run([cursor, "mcp", "list-tools", "ai-council"], cwd=str(_cwd(work, agent)),  # noqa: S603
                              env=_env(home, work), stdin=subprocess.DEVNULL, stdout=out,
                              stderr=subprocess.STDOUT, timeout=180, check=False).returncode


def _run_amp(amp: str, work: Path, home: Path) -> int:
    agent = AGENTS[1]
    # Nothing leaves this machine: Amp's own server is a closed local port, its key a stand-in.
    env = {**_env(home, work), "AMP_URL": "http://127.0.0.1:9", "AMP_API_KEY": "smoke-not-a-key"}
    cwd = _cwd(work, agent)
    _amp_session_start(amp, work, home, env)
    with (work / "amp.out").open("w") as out:
        return subprocess.run([amp, "mcp", "doctor"], cwd=str(cwd), env=env,  # noqa: S603
                              stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, timeout=180,
                              check=False).returncode


def _amp_session_start(amp: str, work: Path, home: Path, env: dict[str, str]) -> None:
    """Council's plugin handed ``session.start`` in Amp's own plugin runtime; the main process's pid — the
    one Amp starts its MCP servers from — is what the marker must name."""
    plugin = home / ".config/amp/plugins/ai-council.js"
    data = json.dumps({"thread": {"id": AMP_THREAD}})
    with (work / "amp-plugin.out").open("w") as out:
        main = subprocess.Popen([amp, "plugins", "exec", str(plugin), "session.start", "--data", data],  # noqa: S603
                                cwd=str(work / "cwd-amp"), env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT)
        rc = main.wait(timeout=120)
    # Read at once: the next agent's session-marker collects the markers of clients that are gone, and the
    # main amp process ended with `plugins exec`.
    (work / "amp-plugin.json").write_text(json.dumps({"pid": main.pid, "rc": rc, "thread": AMP_THREAD,
                                                      "markers": _markers(work)}), encoding="utf-8")


def _markers(work: Path) -> dict[str, str]:
    """Each marker in ``<work>/markers``: the client's pid and the session on its first line."""
    markers = work / "markers"
    return {path.name: path.read_text(encoding="utf-8").split("\n", 1)[0]
            for path in (markers.iterdir() if markers.is_dir() else []) if path.name.isdigit()}


def _until(seen: Callable[[], bool], wait_s: float) -> bool:
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if seen():
            return True
        time.sleep(0.5)
    return False


def _acp_input(write_end: int, cwd: Path, seen: Path, said: Path) -> None:
    """Devin's two requests — a new session only once ``initialize`` is answered, Devin refuses it before —
    then its input held open until the proxy has seen ``prompts/list``; nothing when Devin is gone first."""
    def ask(message: dict) -> None:
        stream.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
        stream.flush()

    with contextlib.suppress(OSError), os.fdopen(write_end, "w") as stream:
        ask({"id": 1, "method": "initialize", "params": {"protocolVersion": 1, "clientCapabilities": {}}})
        _until(lambda: '"id":1,"result"' in hermes_leg._read(said.parent, said.name), DEVIN_WAIT_S)
        ask({"id": 2, "method": "session/new", "params": {"cwd": str(cwd), "mcpServers": []}})
        if _until(lambda: any(row.get("method") == AGENTS[2].asks for row in leg_mcp_recorder.rows(seen)),
                  DEVIN_WAIT_S):
            time.sleep(2)  # Devin says the server is connected after it listed the prompts


def _run_devin(devin: str, work: Path, home: Path) -> int:
    agent = AGENTS[2]
    cwd = _cwd(work, agent)
    read_end, write_end = os.pipe()
    threading.Thread(target=_acp_input, args=(write_end, cwd, _seen_log(work, agent), work / "devin.out"),
                     daemon=True).start()
    try:
        with (work / "devin.out").open("w") as out:
            return subprocess.run([devin, "acp"], cwd=str(cwd), env=_env(home, work), stdin=read_end,  # noqa: S603
                                  stdout=out, stderr=subprocess.DEVNULL, timeout=180, check=False).returncode
    finally:
        os.close(read_end)


RUNS = {"cursor": _run_cursor, "amp": _run_amp, "devin": _run_devin}


def _each_agent(work: Path, home: Path, broken: str) -> dict:
    """Each agent on this machine through its own command; what each left, and the ones that are not here."""
    ran: dict = {"skipped": [], "agents": {}}
    for agent in AGENTS:
        binary = _binary(agent)
        if not binary:
            ran["skipped"].append(f"{agent.program} is not on this machine (SMOKE_{agent.id.upper()}_BIN)")
            continue
        recorder = _bridge(work, home, agent, broken)
        try:
            rc = RUNS[agent.id](binary, work, home)
        finally:
            if recorder:
                recorder.shutdown()
        ran["agents"][agent.id] = {"rc": rc, "version": hermes_leg._version(binary),
                                   "mcp_recorded": recorder is not None}
        if agent.id == "devin":
            said = hermes_leg._read(work, "devin.out")
            ran["agents"]["devin"]["sessions"] = sorted(set(re.findall(r'"sessionId":"([^"]+)"', said)))
    return ran


def drive(origin: str, work: Path) -> dict:
    if not any(_binary(agent) for agent in AGENTS):
        return {"skipped": "none of cursor-agent, amp, devin is on this machine"}
    broken, token = os.environ.get("SMOKE_SIGNIN_AGENTS_BREAK", ""), os.environ["AIC_SESSION_TOKEN"]
    home = work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    try:
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"])
        if broken == "no-marker":
            _unmark(home)
        ran = _each_agent(work, home, broken)
    finally:
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "install_rc": install_rc, **ran}


def _installed(log: str, evidence: dict, agent: Agent) -> str:
    named = re.search(rf"(?m)^\s*- {re.escape(agent.name)} \(.*\): Council installed [a-z, ]*\bmcp\b", log)
    return hermes_leg._seen(evidence["install_rc"] == 0 and bool(named),
                           f"install exit {evidence['install_rc']}; no line naming {agent.name} with mcp")


def _reaches(work: Path, agent: Agent) -> str:
    said = hermes_leg._read(work, f"{agent.id}.out")
    return hermes_leg._seen(agent.connected in said,
                           f"{agent.name} did not say Council's server answered it ({agent.connected!r}): "
                           f"{said[-160:]!r}")


def _amp_marked(work: Path) -> str:
    """``ok`` when the marker of the thread Council's plugin was handed sat, once the plugin was done, under
    the main ``amp`` process and under no other (not under the plugin runtime, a child of the main one)."""
    try:
        ran = json.loads((work / "amp-plugin.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "Amp's plugin was not handed session.start (no amp-plugin.json)"
    found = ran.get("markers", {})
    under = sorted(pid for pid, session in found.items() if session == ran["thread"])
    if under == [str(ran["pid"])]:
        return "ok"
    return (f"the session of Amp's thread {ran['thread']!r} is under {under or 'no process'}, not under the "
            f"main amp process {ran['pid']} that starts Council's bridge (exit {ran['rc']}; markers {found})")


def _attributed(work: Path, ran: dict, agent: Agent) -> str:
    if agent.id == "amp":
        return _amp_marked(work)
    return leg_mcp_recorder.carries_the_session(_seen_log(work, agent), bool(ran[agent.id].get("mcp_recorded")),
                                                agent.name, ran[agent.id].get("sessions", []), method=agent.asks)


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    ran = evidence.get("agents", {})
    if "error" in evidence:
        verdicts = {f"{agent.id}_{promise}": evidence["error"] for agent in AGENTS for promise in PROMISES}
        return {**verdicts, **{f"{agent}_attributed": evidence["error"] for agent in ATTRIBUTED}}
    log, verdicts = hermes_leg._read(work, "install.log"), {}
    for agent in (agent for agent in AGENTS if agent.id in ran):
        verdicts[f"{agent.id}_installed"] = _installed(log, evidence, agent)
        verdicts[f"{agent.id}_reaches"] = _reaches(work, agent)
        verdicts[f"{agent.id}_tree"] = leg_mcp_recorder.names_a_tree(
            _seen_log(work, agent), bool(ran[agent.id].get("mcp_recorded")), agent.name, method=agent.asks)
        if agent.id in ATTRIBUTED:
            verdicts[f"{agent.id}_attributed"] = _attributed(work, ran, agent)
    return verdicts


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: signin_agents_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
