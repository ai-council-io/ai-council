"""scripts/start-council-agent.sh: the local agent's browser tool (Playwright MCP) is installed once
into its own state directory and given to the agent through the environment (OC-7.16).

The script is RUN from a temporary root holding it and a fake host venv whose ``council-agent``
records the environment it was started with. ``node``, ``npm`` and ``npx`` are fakes on PATH: the
fake npm lays out ``@playwright/mcp`` under the prefix it is given, and the launcher it writes
records ``install-browser`` and lays out a chromium directory.

What is asserted is what the agent and the next run see:
* with node and npm the tool is installed under the state directory, chromium is fetched through
  the installed launcher, and the agent receives that launcher's directory on PATH and the
  browsers directory in PLAYWRIGHT_BROWSERS_PATH; mcp.json names ``playwright-mcp``, never npx;
* a second start installs nothing again;
* without node or npm the agent still starts, is told the browser's Node.js is missing, and gets
  no playwright entry;
* an install that ships the browser itself leaves the entry to the agent.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

_RECORD = '#!/bin/sh\necho "$(basename "$0") $*" >> "$CALLS"\n'
_NODE = _RECORD
_NPX = _RECORD
_AGENT = r"""#!/usr/bin/env bash
{
  echo "council-agent $*"
  echo "agent_path=$PATH"
  echo "agent_browsers=${PLAYWRIGHT_BROWSERS_PATH:-}"
} >> "$CALLS"
"""
_NPM = r"""#!/usr/bin/env bash
echo "npm $*" >> "$CALLS"
prefix=""
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
  if [[ "${args[i]}" == "--prefix" ]]; then prefix="${args[i + 1]}"; fi
done
[[ -n "$prefix" ]] || exit 0
mkdir -p "$prefix/node_modules/@playwright/mcp" "$prefix/node_modules/.bin"
echo '{"name":"@playwright/mcp","version":"0.0.76"}' > "$prefix/node_modules/@playwright/mcp/package.json"
cat > "$prefix/node_modules/.bin/playwright-mcp" <<'EOS'
#!/usr/bin/env bash
echo "playwright-mcp $*" >> "$CALLS"
if [[ "${1:-}" == "install-browser" ]]; then
  mkdir -p "$PLAYWRIGHT_BROWSERS_PATH/chromium-1226/chrome-linux64"
  : > "$PLAYWRIGHT_BROWSERS_PATH/chromium-1226/chrome-linux64/chrome"
fi
EOS
chmod +x "$prefix/node_modules/.bin/playwright-mcp"
"""


def _executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture(scope="module")
def machine_bin(tmp_path_factory: pytest.TempPathFactory) -> str:
    """The machine's own programs without node, npm and npx, which the tests put in themselves."""
    bindir = tmp_path_factory.mktemp("machine-bin")
    for directory in ("/usr/local/bin", "/usr/bin", "/bin"):
        for program in Path(directory).iterdir():
            if program.name not in {"node", "npm", "npx"} and not (bindir / program.name).exists():
                (bindir / program.name).symlink_to(program)
    return str(bindir)


@pytest.fixture
def agent(tmp_path: Path, machine_bin: str) -> dict:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(_REPO / "scripts" / "start-council-agent.sh", root / "scripts" / "start-council-agent.sh")
    venv = tmp_path / "host-runtime" / "current" / "venv"
    _executable(venv / "bin" / "council-agent", _AGENT)
    tools = tmp_path / "bin"
    for name, body in (("node", _NODE), ("npm", _NPM), ("npx", _NPX)):
        _executable(tools / name, body)
    home = tmp_path / "home"
    home.mkdir()
    calls = tmp_path / "calls"
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AI_COUNCIL_", "COUNCIL_"))}
    env.update(
        HOME=str(home),
        CALLS=str(calls),
        AI_COUNCIL_HOST_VENV=str(venv),
        AI_COUNCIL_AGENT_JWT_TOKEN="agent-jwt",
    )
    return {
        "root": root,
        "env": env,
        "home": home,
        "calls": calls,
        "tools": tools,
        "machine_path": machine_bin,
        "state": home / ".local" / "share" / "council-agent",
    }


def _run(agent: dict, *, missing: str = "", **extra: str) -> subprocess.CompletedProcess[str]:
    # One directory holds node, npm and npx; a missing tool is hidden by a copy of the directory
    # without it, so the real machine's tool cannot answer for the fake.
    root = agent["root"]
    tools: Path = agent["tools"]
    directory = tools
    if missing:
        kept = agent["home"] / f"without-{missing}"
        if not kept.exists():
            kept.mkdir()
            for path in tools.iterdir():
                if path.name != missing:
                    shutil.copy2(path, kept / path.name)
        directory = kept
    path = f"{directory}:{agent['machine_path']}"
    return subprocess.run(
        ["bash", str(root / "scripts" / "start-council-agent.sh")],
        env={**agent["env"], "PATH": path, **extra},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _calls(agent: dict) -> list[str]:
    path: Path = agent["calls"]
    return [line.strip() for line in path.read_text().splitlines()] if path.exists() else []


def _mcp(agent: dict) -> dict:
    return json.loads((agent["state"] / "mcp.json").read_text())


def test_the_agent_gets_a_browser_installed_in_its_state_dir(agent: dict) -> None:
    done = _run(agent)

    assert done.returncode == 0, done.stdout + done.stderr
    calls = _calls(agent)
    browser = agent["state"] / "browser"
    install = next(c for c in calls if c.startswith("npm install "))
    assert f"--prefix {browser}" in install, install
    assert "@playwright/mcp@0.0.76" in install, install
    assert any(c.startswith("playwright-mcp install-browser chromium") for c in calls), calls
    agent_call = calls.index("council-agent")
    assert calls.index(install) < agent_call
    path_line = next(c for c in calls if c.startswith("agent_path="))
    assert path_line.startswith(f"agent_path={browser / 'node_modules' / '.bin'}:"), path_line
    browsers_line = next(c for c in calls if c.startswith("agent_browsers="))
    assert browsers_line == f"agent_browsers={browser / 'ms-playwright'}", browsers_line

    entry = _mcp(agent)["mcpServers"]["playwright"]
    assert entry["command"] == "playwright-mcp"
    assert not any(a.startswith("@playwright/mcp") for a in entry["args"])
    assert "--headless" in entry["args"] and "--browser" in entry["args"]
    out = entry["args"].index("--output-dir")
    assert entry["args"][out + 1] == str(agent["state"] / "browser-output")


def test_a_second_start_does_not_install_again(agent: dict) -> None:
    assert _run(agent).returncode == 0
    assert _run(agent).returncode == 0

    calls = _calls(agent)
    assert len([c for c in calls if c.startswith("npm install ")]) == 1, calls
    assert len([c for c in calls if c.startswith("playwright-mcp install-browser")]) == 1, calls
    assert len([c for c in calls if c.startswith("council-agent")]) == 2, calls


def test_a_new_browser_version_is_installed(agent: dict) -> None:
    assert _run(agent).returncode == 0
    marker = agent["state"] / "browser" / "VERSION"
    marker.write_text("0.0.75\n", encoding="utf-8")

    assert _run(agent, PLAYWRIGHT_MCP_VERSION="0.0.77").returncode == 0

    installs = [c for c in _calls(agent) if c.startswith("npm install ")]
    assert len(installs) == 2 and "@playwright/mcp@0.0.77" in installs[-1], installs


@pytest.mark.parametrize("missing", ["node", "npm"])
def test_without_node_or_npm_the_agent_starts_without_a_browser_entry(agent: dict, missing: str) -> None:
    done = _run(agent, missing=missing)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "Node.js" in done.stderr + done.stdout
    assert "playwright" not in _mcp(agent)["mcpServers"]
    calls = _calls(agent)
    assert "council-agent" in calls
    assert not [c for c in calls if c.startswith(("npm ", "playwright-mcp "))], calls


def test_a_unit_that_ships_the_browser_leaves_the_entry_to_the_agent(agent: dict) -> None:
    done = _run(
        agent,
        AI_COUNCIL_AGENT_BROWSER_MCP_COMMAND="/opt/ai-council/bin/playwright-mcp",
        AI_COUNCIL_AGENT_BROWSER_EXECUTABLE="/opt/ai-council/bin/chromium",
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "playwright" not in _mcp(agent)["mcpServers"]
    calls = _calls(agent)
    assert "council-agent" in calls
    assert not [c for c in calls if c.startswith("npm ")], calls
