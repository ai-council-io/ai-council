"""The agent registry (`council-hooks/agents.json`, HK-7.1) says what the installer puts into each
agent, and the installer does exactly that.

The real installer — on the download road, carrying this tree's program, so it finds the agents
itself — runs into a throwaway HOME holding Claude Code's and Codex's directories; the program then
names, through `agents --here`, where every level of every agent resolves in that HOME. For an
agent with an install target each level the target claims holds Council there, and each level it
withholds does not; for an agent whose target is pending, nothing of Council appeared at any of
its places. The registry is read through the program, so the program's copy and the file must be
one.

What it does not see: whether a place is the one the AGENT reads — that is a live run of the agent
(the agent × level table in the knowledge base). "Holds Council" means the file names
`ai-council` or the directory has an `ai-council` (or `ai-council.<ext>`) entry; the shape of what is written is the
installer tests' business. Places are resolved for this system only, with no agent variable set.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.council_hooks_program import CRATE, program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install

#: The installer tests' stand-ins for Council and MCP, found by pytest under these names.
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council


def _target_dirs() -> tuple[str, ...]:
    """The directory, relative to HOME, by which the program finds each agent the registry gives a
    target — read off the registry, so a target added there is in the installed HOME too. Where the
    directory counts only holding an entry the agent itself keeps (``holding``), that entry, made a
    directory: the program asks only whether it exists."""
    found = []
    for agent in json.loads((CRATE / "agents.json").read_text(encoding="utf-8"))["agents"]:
        if not (agent.get("install") or {}).get("target"):
            continue
        detect_dir = agent["detect"]["dirs"][0]
        held = detect_dir.get("holding") if isinstance(detect_dir, dict) else None
        place = detect_dir["place"] if held else detect_dir
        place = place["linux"] if isinstance(place, dict) else place
        place = re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", place).removeprefix("~/")
        found.append(f"{place}/{held[0]}" if held else place)
    return tuple(found)


#: The agents whose directories the installed HOME holds: every agent the installer has a target for.
AGENT_DIRS = _target_dirs()


def _here(home: Path, **agent_env: str) -> list[dict[str, Any]]:
    """`council-hooks agents --here` with HOME, PATH and only the agent variables given."""
    env = {**hook_isolation_env(), "HOME": str(home), "PATH": os.environ["PATH"], **agent_env}
    answer = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "agents", "--here"], env=env, capture_output=True, text=True, check=True,
    )
    return json.loads(answer.stdout)


#: What shows a level of Council in a file that holds several levels of one agent (Gemini's and
#: Qwen's settings.json carry both hooks and servers, Hermes's config.yaml too): the hook program's
#: registration, or the server entry's key — `"ai-council":` in JSON, `ai-council:` in YAML. Naming
#: Council anywhere is not evidence of the level asked about there: `ai-council-bin` is not the key.
_LEVEL_IN_A_SHARED_FILE = {
    # A hook registration names its agent (`council-hooks --agent <id> <hook>`, HK-7.7); the program's path
    # alone is no evidence, since the MCP bridge in the same file runs the program too (HK-7.43).
    "hooks": re.compile(r"--agent\b"),
    "mcp": re.compile(r"""(?:^|["'\s])ai-council["']?\s*:""", re.MULTILINE),
}


def _holds_council(place: Path, level: str = "", shared: bool = False) -> bool:
    """A directory holds Council by an entry named for it — `ai-council`, or `ai-council.md` where the
    agent reads every file of a kind there (Kiro's steering), or a file of one event that runs the program's
    `hook-file` (Cline's hooks, named after their events); a file holds it by naming it — or, when the file is
    shared between levels, by that level's own evidence."""
    if place.is_dir():
        return any(entry.name == "ai-council" or entry.name.startswith("ai-council.") or _is_council_event_file(entry)
                   for entry in place.iterdir())
    text = place.read_text(encoding="utf-8", errors="replace") if place.is_file() else ""
    if shared and level in _LEVEL_IN_A_SHARED_FILE:
        return bool(_LEVEL_IN_A_SHARED_FILE[level].search(text))
    return "ai-council" in text


def _is_council_event_file(entry: Path) -> bool:
    if not entry.is_file():
        return False
    with entry.open(encoding="utf-8", errors="replace") as text:
        first = text.readline().rstrip("\n")
    return first.startswith("#!") and first.endswith(" hook-file")


def _installed_by() -> dict[tuple[str, str], str]:
    """(agent, level) → the agent whose target writes that level's place (``levels.<level>.installed_by``,
    Copilot in VS Code's hooks — Copilot CLI's directory)."""
    agents = json.loads((CRATE / "agents.json").read_text(encoding="utf-8"))["agents"]
    return {(agent["id"], level): entry["installed_by"] for agent in agents
            for level, entry in agent["levels"].items() if "installed_by" in entry}


def broken_claims(rows: list[dict[str, Any]]) -> list[str]:
    """Every place where the registry's word about an install and the installed HOME disagree. A level
    another agent's target writes is claimed exactly when that agent's row claims it."""
    wrong, by = [], _installed_by()
    claims = {row["id"]: set(row["council"]) for row in rows}
    for row in rows:
        council = set(row["council"]) | {level for (agent, level), other in by.items()
                                         if agent == row["id"] and level in claims.get(other, set())}
        places = list(row["places"].values())
        for level, place in row["places"].items():
            holds = _holds_council(Path(place), level, places.count(place) > 1)
            if level in council and not holds:
                wrong.append(f"{row['id']}: the registry installs {level} at {place}, and Council is not there")
            elif level not in council and holds:
                wrong.append(f"{row['id']}: the registry does not install {level}, and Council is at {place}")
    return wrong


def _install(tmp_path: Path, served: tuple[str, Path], mcp: str, **env: str) -> Path:
    """An install with a key, as Profile's one-liner runs it: a target may write nothing without one
    (Claude Desktop hands its servers no environment of the person's)."""
    keyed = {"AI_COUNCIL_API_TOKEN": "aic_registry_gate", **env}
    home, result = _run_install(tmp_path, served, mcp, AGENT_DIRS, **keyed)
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home


@pytest.fixture()
def installed(tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str) -> tuple[Path, list[dict[str, Any]]]:
    """One real install; (its HOME, the program's places in it)."""
    home = _install(tmp_path, served_council, fake_mcp)
    return home, _here(home)


def test_the_program_serves_the_registry_file_itself() -> None:
    answer = subprocess.run(  # noqa: S603
        [str(program()), "agents"], capture_output=True, text=True, check=True,
        env={**hook_isolation_env(), "PATH": os.environ["PATH"]},
    )
    assert answer.stdout == (CRATE / "agents.json").read_text(encoding="utf-8")


def test_every_install_claim_holds_in_an_installed_home(installed: tuple[Path, list[dict[str, Any]]]) -> None:
    home, rows = installed
    claimed = [row for row in rows if row["council"]]
    targets = [row["id"] for row in claimed]
    assert targets == [
        "claude-code", "claude-desktop", "codex", "qwen-code", "gemini-cli", "antigravity", "cursor",
        "grok-build", "hermes", "deepseek-harness", "pi", "oh-my-pi", "opencode", "kiro", "copilot-cli",
        "copilot-vscode",
        "copilot-jetbrains", "kilo-code", "openclaw", "factory-droid", "trae", "trae-cn",
        "codebuddy", "kimi-code", "amp", "devin", "junie", "cline", "zed", "goose", "crush", "warp",
    ], "control: the targets there are today"
    assert len(rows) >= 30, "control: the whole registry was read"
    wrong = broken_claims(rows)
    assert not wrong, "\n".join([*wrong, f"installed into {home}"])


def test_a_wrong_claim_is_named(installed: tuple[Path, list[dict[str, Any]]]) -> None:
    """The check run on claims known to be false: each must be named, or it measures nothing."""
    home, rows = installed
    edited = json.loads(json.dumps(rows))
    claude = next(row for row in edited if row["id"] == "claude-code")
    codex = next(row for row in edited if row["id"] == "codex")
    claude["places"]["skill"] = str(home / ".claude" / "skillz")
    claude["council"].append("rules")
    codex["places"]["skill"] = str(home / ".codex" / "skillz")
    # A file shared between levels: Gemini CLI's hook lives in the settings.json its server is in; with
    # Council's hook taken out of that file, the registry's "hooks" there is a claim known to be false.
    settings = home / ".gemini" / "settings.json"
    doc = json.loads(settings.read_text(encoding="utf-8"))
    assert doc.pop("hooks", None), "control: the install put Council's hook into Gemini's settings"
    settings.write_text(json.dumps(doc), encoding="utf-8")
    qwen = next(row for row in edited if row["id"] == "qwen-code")
    qwen["council"].remove("mcp")
    wrong = broken_claims(edited)
    assert any(w.startswith("gemini-cli: the registry installs hooks") for w in wrong), wrong
    assert any(w.startswith("qwen-code: the registry does not install mcp") for w in wrong), wrong
    assert any("claude-code" in w and "skill" in w and "skillz" in w for w in wrong), wrong
    assert any("claude-code" in w and "rules" in w for w in wrong), wrong
    assert any(w.startswith("codex: the registry installs skill") and "skillz" in w for w in wrong), wrong


def test_install_claims_hold_under_the_agents_own_config_directory(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    """Claude Code reads its settings, skills and servers from `$CLAUDE_CONFIG_DIR` when it is set
    (measured 2026-11-17 on 2.1.326: hooks fired from `$CLAUDE_CONFIG_DIR/settings.json` alone), so
    an install under that variable must put Council where the registry says it then lives."""
    config = tmp_path / "claude-config"
    config.mkdir()
    home = _install(tmp_path, served_council, fake_mcp, CLAUDE_CONFIG_DIR=str(config))
    rows = _here(home, CLAUDE_CONFIG_DIR=str(config))
    claude = next(row for row in rows if row["id"] == "claude-code")
    assert all(place.startswith(str(config)) for place in claude["places"].values()), claude
    wrong = broken_claims(rows)
    assert not wrong, "\n".join([*wrong, f"installed into {home} with CLAUDE_CONFIG_DIR={config}"])


def _describes(agent_id: str, home: Path) -> subprocess.CompletedProcess[str]:
    """`council-hooks install <agent> describe` — the program's target for the agent, asked where it writes."""
    env = {**hook_isolation_env(), "HOME": str(home), "PATH": os.environ.get("PATH", "")}
    return subprocess.run([str(program()), "install", agent_id, "describe"], capture_output=True, text=True,
                          check=False, env=env)


def test_every_target_in_the_registry_is_one_the_program_runs(tmp_path: Path) -> None:
    """Since HK-4.1 step 1c the installer is a loader and the program runs every target itself: one
    the registry names must be one the program answers for; an id that is no target is refused."""
    registry = json.loads((CRATE / "agents.json").read_text(encoding="utf-8"))
    claimed = sorted(agent["id"] for agent in registry["agents"] if "target" in agent["install"])
    assert claimed, "control: the registry names at least one target"
    wrong = [f"{agent}: exit {result.returncode}: {result.stderr.strip()}"
             for agent in claimed if (result := _describes(agent, tmp_path / agent)).returncode != 0]
    assert not wrong, "\n".join(wrong)
    assert _describes("no-such-agent", tmp_path / "none").returncode != 0, "control: an unknown agent is refused"


def test_the_minimum_claude_code_version_has_one_copy_the_registry_s() -> None:
    """HK-D7: the version below which Claude Code gets no hook on the program is the registry's
    `min_version` for claude-code, which the program's install step reads itself
    (`council-hooks/src/install/claude_code/version.rs`); the installer keeps no second copy of it,
    and a copy would drift. The step's own tests hold the comparison against the registry's number."""
    root = Path(__file__).resolve().parents[3]
    registry = json.loads((root / "council-hooks" / "agents.json").read_text(encoding="utf-8"))
    wanted = next(a["min_version"] for a in registry["agents"] if a["id"] == "claude-code")
    installer = (root / "scripts" / "install-hooks.sh").read_text(encoding="utf-8")
    assert wanted not in installer, f"install-hooks.sh carries a copy of the minimum version {wanted}"
    step = (root / "council-hooks" / "src" / "install" / "claude_code" / "version.rs").read_text(encoding="utf-8")
    assert '["min_version"]' in step, "the install step no longer reads the registry's min_version"


def _program_hooks() -> set[str]:
    """The hooks the program carries, as `describe` names them."""
    answer = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "describe"], capture_output=True, text=True, check=True,
        env={**hook_isolation_env(), "PATH": os.environ["PATH"]},
    )
    return {hook["name"] for hook in json.loads(answer.stdout)["hooks"]}


def _registered(place: Path, agent_id: str) -> set[str]:
    """The program's hooks an agent's hook place registers: `--agent <id> <hook>` in its files, the
    hooks a plugin's registration runs (`registration.json` in Council's plugin directory, or
    `ai-council.json` beside a plugin of one file), and the hooks a file of one event lists."""
    files = [p for p in place.rglob("*") if p.is_file()] if place.is_dir() else [place] if place.is_file() else []
    found: set[str] = set()
    for file in files:
        text = file.read_text(encoding="utf-8", errors="replace")
        # The shell form `--agent <id> <hook>` and Claude Code's args form `"--agent", "<id>", "<hook>"`.
        found |= set(re.findall(rf"--agent[\s\",]+{re.escape(agent_id)}[\s\",]+([a-z][a-z-]*)", text))
        doc = json.loads(text) if file.name in ("registration.json", "ai-council.json") else {}
        if isinstance(doc, dict) and doc.get("agent") == agent_id and isinstance(doc.get("hooks"), dict):
            found |= {hook for hooks in doc["hooks"].values() for hook in hooks}
        found |= _event_file_hooks(text, agent_id)
    return found


def _event_file_hooks(text: str, agent_id: str) -> set[str]:
    """The hooks a file of one event lists (Cline's form): after its `#!<program> hook-file` line, the
    registration the program's `hook-file` reads — `{"agent", "event", "hooks": [{"hook", …}]}`."""
    first, _, body = text.partition("\n")
    if not (first.startswith("#!") and first.endswith(" hook-file")):
        return set()
    doc = json.loads(body)
    if doc.get("agent") != agent_id:
        return set()
    return {row["hook"] for row in doc.get("hooks", [])}


def _lacks(home: Path) -> dict[str, set[str]]:
    """The hooks each found agent cannot run, from the sixth column of `agents --found`; its `hooks`
    entry is said of the whole level (not checked live, HK-D14) and names no hook, so it is left out."""
    env = {**hook_isolation_env(), "HOME": str(home), "PATH": os.environ["PATH"]}
    answer = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "agents", "--found"], env=env, capture_output=True, text=True, check=True,
    )
    lacks: dict[str, set[str]] = {}
    for line in answer.stdout.splitlines():
        fields = line.split("\t")
        said = fields[5] if len(fields) > 5 else "-"
        named = set() if said == "-" else {entry.split("=", 1)[0] for entry in said.split("|")}
        lacks[fields[0]] = named - {"hooks"}
    return lacks


def test_every_hook_of_the_program_is_registered_or_named_as_one_the_agent_cannot_run(
    installed: tuple[Path, list[dict[str, Any]]],
) -> None:
    """HK invariant 11, held for every agent Council puts hooks into: a hook the program carries is in
    the agent's hook place, or the agent's adapter names it with why — never silently absent, never both.
    A hook added to the program, or an agent given hooks, without either fails here by name. A part of a
    hook the agent lacks (`<hook>:<part>`) belongs to a hook that IS registered there."""
    home, rows = installed
    carried, lacks = _program_hooks(), _lacks(home)
    assert {"update-notice", "knowledge-tree"} <= carried, "control: the program's hooks were read"
    wrong = []
    for row in rows:
        if "hooks" not in row["council"]:
            continue
        registered = _registered(Path(row["places"]["hooks"]), row["id"]) & carried
        named = lacks.get(row["id"], set())
        lacked = {name for name in named if ":" not in name}
        partly = {name.split(":", 1)[0] for name in named if ":" in name}
        if registered | lacked != carried or registered & lacked or not partly <= registered:
            wrong.append(f"{row['id']}: registered {sorted(registered)}, cannot run {sorted(lacked)}, "
                         f"the program carries {sorted(carried)}")
    assert not wrong, "\n".join(wrong)
