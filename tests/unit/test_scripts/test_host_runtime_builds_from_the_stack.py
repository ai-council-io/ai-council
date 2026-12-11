"""scripts/host_runtime.py: a Council installed without a checkout builds the host processes'
Python environment from what its own stack serves under /agent/ (OC-7.11, OC-D32).

The program runs against a real HTTP server serving a directory laid out as the ui image's /agent/
(a manifest with `from_network`, wheels, the requirements), and a fake `uv` on PATH that records
what it is asked and lays out a venv whose `python` answers the import check. What is asserted is
what the units and the next run see: `current` names a bundle only after everything it holds was
fetched, checked and built; a file whose digest is not the manifest's, an address outside /agent/
or a failed import leaves `current` where it was; the same bundle twice builds nothing.
"""

from __future__ import annotations

import functools
import hashlib
import http.server
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_PROGRAM = _ROOT / "scripts" / "host_runtime.py"

# Records each call; `venv <dir>` lays out a venv whose python records the import check and fails
# it when FAKE_IMPORT_FAILS is set; `pip install` fails when FAKE_PIP_FAILS is set.
_FAKE_UV = r"""#!/usr/bin/env python3
import os, pathlib, sys
args = sys.argv[1:]
with open(os.environ["UV_CALLS"], "a") as log:
    log.write(" ".join(args) + "\n")
if args[:1] == ["venv"]:
    venv = pathlib.Path(args[-1])
    (venv / "bin").mkdir(parents=True)
    python = venv / "bin" / "python"
    python.write_text(
        '#!/bin/sh\necho "python $*" >> "$UV_CALLS"\n'
        '[ -z "$FAKE_IMPORT_FAILS" ] || { echo "No module named claude_bridge" >&2; exit 1; }\n'
    )
    python.chmod(0o755)
elif args[:2] == ["pip", "install"] and os.environ.get("FAKE_PIP_FAILS"):
    print("hash mismatch", file=sys.stderr)
    sys.exit(2)
"""


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
        pass


@pytest.fixture
def served(tmp_path: Path) -> Iterator[Path]:
    """A directory served at http://127.0.0.1:<port>/ — its `agent/` is the stack's /agent/."""
    root = tmp_path / "www"
    (root / "agent").mkdir(parents=True)
    handler = functools.partial(_Quiet, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    root.joinpath(".port").write_text(str(server.server_address[1]))
    try:
        yield root
    finally:
        server.shutdown()
        server.server_close()


def _piece(agent: Path, name: str, body: bytes) -> dict[str, object]:
    (agent / name).write_bytes(body)
    return {"filename": name, "url": f"/agent/{name}", "sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}


def _publish(root: Path, bundle: str, *, wheel_body: bytes = b"wheel", **change: object) -> dict[str, object]:
    agent = root / "agent"
    source = {
        "wheels": [
            _piece(agent, "claude_bridge-0.1.0-py3-none-any.whl", wheel_body),
            _piece(agent, "council_agent-0.1.0-py3-none-any.whl", b"agent"),
        ],
        "requirements": _piece(agent, "agent-requirements.txt", b"anyio==4.12.1 --hash=sha256:ddd\n"),
        "recipe": _piece(agent, "agent-runtime-recipe.tar.gz", b"recipe"),
    }
    manifest: dict[str, object] = {"bundle_id": bundle, "from_network": source, **change}
    (agent / "manifest.json").write_text(json.dumps(manifest))
    return manifest


@pytest.fixture
def run(tmp_path: Path, served: Path):
    tools = tmp_path / "bin"
    tools.mkdir()
    uv = tools / "uv"
    uv.write_text(_FAKE_UV)
    uv.chmod(0o755)
    calls = tmp_path / "uv.calls"
    target = tmp_path / "home" / "ai-council" / "host-runtime"
    url = f"http://127.0.0.1:{(served / '.port').read_text()}/agent/"

    def _run(**env: str) -> subprocess.CompletedProcess[str]:
        environment = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "UV_CALLS": str(calls), **env}
        return subprocess.run(
            [sys.executable, str(_PROGRAM), "install", "--agent-url", url, "--dir", str(target)],
            capture_output=True,
            text=True,
            env=environment,
            check=False,
            timeout=60,
        )

    _run.calls = calls  # type: ignore[attr-defined]
    _run.target = target  # type: ignore[attr-defined]
    return _run


def _uv_calls(run) -> list[str]:
    path: Path = run.calls
    return path.read_text().splitlines() if path.exists() else []


def test_it_builds_the_bundle_the_stack_serves_and_points_current_at_it(served: Path, run) -> None:
    _publish(served, "b111")

    done = run()

    assert done.returncode == 0, done.stderr
    target: Path = run.target
    assert (target / "current").resolve() == (target / "bundle-b111").resolve()
    assert done.stdout.strip() == str(target / "current" / "venv")
    calls = _uv_calls(run)
    venv = target / "bundle-b111" / "venv"
    assert calls[0].startswith("venv ") and calls[0].endswith(str(venv))
    assert "--no-config" in calls[0], "uv must not read a pyproject from wherever it runs"
    requirements = next(c for c in calls if "--require-hashes" in c)
    assert "--no-config" in requirements and "agent-requirements.txt" in requirements
    wheels = next(c for c in calls if "--no-deps" in c)
    assert "claude_bridge-0.1.0-py3-none-any.whl" in wheels and "council_agent-0.1.0-py3-none-any.whl" in wheels
    assert calls.index(requirements) < calls.index(wheels)
    check = next(c for c in calls if c.startswith("python "))
    for program in ("claude_bridge.main", "agent_job_worker.main", "council_agent.main"):
        assert program in check, f"the import check does not reach {program}"
    assert not list(target.glob(".incoming-*")), "the downloads were left behind"


def test_the_python_it_asks_for_is_the_recipe_s(served: Path, run) -> None:
    """The VM builds its runtime with the recipe's Python; the host's must be the same one."""
    _publish(served, "b111")
    assert run().returncode == 0
    pins = (_ROOT / "infrastructure" / "agent-runtime-recipe" / "pins.sh").read_text()
    recipe_python = re.search(r"^PYTHON_VERSION=(\S+)", pins, re.MULTILINE)
    assert recipe_python is not None
    assert f"--python {recipe_python.group(1)}" in _uv_calls(run)[0]


def test_the_same_bundle_again_builds_nothing(served: Path, run) -> None:
    _publish(served, "b111")
    assert run().returncode == 0
    built = len(_uv_calls(run))

    again = run()

    assert again.returncode == 0, again.stderr
    assert len(_uv_calls(run)) == built, "an installed bundle was built again"
    assert again.stdout.strip() == str(run.target / "current" / "venv")


def test_a_new_bundle_moves_current_and_keeps_only_the_one_before(served: Path, run) -> None:
    target: Path = run.target
    for bundle, body in (("b111", b"one"), ("b222", b"two"), ("b333", b"three")):
        _publish(served, bundle, wheel_body=body)
        assert run().returncode == 0
    assert (target / "current").resolve() == (target / "bundle-b333").resolve()
    assert (target / "bundle-b222").is_dir(), "the bundle the running units still use was removed"
    assert not (target / "bundle-b111").exists(), "bundles older than the previous one pile up"


@pytest.mark.parametrize(
    ("damage", "said"),
    [
        ("digest", "sha256"),
        ("outside", "/agent/"),
        ("import", "No module named claude_bridge"),
        ("pip", "hash mismatch"),
    ],
)
def test_a_bundle_that_fails_any_check_leaves_current_where_it_was(served: Path, run, damage: str, said: str) -> None:
    target: Path = run.target
    _publish(served, "b111")
    assert run().returncode == 0
    manifest = _publish(served, "b222", wheel_body=b"two")
    env: dict[str, str] = {}
    source = manifest["from_network"]
    assert isinstance(source, dict)
    if damage == "digest":
        source["requirements"]["sha256"] = "0" * 64
    elif damage == "outside":
        source["wheels"][0]["url"] = "/etc/claude_bridge-0.1.0-py3-none-any.whl"
    elif damage == "import":
        env["FAKE_IMPORT_FAILS"] = "1"
    else:
        env["FAKE_PIP_FAILS"] = "1"
    (served / "agent" / "manifest.json").write_text(json.dumps(manifest))

    done = run(**env)

    assert done.returncode != 0
    assert said in done.stderr, done.stderr
    assert (target / "current").resolve() == (target / "bundle-b111").resolve()
    assert not (target / "bundle-b222").exists(), "a bundle that failed its check was left as if built"
    assert not list(target.glob(".incoming-*"))


def test_a_stack_that_serves_the_archive_is_told_apart(served: Path, run) -> None:
    """The paid build serves the host-runtime archive, and its own installer runs the host
    processes from it; this program builds only the network source."""
    agent = served / "agent"
    archive = _piece(agent, "host-runtime.tar.zst", b"zst")
    (agent / "manifest.json").write_text(json.dumps({"bundle_id": "b999", "runtime": archive}))

    done = run()

    assert done.returncode != 0
    assert "archive" in done.stderr
    assert not run.target.joinpath("current").exists()
    assert _uv_calls(run) == []


def test_a_stack_that_does_not_answer_is_named(tmp_path: Path) -> None:
    done = subprocess.run(
        [
            sys.executable,
            str(_PROGRAM),
            "install",
            "--agent-url",
            "http://127.0.0.1:9/agent/",
            "--dir",
            str(tmp_path / "rt"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode != 0
    assert "http://127.0.0.1:9/agent/manifest.json" in done.stderr
