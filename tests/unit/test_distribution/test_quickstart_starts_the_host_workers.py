"""scripts/quickstart.sh: the three host processes behind chat, workspace tasks and the knowledge
review run, unless --no-host-workers declines them, as user units of the person who ran the command
— from the checkout's own .venv, or, in a set scripts/install.sh unpacked (no checkout), from an
environment built out of what the stack serves under /agent/ (scripts/host_runtime.py, OC-7.11).

The script is RUN, in a temporary repository root holding what it reads: itself, its libraries,
the real env_reconcile.py, the real launchers (the units point at them) and recording stand-ins for
scripts/deploy-stack.sh and scripts/local_agent.py — each has tests of its own; what is asserted
here is what quickstart hands them. docker, systemctl, loginctl, uv and claude are fakes on PATH
that write what they were asked into one log, so the ORDER of the steps can be read.

What is asserted is what a person and the next run see:
* the units run the clone's own launchers, with the PATH the person's claude was found on, and
  the local agent's unit reads the token its registration wrote;
* every package is installed before any unit starts, one at a time and without removing another's;
* the administrator's session reaches the registration in the environment, never on a command line;
* a first install runs them without being asked; without claude, uv or a user systemd it deploys
  nothing and names the tool and --no-host-workers; an update without them still deploys;
* --no-host-workers is kept in .env for the next run, and stops the units this checkout installed;
* a claude nobody signed in to is said, and the processes still start;
* an agent that could not be registered stays off and the person is told how to finish;
* installed units are rewritten and restarted by every later run, and a run that declined them
  touches none.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

UNITS = ("ai-council-bridge.service", "ai-council-agent-job-worker.service", "ai-council-agent.service")
LAUNCHERS = {
    "ai-council-bridge.service": "start-bridge.sh",
    "ai-council-agent-job-worker.service": "start-agent-job-worker.sh",
    "ai-council-agent.service": "start-council-agent.sh",
}
SESSION = "session-token-of-the-administrator"

_FAKE_DOCKER = r"""#!/usr/bin/env bash
case "$*" in
  info) exit 0 ;;
  "compose version --short") echo "2.32.4" ;;
  "compose "*" exec -T api-gateway python3 -c "*) exit 0 ;;
  "compose "*" port ui 80") echo "0.0.0.0:8081" ;;
  "compose "*" exec -T api-gateway python -m api_gateway.operator_session "*)
    args="$*"; echo "operator_session ${args##*operator_session }" >> "$ACTIONS_LOG"
    echo "$FAKE_SESSION" ;;
  *) echo "fake docker: unexpected: $*" >&2; exit 1 ;;
esac
"""

_FAKE_SYSTEMCTL = r"""#!/usr/bin/env bash
if [[ "$*" == "--user show-environment" ]]; then exit "${FAKE_NO_USER_SYSTEMD:-0}"; fi
echo "systemctl $*" >> "$ACTIONS_LOG"
"""

_FAKE_LOGINCTL = '#!/usr/bin/env bash\necho "loginctl $*" >> "$ACTIONS_LOG"\n'
_FAKE_UV = '#!/usr/bin/env bash\necho "uv $*" >> "$ACTIONS_LOG"\n'
_FAKE_CLAUDE = r"""#!/usr/bin/env bash
[[ "$*" == "auth status" ]] && exit "${FAKE_CLAUDE_AUTH_RC:-0}"
echo "fake claude: unexpected: $*" >&2; exit 1
"""
_FAKE_NODE = '#!/usr/bin/env bash\nexit 0\n'
_FAKE_NPM = '#!/usr/bin/env bash\nexit 0\n'

_RECORDING_DEPLOY = '#!/usr/bin/env bash\necho "deploy $*" >> "$ACTIONS_LOG"\n'

# Records how it was called and, unless told to fail, writes a token line as the real one does.
_RECORDING_LOCAL_AGENT = r"""import os, sys
argv = sys.argv[1:]
with open(os.environ["ACTIONS_LOG"], "a") as log:
    log.write("local_agent " + " ".join(argv) + "\n")
    log.write("local_agent_session " + os.environ.get("AIC_SESSION_TOKEN", "") + "\n")
code = int(os.environ.get("FAKE_REGISTER_RC", "0"))
if code:
    print("local agent: the gateway refused", file=sys.stderr)
    sys.exit(code)
env_file = argv[argv.index("--env-file") + 1]
lines = [ln for ln in open(env_file).read().splitlines() if not ln.startswith("AI_COUNCIL_AGENT_JWT_TOKEN=")]
open(env_file, "w").write("\n".join([*lines, "AI_COUNCIL_AGENT_JWT_TOKEN=agent-jwt"]) + "\n")
print("enrolled vm-1 token valid until 2027-12-02")
"""


def _executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture(scope="module")
def machine_bin(tmp_path_factory: pytest.TempPathFactory) -> str:
    """The machine's own programs without node and npm, which the tests put in themselves."""
    bindir = tmp_path_factory.mktemp("machine-bin")
    for directory in ("/usr/local/bin", "/usr/bin", "/bin"):
        for program in Path(directory).iterdir():
            if program.name not in {"node", "npm"} and not (bindir / program.name).exists():
                (bindir / program.name).symlink_to(program)
    return str(bindir)


@pytest.fixture
def checkout(tmp_path: Path, machine_bin: str) -> dict:
    root = tmp_path / "repo"
    (root / "scripts" / "lib").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "infrastructure").mkdir()
    for name in ("docker-compose.yml", "docker-compose.images.yml"):
        (root / "infrastructure" / name).write_text("services: {}\n", encoding="utf-8")
    for name in ("quickstart.sh", "env_reconcile.py", *LAUNCHERS.values()):
        shutil.copy(_REPO / "scripts" / name, root / "scripts" / name)
    for name in ("stack-steps.sh", "host-workers.sh"):
        shutil.copy(_REPO / "scripts" / "lib" / name, root / "scripts" / "lib" / name)
    _executable(root / "scripts" / "deploy-stack.sh", _RECORDING_DEPLOY)
    (root / "scripts" / "local_agent.py").write_text(_RECORDING_LOCAL_AGENT, encoding="utf-8")

    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in (("docker", _FAKE_DOCKER), ("systemctl", _FAKE_SYSTEMCTL), ("loginctl", _FAKE_LOGINCTL)):
        _executable(tools / name, body)
    # Each tool in a directory of its own, so a test can leave any one off PATH.
    vendor = {name: tmp_path / f"{name}-bin" for name in ("claude", "uv", "node", "npm")}
    for name, body in (
        ("claude", _FAKE_CLAUDE), ("uv", _FAKE_UV), ("node", _FAKE_NODE), ("npm", _FAKE_NPM),
    ):
        vendor[name].mkdir()
        _executable(vendor[name] / name, body)

    home = tmp_path / "home"
    home.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AIC_", "AI_COUNCIL_", "XDG_"))}
    env.update(
        HOME=str(home),
        ACTIONS_LOG=str(tmp_path / "actions.log"),
        FAKE_SESSION=SESSION,
        AIC_ADMIN_EMAIL="owner@example.com",
    )
    # The machine's own tools must not answer for the fakes.
    system_path = machine_bin
    return {
        "root": root,
        "env": env,
        "home": home,
        "log": tmp_path / "actions.log",
        "units": home / ".config" / "systemd" / "user",
        "agent_env": home / ".config" / "ai-council" / "council-agent.env",
        "path": lambda *dirs: ":".join([str(tools), *(str(vendor[d]) for d in dirs), system_path]),
        "vendor": vendor,
    }


def _run(
    checkout: dict, *args: str, have: tuple[str, ...] = ("claude", "uv", "node", "npm"), **env: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(checkout["root"] / "scripts" / "quickstart.sh"), *args],
        env={**checkout["env"], "PATH": checkout["path"](*have), **env},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _first(
    checkout: dict, *extra: str, have: tuple[str, ...] = ("claude", "uv", "node", "npm"), **env: str
) -> subprocess.CompletedProcess[str]:
    return _run(checkout, "--registry", "r.example/x", "--tag", "r1", *extra, have=have, **env)


def _actions(checkout: dict) -> list[str]:
    log = checkout["log"]
    return log.read_text().splitlines() if log.exists() else []


def _unit(checkout: dict, name: str) -> dict[str, list[str]]:
    keys: dict[str, list[str]] = {}
    for line in (checkout["units"] / name).read_text().splitlines():
        if "=" in line and not line.startswith(("#", "[")):
            key, _, value = line.partition("=")
            keys.setdefault(key, []).append(value)
    return keys


def test_the_units_run_the_clones_launchers_with_the_persons_claude(checkout: dict) -> None:
    result = _first(checkout, "--host-workers")
    assert result.returncode == 0, result.stdout + result.stderr

    root = checkout["root"]
    for name, launcher in LAUNCHERS.items():
        unit = _unit(checkout, name)
        assert unit["ExecStart"] == [str(root / "scripts" / launcher)], name
        assert unit["WorkingDirectory"] == [str(root)], name
        (path,) = unit["Environment"]
        assert path.startswith('"PATH=') and str(checkout["vendor"]["claude"]) in path, name
    agent = _unit(checkout, "ai-council-agent.service")
    assert agent["EnvironmentFile"] == [str(checkout["agent_env"])]
    assert "AI_COUNCIL_AGENT_JWT_TOKEN=agent-jwt" in checkout["agent_env"].read_text().splitlines()
    assert oct(checkout["agent_env"].stat().st_mode & 0o777) == "0o600"

    actions = _actions(checkout)
    assert "systemctl --user daemon-reload" in actions
    assert f"systemctl --user enable {' '.join(UNITS)}" in actions
    assert f"systemctl --user restart {' '.join(UNITS)}" in actions
    assert any(a.startswith("loginctl enable-linger") for a in actions)
    assert "System health" in result.stdout


def test_every_package_is_installed_one_at_a_time_before_any_unit_starts(checkout: dict) -> None:
    result = _first(checkout, "--host-workers")
    assert result.returncode == 0, result.stdout + result.stderr

    actions = _actions(checkout)
    syncs = [i for i, a in enumerate(actions) if a.startswith("uv ")]
    first_start = next(i for i, a in enumerate(actions) if a.startswith("systemctl --user restart"))
    assert syncs and max(syncs) < first_start, actions
    named = " ".join(actions[i] for i in syncs)
    for package in ("claude-bridge", "agent-job-worker", "council-agent"):
        assert f"--package {package}" in named
    assert all("--inexact" in actions[i] for i in syncs), actions
    assert "--extra service" in named


def test_the_administrators_session_travels_in_the_environment_only(checkout: dict) -> None:
    result = _first(checkout, "--host-workers")
    assert result.returncode == 0, result.stdout + result.stderr

    actions = _actions(checkout)
    assert "operator_session --email owner@example.com" in actions
    registration = next(a for a in actions if a.startswith("local_agent "))
    assert SESSION not in registration
    assert f"--env-file {checkout['agent_env']}" in registration
    assert f"local_agent_session {SESSION}" in actions


@pytest.mark.parametrize("missing", ["claude", "uv", "node", "npm"])
def test_without_a_tool_the_host_workers_need_nothing_is_deployed(checkout: dict, missing: str) -> None:
    present = tuple(t for t in ("claude", "uv", "node", "npm") if t != missing)
    result = _first(checkout, "--host-workers", have=present)

    assert result.returncode != 0
    assert missing in result.stderr
    assert not any(a.startswith("deploy") for a in _actions(checkout))


def test_without_a_user_systemd_nothing_is_deployed(checkout: dict) -> None:
    result = _first(checkout, "--host-workers", FAKE_NO_USER_SYSTEMD="1")

    assert result.returncode != 0
    assert "systemctl --user" in result.stderr
    assert not any(a.startswith("deploy") for a in _actions(checkout))


def test_a_claude_nobody_signed_in_to_is_said_and_the_processes_still_start(checkout: dict) -> None:
    result = _first(checkout, "--host-workers", FAKE_CLAUDE_AUTH_RC="1")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "claude auth login" in result.stdout + result.stderr
    assert f"systemctl --user restart {' '.join(UNITS)}" in _actions(checkout)


def test_an_agent_that_could_not_be_registered_stays_off(checkout: dict) -> None:
    result = _first(checkout, "--host-workers", FAKE_REGISTER_RC="3")

    assert result.returncode == 0, result.stdout + result.stderr
    actions = _actions(checkout)
    others = " ".join(u for u in UNITS if u != "ai-council-agent.service")
    assert f"systemctl --user restart {others}" in actions
    assert not any("ai-council-agent.service" in a for a in actions if a.startswith("systemctl --user enable"))
    assert not any("ai-council-agent.service" in a for a in actions if a.startswith("systemctl --user restart"))
    assert "--host-workers" in result.stdout + result.stderr


def test_installed_units_are_rewritten_and_restarted_by_a_later_run(checkout: dict) -> None:
    first = _first(checkout, "--host-workers")
    assert first.returncode == 0, first.stdout + first.stderr
    stale = f"[Service]\nWorkingDirectory={checkout['root']}\nExecStart=/stale\n"
    (checkout["units"] / "ai-council-bridge.service").write_text(stale)
    checkout["log"].unlink()

    second = _run(checkout, "--tag", "r2")
    assert second.returncode == 0, second.stdout + second.stderr
    assert _unit(checkout, "ai-council-bridge.service")["ExecStart"] == [
        str(checkout["root"] / "scripts" / "start-bridge.sh")
    ]
    assert f"systemctl --user restart {' '.join(UNITS)}" in _actions(checkout)


def test_a_run_that_declined_them_touches_no_host_process(checkout: dict) -> None:
    result = _first(checkout, "--no-host-workers", have=())

    assert result.returncode == 0, result.stdout + result.stderr
    assert not checkout["units"].exists()
    assert [a.split()[0] for a in _actions(checkout)] == ["deploy"]
    assert "Chat, workspace tasks, knowledge review: scripts/quickstart.sh --host-workers" in result.stdout


def _env_value(checkout: dict, key: str) -> str | None:
    for line in (checkout["root"] / "infrastructure" / ".env").read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.partition("=")[2]
    return None


def test_a_first_install_runs_them_without_being_asked(checkout: dict) -> None:
    result = _first(checkout)

    assert result.returncode == 0, result.stdout + result.stderr
    for name, launcher in LAUNCHERS.items():
        assert _unit(checkout, name)["ExecStart"] == [str(checkout["root"] / "scripts" / launcher)], name
    assert f"systemctl --user restart {' '.join(UNITS)}" in _actions(checkout)


@pytest.mark.parametrize("missing", ["claude", "uv", "node", "npm", "user systemd"])
def test_a_first_install_without_what_they_need_deploys_nothing_and_names_the_way_out(
    checkout: dict, missing: str
) -> None:
    have = tuple(t for t in ("claude", "uv", "node", "npm") if t != missing)
    switch = {"FAKE_NO_USER_SYSTEMD": "1"} if missing == "user systemd" else {}
    result = _first(checkout, have=have, **switch)

    assert result.returncode != 0
    assert "--no-host-workers" in result.stderr
    assert not any(a.startswith("deploy") for a in _actions(checkout))


def test_declining_them_is_kept_for_the_next_run(checkout: dict) -> None:
    first = _first(checkout, "--no-host-workers", have=())
    assert first.returncode == 0, first.stdout + first.stderr
    assert _env_value(checkout, "AI_COUNCIL_HOST_WORKERS") == "off"

    update = _run(checkout, "--tag", "r2")
    assert update.returncode == 0, update.stdout + update.stderr
    assert not checkout["units"].exists()
    assert [a.split()[0] for a in _actions(checkout)] == ["deploy", "deploy"]


def test_asking_for_them_after_declining_turns_them_on_for_good(checkout: dict) -> None:
    assert _first(checkout, "--no-host-workers", have=()).returncode == 0
    asked = _run(checkout, "--tag", "r2", "--host-workers")
    assert asked.returncode == 0, asked.stdout + asked.stderr
    assert _env_value(checkout, "AI_COUNCIL_HOST_WORKERS") == "on"
    checkout["log"].unlink()

    update = _run(checkout, "--tag", "r3")
    assert update.returncode == 0, update.stdout + update.stderr
    assert f"systemctl --user restart {' '.join(UNITS)}" in _actions(checkout)


def test_declining_them_stops_the_units_this_checkout_installed(checkout: dict) -> None:
    assert _first(checkout).returncode == 0
    checkout["log"].unlink()

    result = _run(checkout, "--tag", "r2", "--no-host-workers")

    assert result.returncode == 0, result.stdout + result.stderr
    actions = _actions(checkout)
    assert f"systemctl --user disable --now {' '.join(UNITS)}" in actions
    assert not any(a.startswith("systemctl --user restart") for a in actions)
    assert not [p.name for p in checkout["units"].glob("ai-council-*.service")]


def test_an_update_without_claude_still_deploys_and_says_why_they_are_not_running(checkout: dict) -> None:
    # An install made before the host processes were the default: settings, no units, no choice.
    env_file = checkout["root"] / "infrastructure" / ".env"
    env_file.write_text(
        "AI_COUNCIL_SEED_ADMIN_EMAIL=owner@example.com\nAI_COUNCIL_SEED_ADMIN_PASSWORD=kept-password\n"
        "AI_COUNCIL_IMAGE_REGISTRY=r.example/x\nAI_COUNCIL_IMAGE_TAG=r1\n"
    )

    result = _run(checkout, "--tag", "r2", have=("uv",))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "claude" in result.stdout + result.stderr
    assert [a.split()[0] for a in _actions(checkout)] == ["deploy"]


def test_units_another_checkout_installed_are_not_taken_over_by_a_run_that_did_not_ask(checkout: dict) -> None:
    # The units live in the user's home, not in the checkout: a second checkout of the same user —
    # a copy the open-tree check deploys, say — must not point them at itself.
    checkout["units"].mkdir(parents=True)
    other = (
        "[Service]\nWorkingDirectory=/elsewhere/ai-council\nExecStart=/elsewhere/ai-council/scripts/start-bridge.sh\n"
    )
    (checkout["units"] / "ai-council-bridge.service").write_text(other)

    result = _first(checkout)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (checkout["units"] / "ai-council-bridge.service").read_text() == other
    assert [a.split()[0] for a in _actions(checkout)] == ["deploy"]


# Records how it was called and prints the venv, as the real one does; FAKE_RUNTIME_RC makes it refuse.
_RECORDING_HOST_RUNTIME = r"""import os, sys
with open(os.environ["ACTIONS_LOG"], "a") as log:
    log.write("host_runtime " + " ".join(sys.argv[1:]) + "\n")
code = int(os.environ.get("FAKE_RUNTIME_RC", "0"))
if code:
    print("host runtime: claude_bridge.whl: its sha256 is not the one the manifest names", file=sys.stderr)
    sys.exit(code)
print(sys.argv[sys.argv.index("--dir") + 1] + "/current/venv")
"""


@pytest.fixture
def unpacked(checkout: dict, tmp_path: Path) -> dict:
    """The set scripts/install.sh unpacks — staged by the real installer_set.py, so a file the
    host-workers road reads and the set does not carry fails here — with the same fakes."""
    root = tmp_path / "unpacked"
    staged = subprocess.run(
        ["python3", str(_REPO / "scripts" / "installer" / "installer_set.py"), "--stage", str(root)],
        capture_output=True, text=True, check=False,
    )
    assert staged.returncode == 0, staged.stderr
    _executable(root / "scripts" / "deploy-stack.sh", _RECORDING_DEPLOY)
    (root / "scripts" / "local_agent.py").write_text(_RECORDING_LOCAL_AGENT, encoding="utf-8")
    assert (root / "scripts" / "host_runtime.py").is_file(), "the set does not carry scripts/host_runtime.py"
    (root / "scripts" / "host_runtime.py").write_text(_RECORDING_HOST_RUNTIME, encoding="utf-8")
    return {**checkout, "root": root}


def test_without_a_checkout_the_host_processes_are_built_from_what_the_stack_serves(unpacked: dict) -> None:
    result = _first(unpacked, "--host-workers")
    assert result.returncode == 0, result.stdout + result.stderr

    root = unpacked["root"]
    actions = _actions(unpacked)
    build = f"host_runtime install --agent-url http://127.0.0.1:8081/agent/ --dir {root / 'host-runtime'}"
    assert build in actions, actions
    first_start = next(i for i, a in enumerate(actions) if a.startswith("systemctl --user restart"))
    assert actions.index(build) < first_start, "a unit started before its environment was built"
    assert not [a for a in actions if a.startswith("uv ")], "a set has no checkout for uv to sync"
    for name, launcher in LAUNCHERS.items():
        unit = _unit(unpacked, name)
        (exec_start,) = unit["ExecStart"]
        assert exec_start == str(root / "scripts" / launcher), name
        assert Path(exec_start).is_file(), f"the set does not carry {launcher}, which {name} runs"
        assert f"AI_COUNCIL_HOST_VENV={root / 'host-runtime' / 'current' / 'venv'}" in unit["Environment"], name
    assert f"systemctl --user restart {' '.join(UNITS)}" in actions


def test_an_environment_that_could_not_be_built_starts_no_unit(unpacked: dict) -> None:
    result = _first(unpacked, "--host-workers", FAKE_RUNTIME_RC="1")

    assert result.returncode != 0
    assert "sha256" in result.stderr
    assert not [a for a in _actions(unpacked) if a.startswith(("systemctl --user enable", "systemctl --user restart"))]


def test_a_checkout_builds_nothing_from_the_stack(checkout: dict) -> None:
    result = _first(checkout, "--host-workers")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not [a for a in _actions(checkout) if a.startswith("host_runtime ")]
    environment = _unit(checkout, "ai-council-bridge.service")["Environment"]
    assert not any(v.startswith("AI_COUNCIL_HOST_VENV=") for v in environment)
