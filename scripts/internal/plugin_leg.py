"""Smoke legs 16zu (pi), 16zv (oh-my-pi), 16zw (opencode), 16zzi (Kilo Code) and 16zzj (OpenClaw): drive the
real agent on a fake model, and judge what it left — the agents that run Council's plugin in their own process
(HK-6.6, HK-6.7, HK-7.35).

``drive <agent> <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), plants
the agent's model file naming a stand-in model, installs Council into that throwaway HOME (with Claude
Code's folder too) with the origin's own ``install-hooks.sh``, plants an update notice, and runs the agent
headless (``-p``; ``opencode run``; ``kilo run``; ``openclaw agent --local``) against a stand-in OpenAI Chat
Completions API that records every request (``hermes_leg``'s). The stand-in calls Council's ``list_projects``
— by the name pi, opencode and Kilo list it under, the shell command oh-my-pi mounts it as, or the deferred id
OpenClaw's ``dispatch_action`` takes — then a shell command, then answers in text. OpenClaw loads Council's
plugin only once the person consents; the drive consents as a person does (``openclaw plugins install --link …
--accept-capabilities``) after the install, never the installer.
Each agent also loads Council's skill and its rules file by itself; the judge holds both to the model's
requests (HK-7.13) — pi's skill to pi's own place, as pi prints its path; oh-my-pi and opencode print none.
After the run the drive waits for the self-update hook's status (pi's ``session_start``, opencode's and
Kilo's and OpenClaw's ``plugin.setup``): the install was just taken from the origin, so the verdict is known —
``up-to-date``.
Everything lands in ``<work>/evidence.json`` and the files beside it, and the key is revoked whatever
happened.

``judge <agent> <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or
the reason it failed. The leg turns each into its PASS or FAIL line.

``<agent>`` is ``pi``, ``oh-my-pi``, ``opencode``, ``kilo-code`` or ``openclaw``. The agent is the program
``SMOKE_PI_BIN`` / ``SMOKE_OMP_BIN`` / ``SMOKE_OPENCODE_BIN`` / ``SMOKE_KILO_BIN`` / ``SMOKE_OPENCLAW_BIN`` names,
else ``pi`` / ``omp`` / ``opencode`` / ``kilo`` / ``openclaw`` on PATH; without one the leg says so and verifies
nothing. ``SMOKE_PI_BREAK`` / ``SMOKE_OMP_BREAK`` / ``SMOKE_OPENCODE_BREAK`` / ``SMOKE_KILO_BREAK`` /
``SMOKE_OPENCLAW_BREAK`` break one link on purpose (``no-install``, ``registration``, ``no-agent``,
``no-notice``, ``no-marker``; OpenClaw also ``no-consent``; pi, oh-my-pi, opencode and Kilo also ``http-mcp``)
so each promise can be seen red live. pi, oh-my-pi, opencode and Kilo reach Council through the hook program's MCP
bridge, which each starts in its working folder (HK-7.43): a recording proxy stands between the bridge and
the stand (``leg_mcp_recorder``), a tool call must name the working tree the agent runs in — a git folder
of its own — and ``http-mcp`` puts back the remote entry an earlier install wrote. A tool call must also carry
the agent's own session id, read off its record after the run, from the marker the ``session-marker`` hook
wrote under the agent's process; ``no-marker`` takes that hook out of the plugin's registration and reddens
that alone.

What it does not do: sign in — the model is the stand-in — or run the agent's terminal interface. Nor
skip a permission prompt: all five call Council's tools headless without asking (measured on pi 1.6.0,
oh-my-pi 19.1.0 and opencode 2.3.2, HK-7.26; Kilo Code CLI 7.8.40 without ``--auto`` and OpenClaw 2026.12.1,
HK-7.35), so each runs as a person runs it.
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
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
from pathlib import Path

import hermes_leg
import leg_context
import leg_evidence
import leg_machine
import leg_mcp_recorder


@dataclass(frozen=True)
class Agent:
    id: str
    binary: str
    bin_env: str
    break_env: str
    agent_dir: str
    registration: str  # where Council's plugin's registration lies under agent_dir
    shell: str  # the agent's shell tool
    run: tuple[str, ...]  # the headless run, before the prompt
    reported: re.Pattern[str]
    own_skill: re.Pattern[str] | None  # where the agent lists Council's skill from, where it prints a path
    rules_name: str  # the agent Council's rules block names
    mcp: str = ""  # where Council's bridge is registered under agent_dir; "" — not through the bridge yet
    mcp_key: leg_mcp_recorder.Key = "mcpServers"
    remote: tuple[tuple[str, object], ...] = ()  # the fields of the remote entry an earlier install wrote
    record: tuple[str, str] = ("", "")  # the agent's own record of its sessions under HOME: a folder of
    # ``<time>_<id>.jsonl`` files a level down, or a SQLite database and the query naming the ids


_PI_RUN = ("-p", "--model", "smoke/smoke-model")
_OPENCODE_RUN = ("run", "--standalone", "--format", "json", "-m", "smoke/smoke-model")
_KILO_RUN = ("run", "--format", "json", "-m", "smoke/smoke-model")
_OPENCLAW_RUN = ("agent", "--local", "--agent", "main", "--session-id", "smoke", "--json", "--message")
AGENTS = {
    "pi": Agent("pi", "pi", "SMOKE_PI_BIN", "SMOKE_PI_BREAK", ".pi/agent", "extensions/ai-council/registration.json",
                "bash", _PI_RUN,
                re.compile(r"(?m)^\s*- pi \(.*\): Council installed hooks, mcp, skill, rules"),
                re.compile(r"/\.pi/agent/skills/ai-council/SKILL\.md$"), "pi", "mcp.json",
                remote=(("exposure", "direct"),), record=(".pi/agent/sessions", "")),
    "oh-my-pi": Agent("oh-my-pi", "omp", "SMOKE_OMP_BIN", "SMOKE_OMP_BREAK", ".omp/agent",
                      "extensions/ai-council/registration.json", "bash", _PI_RUN,
                      re.compile(r"(?m)^\s*- oh-my-pi \(.*\): Council installed hooks, mcp, skill, rules"),
                      None, "oh-my-pi", "mcp.json", remote=(("type", "http"),),
                      record=(".omp/agent/sessions", "")),
    "opencode": Agent("opencode", "opencode", "SMOKE_OPENCODE_BIN", "SMOKE_OPENCODE_BREAK", ".config/opencode",
                      "plugins/ai-council/registration.json", "shell", _OPENCODE_RUN,
                      re.compile(r"(?m)^\s*- opencode \(.*\): Council installed hooks, mcp, skill, rules"),
                      None, "opencode", "opencode.jsonc", ("mcp", "servers"),
                      (("type", "remote"), ("codemode", False)),
                      (".local/share/opencode/opencode.db", "SELECT id FROM session_v2")),
    "kilo-code": Agent("kilo-code", "kilo", "SMOKE_KILO_BIN", "SMOKE_KILO_BREAK", ".config/kilo",
                       "plugin/ai-council.json", "bash", _KILO_RUN,
                       re.compile(r"(?m)^\s*- Kilo Code \(.*\): Council installed hooks, mcp, skill, rules"),
                       None, "Kilo Code", "kilo.jsonc", "mcp", (("type", "remote"), ("enabled", True)),
                       (".local/share/kilo/kilo.db", "SELECT id FROM session")),
    "openclaw": Agent("openclaw", "openclaw", "SMOKE_OPENCLAW_BIN", "SMOKE_OPENCLAW_BREAK", ".openclaw",
                      "ai-council/registration.json", "exec", _OPENCLAW_RUN,
                      re.compile(r"(?m)^\s*- OpenClaw \(.*\): Council installed hooks, mcp, skill, rules"),
                      None, "OpenClaw", "openclaw.json", ("mcp", "servers"), (("transport", "streamable-http"),),
                      (".openclaw/agents/main/agent/openclaw-agent.sqlite",
                       "SELECT current_session_id FROM session_nodes")),
}
SHELL = {"command": "echo smoke-plugin > smoke-plugin.txt"}
#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"


# --- the stand-in model -------------------------------------------------------------------------


#: oh-my-pi 19.1.0 mounts MCP tools as shell commands and names them in its system prompt ("MCP Tool
#: Commands … run each as a command with the bash tool"), not as tools.
MOUNTED = re.compile(r"`(mcp__\w*list_projects)`")
#: OpenClaw 2026.12.1 lists MCP tools as deferred ids in its system prompt and calls them through
#: dispatch_action ("Deferred MCP tools … call tool_describe … then dispatch_action").
DEFERRED = re.compile(r"(mcp:ai-council:[\w-]*list_projects)")


def _council_step(body: dict) -> list[dict]:
    """Council's list_projects as the agent offers it: a tool by its listed name, else a mounted command."""
    council = next((name for name in hermes_leg._tool_names(body) if name.endswith("list_projects")), "")
    if council:
        return [{"name": council, "input": {}}]
    messages = json.dumps(body.get("messages", []))
    deferred = DEFERRED.search(messages)
    if deferred and "dispatch_action" in hermes_leg._tool_names(body):
        return [{"name": "dispatch_action", "input": {"id": deferred.group(1), "args": {}}}]
    mounted = MOUNTED.search(messages)
    return [{"name": "bash", "input": {"command": mounted.group(1)}}] if mounted else []


def _answer(agent: Agent, body: dict) -> dict:
    """Council's tool, then a shell command, then text."""
    if not body.get("tools"):
        return {"role": "assistant", "content": "smoke"}
    steps = _council_step(body) + [{"name": agent.shell, "input": SHELL}]
    done = len(hermes_leg._results(body))
    if done >= len(steps):
        return {"role": "assistant", "content": "done"}
    step = steps[done]
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": f"call_{done}", "type": "function",
        "function": {"name": step["name"], "arguments": json.dumps(step["input"])}}]}


# --- the drive ----------------------------------------------------------------------------------


def _openclaw_config(url: str) -> dict:
    """OpenClaw's own settings naming the stand-in as its one model (``models.providers``, JSON5 read as JSON)."""
    model = {"id": "smoke-model", "name": "smoke-model", "reasoning": False, "input": ["text"],
             "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
             "contextWindow": 128000, "maxTokens": 4096}
    provider = {"baseUrl": url, "apiKey": "smoke", "api": "openai-completions", "models": [model]}
    return {"agents": {"defaults": {"model": {"primary": "smoke/smoke-model"}}},
            "models": {"mode": "merge", "providers": {"smoke": provider}}}


def _plant_model(agent: Agent, home: Path, port: int) -> None:
    where = home / agent.agent_dir
    where.mkdir(parents=True, exist_ok=True)
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    url = f"http://127.0.0.1:{port}/v1"
    if agent.id == "opencode":
        provider = {"package": "@opencode/ai/providers/openai-compatible",
                    "settings": {"baseURL": url, "apiKey": "smoke"}, "models": {"smoke-model": {}}}
        config = json.dumps({"providers": {"smoke": provider}}, indent=2)
        (where / "opencode.jsonc").write_text(config, encoding="utf-8")
        return
    if agent.id == "kilo-code":
        provider = {"npm": "@ai-sdk/openai-compatible", "name": "smoke",
                    "options": {"baseURL": url, "apiKey": "smoke"}, "models": {"smoke-model": {"name": "smoke-model"}}}
        (where / "kilo.jsonc").write_text(json.dumps({"provider": {"smoke": provider}}, indent=2), encoding="utf-8")
        return
    if agent.id == "openclaw":
        (where / "openclaw.json").write_text(json.dumps(_openclaw_config(url), indent=2), encoding="utf-8")
        return
    if agent.id == "pi":
        provider = {"baseUrl": url, "api": "openai-completions", "apiKey": "smoke", "models": [{"id": "smoke-model"}]}
        (where / "models.json").write_text(json.dumps({"providers": {"smoke": provider}}), encoding="utf-8")
        return
    (where / "models.yml").write_text(
        f"providers:\n  smoke:\n    baseUrl: {url}\n    api: openai-completions\n    apiKey: smoke\n"
        "    models:\n      - id: smoke-model\n", encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str, binary: str) -> int:
    """The origin's installer, run as the person runs it: the agent's program on PATH (the installer finds
    OpenClaw by it, not by ~/.openclaw, where Council writes too)."""
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    dropped = ("PI_CODING_AGENT_DIR", "XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL")
    env = {k: v for k, v in os.environ.items() if k not in dropped}
    path = os.pathsep.join([str(Path(binary).parent), env.get("PATH", "/usr/bin:/bin")])
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key, PATH=path)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(agent: Agent, home: Path, broken: str) -> None:
    registration = home / agent.agent_dir / agent.registration
    if broken not in ("registration", "no-agent", "no-marker") or not registration.is_file():
        return
    doc = json.loads(registration.read_text(encoding="utf-8"))
    if broken == "registration":
        program = str(doc.get("program", ""))
        doc["program"] = program.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
    elif broken == "no-marker":
        doc["hooks"] = {event: [hook for hook in hooks if hook != "session-marker"]
                        for event, hooks in doc.get("hooks", {}).items()}
    else:
        doc.pop("agent", None)
    registration.write_text(json.dumps(doc), encoding="utf-8")


def _agent_env(work: Path, home: Path) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb", "PI_OFFLINE": "1",
            "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}


def _consent(agent: Agent, binary: str, work: Path, home: Path, broken: str) -> int | None:
    """OpenClaw's own consent to Council's plugin, given as the person gives it — the installer only says
    the command; None for an agent that loads Council's plugin without one."""
    if agent.id != "openclaw" or broken == "no-consent":
        return None
    argv = [binary, "plugins", "install", "--link", str(home / agent.agent_dir / "ai-council"), "--force",
            "--accept-capabilities"]
    with (work / "consent.log").open("w") as log:
        return subprocess.run(argv, cwd=str(work), env=_agent_env(work, home), stdin=subprocess.DEVNULL,  # noqa: S603
                              stdout=log, stderr=subprocess.STDOUT, timeout=300, check=False).returncode


def _bridge(agent: Agent, work: Path, home: Path, broken: str) -> ThreadingHTTPServer | None:
    """The recording proxy in front of Council's bridge, or None for an agent not on it yet; ``http-mcp``
    first puts back the remote entry an earlier install wrote, so nothing is recorded."""
    if not agent.mcp:
        return None
    config = home / agent.agent_dir / agent.mcp
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(config, key=agent.mcp_key, url_key="url", remote=dict(agent.remote))
    return leg_mcp_recorder.record_bridge(config, work / MCP_SEEN, key=agent.mcp_key)


def _sessions(agent: Agent, home: Path) -> list[str]:
    """The ids of the sessions the agent ran, read off its own record under ``home`` (``Agent.record``)."""
    place, query = agent.record
    if not query:
        return sorted({path.stem.rsplit("_", 1)[-1] for path in (home / place).glob("*/*.jsonl")
                       if not path.name.startswith(".")})
    database = home / place
    if not database.is_file():
        return []
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as connection:
        return sorted({str(row[0]) for row in connection.execute(query) if row[0]})


def _run_agent(agent: Agent, binary: str, work: Path, home: Path) -> int:
    (work / "cwd").mkdir(exist_ok=True)
    # a working tree for Council's bridge to name, as a person's project is one
    subprocess.run(["git", "init", "-q", str(work / "cwd")], check=False)  # noqa: S603, S607
    env = _agent_env(work, home)
    argv = [binary, *agent.run, "list the projects, then write a file"]
    with (work / "agent.out").open("w") as out, (work / "agent.log").open("w") as log:
        return subprocess.run(argv, cwd=str(work / "cwd"), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=300, check=False).returncode


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-plugin-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


def drive(agent: Agent, origin: str, work: Path) -> dict:
    binary = os.environ.get(agent.bin_env) or shutil.which(agent.binary) or ""
    if not binary:
        return {"skipped": f"{agent.binary} is not on this machine ({agent.bin_env})"}
    broken, token, home = os.environ.get(agent.break_env, ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name=smoke-{agent.id}-leg", token)
    model = hermes_leg._model(work / "model", lambda body: _answer(agent, body))
    try:
        _plant_model(agent, home, model.server_address[1])
        install_rc = 0 if broken == "no-install" else _install(origin, work, home, minted["raw_key"], binary)
        _break_registration(agent, home, broken)
        notice = _plant_notice(home, broken)
        consent_rc = _consent(agent, binary, work, home, broken)
        recorder = _bridge(agent, work, home, broken)
        try:
            agent_rc = _run_agent(agent, binary, work, home)
        finally:
            if recorder:
                recorder.shutdown()
        self_update = hermes_leg.self_update_status(home)
    finally:
        model.shutdown()
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"agent": agent.id, "break": broken, "version": hermes_leg._version(binary), "install_rc": install_rc,
            "agent_rc": agent_rc, "consent_rc": consent_rc, "notice": notice, "self_update": self_update,
            "mcp_recorded": recorder is not None, "sessions": _sessions(agent, home)}


# --- the judgement ------------------------------------------------------------------------------


def judge(agent: Agent, work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        keys = ("installed", "hook", "call", "skill", "rules", "self_update", "consent", "tree", "attributed")
        return dict.fromkeys(keys, evidence["error"])
    requests, log = hermes_leg._requests(work), hermes_leg._read(work, "install.log")
    answer = hermes_leg._council_answer(requests)
    seen = hermes_leg._seen
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(agent.reported.search(log)),
                          f"install exit {evidence['install_rc']}; no line naming {agent.id} with the levels it gets"),
        "hook": seen(bool(evidence["notice"]) and any(evidence["notice"] in json.dumps(body) for body in requests),
                     f"the planted update notice did not reach the model: Council's {agent.id} plugin did not run"),
        "call": seen("<projects" in answer, f"Council's list_projects did not answer the model: {answer[:160]!r}"),
        "skill": leg_context.skill(requests, agent.own_skill),
        "rules": leg_context.rules(requests, agent.rules_name),
        "self_update": hermes_leg.self_update_verdict(evidence),
        **_consent_verdict(agent, log),
        **_tree_verdict(agent, work, evidence),
    }


def _tree_verdict(agent: Agent, work: Path, evidence: dict) -> dict:
    """A tool call through Council's bridge named the working tree, and carried the agent's session from the
    hook's marker — for an agent on the bridge."""
    if not agent.mcp:
        return {}
    recorded, seen = bool(evidence.get("mcp_recorded")), work / MCP_SEEN
    return {"tree": leg_mcp_recorder.names_a_tree(seen, recorded, agent.rules_name),
            "attributed": leg_mcp_recorder.carries_the_session(seen, recorded, agent.rules_name,
                                                                evidence.get("sessions") or [])}


def _consent_verdict(agent: Agent, log: str) -> dict:
    """OpenClaw's consent is the person's: the installer must name the command, as the drive then runs it."""
    if agent.id != "openclaw":
        return {}
    named = "openclaw plugins install --link" in log and "--accept-capabilities" in log
    return {"consent": hermes_leg._seen(named, "the installer did not tell the person OpenClaw's consent command")}


def main(argv: list[str]) -> int:
    agent = AGENTS.get(argv[2]) if len(argv) > 2 else None
    if agent and len(argv) == 5 and argv[1] == "drive":
        work = Path(argv[4])
        leg_evidence.record(work, drive(agent, argv[3].rstrip("/"), work))
        return 0
    if agent and len(argv) == 4 and argv[1] == "judge":
        print(json.dumps(judge(agent, Path(argv[3]))))
        return 0
    print(f"usage: plugin_leg.py drive|judge {'|'.join(AGENTS)} [<origin>] <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
