"""A file outside the session's directory speaks for this project only if it lives in its repository.

Measured live on 2026-10-28 (`knowledge/note/620c5d5d4a3a41b987b3235681e7b473`), from a session in
ai_council, through the hook's own route:

    ~/projects/keycloak/.gitignore         three entries about ai_council's .gitignore
    /tmp/probe/services/…/new_file.py      seven rules of services/*/src/**
    <scratchpad>/adr205.md                 two rules about documentation, on every touch

The hook sent the absolute path and left the question to the server, which can only compare the tail
of a path with what it stores: `ai-council/.gitignore` and `keycloak/.gitignore` end the same way.
The machine the file lies on is the one place the question can be answered, so the hook answers it
and never sends an absolute path.

The real context hook (`council-hooks context`), real git repositories, and a stand-in Council that
records what it was asked: the server's answers are not what these tests judge, the request is.

WHAT TURNS THESE RED: sending the absolute path; not asking the common dir; not comparing remotes;
not reading the project's repositories; a project repository without its prefix; a raw remote in
the log.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks import project_route
from tests.unit.test_hooks.context_program import install_with_project
from tests.unit.test_hooks.file_context_route import answer
from tests.unit.test_hooks.program_place import place

HOOKS = Path(__file__).resolve().parents[3] / "scripts" / "hooks" / "ai-council-conventions"
PID = "a1000000-0000-4000-8000-00000000f1e5"
REMOTE = "https://gl.example.test/group/ours.git"
OTHER_REPO_OF_THE_PROJECT = "https://gl.example.test/group/second.git"
FOREIGN = "https://github.com/someone/else.git"
SECRET = "s3cret-from-the-remote"


def _git(where: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        ["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
        check=True, capture_output=True, timeout=30,
    )


def _repo(root: Path, remote: str | None = None, *files: str) -> Path:
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True, timeout=30)  # noqa: S607
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", "init")
    if remote:
        _git(root, "remote", "add", "origin", remote)
    return root


def _council(stand: _Stand) -> type[BaseHTTPRequestHandler]:
    """Council as the context hook asks it: the project lookup (mcp-server's own route, answered from
    the stand's listing), the project's repositories as the stand's ``listing`` mode says, and the
    file-context render (mcp-server's own renderer, over an empty context). Every path is recorded."""

    class Council(BaseHTTPRequestHandler):
        def _reply(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
            stand.asked.append(self.path)
            if self.path.startswith(f"/mcp{project_route.ROUTE}?") or self.path.startswith(f"{project_route.ROUTE}?"):
                auth = self.headers.get("Authorization", "")
                status, body = project_route._answer(stand.listing_json, f"http://x{self.path}", auth)  # noqa: SLF001
                return self._reply(status, body)
            if self.path == f"/api/v1/projects/{PID}":
                served = {"answers": (200, stand.project_json.read_bytes()), "refuses": (503, b"{}"),
                          "garbage": (200, b"{}")}[stand.listing]
                return self._reply(*served)
            return self._reply(404, b"{}")

        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            stand.asked.append(self.path)
            answer(self, {"conventions": [], "knowledge": []})

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
            """Quiet."""

    return Council


class _Stand:
    def __init__(
        self, tmp_path: Path, *, listing: str = "answers", prefix: str = "", base: bool = False,
    ) -> None:
        self.tmp = tmp_path
        self.hooks = tmp_path / "hooks"
        shutil.copytree(HOOKS, self.hooks, ignore=shutil.ignore_patterns("__pycache__", "config.json"))
        self.name = f"ours-{uuid.uuid4().hex[:8]}"
        # A repository of a multi-repo project resolves by name, not through the config override:
        # that is what gives a session its prefix.
        projects = {} if prefix else {self.name: PID}
        (self.hooks / "config.json").write_text(json.dumps({"projects": projects}), encoding="utf-8")
        self.proj = _repo(tmp_path / self.name, REMOTE, "services/x.py", ".gitignore")
        self.log = tmp_path / "hooks.log"
        self.git_asked = tmp_path / "git.log"
        context = tmp_path / "context.json"
        context.write_text(json.dumps({"knowledge": [], "conventions": []}), encoding="utf-8")
        project = tmp_path / "project.json"
        ours = {"name": "ours", "canonical_url": REMOTE, **({"default_branch": "main"} if base else {})}
        project.write_text(json.dumps({"id": PID, "repositories": [
            ours,
            {"name": "second-repo", "canonical_url": OTHER_REPO_OF_THE_PROJECT},
            {"name": "no-url", "canonical_url": ""},
        ]}), encoding="utf-8")
        listing_json = tmp_path / "listing.json"
        listing_json.write_text(json.dumps({"projects": [{
            "id": PID, "name": "the-project", "repositories": [{"name": self.name}],
        }]}), encoding="utf-8")
        self.listing, self.listing_json, self.project_json = listing, listing_json, project
        self.asked: list[str] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _council(self))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        # The context hook runs on the program since HK-3.2: it reads the project map beside it.
        self.program = install_with_project(tmp_path / "hooks-root", self.name, PID)
        if prefix:
            self.projects({})
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        real_git = shutil.which("git")
        assert real_git
        (bin_dir / "git").write_text(
            f'#!/bin/bash\nprintf "%s\\n" "$*" >> "{self.git_asked}"\nexec "{real_git}" "$@"\n', encoding="utf-8",
        )
        (bin_dir / "git").chmod(0o755)
        self.bin = bin_dir
        self.session = "sess-" + uuid.uuid4().hex[:12]
        if not base:
            # The reader's base (BR-3.3) asks Council for the project's default branches once in ten
            # minutes; answered from its own cache here, `project_reads` counts placement's questions
            # alone. What the base costs is pinned in `TestAFileInsideTheSession`.
            place("project-default-branches", PID, env=self.env()).write_text("", encoding="utf-8")

    def env(self, project_dir: Path | None = None) -> dict[str, str]:
        env = {
            **hook_isolation_env(),
            "HOME": str(self.tmp),
            "PATH": f"{self.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "CLAUDE_PROJECT_DIR": str(project_dir or self.proj),
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_API_TOKEN": "tok",
            "AI_COUNCIL_URL": self.url,
            "AI_COUNCIL_MCP_URL": f"{self.url}/mcp",
            "AI_COUNCIL_RETRIES": "0",
            "AI_COUNCIL_TELEMETRY_ENABLED": "false",
            "AI_COUNCIL_DELIVERY_LIMITS_TTL_S": "0",
            "GIT_CEILING_DIRECTORIES": str(self.tmp),
            "AI_COUNCIL_HOOK_LOG": "1",
            "AI_COUNCIL_HOOK_LOG_FILE": str(self.log),
        }
        env.pop("AI_COUNCIL_PROJECT_NAME", None)
        return env

    def call(self, tool_name: str, tool_input: dict[str, str], *, project_dir: Path | None = None) -> str:
        """One call of ``tool_name`` through the context hook; what it told the model."""
        proc = subprocess.run(  # noqa: S603 — the program built from this tree
            [str(self.program), "--agent", "claude-code", "context"],
            input=json.dumps({
                "hook_event_name": "PreToolUse", "session_id": self.session, "cwd": str(self.proj),
                "tool_name": tool_name, "tool_input": tool_input,
                "tool_use_id": "toolu_" + uuid.uuid4().hex[:12],
            }),
            capture_output=True, text=True, env=self.env(project_dir), check=False, timeout=60, cwd=self.proj,
        )
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    def projects(self, projects: dict[str, str]) -> None:
        """The project map the program reads beside it."""
        config = self.program.parents[1] / "ai-council-conventions" / "config.json"
        config.write_text(json.dumps({"projects": projects}), encoding="utf-8")

    def touch(self, file: Path, *, project_dir: Path | None = None) -> str:
        """One Read of ``file``; what the hook told the model."""
        return self.call("Read", {"file_path": str(file)}, project_dir=project_dir)

    def _urls(self) -> list[str]:
        return list(self.asked)

    @property
    def paths_asked(self) -> list[str]:
        """The `path` of every context request."""
        return [
            parse_qs(urlsplit(url).query)["path"][0] for url in self._urls() if "hooks/file-context" in url
        ]

    @property
    def project_reads(self) -> int:
        return sum(1 for url in self._urls() if url.endswith(f"/api/v1/projects/{PID}"))

    def logged(self) -> str:
        return self.log.read_text(errors="replace") if self.log.exists() else ""


@pytest.fixture
def stand(tmp_path: Path) -> object:
    built = _Stand(tmp_path)
    yield built
    built.server.shutdown()


class TestAFileOfNoRepository:
    def test_it_is_not_asked_about_and_the_log_says_why(self, stand: _Stand, tmp_path: Path) -> None:
        """The scratchpad case: a `.md` of nobody's got the project's documentation rules."""
        plain = tmp_path / "scratchpad" / "notes.md"
        plain.parent.mkdir()
        plain.write_text("x\n", encoding="utf-8")

        answer = stand.touch(plain)

        assert stand.paths_asked == []
        assert answer.strip() == ""
        assert "in no git tree" in stand.logged()

    def test_nor_is_a_new_file_in_directories_that_do_not_exist(self, stand: _Stand, tmp_path: Path) -> None:
        """The measured `/tmp/probe/services/…/new_file.py`, which got seven rules."""
        stand.touch(tmp_path / "probe" / "services" / "graph-service" / "new_file.py")

        assert stand.paths_asked == []


class TestAFileOfAForeignRepository:
    def test_a_name_it_shares_with_the_project_gets_it_nothing(self, stand: _Stand, tmp_path: Path) -> None:
        """The measured keycloak/.gitignore, which got ai_council's entries about ITS .gitignore."""
        foreign = _repo(tmp_path / "keycloak", FOREIGN, ".gitignore", "services/x.py")

        stand.touch(foreign / ".gitignore")
        stand.touch(foreign / "services" / "x.py")

        assert stand.paths_asked == []
        assert "not one of this project's" in stand.logged()

    def test_with_no_remote_and_no_common_history_nothing_says_it_is_ours(self, stand: _Stand, tmp_path: Path) -> None:
        foreign = _repo(tmp_path / "scratch", None, "x.py")

        stand.touch(foreign / "x.py")

        assert stand.paths_asked == []
        assert stand.project_reads == 0, "there is no address to compare with the project's"
        assert "no remote" in stand.logged()

    def test_a_fork_shares_the_history_and_is_another_repository(self, stand: _Stand, tmp_path: Path) -> None:
        """History speaks only where an address cannot: two addresses are two repositories."""
        fork = tmp_path / "fork"
        subprocess.run(["git", "clone", "-q", str(stand.proj), str(fork)], check=True, timeout=30)  # noqa: S603, S607
        _git(fork, "remote", "set-url", "origin", FOREIGN)

        stand.touch(fork / "services" / "x.py")

        assert stand.paths_asked == []
        assert "not one of this project's" in stand.logged()

    def test_the_project_s_repositories_are_read_once_for_many_files(self, stand: _Stand, tmp_path: Path) -> None:
        foreign = _repo(tmp_path / "keycloak", FOREIGN, "a.py", "b.py")

        stand.touch(foreign / "a.py")
        stand.touch(foreign / "b.py")

        assert stand.project_reads == 1


class TestAFileOfThisRepository:
    def test_a_linked_worktree_is_asked_about_from_the_repository_root(self, stand: _Stand, tmp_path: Path) -> None:
        worktree = tmp_path / "slot"
        _git(stand.proj, "worktree", "add", "-q", "-b", "slot", str(worktree))

        stand.touch(worktree / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]
        assert stand.project_reads == 0, "git alone answered this"

    def test_a_linked_worktree_needs_no_remote(self, stand: _Stand, tmp_path: Path) -> None:
        """A local repository: its common directory is the only thing that says it is one."""
        _git(stand.proj, "remote", "remove", "origin")
        worktree = tmp_path / "slot"
        _git(stand.proj, "worktree", "add", "-q", "-b", "slot", str(worktree))

        stand.touch(worktree / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]

    def test_a_linked_worktree_is_answered_before_any_history_is_read(self, stand: _Stand, tmp_path: Path) -> None:
        """Cheapest first: history walks the commits, and the common directory is one question."""
        _git(stand.proj, "remote", "remove", "origin")
        worktree = tmp_path / "slot"
        _git(stand.proj, "worktree", "add", "-q", "-b", "slot", str(worktree))

        stand.touch(worktree / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]
        assert "rev-list" not in stand.git_asked.read_text()

    def test_a_linked_worktree_on_an_orphan_branch_shares_no_history_and_is_one_repository(
        self, stand: _Stand, tmp_path: Path,
    ) -> None:
        _git(stand.proj, "remote", "remove", "origin")
        worktree = tmp_path / "slot"
        _git(stand.proj, "worktree", "add", "-q", "-b", "slot", str(worktree))
        _git(worktree, "checkout", "-q", "--orphan", "fresh")
        _git(worktree, "commit", "-q", "--allow-empty", "-m", "another root")

        stand.touch(worktree / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]

    def test_a_linked_worktree_of_a_multi_repo_session_keeps_the_prefix(self, tmp_path: Path) -> None:
        stand = _Stand(tmp_path, prefix="yes")
        worktree = tmp_path / "slot"
        _git(stand.proj, "worktree", "add", "-q", "-b", "slot", str(worktree))

        stand.touch(worktree / "services" / "x.py")

        assert stand.paths_asked == [f"{stand.name}/services/x.py"]

    @pytest.mark.parametrize("spelling", [
        REMOTE,
        "https://gl.example.test:443/group/ours.git",
        "https://gl.example.test/group/ours",
        "https://gl.example.test/group/ours/",
        "git@gl.example.test:group/ours.git",
        "ssh://git@gl.example.test:2222/group/ours.git",
        f"https://oauth2:{SECRET}@gl.example.test/group/ours.git",
        "https://GL.example.test/Group/Ours.git",
    ])
    def test_a_sibling_clone_is_known_by_its_address_however_spelled(
        self, stand: _Stand, tmp_path: Path, spelling: str,
    ) -> None:
        clone = _repo(tmp_path / "another-name", spelling, "services/x.py")

        stand.touch(clone / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]
        assert stand.project_reads == 0, "the session's own remote answered this"

    def test_a_new_file_in_new_directories_of_a_sibling_clone(self, stand: _Stand, tmp_path: Path) -> None:
        clone = _repo(tmp_path / "another-name", REMOTE, "services/x.py")

        stand.touch(clone / "services" / "new" / "deep" / "y.py")

        assert stand.paths_asked == ["services/new/deep/y.py"]

    def test_a_session_opened_through_a_symbolic_link(self, stand: _Stand, tmp_path: Path) -> None:
        """The text of the two paths differs, and they are one tree."""
        link = tmp_path / "links" / stand.name  # the project resolves by the directory's name
        link.parent.mkdir()
        link.symlink_to(stand.proj)

        stand.touch(stand.proj / "services" / "x.py", project_dir=link)

        assert stand.paths_asked == ["services/x.py"]

    def test_a_multi_repo_session_keeps_its_repository_s_prefix(self, tmp_path: Path) -> None:
        """The session resolves to `<id> <repository>`; before, this sent `prefix//abs/path`."""
        stand = _Stand(tmp_path, prefix="yes")
        clone = _repo(tmp_path / "another-name", REMOTE, "services/x.py")

        stand.touch(clone / "services" / "x.py")

        assert stand.paths_asked == [f"{stand.name}/services/x.py"]


class TestACloneNoAddressNames:
    """A local project: the session's repository has no remote, or its clone has none, or the clone
    knows only the path it was cloned from. The commits they share are what says they are one."""

    @staticmethod
    def _clone(source: Path, target: Path) -> Path:
        subprocess.run(["git", "clone", "-q", str(source), str(target)], check=True, timeout=30)  # noqa: S603, S607
        return target

    def test_a_clone_with_no_remote_of_a_session_with_one(self, stand: _Stand, tmp_path: Path) -> None:
        clone = self._clone(stand.proj, tmp_path / "copy")
        _git(clone, "remote", "remove", "origin")

        stand.touch(clone / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]
        assert stand.project_reads == 0, "git alone answered this"

    def test_a_clone_that_knows_only_the_path_it_was_cloned_from(self, stand: _Stand, tmp_path: Path) -> None:
        """`git clone <dir>`: `origin` is a directory on this machine, not an address of a repository,
        so two different `origin`s here do not make two repositories."""
        clone = self._clone(stand.proj, tmp_path / "copy")

        stand.touch(clone / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]

    def test_a_clone_of_a_session_with_no_remote(self, stand: _Stand, tmp_path: Path) -> None:
        """The clone's `origin` is the session's path, which the session itself has no address for."""
        _git(stand.proj, "remote", "remove", "origin")
        clone = self._clone(stand.proj, tmp_path / "copy")

        stand.touch(clone / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]

    def test_neither_has_a_remote(self, stand: _Stand, tmp_path: Path) -> None:
        _git(stand.proj, "remote", "remove", "origin")
        clone = self._clone(stand.proj, tmp_path / "copy")
        _git(clone, "remote", "remove", "origin")

        stand.touch(clone / "services" / "new" / "y.py")

        assert stand.paths_asked == ["services/new/y.py"]

    def test_a_session_on_a_clone_asks_about_the_original(self, stand: _Stand, tmp_path: Path) -> None:
        """The other way round: the session's `origin` is a path and the file's repository has none."""
        _git(stand.proj, "remote", "remove", "origin")
        session = self._clone(stand.proj, tmp_path / "work" / stand.name)

        stand.touch(stand.proj / "services" / "x.py", project_dir=session)

        assert stand.paths_asked == ["services/x.py"]

    def test_a_clone_with_commits_of_its_own_is_still_the_same_repository(self, stand: _Stand, tmp_path: Path) -> None:
        clone = self._clone(stand.proj, tmp_path / "copy")
        _git(clone, "remote", "remove", "origin")
        _git(clone, "commit", "-q", "--allow-empty", "-m", "later")

        stand.touch(clone / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]

    def test_a_repository_with_no_commits_shares_nothing(self, stand: _Stand, tmp_path: Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        subprocess.run(["git", "init", "-q", str(empty)], check=True, timeout=30)  # noqa: S603, S607

        stand.touch(empty / "x.py")

        assert stand.paths_asked == []


class TestAFileOfAnotherRepositoryOfTheProject:
    def test_it_is_asked_about_under_that_repository_s_name(self, stand: _Stand, tmp_path: Path) -> None:
        second = _repo(tmp_path / "wherever", OTHER_REPO_OF_THE_PROJECT, "lib/y.py")

        stand.touch(second / "lib" / "y.py")

        assert stand.paths_asked == ["second-repo/lib/y.py"]

    def test_a_session_outside_any_git_tree_still_finds_it(self, stand: _Stand, tmp_path: Path) -> None:
        """A multi-repo chat's working directory is a view of links: no git tree of its own."""
        view = tmp_path / "view"
        view.mkdir()
        stand.projects({"view": PID})
        second = _repo(tmp_path / "clones" / "second", OTHER_REPO_OF_THE_PROJECT, "lib/y.py")

        stand.touch(second / "lib" / "y.py", project_dir=view)

        assert stand.paths_asked == ["second-repo/lib/y.py"]

    def test_the_token_in_a_remote_goes_nowhere(self, stand: _Stand, tmp_path: Path) -> None:
        second = _repo(
            tmp_path / "wherever", f"https://oauth2:{SECRET}@gl.example.test/group/second.git", "lib/y.py",
        )

        stand.touch(second / "lib" / "y.py")

        assert stand.paths_asked == ["second-repo/lib/y.py"], "control: the remote was read"
        assert SECRET not in stand.logged()
        assert SECRET not in "\n".join(stand.asked)

    @pytest.mark.parametrize("listing", ["refuses", "garbage"])
    def test_a_project_that_cannot_be_read_gets_silence_not_a_guess(self, tmp_path: Path, listing: str) -> None:
        stand = _Stand(tmp_path, listing=listing)
        second = _repo(tmp_path / "wherever", OTHER_REPO_OF_THE_PROJECT, "lib/y.py")

        answer = stand.touch(second / "lib" / "y.py")

        assert stand.paths_asked == []
        assert answer.strip() == ""
        assert "could not be read" in stand.logged()


class TestAFileInsideTheSession:
    """The control, and the cost: nothing above may reach the ordinary call."""

    def test_it_is_asked_about_as_ever(self, stand: _Stand) -> None:
        stand.touch(stand.proj / "services" / "x.py")

        assert stand.paths_asked == ["services/x.py"]

    def test_it_costs_nothing_of_placement(self, stand: _Stand) -> None:
        stand.touch(stand.proj / "services" / "x.py")

        asked = stand.git_asked.read_text()
        assert stand.project_reads == 0
        assert "git-common-dir" not in asked
        assert "rev-list" not in asked
        assert asked.count("remote.origin.url") == 1, "the base's one question, and none of placement's"

    def test_the_base_costs_one_project_read_in_ten_minutes(self, tmp_path: Path) -> None:
        stand = _Stand(tmp_path, base=True)
        try:
            stand.touch(stand.proj / "services" / "x.py")
            stand.touch(stand.proj / ".gitignore")
            head = subprocess.run(  # noqa: S603
                ["git", "-C", str(stand.proj), "rev-parse", "HEAD"],  # noqa: S607
                check=True, capture_output=True, text=True, timeout=30,
            ).stdout.strip()

            bases = [
                parse_qs(urlsplit(url).query).get("base", [""])[0]
                for url in stand.asked if "hooks/file-context" in url
            ]
            assert stand.project_reads == 1
            assert bases == [head, head], "no copy of origin's main: the local main, which HEAD is"
        finally:
            stand.server.shutdown()


class TestAWriteOutsideTheSession:
    """The reanalyze hook (`council-hooks reanalyze`), the same question on the other road: a foreign
    file reported as this project's changed file, by its absolute path, to the list the end of the
    turn reads and to the server. The project is the one a lookup left resolved for the directory;
    its repositories are read from the stand-in Council, as the hook reads them."""

    def _known(self, stand: _Stand, env: dict[str, str]) -> None:
        """The project resolved for the session's directory, as a lookup leaves it cached."""
        resolved = place("project-resolution", str(stand.proj), stand.name, env=env)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        resolved.write_text(f"{PID}\n", encoding="utf-8")

    def _written(self, stand: _Stand, file: Path) -> tuple[list[str], str]:
        """What the hook recorded as changed, and what it asked the server to re-analyse."""
        env = {
            **hook_isolation_env(),
            "HOME": str(stand.tmp),
            "PATH": f"{stand.bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "CLAUDE_PROJECT_DIR": str(stand.proj),
            "AI_COUNCIL_TOKEN": "tok",
            "AI_COUNCIL_URL": stand.url,
            "AI_COUNCIL_MCP_URL": "http://127.0.0.1:1/mcp",
            "AI_COUNCIL_REANALYZE_ENABLED": "true",
            "GIT_CEILING_DIRECTORIES": str(stand.tmp),
            "AI_COUNCIL_HOOK_LOG": "1",
            "AI_COUNCIL_HOOK_LOG_FILE": str(stand.log),
        }
        env.pop("AI_COUNCIL_PROJECT_NAME", None)
        self._known(stand, env)
        proc = subprocess.run(  # noqa: S603
            [str(program()), "--agent", "claude-code", "reanalyze"],
            input=json.dumps({
                "hook_event_name": "PostToolUse", "session_id": stand.session, "cwd": str(stand.proj),
                "tool_name": "Write", "tool_input": {"file_path": str(file)},
            }),
            capture_output=True, text=True, env=env, check=False, timeout=60, cwd=stand.proj,
        )
        assert proc.returncode == 0, proc.stderr
        listed = place("project-changed", PID, env=env)
        changed = listed.read_text().splitlines() if listed.exists() else []
        return changed, stand.logged()

    def test_a_foreign_file_is_not_this_project_s_change(self, stand: _Stand, tmp_path: Path) -> None:
        foreign = _repo(tmp_path / "keycloak", FOREIGN, ".gitignore")

        changed, logged = self._written(stand, foreign / ".gitignore")

        assert changed == []
        assert "triggered reanalysis" not in logged
        assert "not one of this project's" in logged

    def test_a_file_in_no_tree_is_not_either(self, stand: _Stand, tmp_path: Path) -> None:
        changed, logged = self._written(stand, tmp_path / "scratchpad" / "notes.md")

        assert changed == []
        assert "triggered reanalysis" not in logged

    def test_a_sibling_clone_s_file_is_reported_by_its_project_path(self, stand: _Stand, tmp_path: Path) -> None:
        clone = _repo(tmp_path / "another-name", REMOTE, "services/x.py")

        changed, logged = self._written(stand, clone / "services" / "x.py")

        assert changed == ["services/x.py"]
        assert "triggered reanalysis" in logged

    def test_a_file_inside_the_session_as_ever(self, stand: _Stand) -> None:
        changed, logged = self._written(stand, stand.proj / "services" / "x.py")

        assert changed == ["services/x.py"]
        assert "triggered reanalysis" in logged


class TestACommandThatWorksElsewhere:
    """The context hook on Bash: the first real file a command names. A relative name is relative to
    where the command works: `cd keycloak && cat .gitignore` used to answer about THIS project's."""

    def _command(self, stand: _Stand, command: str) -> None:
        stand.call("Bash", {"command": command})

    @pytest.mark.parametrize("template", [
        pytest.param("cd {foreign} && cat .gitignore", id="and"),
        pytest.param("cd {foreign}; cat services/x.py", id="semicolon"),
        pytest.param("(cd {foreign} && cat .gitignore)", id="subshell"),
        pytest.param("cd {foreign}\ncat .gitignore\n", id="on-its-own-line"),
        pytest.param('cd "$D" && cat .gitignore', id="a-variable"),
        pytest.param("cd - && cat .gitignore", id="the-previous-directory"),
        pytest.param("pushd {foreign}; cat .gitignore; popd", id="pushd-and-popd"),
        pytest.param("cd {foreign} && cat .gitignore; cd {project} && cat services/x.py", id="two-directories"),
        pytest.param("popd && cat services/x.py", id="popd-goes-somewhere-its-text-does-not-say"),
    ])
    def test_a_name_that_is_not_this_project_s_is_not_asked_about(
        self, stand: _Stand, tmp_path: Path, template: str,
    ) -> None:
        foreign = _repo(tmp_path / "keycloak", FOREIGN, ".gitignore", "services/x.py")

        self._command(stand, template.format(foreign=foreign, project=stand.proj))

        assert stand.paths_asked == []

    @pytest.mark.parametrize(("template", "asked"), [
        pytest.param('cd "$D" && cat {project}/services/x.py', "services/x.py", id="absolute-whatever-the-directory"),
        pytest.param("cat services/x.py", "services/x.py", id="no-directory-change"),
        pytest.param("cd services && cat x.py", "services/x.py", id="below-the-root"),
        pytest.param("cd {project} && cat services/x.py", "services/x.py", id="to-the-root"),
        pytest.param("echo cd /nowhere; cat services/x.py", "services/x.py", id="cd-as-an-argument"),
        pytest.param("cat {project}/services/x.py", "services/x.py", id="absolute-inside"),
    ])
    def test_a_name_in_this_project_is_asked_about_as_ever(self, stand: _Stand, template: str, asked: str) -> None:
        self._command(stand, template.format(project=stand.proj))

        assert stand.paths_asked == [asked]


def test_no_context_request_ever_carries_an_absolute_path(stand: _Stand, tmp_path: Path) -> None:
    """The property itself, over every kind of file above."""
    foreign = _repo(tmp_path / "keycloak", FOREIGN, ".gitignore")
    clone = _repo(tmp_path / "another-name", REMOTE, "services/x.py")
    second = _repo(tmp_path / "wherever", OTHER_REPO_OF_THE_PROJECT, "lib/y.py")
    plain = tmp_path / "plain.md"
    plain.write_text("x\n", encoding="utf-8")

    for file in (foreign / ".gitignore", clone / "services" / "x.py", second / "lib" / "y.py", plain):
        stand.touch(file)

    assert stand.paths_asked, "control: some of them were asked about"
    assert not [path for path in stand.paths_asked if path.startswith("/") or "//" in path]
