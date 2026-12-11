"""The workspace agent keeps its own copy of the hook package equal to what Council serves.

The package reached a VM once, from `install-council-agent.sh`. `council-agent-update.sh` replaces the
runtime, the reaper and itself and never the hooks, so a VM updated from the UI kept the hooks of the
day it was enrolled, and the installers only warned when the download failed. The agent already owns
`mcp.json` for the same reason, so it owns this too: an update delivers the code that heals it, with
no second update and no root.

A real `curl` talks to a real HTTP server here: the download is the boundary, and a stand-in for it
would be written by whoever holds the wrong belief about it.

WHAT TURNS THESE RED: replacing the package directory instead of syncing it (a task container has it
bind-mounted, so it would keep a deleted directory); not comparing the digest of what was downloaded;
overwriting `config.json`; touching a package a checkout or `install-hooks.sh` owns.

WHAT THIS DOES NOT SEE: a real sysbox container reading through its mount, and TLS. Those are the
multipass run's.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import subprocess
import tarfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from council_agent import hooks_package
from council_agent.hooks_package import (
    CONVENTIONS,
    MARKER,
    PackageSource,
    council_origin,
    keep_hooks_package,
    reconcile_hooks_package,
)
from council_agent.main import _keep_hooks
from pydantic import SecretStr
from structlog.testing import capture_logs

from tests.council_hooks_program import PLATFORM_TABLE as TABLE_PATH
from tests.council_hooks_program import build_member, platforms
from tests.unit.test_distribution.test_hooks_tarball_covers_registrations import UI_DOCKERFILE, _covered
from tests.waiting import file_text, wait_until

DIGEST_PATH = "/agent/ai-council-hooks.tar.gz.sha256"
ARCHIVE_PATH = "/agent/ai-council-hooks.tar.gz"
PACKAGED_CONFIG = {"api_url": "http://localhost:8000", "api_token": "", "timeout": 5, "projects": {}}


def _tar(files: dict[str, str], *, raw_names: tuple[str, ...] = ()) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name.endswith(".sh") or "/council-hooks" in name else 0o644
            tar.addfile(info, io.BytesIO(data))
        for name in raw_names:
            info = tarfile.TarInfo(name)
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
    return buffer.getvalue()


#: The real platform table; a constant file, safe to read at import.
PLATFORM_TABLE = TABLE_PATH.read_text(encoding="utf-8")


def _build(version_answer: str = 'echo "council-hooks test"') -> str:
    """A stand-in build that answers what the hook gate asks the program as well as `version`."""
    return (
        "#!/bin/sh\ncase \"$1\" in\n"
        f"  version) {version_answer} ;;\n"
        "  describe) echo '{\"hooks\": []}' ;;\n"
        "  places) echo '{\"defaults\": {}, \"resolved\": {}}' ;;\n"
        "esac\n"
    )


def _builds(build: str | None = None, per_platform: dict[str, str] | None = None) -> dict[str, str]:
    """`ai-council-builds/` as the recipe lays it out, every build the same stand-in — but for the
    platforms `per_platform` gives a build of their own."""
    files = {"ai-council-builds/platforms.txt": PLATFORM_TABLE}
    for platform in platforms():
        own = (per_platform or {}).get(platform)
        files[f"ai-council-builds/{build_member(platform)}"] = own or build or _build()
    return files


def _release(version: str, *, builds: dict[str, str] | None = None, **extra: str) -> dict[str, str]:
    return {
        "ai-council-conventions/context.sh": f"#!/bin/bash\n# {version}\n",
        "ai-council-conventions/config.json": json.dumps(PACKAGED_CONFIG),
        "ai-council-conventions/commands/nested.md": version,
        "install-hooks.sh": f"#!/bin/bash\n# {version}\n",
        "hook-registrations.json": json.dumps({"claude-code": [], "version": version}),
        **(_builds() if builds is None else builds),
        **extra,
    }


@dataclass
class _Council:
    archive: bytes = b""
    digest: str = ""
    requests: list[str] = field(default_factory=list)
    down: bool = False
    hang: bool = False
    released: threading.Event = field(default_factory=threading.Event)

    def serve(self, archive: bytes, *, digest: str | None = None) -> None:
        self.archive = archive
        self.digest = digest if digest is not None else hashlib.sha256(archive).hexdigest()


@pytest.fixture
def council() -> Iterator[tuple[_Council, str]]:
    state = _Council()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
            return

        def do_GET(self) -> None:  # noqa: N802 — http.server's name
            state.requests.append(self.path)
            if state.hang:
                state.released.wait(60)
            body = {DIGEST_PATH: state.digest.encode(), ARCHIVE_PATH: state.archive}.get(self.path)
            if state.down or body is None:
                self.send_response(503)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_address[1]}"
    state.released.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "home" / ".claude" / "hooks"
    path.mkdir(parents=True)
    return path


def _reconcile(root: Path, source: PackageSource) -> str:
    return asyncio.run(reconcile_hooks_package(root, source))


def _config(root: Path) -> dict:
    return json.loads((root / "ai-council-conventions" / "config.json").read_text(encoding="utf-8"))


class TestReconcile:
    def test_nothing_installed_gets_the_package(self, root: Path, council: tuple[_Council, str]) -> None:
        state, origin = council
        state.serve(_tar(_release("v1")))
        outcome = _reconcile(root, PackageSource(origin, "https://council.example", "jwt"))
        assert outcome == "installed"
        assert (root / "ai-council-conventions/context.sh").read_text(encoding="utf-8").endswith("v1\n")
        assert (root / "ai-council-conventions/commands/nested.md").is_file()
        assert (root / "install-hooks.sh").is_file()
        assert os.access(root / "ai-council-conventions/context.sh", os.X_OK)
        assert (root / MARKER).read_text(encoding="utf-8").strip() == state.digest

    def test_a_first_install_gets_its_address_and_token_and_keeps_the_file_private(
        self, root: Path, council: tuple[_Council, str],
    ) -> None:
        state, origin = council
        state.serve(_tar(_release("v1")))
        _reconcile(root, PackageSource(origin, "https://council.example", "jwt"))
        config = _config(root)
        assert config["api_url"] == "https://council.example"
        assert config["api_token"] == "jwt"
        assert config["timeout"] == PACKAGED_CONFIG["timeout"]
        mode = (root / "ai-council-conventions/config.json").stat().st_mode & 0o777
        assert mode == 0o600

    def test_an_equal_package_is_not_downloaded_again(self, root: Path, council: tuple[_Council, str]) -> None:
        state, origin = council
        state.serve(_tar(_release("v1")))
        _reconcile(root, PackageSource(origin, "u", "t"))
        state.requests.clear()
        assert _reconcile(root, PackageSource(origin, "u", "t")) == "kept"
        assert state.requests == [DIGEST_PATH]

    def test_a_package_removed_by_hand_is_restored_though_the_marker_stayed(
        self, root: Path, council: tuple[_Council, str],
    ) -> None:
        state, origin = council
        state.serve(_tar(_release("v1")))
        _reconcile(root, PackageSource(origin, "u", "t"))
        (root / "ai-council-conventions/config.json").unlink()
        assert _reconcile(root, PackageSource(origin, "u", "t")) == "updated"
        assert (root / "ai-council-conventions/config.json").is_file()


class TestAnUpdate:
    @pytest.fixture
    def old(self, root: Path, council: tuple[_Council, str]) -> tuple[Path, _Council, str]:
        """A VM enrolled before this mechanism: files in place, no marker, a config the installer wrote."""
        state, origin = council
        package = root / "ai-council-conventions"
        (package / "commands").mkdir(parents=True)
        (package / "context.sh").write_text("#!/bin/bash\n# old\n", encoding="utf-8")
        (package / "retired-hook.sh").write_text("#!/bin/bash\n# old\n", encoding="utf-8")
        (package / "commands" / "retired.md").write_text("old", encoding="utf-8")
        (package / "config.json").write_text(json.dumps({
            "api_url": "https://council.example", "api_token": "the-old-jwt", "projects": {"task-1": "p"},
        }), encoding="utf-8")
        state.serve(_tar(_release("v2")))
        return root, state, origin

    def test_a_vm_with_no_marker_is_updated(self, old: tuple[Path, _Council, str]) -> None:
        root, _, origin = old
        assert _reconcile(root, PackageSource(origin, "ignored", "t")) == "updated"
        assert (root / "ai-council-conventions/context.sh").read_text(encoding="utf-8").endswith("v2\n")

    def test_the_directory_a_container_has_mounted_stays_the_same_directory(
        self, old: tuple[Path, _Council, str],
    ) -> None:
        """Held open as a mount holds it. An inode number alone says nothing: a directory deleted and
        made again can get the same one back, and did when this test first compared them."""
        root, _, origin = old
        held = os.open(root / "ai-council-conventions", os.O_RDONLY)
        try:
            _reconcile(root, PackageSource(origin, "ignored", "t"))
            assert os.fstat(held).st_nlink > 0, "the directory a container has mounted was deleted"
            assert "context.sh" in os.listdir(held), "the mount would keep seeing an empty directory"
            assert os.fstat(held).st_ino == (root / "ai-council-conventions").stat().st_ino
        finally:
            os.close(held)

    def test_what_a_release_dropped_is_removed(self, old: tuple[Path, _Council, str]) -> None:
        root, _, origin = old
        _reconcile(root, PackageSource(origin, "ignored", "t"))
        assert not (root / "ai-council-conventions/retired-hook.sh").exists()
        assert not (root / "ai-council-conventions/commands/retired.md").exists()
        assert (root / "ai-council-conventions/commands/nested.md").is_file()

    def test_the_config_keeps_what_the_machine_wrote_and_takes_new_keys(
        self, old: tuple[Path, _Council, str],
    ) -> None:
        root, _, origin = old
        _reconcile(root, PackageSource(origin, "ignored", "the-new-jwt"))
        config = _config(root)
        assert config["api_url"] == "https://council.example"
        assert config["projects"] == {"task-1": "p"}
        assert config["timeout"] == PACKAGED_CONFIG["timeout"]
        assert config["api_token"] == "the-new-jwt"

    def test_no_temporary_directory_is_left_behind(
        self, old: tuple[Path, _Council, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        root, _, origin = old
        _uname(monkeypatch, "Linux", "x86_64")
        _reconcile(root, PackageSource(origin, "ignored", "t"))
        assert sorted(p.name for p in root.iterdir()) == sorted(
            ["ai-council-bin", "ai-council-conventions", "hook-registrations.json", "install-hooks.sh", MARKER],
        )


    def test_what_a_killed_agent_left_unpacked_is_cleared_by_the_next_update(
        self, old: tuple[Path, _Council, str],
    ) -> None:
        root, _, origin = old
        debris = root / ".hooks-unpack-left-by-a-kill"
        debris.mkdir()
        (debris / "half.sh").write_text("x", encoding="utf-8")
        _reconcile(root, PackageSource(origin, "ignored", "t"))
        assert not debris.exists()

    def test_a_sync_cut_short_is_finished_on_the_next_check(self, old: tuple[Path, _Council, str]) -> None:
        """The version is recorded last, so a kill between two renames reads as "not installed"."""
        root, _, origin = old
        source = PackageSource(origin, "ignored", "t")
        _reconcile(root, source)
        (root / "ai-council-conventions/commands/nested.md").unlink()
        (root / MARKER).unlink()
        assert _reconcile(root, source) == "updated"
        assert (root / "ai-council-conventions/commands/nested.md").is_file()


class TestARefusal:
    def _keeps_old(self, root: Path, origin: str) -> str:
        package = root / "ai-council-conventions"
        package.mkdir()
        (package / "context.sh").write_text("# old\n", encoding="utf-8")
        outcome = _reconcile(root, PackageSource(origin, "u", "t"))
        assert (package / "context.sh").read_text(encoding="utf-8") == "# old\n", "the old package must survive"
        assert not (root / MARKER).exists(), "a failed attempt must not record the version"
        return outcome

    def test_an_archive_that_is_not_the_advertised_one_is_refused(
        self, root: Path, council: tuple[_Council, str],
    ) -> None:
        state, origin = council
        state.serve(_tar(_release("v2")), digest="f" * 64)
        assert "sha256" in self._keeps_old(root, origin)

    def test_council_not_answering_is_a_reason_not_an_exception(
        self, root: Path, council: tuple[_Council, str],
    ) -> None:
        state, origin = council
        state.down = True
        assert "could not read" in self._keeps_old(root, origin)

    def test_a_path_climbing_out_of_the_package_is_refused(
        self, root: Path, tmp_path: Path, council: tuple[_Council, str],
    ) -> None:
        state, origin = council
        state.serve(_tar(_release("v2"), raw_names=("../../../escaped.txt",)))
        outcome = self._keeps_old(root, origin)
        assert "could not unpack" in outcome
        assert not any(p.name == "escaped.txt" for p in tmp_path.rglob("*"))

    def test_an_archive_without_the_hooks_is_refused(self, root: Path, council: tuple[_Council, str]) -> None:
        state, origin = council
        state.serve(_tar({"something-else/file.txt": "x"}))
        assert "no ai-council-conventions" in self._keeps_old(root, origin)

    def test_a_package_that_cannot_be_written_is_a_reason(
        self, root: Path, council: tuple[_Council, str],
    ) -> None:
        state, origin = council
        state.serve(_tar(_release("v2")))
        root.chmod(0o500)
        try:
            outcome = _reconcile(root, PackageSource(origin, "u", "t"))
        finally:
            root.chmod(0o700)
        assert "could not" in outcome


class TestAPackageSomeoneElseOwns:
    def test_a_link_to_a_checkout_is_left_alone(
        self, root: Path, tmp_path: Path, council: tuple[_Council, str],
    ) -> None:
        """`start-council-agent.sh` runs the agent as a developer whose hooks point at the repository:
        syncing through that link would overwrite the working tree."""
        state, origin = council
        state.serve(_tar(_release("v2")))
        checkout = tmp_path / "repo-hooks"
        checkout.mkdir()
        (checkout / "context.sh").write_text("# the developer's\n", encoding="utf-8")
        (root / "ai-council-conventions").symlink_to(checkout)
        assert _reconcile(root, PackageSource(origin, "u", "t")) == "owned elsewhere"
        assert (checkout / "context.sh").read_text(encoding="utf-8") == "# the developer's\n"
        assert not state.requests

    def test_a_package_install_hooks_manages_is_left_alone(self, root: Path, council: tuple[_Council, str]) -> None:
        state, origin = council
        state.serve(_tar(_release("v2")))
        (root / ".ai-council-hooks-state.json").write_text('{"mode": "download"}', encoding="utf-8")
        assert _reconcile(root, PackageSource(origin, "u", "t")) == "owned elsewhere"
        assert not state.requests
        assert not (root / "ai-council-conventions").exists()


class TestTheToolItDownloadsWith:
    """Found by the offline leg on a clean host: `curl` is the host's, not the runtime's, and the agent
    stayed without hooks on a machine the installation had let through."""

    def test_no_curl_is_a_reason_not_an_exception(
        self, root: Path, council: tuple[_Council, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("PATH", str(root))
        outcome = _reconcile(root, PackageSource(council[1], "u", "t"))
        assert "could not read" in outcome
        assert "curl" in outcome

    def test_the_vm_installer_demands_it_of_the_machine(self) -> None:
        """The offline bundle's installer is asked the same where that bundle lives."""
        repo = Path(__file__).resolve().parents[3]
        vm = (repo / "infrastructure/scripts/install-council-agent.sh").read_text(encoding="utf-8")
        assert "require_cmd curl" in vm


def _uname(monkeypatch: pytest.MonkeyPatch, sysname: str, machine: str) -> None:
    monkeypatch.setattr(hooks_package.os, "uname", lambda: SimpleNamespace(sysname=sysname, machine=machine))


class TestTheHookProgram:
    """The archive carries a build per platform (HK-2); the agent keeps this machine's only, at
    ai-council-bin/, and only if it answers — and keeps the hooks whatever happens to the program."""

    def test_this_machines_build_is_kept_and_the_others_are_not(
        self, root: Path, council: tuple[_Council, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _uname(monkeypatch, "Linux", "x86_64")
        state, origin = council
        state.serve(_tar(_release("v1")))
        with capture_logs() as logs:
            assert _reconcile(root, PackageSource(origin, "u", "t")) == "installed"
        program = root / "ai-council-bin" / "council-hooks"
        answer = subprocess.run([str(program), "version"], capture_output=True, text=True, check=True)
        assert answer.stdout.strip() == "council-hooks test"
        assert not (root / "ai-council-builds").exists(), "the other platforms' builds were synced in"
        assert any(log.get("platform") == "linux-x86_64" for log in logs), logs

    @pytest.mark.parametrize(
        ("release", "uname", "reason"),
        [
            (
                lambda: _release("v1", builds={}), ("Linux", "x86_64"),
                "the archive carries no build of the hook program",
            ),
            (lambda: _release("v1"), ("FreeBSD", "amd64"), "there is no build for this platform (FreeBSD amd64)"),
            (
                lambda: _release("v1", builds=_builds(_build("echo broken; exit 3"))), ("Linux", "x86_64"),
                "the linux-x86_64 build answered 'version' with exit 3: broken; "
                "the linux-x86_64-musl build answered 'version' with exit 3: broken",
            ),
        ],
        ids=["no-builds", "no-build-for-the-platform", "a-build-that-fails"],
    )
    def test_a_program_it_cannot_keep_is_named_and_the_hooks_still_arrive(
        self, root: Path, council: tuple[_Council, str], monkeypatch: pytest.MonkeyPatch,
        release: object, uname: tuple[str, str], reason: str,
    ) -> None:
        _uname(monkeypatch, *uname)
        state, origin = council
        state.serve(_tar(release()))  # type: ignore[operator]
        with capture_logs() as logs:
            assert _reconcile(root, PackageSource(origin, "u", "t")) == "installed"
        assert (root / "ai-council-conventions" / "context.sh").is_file(), "the hooks did not arrive"
        assert not (root / "ai-council-bin").exists()
        assert [log["reason"] for log in logs if "reason" in log] == [reason]

    def test_where_the_glibc_build_cannot_start_the_musl_build_is_kept(
        self, root: Path, council: tuple[_Council, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Alpine, or NixOS without nix-ld: the glibc build's ELF loader is missing, so the static musl
        build of the same machine is the one kept."""
        _uname(monkeypatch, "Linux", "x86_64")
        state, origin = council
        builds = _builds(per_platform={"linux-x86_64": "#!/nonexistent/ld-linux-x86-64.so.2\n",
                                       "linux-x86_64-musl": _build('echo "council-hooks musl"')})
        state.serve(_tar(_release("v1", builds=builds)))
        with capture_logs() as logs:
            assert _reconcile(root, PackageSource(origin, "u", "t")) == "installed"
        program = root / "ai-council-bin" / "council-hooks"
        answer = subprocess.run([str(program), "version"], capture_output=True, text=True, check=True)
        assert answer.stdout.strip() == "council-hooks musl"
        assert any(log.get("platform") == "linux-x86_64-musl" for log in logs), logs

    def test_a_program_an_earlier_package_left_goes_with_a_package_that_has_none(
        self, root: Path, council: tuple[_Council, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _uname(monkeypatch, "Linux", "x86_64")
        state, origin = council
        state.serve(_tar(_release("v1")))
        _reconcile(root, PackageSource(origin, "u", "t"))
        assert (root / "ai-council-bin" / "council-hooks").is_file(), "precondition: the first package kept it"
        state.serve(_tar(_release("v2", builds={})))
        assert _reconcile(root, PackageSource(origin, "u", "t")) == "updated"
        assert not (root / "ai-council-bin").exists()

    def test_it_tries_the_platforms_the_installer_tries(self) -> None:
        """The same cases `install-hooks.sh::platforms_of` answers in its own test — one rule, two
        spellings, held to one answer."""
        from tests.unit.test_hooks.test_the_installer_puts_the_program_in_place import PLATFORM_CASES

        for sysname, machine, expected in PLATFORM_CASES:
            tried = hooks_package.platforms_of(PLATFORM_TABLE, sysname, machine)
            assert " ".join(tried) == expected, (sysname, machine)


class TestTheFixtureIsWhatTheBuildPacks:
    """`_release` stands in for the archive `ui/Dockerfile` builds. A fixture written by the author of
    the code reading it cannot contradict it, so its layout is read off the real command."""

    def test_the_top_level_is_the_real_one(self) -> None:
        packed = {member for _, member in _covered(UI_DOCKERFILE)}
        assert {name.split("/")[0] for name in _release("v1")} == packed

    def test_the_files_this_module_relies_on_are_in_the_real_package(self) -> None:
        package = Path(__file__).resolve().parents[3] / "scripts" / "hooks" / CONVENTIONS
        assert (package / "context.sh").is_file()
        assert (package / "config.json").is_file()

    def test_the_package_ships_no_token(self) -> None:
        """Every archive is built from this file, and every machine that takes one starts from it."""
        package = Path(__file__).resolve().parents[3] / "scripts" / "hooks" / CONVENTIONS
        assert json.loads((package / "config.json").read_text(encoding="utf-8"))["api_token"] == ""


class TestTheOrigin:
    def test_an_installer_named_it(self) -> None:
        assert council_origin("https://council.example/", "council.example:50100", Path("/nope")) == (
            "https://council.example"
        )

    def test_a_vm_from_before_the_setting_reads_it_from_its_hooks_config(self, tmp_path: Path) -> None:
        """What `install-council-agent.sh` wrote keeps the scheme an address alone cannot tell."""
        config = tmp_path / "config.json"
        config.write_text(json.dumps({"api_url": "https://council.example:8443/"}), encoding="utf-8")
        assert council_origin("", "council.example:50100", config) == "https://council.example:8443"

    def test_a_loopback_config_means_this_host_s_nginx(self, tmp_path: Path) -> None:
        config = tmp_path / "config.json"
        config.write_text(json.dumps({"api_url": "http://127.0.0.1:8000"}), encoding="utf-8")
        assert council_origin("", "127.0.0.1:50100", config) == "http://127.0.0.1"

    def test_nothing_written_falls_back_to_the_address_it_connects_to(self) -> None:
        assert council_origin("", "council.example:50100", Path("/nope")) == "http://council.example"


class TestTheKeeper:
    def test_every_update_is_logged_and_a_failure_that_repeats_once(
        self, root: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The log is where an operator reads what happened to a VM's hooks. Seen on a live VM: a second
        release landing before any check had found nothing to do left no line at all."""
        script = iter(["updated", "updated", "could not read it", "could not read it", "kept", "updated"])

        async def scripted(_root: Path, _source: PackageSource) -> str:
            try:
                return next(script)
            except StopIteration:
                stop.set()
                return "kept"

        monkeypatch.setattr(hooks_package, "reconcile_hooks_package", scripted)
        stop = asyncio.Event()

        async def scenario() -> None:
            await keep_hooks_package(root, PackageSource("http://o", "u", "t"), stop, every_s=0)

        with capture_logs() as logs:
            asyncio.run(scenario())

        said = [(entry["log_level"], entry.get("outcome") or entry.get("reason")) for entry in logs]
        assert said == [
            ("info", "updated"), ("info", "updated"), ("error", "could not read it"), ("info", "updated"),
        ]

    def test_a_stopping_agent_does_not_wait_for_a_council_that_hangs(
        self, root: Path, council: tuple[_Council, str],
    ) -> None:
        """systemd gives the agent 30 s to stop, and a download may run for two minutes."""
        state, origin = council
        state.hang = True

        async def scenario() -> None:
            stop = asyncio.Event()
            task = asyncio.create_task(keep_hooks_package(root, PackageSource(origin, "u", "t"), stop))
            for _ in range(100):
                if state.requests:
                    break
                await asyncio.sleep(0.05)
            assert state.requests, "the check never reached Council"
            stop.set()
            await asyncio.wait_for(task, timeout=3)

        asyncio.run(scenario())
        left = subprocess.run(["pgrep", "-f", f"curl.*{origin}"], capture_output=True, text=True, check=False)
        assert left.stdout == "", "the stopped check left its download running"

    def test_a_council_that_was_down_is_tried_again_and_the_keeper_stops_with_the_agent(
        self, root: Path, council: tuple[_Council, str],
    ) -> None:
        state, origin = council
        state.serve(_tar(_release("v1")))
        state.down = True

        async def scenario() -> None:
            stop = asyncio.Event()
            task = asyncio.create_task(keep_hooks_package(root, PackageSource(origin, "u", "t"), stop, every_s=0.05))
            await asyncio.sleep(0.2)
            assert not (root / MARKER).exists()
            state.down = False
            await wait_until(lambda: (root / MARKER).exists(), "the package installed once the Council is back")
            stop.set()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(scenario())
        assert (root / MARKER).read_text(encoding="utf-8").strip() == state.digest

    def test_a_new_release_reaches_a_running_agent(self, root: Path, council: tuple[_Council, str]) -> None:
        state, origin = council
        state.serve(_tar(_release("v1")))

        async def scenario() -> None:
            stop = asyncio.Event()
            task = asyncio.create_task(keep_hooks_package(root, PackageSource(origin, "u", "t"), stop, every_s=0.05))
            await wait_until(lambda: (root / MARKER).exists(), "the first release installed")
            state.serve(_tar(_release("v2")))
            await wait_until(
                lambda: file_text(root / MARKER).strip() == state.digest, "the new release installed",
                evidence=lambda: file_text(root / MARKER),
            )
            stop.set()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(scenario())
        assert (root / "ai-council-conventions/context.sh").read_text(encoding="utf-8").endswith("v2\n")


class TestTheAgentStartsIt:
    """What `main._run` hands to its task group, against a real server and a real `$HOME`."""

    def test_the_settings_reach_the_package(
        self, tmp_path: Path, council: tuple[_Council, str], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        state, origin = council
        state.serve(_tar(_release("v1")))
        monkeypatch.setenv("HOME", str(tmp_path))
        settings = SimpleNamespace(
            council_origin=origin, council_host="ignored:50100", jwt_token=SecretStr("machine-jwt"),
        )
        marker = tmp_path / ".claude" / "hooks" / MARKER

        async def scenario() -> None:
            stop = asyncio.Event()
            task = asyncio.create_task(_keep_hooks(settings, stop))  # type: ignore[arg-type]
            await wait_until(marker.exists, "the agent's keeper installed the package")
            stop.set()
            await asyncio.wait_for(task, timeout=5)

        asyncio.run(scenario())
        assert marker.read_text(encoding="utf-8").strip() == state.digest
        config = _config(tmp_path / ".claude" / "hooks")
        assert config["api_token"] == "machine-jwt"
        assert config["api_url"] == origin.replace(origin.rsplit(":", 1)[1], "8000")
