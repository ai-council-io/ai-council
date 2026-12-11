"""The bridge tells the server what this machine knows about an absolute path in a tool call.

The server cannot find it out. Handed `/home/u/work/checkout/notes.md` it can only compare the end of
the path with what it stores, which trusts any tree with the same names and places nothing for a new
file at the top of a repository. The bridge runs where the file lies, so it asks git, the way the
hooks do (`placement::file_facts` in the hook program), and sends the answer beside the call. It changes no argument
and decides nothing: which project a repository belongs to is the server's to say.

The real bridge as a subprocess, real git repositories, and what the server RECEIVED.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.mcp_config import PATH_FACTS_META

from tests.unit.test_hooks.test_mcp_bridge import (  # noqa: F401
    _run_bridge,
    _write_marker,
    recorder,
)

REMOTE = "https://gl.example.test/group/ours.git"
SECRET = "s3cret-from-the-remote"
#: How many paths of one call the bridge explains (`council-hooks/src/bridge/paths.rs`).
MAX_PATHS_EXPLAINED = 64


def _digest(identity: str) -> str:
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


def _repo(root: Path, remote: str = "", *files: str) -> Path:
    root.mkdir(parents=True)
    for name in files:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x\n")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "--allow-empty", "-m", root.name]):
        subprocess.run(  # noqa: S603
            ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
            check=True, capture_output=True, timeout=30,
        )
    if remote:
        subprocess.run(  # noqa: S603
            ["git", "-C", str(root), "remote", "add", "origin", remote],  # noqa: S607
            check=True, timeout=30,
        )
    return root


def _call(arguments: dict[str, Any], **params: Any) -> str:  # noqa: ANN401
    return json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "check_conventions_before_editing", "arguments": arguments, **params},
    })


class _Run:
    def __init__(self, rec: Any, tmp_path: Path) -> None:  # noqa: ANN401
        self.rec = rec
        self.tmp = tmp_path
        self.markers = tmp_path / "markers"
        self.markers.mkdir()
        _write_marker(self.markers, "session-from-hook")
        self.session = _repo(tmp_path / "checkout_named_otherwise", REMOTE, "services/x.py")

    def sent(self, message: str, *, cwd: Path | None = None, path: str = "") -> dict[str, Any]:
        extra = {"GIT_CEILING_DIRECTORIES": str(self.tmp), **({"PATH": path} if path else {})}
        _run_bridge(self.rec.url, [message], marker_dir=self.markers, cwd=cwd or self.session, extra_env=extra)
        return json.loads(self.rec.requests[-1]["body"])

    def facts(self, message: str, *, cwd: Path | None = None) -> dict[str, dict[str, str]]:
        return self.sent(message, cwd=cwd)["params"].get("_meta", {}).get(PATH_FACTS_META, {})


@pytest.fixture
def run(recorder: Any, tmp_path: Path) -> _Run:  # noqa: ANN401, F811
    return _Run(recorder, tmp_path)


class TestAnAbsolutePathIsExplained:
    def test_a_new_file_at_the_top_of_a_repository_is_placed_exactly(self, run: _Run) -> None:
        """What no tail can do: nothing in the path says where the repository begins."""
        path = str(run.session / "notes.md")

        facts = run.facts(_call({"paths": [path]}))

        assert facts == {path: {
            "repo_path": "notes.md", "same_repository": "worktree", "remote": _digest("gl.example.test/group/ours"),
        }}

    def test_a_foreign_repository_is_named_only_by_a_digest(self, run: _Run) -> None:
        remote = f"https://oauth2:{SECRET}@github.example.test/someone/else.git"
        foreign = _repo(run.tmp / "keycloak", remote, ".gitignore")
        path = str(foreign / ".gitignore")

        message = run.facts(_call({"paths": [path]}))

        assert message == {path: {"repo_path": ".gitignore", "remote": _digest("github.example.test/someone/else")}}
        body = run.rec.requests[-1]["body"]
        assert SECRET not in body
        assert "github.example.test" not in body, "a foreign repository's address is none of the server's business"

    def test_a_clone_with_no_remote_is_known_by_its_history(self, run: _Run) -> None:
        clone = run.tmp / "copy"
        subprocess.run(["git", "clone", "-q", str(run.session), str(clone)], check=True, timeout=30)  # noqa: S603, S607
        subprocess.run(["git", "-C", str(clone), "remote", "remove", "origin"], check=True, timeout=30)  # noqa: S603, S607
        path = str(clone / "services/x.py")

        assert run.facts(_call({"paths": [path]}))[path]["same_repository"] == "history"

    def test_a_file_of_no_repository_says_so(self, run: _Run) -> None:
        path = str(run.tmp / "plain" / "notes.md")

        assert run.facts(_call({"paths": [path]})) == {path: {"why": "it is in no git tree"}}

    @pytest.mark.parametrize("arguments", [
        pytest.param(lambda p: {"target": p}, id="a-string-argument"),
        pytest.param(lambda p: {"paths": ["services/x.py", p]}, id="in-a-list"),
        pytest.param(lambda p: {"items": [{"title": "t", "cited_files": [p]}]}, id="nested-as-in-a-batch"),
    ])
    def test_it_is_found_in_whichever_argument_holds_it(self, run: _Run, arguments: Any) -> None:  # noqa: ANN401
        """By shape, not by tool: a table of tools here is a list the next tool's author forgets."""
        path = str(run.session / "services/x.py")

        assert list(run.facts(_call(arguments(path)))) == [path]

    def test_the_arguments_themselves_are_not_touched(self, run: _Run) -> None:
        path = str(run.session / "notes.md")

        sent = run.sent(_call({"paths": [path], "intent": "x"}))

        assert sent["params"]["arguments"] == {"paths": [path], "intent": "x"}

    def test_the_client_s_own_meta_is_kept(self, run: _Run) -> None:
        path = str(run.session / "notes.md")

        meta = run.sent(_call({"paths": [path]}, _meta={"progressToken": 7}))["params"]["_meta"]

        assert meta["progressToken"] == 7
        assert path in meta[PATH_FACTS_META]


class TestAnythingElseGoesThroughAsItCame:
    @pytest.mark.parametrize("arguments", [
        pytest.param({"paths": ["services/x.py"]}, id="a-path-from-the-root"),
        pytest.param({"target": "file/ai-council/services/x.py"}, id="an-fqn"),
        pytest.param({"content": "/starts/with/a/slash\nand goes on over lines"}, id="prose-over-lines"),
        pytest.param({"limit": 3, "flag": True}, id="not-text"),
    ])
    def test_the_body_is_forwarded_byte_for_byte(self, run: _Run, arguments: dict[str, Any]) -> None:
        message = _call(arguments)

        run.sent(message)

        assert run.rec.requests[-1]["body"] == message

    def test_another_method_is_not_looked_into(self, run: _Run) -> None:
        """`prompts/get` carries `arguments` too, and an absolute string in them names no file of ours."""
        message = json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "prompts/get",
            "params": {"name": "x", "arguments": {"topic": "/etc/hosts"}},
        })

        run.sent(message)

        assert run.rec.requests[-1]["body"] == message


def test_a_call_naming_very_many_paths_stays_bounded(run: _Run) -> None:
    """Each path costs several git commands, and this runs inside the agent's call."""
    paths = [str(run.session / f"f{index}.py") for index in range(MAX_PATHS_EXPLAINED + 5)]

    assert len(run.facts(_call({"paths": paths}))) == MAX_PATHS_EXPLAINED


#: What the bridge says of a path when git cannot be started (`council_hooks::git::NOT_RUN`).
GIT_NOT_RUN = "git could not be run here"


def test_a_failure_here_never_costs_the_call(run: _Run, tmp_path: Path) -> None:
    """Whatever goes wrong while asking git, the tool call still goes out with what it came with: here
    the machine has no git at all. Both files ARE in git trees — another repository and the session's
    own — so "in no git tree" or a placement by the session's directory would be claims nobody could
    check; the facts say git could not be run, and place neither."""
    foreign = _repo(run.tmp / "elsewhere", "", "notes.md")
    path = str(foreign / "notes.md")
    own = str(run.session / "services/x.py")
    message = _call({"paths": [path, own]})
    assert set(run.facts(message)) == {path, own}, "control: with git on the PATH both are explained"

    no_git = tmp_path / "no-git"
    no_git.mkdir()
    sent = run.sent(message, path=str(no_git))
    original = json.loads(message)

    assert {k: v for k, v in sent.items() if k != "params"} == {k: v for k, v in original.items() if k != "params"}
    assert {k: v for k, v in sent["params"].items() if k != "_meta"} == original["params"]
    assert sent["params"]["_meta"][PATH_FACTS_META] == {path: {"why": GIT_NOT_RUN}, own: {"why": GIT_NOT_RUN}}
