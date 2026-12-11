"""A developer VM is installed and updated from Council alone (RN-D10, RN-D25, RN-D26).

The scripts Council serves a VM — the installer and the ``council-agent-*`` family the
updater, the boot guard and the reaper are made of — must not reach anywhere but the
Council they were given: no package manager, no npm, no PyPI, no literal address of
another host. On 2026-10-27 a customer's VM install stopped at its first step,
``curl … deb.nodesource.com``, behind a firewall that let it reach Council and nothing
else; that is the failure this gate keeps out.

What it reads: every executable line of those scripts, after removing what is not run
on the default path — comments, text the scripts print (here-documents), the Model B
provisioning, which is opt-in (``WORKSPACE_CONTAINER_MODE=sysbox``) and says it needs the
internet, and the build of the runtime from the network, which runs only when Council
serves no runtime archive (the open build, OC-7.3). That those functions really are
reached only that way is asserted too, or stripping them would hide the very thing this
gate looks for.

What it cannot see: a command assembled at run time, or an address in a variable set
from outside. The smoke leg that installs a VM in a network with no route out (17k) is
the behavioural half.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "infrastructure" / "scripts"
_INSTALLER = _SCRIPTS / "install-council-agent.sh"

#: Model B provisioning: run only when WORKSPACE_CONTAINER_MODE=sysbox.
_SYSBOX_ONLY = ("provision_workspace_runtime", "run_stand_registry_cache", "match_docker_bridge_mtu")
#: The runtime built from the network: run only for a manifest that names no archive.
_NETWORK_ONLY = ("cav_build_runtime_from_network",)
#: Helpers that reach the internet and are called from the network build alone.
_NETWORK_HELPERS = ("cav_install_recipe_tools",)
_LIB = _SCRIPTS / "council-agent-venv-lib.sh"

#: Commands that fetch software from outside Council.
_FETCHERS = re.compile(
    r"(?:^|[\s;&|(`$])(apt-get|apt|add-apt-repository|npm|npx|pip3?|uv|snap|wget)\s",
)
_LITERAL_URL = re.compile(r"https?://[A-Za-z0-9.-]+")


def _served_scripts() -> list[Path]:
    """What Council hands a VM under /agent/ and /_bootstrap/ (ui/Dockerfile)."""
    return [_INSTALLER, *sorted(p for p in _SCRIPTS.glob("council-agent-*.sh"))]


def _function_span(lines: list[str], name: str) -> tuple[int, int] | None:
    for i, line in enumerate(lines):
        if re.match(rf"^{name}\(\)\s*\{{", line):
            for j in range(i + 1, len(lines)):
                if lines[j] == "}":
                    return i, j
    return None


def _executable_lines(path: Path) -> list[tuple[int, str]]:
    lines = path.read_text().splitlines()
    skip: set[int] = set()
    for name in (*_SYSBOX_ONLY, *_NETWORK_ONLY, *_NETWORK_HELPERS):
        span = _function_span(lines, name)
        if span:
            skip.update(range(span[0], span[1] + 1))
    heredoc_end: str | None = None
    kept: list[tuple[int, str]] = []
    for number, line in enumerate(lines, start=1):
        if heredoc_end is not None:
            if line.strip() == heredoc_end:
                heredoc_end = None
            continue
        if number - 1 in skip or line.lstrip().startswith("#"):
            continue
        opened = re.search(r"<<-?\s*'?\"?([A-Z_]+)'?\"?", line)
        if opened:
            heredoc_end = opened.group(1)
        kept.append((number, line))
    return kept


@pytest.mark.parametrize("script", _served_scripts(), ids=lambda p: p.name)
def test_a_served_script_fetches_nothing_from_outside_council(script: Path) -> None:
    offences = [
        f"{script.name}:{number}: {line.strip()}"
        for number, line in _executable_lines(script)
        if _FETCHERS.search(line) or _LITERAL_URL.search(line)
    ]
    assert not offences, (
        "a script Council serves a VM reaches outside Council on its default path "
        "(RN-D10) — everything it installs comes in the runtime Council serves:\n"
        + "\n".join(offences)
    )


def test_model_b_is_reached_only_through_its_opt_in() -> None:
    """The gate strips the Model B functions; that is honest only while they run
    nowhere but behind WORKSPACE_CONTAINER_MODE=sysbox."""
    lines = _INSTALLER.read_text().splitlines()
    span = _function_span(lines, "provision_workspace_runtime")
    assert span is not None
    body = [ln.strip() for ln in lines[span[0] + 1:span[1]] if ln.strip() and not ln.strip().startswith("#")]
    assert body[0] == '[ "${WORKSPACE_CONTAINER_MODE:-host}" = "sysbox" ] || return 0', body[0]
    text = "\n".join(lines)
    for helper in ("run_stand_registry_cache", "match_docker_bridge_mtu"):
        callers = [
            i for i, ln in enumerate(lines)
            if re.search(rf"\b{helper}\b", ln) and not ln.lstrip().startswith("#")
            and not re.match(rf"^{helper}\(\)", ln)
        ]
        assert callers, f"{helper} is never called — drop it from the gate's list"
        assert all(span[0] < i < span[1] for i in callers), (
            f"{helper} is called outside provision_workspace_runtime — the default path runs it"
        )
    assert 'WORKSPACE_CONTAINER_MODE="${WORKSPACE_CONTAINER_MODE:-host}"' in text


def _stage_with_recorders(tmp_path: Path, rows: list[str]) -> str:
    """Run cav_stage_runtime over served files with the three ways a runtime is made
    replaced by recorders: which one a manifest leads to is the question."""
    agent = tmp_path / "served" / "agent"
    agent.mkdir(parents=True)
    lines = []
    for role, name in (row.split(":") for row in rows):
        (agent / name).write_bytes(name.encode())
        sha = hashlib.sha256(name.encode()).hexdigest()
        lines.append(f"{role}\t{name}\t{sha}\t/agent/{name}")
    rows_file = tmp_path / "rows"
    rows_file.write_text("\n".join(lines) + "\n")
    script = (
        f"export INSTALL_PREFIX={tmp_path / 'prefix'} CAV_STATE_BASE={tmp_path / 'state'} CAV_PYTHON=python3\n"
        f". {_LIB}\n"
        'cav_unpack_runtime() { echo "CALLED unpack"; mkdir -p "$(cav_runtime_path "$1")"; }\n'
        'cav_build_runtime_from_network() { echo "CALLED network"; mkdir -p "$(cav_runtime_path "$1")"; }\n'
        'cav_smoke_runtime() { :; }\n'
        f"cav_stage_runtime file://{tmp_path / 'served'} bid \"$(cat {rows_file})\"\n"
        'echo "rc=$?"\n'
    )
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert "rc=0" in out.stdout, out.stderr
    return out.stdout


def test_the_network_is_reached_only_for_a_manifest_without_an_archive(tmp_path: Path) -> None:
    for name in _NETWORK_ONLY:
        assert _function_span(_LIB.read_text().splitlines(), name), f"{name} is gone — drop it from the gate"
    with_archive = _stage_with_recorders(tmp_path / "a", ["runtime:host-runtime.tar.zst"])
    assert with_archive.count("CALLED") == 1 and "CALLED unpack" in with_archive
    without = _stage_with_recorders(
        tmp_path / "n",
        ["wheel:a-1-py3-none-any.whl", "requirements:agent-requirements.txt", "recipe:agent-runtime-recipe.tar.gz"],
    )
    assert without.count("CALLED") == 1 and "CALLED network" in without


def test_a_network_helper_is_called_from_the_network_build_alone() -> None:
    """A helper exempt from the gate is exempt because only the network build reaches it: a call
    from anywhere else would put its fetch on the archive road."""
    entry = _function_span(_LIB.read_text().splitlines(), _NETWORK_ONLY[0])
    assert entry, "the network build is gone — this gate is blind"
    for name in _NETWORK_HELPERS:
        for script in sorted(_SCRIPTS.glob("*.sh")):
            lines = script.read_text().splitlines()
            own = _function_span(lines, name)
            calls = [i for i, line in enumerate(lines)
                     if re.search(rf"\b{name}\b", line) and not line.lstrip().startswith("#")
                     and not (own and i == own[0])]
            for i in calls:
                assert script == _LIB and entry[0] < i < entry[1], f"{script.name}:{i + 1} calls {name}"
        assert _function_span(_LIB.read_text().splitlines(), name), f"{name} is gone — drop it from the gate"


def test_the_gate_sees_a_fetch_where_there_is_one(tmp_path: Path) -> None:
    """Positive control: the reader must find the line the customer's VM died on."""
    probe = tmp_path / "probe.sh"
    probe.write_text(
        "#!/usr/bin/env bash\n"
        "# curl https://comment.example — a comment is not run\n"
        "cat <<EOF\nsee https://printed.example\nEOF\n"
        "curl -fsSL https://deb.nodesource.com/setup_20.x | bash -\n"
        "npm install -g @anthropic-ai/claude-code\n"
        'curl -fsSL "${COUNCIL_BASE_URL}/agent/manifest.json"\n',
    )
    flagged = [
        line for _, line in _executable_lines(probe)
        if _FETCHERS.search(line) or _LITERAL_URL.search(line)
    ]
    assert flagged == [
        "curl -fsSL https://deb.nodesource.com/setup_20.x | bash -",
        "npm install -g @anthropic-ai/claude-code",
    ]
