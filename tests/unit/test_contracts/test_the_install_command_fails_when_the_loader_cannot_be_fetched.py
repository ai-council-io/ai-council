"""The Profile → API Keys and Enrol VM commands report failed downloads.

The command is ``sh -c "$(curl -fsSL <origin>/install-hooks.sh …)"``. A command substitution's exit
status is lost, so a failed fetch used to hand ``sh -c`` an empty script and the command exited 0
with nothing installed — a script or CI judging by the exit code read "installed" (defect ea4d28a9).

Each case runs the command the gateway's own builder returns in a real ``sh`` with a real ``curl``
against a real HTTP server on 127.0.0.1: one that has no loader (404), a port nobody listens on, and
— the positive control — one that serves a stand-in loader, which must still run, see the two
variables and receive the arguments of the ``… _ --uninstall`` form from docs/setup-guide.md.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Iterator
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from api_gateway.routes.profile import _hooks_install_command
from api_gateway.routes.vms import _install_command

from tests.free_port import free_port

pytestmark = pytest.mark.skipif(
    shutil.which("sh") is None or shutil.which("curl") is None,
    reason="the command is run by a real sh and fetched by a real curl",
)

TOKEN = "aic_ea4d28a9"
STAND_IN_LOADER = """\
printf 'url=%s\\n' "$AI_COUNCIL_URL" > "$HOME/loader-ran"
printf 'token=%s\\n' "$AI_COUNCIL_API_TOKEN" >> "$HOME/loader-ran"
printf 'args=%s\\n' "$*" >> "$HOME/loader-ran"
"""


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
        pass


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """An HTTP origin on 127.0.0.1 serving the files of a directory the test fills (empty: 404)."""
    root = tmp_path / "www"
    root.mkdir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", root
    finally:
        server.shutdown()
        server.server_close()


def _dead_origin() -> str:
    """A port nobody listens on, from below the ephemeral range (``free_port``)."""
    return f"http://127.0.0.1:{free_port()}"


def _run(origin: str, home: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    scheme, host = origin.split("://", 1)
    command = _hooks_install_command(TOKEN, scheme=scheme, host=host)
    if extra:
        command += " " + " ".join(extra)
    home.mkdir(exist_ok=True)
    return subprocess.run(["sh", "-c", command], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                          cwd=home, capture_output=True, text=True, timeout=30, check=False)


def test_a_council_without_the_loader_fails_the_command(served: tuple[str, Path], tmp_path: Path) -> None:
    origin, _empty = served

    done = _run(origin, tmp_path / "home")

    assert done.returncode != 0, f"404 on the loader read as success:\n{done.stderr}"
    assert "404" in done.stderr, done.stderr


def test_an_unreachable_council_fails_the_command(tmp_path: Path) -> None:
    done = _run(_dead_origin(), tmp_path / "home")

    assert done.returncode != 0, f"an unreachable Council read as success:\n{done.stderr}"


def test_a_served_loader_still_runs_and_takes_its_arguments(served: tuple[str, Path], tmp_path: Path) -> None:
    """Positive control: the same command against a Council that serves the loader."""
    origin, root = served
    (root / "install-hooks.sh").write_text(STAND_IN_LOADER)
    home = tmp_path / "home"

    done = _run(origin, home, "_", "--uninstall")

    assert done.returncode == 0, done.stderr
    assert (home / "loader-ran").read_text().splitlines() == [
        f"url={origin}", f"token={TOKEN}", "args=--uninstall",
    ]


def test_the_loader_s_own_failure_is_the_command_s(served: tuple[str, Path], tmp_path: Path) -> None:
    """A fetched loader that fails is not turned into the fetch's code, nor into success."""
    origin, root = served
    (root / "install-hooks.sh").write_text("exit 3\n")

    assert _run(origin, tmp_path / "home").returncode == 3


def _run_vm_install(origin: str, home: Path) -> subprocess.CompletedProcess[str]:
    scheme, host = origin.split("://", 1)
    command = _install_command(TOKEN, scheme=scheme, host=host)
    return subprocess.run(
        ["bash", "-c", 'sudo() { "$@"; }\n' + command],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
        cwd=home, capture_output=True, text=True, timeout=30, check=False,
    )


@pytest.mark.parametrize(("reachable", "expected_status"), [(True, 22), (False, 7)])
def test_vm_install_returns_the_download_status(
    served: tuple[str, Path], tmp_path: Path, reachable: bool, expected_status: int,
) -> None:
    origin = served[0] if reachable else _dead_origin()

    done = _run_vm_install(origin, tmp_path)

    assert done.returncode == expected_status, done.stderr


def test_vm_install_does_not_run_a_partial_download(
    served: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin, root = served
    (root / "install-council-agent.sh").write_text("echo partial-script-ran\necho transfer-complete\n")
    # Keep the real HTTP Content-Length and close the response after the first line.
    monkeypatch.setattr(_Quiet, "copyfile", lambda self, source, output: output.write(source.readline()))

    done = _run_vm_install(origin, tmp_path)

    assert done.stdout == ""
    assert done.returncode == 18, done.stderr


@pytest.mark.parametrize("installer_status", [0, 17])
def test_vm_install_passes_the_environment_and_returns_the_installer_status(
    served: tuple[str, Path], tmp_path: Path, installer_status: int,
) -> None:
    origin, root = served
    (root / "install-council-agent.sh").write_text(
        'printf "%s\\n" "$AI_COUNCIL_API_TOKEN" "$COUNCIL_HOST" "$COUNCIL_SCHEME"\n'
        f"exit {installer_status}\n",
    )

    done = _run_vm_install(origin, tmp_path)

    assert done.returncode == installer_status, done.stderr
    assert done.stdout.splitlines() == [TOKEN, origin.removeprefix("http://"), "http"]
