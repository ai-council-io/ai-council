"""An agent's smoke leg never lets an approval bypass stand in for the trust Council's install gives.

A leg that skips the agent's approval prompts (``--yolo`` and the like) can hide what every person sees:
Codex's leg passed with ``default_tools_approval_mode = "approve"`` while Codex asked before each read of
Council (HK-7.24). Measured on 2026-12-01 (HK-7.26, ``knowledge/note/531599b5af9049dab752c8886284c599``):

- Crush, Hermes, opencode, pi, oh-my-pi and Codex run Council's tools headless with no bypass, so their
  legs carry none; so does Goose, whose default mode is auto (measured on 1.61.1, HK-7.35),
  and Cline, which runs a prompt with its tools approved unless told otherwise (``cline --help``, 3.0.76);
- Qwen Code, Gemini CLI, Antigravity and Grok Build ask before every MCP call and refuse it headless,
  so Council's install trusts Council's server in them (owner decision HK-D18). Their legs' main run
  still passes a bypass — the agent's OWN shell and file tools ask too, and the leg's other promises
  need them — so each makes a second run with no bypass (``scripts/internal/leg_trust.py``) whose
  verdict ``trusted`` holds the trust.

The population is every ``_run_*`` function of ``scripts/internal/*_leg.py``, each run with
``subprocess.run`` captured, so the argv judged is the one the leg would start the agent with.
"""
from __future__ import annotations

import importlib
import inspect
import json
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[3]
LEGS = REPO / "scripts" / "internal"
REGISTRY = REPO / "council-hooks" / "agents.json"

#: The second run as a leg's drive must start it: the main command handed to ``leg_trust.rerun``, which
#: takes the bypass out, and the command it hands back run as it is.
SECOND_RUN = re.compile(r"leg_trust\.rerun\(work, _argv\(\w+\), lambda argv, where: _run_\w+\(\s*argv, where,")

#: Each leg's run function and the registry id of the agent it starts.
RUNS: dict[tuple[str, str], tuple[str, ...]] = {
    ("codex_leg", "_run_codex"): ("codex",),
    ("qwen_leg", "_run_qwen"): ("qwen-code",),
    ("gemini_cli_leg", "_run_gemini"): ("gemini-cli",),
    ("antigravity_leg", "_run_agy"): ("antigravity",),
    ("grok_leg", "_run_grok"): ("grok-build",),
    ("hermes_leg", "_run_hermes"): ("hermes",),
    ("crush_leg", "_run_crush"): ("crush",),
    ("dsh_leg", "_run_dsh"): ("deepseek-harness",),
    ("copilot_leg", "_run_copilot"): ("copilot-cli",),
    ("factory_leg", "_run_droid"): ("factory-droid",),
    ("codebuddy_leg", "_run_codebuddy"): ("codebuddy",),
    ("goose_leg", "_run_goose"): ("goose",),
    ("kimi_leg", "_run_kimi"): ("kimi-code",),
    ("junie_leg", "_run_junie"): ("junie",),
    ("cline_leg", "_run_cline"): ("cline",),
    ("plugin_leg", "_run_agent"): ("pi", "oh-my-pi", "opencode", "kilo-code", "openclaw"),
    ("vscode_leg", "_run_code"): ("copilot-vscode",),
    ("signin_agents_leg", "_run_cursor"): ("cursor",),
    ("signin_agents_leg", "_run_amp"): ("amp",),
    ("signin_agents_leg", "_run_devin"): ("devin",),
}


def _leg(name: str) -> ModuleType:
    if str(LEGS) not in sys.path:
        sys.path.insert(0, str(LEGS))
    return importlib.import_module(name)


def _call(leg: ModuleType, function: str, agent: str, first: object, tmp_path: Path) -> None:
    work, home = tmp_path / "work", tmp_path / "home"
    work.mkdir(exist_ok=True)
    home.mkdir(exist_ok=True)
    call = getattr(leg, function)
    if leg.__name__ == "plugin_leg":
        call(leg.AGENTS[agent], first, work, home)
    elif function in ("_run_qwen", "_run_gemini", "_run_copilot"):
        call(first, work, home, 9, ("", ""))
    elif function in ("_run_agy", "_run_dsh", "_run_junie"):
        call(first, work, home, 9)
    elif function in ("_run_codex", "_run_grok", "_run_droid", "_run_codebuddy", "_run_kimi"):
        call(first, work, home, ("", ""))
    elif function == "_run_code":
        call(first, work, home, work)
    else:
        call(first, work, home)


def _started(module: str, function: str, agent: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
             bypass: bool = True) -> list[str]:
    """The argv the leg's run function starts the agent with — the main run's, or with ``bypass`` off the
    second run's — nothing started."""
    leg = _leg(module)
    trust = _leg("leg_trust")
    seen: list[list[str]] = []

    def run(argv: list[str], *_: object, **__: object) -> subprocess.CompletedProcess[str]:
        seen.append([str(arg) for arg in argv])
        return subprocess.CompletedProcess(argv, 0, "", "")

    def popen(argv: list[str], *_: object, **__: object) -> SimpleNamespace:
        """A leg that needs the agent's pid (Amp's ``plugins exec``) starts it with ``Popen``."""
        seen.append([str(arg) for arg in argv])
        return SimpleNamespace(pid=0, wait=lambda **_: 0)

    monkeypatch.setattr(leg, "subprocess", SimpleNamespace(run=run, Popen=popen, DEVNULL=subprocess.DEVNULL,
                                                           STDOUT=subprocess.STDOUT, PIPE=subprocess.PIPE))
    binary = str(tmp_path / "agent-binary")
    first: object = binary
    if hasattr(leg, "_argv"):
        first = leg._argv(binary) if bypass else trust.without_bypass(leg._argv(binary))
    _call(leg, function, agent, first, tmp_path)
    # VS Code's leg starts the agent under `timeout` and `xvfb-run`: the agent is wherever it stands in argv.
    started = [argv for argv in seen if binary in argv]
    assert started, f"{module}.{function} started no agent: {seen}"
    return started[-1]


def _bypasses(argv: list[str]) -> list[str]:
    bypass = _leg("leg_trust").BYPASS
    pairs = zip(argv, argv[1:] + [""], strict=True)
    yolo = [f"{a} {b}" for a, b in pairs if a == "--approval-mode" and b == "yolo"]
    return [arg for arg in argv if arg in bypass] + yolo


def _trusted_by_the_install(agent: str) -> bool:
    record = next(a for a in json.loads(REGISTRY.read_text(encoding="utf-8"))["agents"] if a["id"] == agent)
    mcp = record.get("install", {}).get("mcp", {})
    return bool(mcp.get("trust")) or mcp.get("extra", {}).get("trust") is True


#: Evidence of a drive whose runs reached the model with no request: every key the four judges read.
_EMPTY_RUN = {"install_rc": 0, "notice": "", "checkpoint_expected": False, "sessions": [],
              "trusted": {"first_request": 1, "rc": 0}}


def _trusted_verdict(module: str, tmp_path: Path) -> str:
    """What the leg's judge says of the run with no bypass, on evidence of runs that got no answer — a
    verdict the judge computes, not a key it lists."""
    work = tmp_path / "judged"
    (work / "model").mkdir(parents=True)
    (work / "evidence.json").write_text(json.dumps(_EMPTY_RUN), encoding="utf-8")
    return str(_leg(module).judge(work).get("trusted", ""))


def test_every_leg_s_run_function_is_judged() -> None:
    found = {(path.stem, name) for path in LEGS.glob("*_leg.py")
             for name in re.findall(r"(?m)^def (_run_\w+)\(", path.read_text(encoding="utf-8"))}
    assert found == set(RUNS), f"legs whose run is not judged: {sorted(found - set(RUNS))}"


@pytest.mark.parametrize(("module", "function", "agent"),
                         [(m, f, a) for (m, f), agents in RUNS.items() for a in agents])
def test_a_bypass_in_the_main_run_comes_with_a_run_that_holds_the_install_s_trust(
    module: str, function: str, agent: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    bypassed = _bypasses(_started(module, function, agent, tmp_path, monkeypatch))
    if not bypassed:
        return
    leg = _leg(module)
    assert hasattr(leg, "_argv"), f"{module} starts {agent} with {bypassed} and has no run without it"
    second = _started(module, function, agent, tmp_path, monkeypatch, bypass=False)
    assert not _bypasses(second), f"{module}'s second run still bypasses approval: {second}"
    drive = inspect.getsource(leg.drive)
    assert SECOND_RUN.search(drive), (f"{module}'s drive does not hand its main command to leg_trust.rerun, "
                                      "which takes the bypass out, and run what it gets back")
    verdict = _trusted_verdict(module, tmp_path)
    assert verdict.startswith("the run without the approval bypass"), (
        f"{module} makes a run without the bypass and does not judge it: {verdict!r}")
    assert _trusted_by_the_install(agent), (f"{module} bypasses approval for {agent}, whose install does not "
                                            "trust Council's server — the bypass hides what a person sees")
