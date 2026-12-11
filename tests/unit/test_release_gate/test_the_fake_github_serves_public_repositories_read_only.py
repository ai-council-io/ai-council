"""The scripted GitHub serves a public repository to a git client with no credential, read-only.

``scripts/internal/fake-github/fake_github.py --public-git-root DIR`` answers git for every
``<owner>/<name>.git`` under ``DIR`` the way GitHub answers it for a public repository: anybody may
clone and fetch, nobody may push. Smoke leg 17c (``scripts/internal/branch-analysis-leg.sh``)
stands on it: its analysis runs under a user with no GitHub App installation, so the orchestrator
gets no token and clones anonymously. Each property the leg trusts is pinned here against a real
``git`` client, not a double:

* a shallow clone of a branch works — the orchestrator clones with ``--depth``;
* a tag named like the branch is served too, so the SHORT-name fetch the old checkout made really
  brings the tag through this forge — the leg's trap is reachable, not assumed;
* a push is refused and the branch does not move: nothing in Council pushes to a forge it analyses;
* each upload-pack request is logged with its ``have`` count, the evidence that tells a fetch into
  an existing clone from a fresh clone;
* a repository that is not on disk is 404, and without the option there is no public git at all.
"""
from __future__ import annotations

import http.client
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.free_port import free_port
from tests.waiting import file_text, wait_until_blocking

REPO = Path(__file__).resolve().parents[3]
FAKE_GITHUB = REPO / "scripts" / "internal" / "fake-github" / "fake_github.py"
GIT_HTTP_DIR = REPO / "scripts" / "internal" / "fake-forge"

_HERMETIC = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_TERMINAL_PROMPT": "0",
}


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False,
        env={**os.environ, **_HERMETIC},
    )
    if check:
        assert result.returncode == 0, f"git {args}: {result.stderr}"
    return result


class _Served:
    def __init__(self, root: Path, *, public: bool = True) -> None:
        self.git_root = root / "public"
        self.bare = self.git_root / "smoke" / "repo.git"
        self.work = root / "work"
        self.bare.parent.mkdir(parents=True)
        _git(root, "init", "-q", "--bare", "--initial-branch=main", str(self.bare))
        _git(root, "init", "-q", "--initial-branch=main", str(self.work))
        (self.work / "decoy.txt").write_text("decoy\n")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", "decoy")
        self.decoy = _git(self.work, "rev-parse", "HEAD").stdout.strip()
        (self.work / "decoy.txt").unlink()
        (self.work / "base.txt").write_text("base\n")
        _git(self.work, "add", "-A")
        _git(self.work, "commit", "-q", "-m", "base")
        self.tip = _git(self.work, "rev-parse", "HEAD").stdout.strip()
        _git(self.work, "push", "-q", str(self.bare), f"{self.tip}:refs/heads/main", f"{self.decoy}:refs/tags/main")
        # A repository just OUTSIDE the public root: what a path climbing out of it would reach.
        _git(root, "clone", "-q", "--bare", str(self.bare), str(root / "outside.git"))
        self.port = free_port()
        self.log = root / "github.log"
        argv = [sys.executable, str(FAKE_GITHUB), "--host", "127.0.0.1", "--port", str(self.port),
                "--repo", "smoke/issues", "--token", "github_pat_unused"]
        if public:
            argv += ["--public-git-root", str(self.git_root)]
        # Started FROM the public root, so a public half switched on without being asked would find
        # the repository relative to where it runs and the control below could see it.
        self.proc = subprocess.Popen(  # noqa: S603 — fixed argv
            argv, stdout=subprocess.DEVNULL, stderr=self.log.open("w"), cwd=str(self.git_root),
            env={**os.environ, "PYTHONPATH": str(GIT_HTTP_DIR)},
        )
        wait_until_blocking(
            lambda: "listening on" in file_text(self.log) or self.proc.poll() is not None,
            "the fake GitHub to listen", budget_s=10, evidence=lambda: file_text(self.log),
        )
        assert self.proc.poll() is None, file_text(self.log)

    def url(self, path: str = "smoke/repo") -> str:
        return f"http://127.0.0.1:{self.port}/{path}.git"

    def upload_packs(self) -> list[str]:
        return [line for line in file_text(self.log).splitlines() if "git upload-pack" in line]


def _serve(tmp_path: Path, *, public: bool) -> Iterator[_Served]:
    github = _Served(tmp_path, public=public)
    try:
        yield github
    finally:
        github.proc.terminate()
        github.proc.wait(timeout=10)


@pytest.fixture
def served(tmp_path: Path) -> Iterator[_Served]:
    yield from _serve(tmp_path, public=True)


@pytest.fixture
def unpublished(tmp_path: Path) -> Iterator[_Served]:
    yield from _serve(tmp_path, public=False)


def test_a_shallow_clone_of_the_branch_works_without_a_credential(served: _Served, tmp_path: Path) -> None:
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--depth=5", "--branch=main", served.url(), str(clone))
    assert _git(clone, "rev-parse", "HEAD").stdout.strip() == served.tip


def test_the_tag_named_like_the_branch_is_served_so_the_trap_is_reachable(
    served: _Served, tmp_path: Path,
) -> None:
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--depth=5", "--branch=main", served.url(), str(clone))
    _git(clone, "fetch", "-q", "origin", "main")
    assert (clone / ".git" / "FETCH_HEAD").read_text().startswith(served.decoy)


def test_a_push_is_refused_and_the_branch_does_not_move(served: _Served, tmp_path: Path) -> None:
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--branch=main", served.url(), str(clone))
    (clone / "more.txt").write_text("more\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-q", "-m", "more")
    pushed = _git(clone, "push", "origin", "HEAD:refs/heads/main", check=False)
    assert pushed.returncode != 0, pushed.stdout
    assert "403" in pushed.stderr, pushed.stderr
    assert _git(served.bare, "rev-parse", "refs/heads/main").stdout.strip() == served.tip


def test_the_log_tells_a_fetch_into_a_clone_from_a_fresh_clone(served: _Served, tmp_path: Path) -> None:
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--depth=5", "--branch=main", served.url(), str(clone))
    fresh = served.upload_packs()
    assert fresh and all("haves=0" in line for line in fresh), fresh

    _git(served.work, "commit", "-q", "--allow-empty", "-m", "next")
    next_tip = _git(served.work, "rev-parse", "HEAD").stdout.strip()
    _git(served.work, "push", "-q", str(served.bare), f"{next_tip}:refs/heads/main")
    _git(clone, "fetch", "-q", "--depth=5", "origin", "+refs/heads/main:refs/remotes/origin/main")
    later = served.upload_packs()[len(fresh):]
    assert any("haves=" in line and "haves=0" not in line for line in later), later


def test_a_repository_that_is_not_on_disk_is_not_found(served: _Served, tmp_path: Path) -> None:
    missing = _git(tmp_path, "ls-remote", served.url("smoke/absent"), check=False)
    assert missing.returncode != 0
    assert "404" in missing.stderr or "not found" in missing.stderr.lower(), missing.stderr
    # Sent raw: git and curl collapse dot segments before a request leaves them.
    connection = http.client.HTTPConnection("127.0.0.1", served.port, timeout=10)
    try:
        connection.request("GET", "/../outside.git/info/refs?service=git-upload-pack")
        escaping = connection.getresponse()
        escaping.read()
    finally:
        connection.close()
    assert escaping.status == 404, "a path climbing out of the public root must not be served"


def test_a_wrong_credential_is_not_let_through_because_the_repository_is_public(
    served: _Served, tmp_path: Path,
) -> None:
    """GitHub answers a bad credential with 401 even on a public repository; a public half that
    ignored the header would let a token nobody issued read as a working one."""
    wrong = _git(
        tmp_path, "-c", "http.extraHeader=Authorization: Basic eC1hY2Nlc3MtdG9rZW46bm9wZQ==",
        "ls-remote", served.url(), check=False,
    )
    assert wrong.returncode != 0, wrong.stdout


def test_without_the_option_no_repository_is_public(unpublished: _Served, tmp_path: Path) -> None:
    """Control: the public half answers only when asked for — the issues-only GitHub of 17g stays
    a private repository nobody can clone."""
    refused = _git(tmp_path, "ls-remote", unpublished.url(), check=False)
    assert refused.returncode != 0, refused.stdout
