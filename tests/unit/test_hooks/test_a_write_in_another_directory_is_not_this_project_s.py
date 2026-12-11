"""A Bash write is filed under the file it wrote, not under the spelling in the command's text.

`cd ~/projects/keycloak && sed -i … README.md` was recorded as `README.md`: the extractor reads
paths out of the command and never asked which directory they are relative to. The session's file
list then named a file of THIS project, `cited_files` let it through because it was relative, and
the knowledge entry written next got a `TOUCHED` edge on a file nobody had opened.

Measured 2026-11-03 on real calls of a live session: after `cd <foreign> && printf z >
docs/setup-guide.md`, the entry stored next had exactly one `TOUCHED` edge, on
`ai-council/docs/setup-guide.md` (knowledge/note/09bfaa54ab7540d589fb7c47a4bb09ee).

So these tests drive the whole hook, with real directories and a real payload, and read the paths
the hook posted. Every "not this project's" case has a control that must keep its relative path:
the cure for a false claim must not be to stop recording writes.
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
from ai_council_telemetry.cited_files import select_cited_files

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.test_agent_telemetry_hook import COUNCIL_PROJECT_ID, _run, hook_path


@functools.cache
def _extraction_home() -> str:
    """A HOME of the test's own for the program's extraction: it reads its places, and the hooks'
    root follows HOME."""
    return tempfile.mkdtemp(prefix="written-paths-home-")


class _Stand:
    """A project and a foreign tree holding files of the same names."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.project = tmp_path / "proj"
        self.foreign = tmp_path / "foreign"
        for root in (self.project, self.foreign):
            (root / "docs").mkdir(parents=True)
            (root / "README.md").write_text("x\n")
            (root / "docs/setup-guide.md").write_text("x\n")
        (self.project / "services/a").mkdir(parents=True)
        (self.project / "services/a/x.txt").write_text("x\n")
        (tmp_path / "sibling.txt").write_text("x\n")

    def posted(self, command: str, *, cwd: Path | None = None, expect: int = 1) -> list[str]:
        payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "session_id": "s-written",
            "cwd": str(cwd or self.project),
        }
        bodies = _run(payload, self.tmp, expect=expect, env_extra={"CLAUDE_PROJECT_DIR": str(self.project)})
        return [body["payload"]["file_path"] for body in bodies]


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


class TestAWriteInAnotherDirectoryIsNamedForWhereItWent:
    @pytest.mark.parametrize(
        ("template", "written"),
        [
            pytest.param("cd {foreign} && sed -i s/x/y/ README.md", "README.md", id="sed"),
            pytest.param("cd {foreign} && printf z > docs/setup-guide.md", "docs/setup-guide.md", id="redirection"),
            pytest.param("(cd {foreign} && printf z > README.md)", "README.md", id="subshell"),
            pytest.param("cd {foreign}\nprintf z > README.md\n", "README.md", id="on-its-own-line"),
            pytest.param("cd {foreign}; printf z | tee README.md", "README.md", id="tee"),
            pytest.param(
                "cd {foreign} && python3 - <<'PY'\nimport pathlib\npathlib.Path(\"README.md\").write_text(\"y\")\nPY",
                "README.md",
                id="python-heredoc",
            ),
        ],
    )
    def test_it_is_not_reported_as_the_project_s_file(self, stand: _Stand, template: str, written: str) -> None:
        paths = stand.posted(template.format(foreign=stand.foreign))
        assert paths == [str(stand.foreign / written)], (
            f"a write under {stand.foreign} was reported as {paths}: the project holds a file of that "
            "name, and the entry written next is linked to it"
        )

    def test_the_session_s_file_list_leaves_it_out(self, stand: _Stand) -> None:
        """The reader this exists for: the list `TOUCHED` edges are made from."""
        paths = stand.posted(f"cd {stand.foreign} && printf z > docs/setup-guide.md")
        assert select_cited_files(paths, []) == ([], "")

    def test_a_home_relative_directory_is_read(self, stand: _Stand) -> None:
        """The hook's HOME is the test's tmp directory, as `_run` sets it."""
        assert stand.posted("cd ~/foreign && printf z > README.md") == [str(stand.foreign / "README.md")]

    def test_a_parent_directory_is_resolved_rather_than_spelled(self, stand: _Stand) -> None:
        assert stand.posted("cd .. && printf z > sibling.txt") == [str(stand.tmp / "sibling.txt")]


class TestAWriteInTheProjectKeepsItsPathFromTheRoot:
    @pytest.mark.parametrize(
        ("template", "cwd", "written"),
        [
            pytest.param("sed -i s/x/y/ README.md", ".", "README.md", id="no-directory-change"),
            pytest.param("cd {project} && sed -i s/x/y/ README.md", ".", "README.md", id="cd-to-the-root"),
            pytest.param("cd services/a && printf z > x.txt", ".", "services/a/x.txt", id="cd-below-the-root"),
            pytest.param(
                # The client keeps a `cd` that stays inside its working directories, and `cwd` is read
                # after the command: the same command, seen from where it left the session.
                "cd services/a && printf z > x.txt", "services/a", "services/a/x.txt", id="the-client-kept-the-cd",
            ),
            pytest.param(
                # An earlier command moved the session; nothing in THIS command says so.
                "printf z > x.txt", "services/a", "services/a/x.txt", id="an-earlier-cd",
            ),
            pytest.param("printf z > {project}/README.md", ".", "README.md", id="absolute-inside"),
            pytest.param("echo cd {foreign}; printf z > README.md", ".", "README.md", id="cd-as-an-argument"),
        ],
    )
    def test_it_stays_relative(self, stand: _Stand, template: str, cwd: str, written: str) -> None:
        command = template.format(project=stand.project, foreign=stand.foreign)
        assert stand.posted(command, cwd=stand.project / cwd) == [written]

    def test_a_payload_without_a_directory_falls_back_to_the_project(self, stand: _Stand) -> None:
        payload = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "sed -i s/x/y/ README.md"},
            "session_id": "s-no-cwd",
        }
        bodies = _run(payload, stand.tmp, env_extra={"CLAUDE_PROJECT_DIR": str(stand.project)})
        assert [body["payload"]["file_path"] for body in bodies] == ["README.md"]


class TestACommandThatDoesNotSayWhereItWroteClaimsNothing:
    """No evidence, no claim: a miss here costs one link, a wrong path costs a false one."""

    @pytest.mark.parametrize(
        "template",
        [
            pytest.param('cd "$DIR" && printf z > README.md', id="a-variable"),
            pytest.param("cd - && printf z > README.md", id="the-previous-directory"),
            pytest.param("cd && printf z > README.md", id="home-unnamed"),
            pytest.param("cd\nprintf z > README.md\n", id="home-unnamed-on-its-own-line"),
            pytest.param(
                "cd {foreign} && printf a > README.md; cd {project} && printf b > docs/setup-guide.md", id="two",
            ),
            pytest.param("pushd {foreign}; printf z > README.md; popd", id="pushd-and-popd"),
        ],
    )
    def test_a_relative_path_is_not_reported(self, stand: _Stand, template: str) -> None:
        command = template.format(project=stand.project, foreign=stand.foreign)
        assert stand.posted(command, expect=0) == []

    def test_an_absolute_path_is_still_reported(self, stand: _Stand) -> None:
        """CONTROL: an unsettled directory says nothing about a path that names its own."""
        target = stand.project / "README.md"
        assert stand.posted(f'cd "$DIR" && printf z > {target}') == ["README.md"]


@pytest.mark.parametrize(("code", "start", "directory"), [
    pytest.param("printf z > f", "/s", "/s", id="no-change"),
    pytest.param("cd /a; printf z > f", "/s", "/a", id="absolute"),
    pytest.param("cd sub && printf z > f", "/s", "/s/sub", id="relative"),
    pytest.param("cd sub && printf z > f", "/s/sub", "/s/sub", id="relative-the-client-kept"),
    pytest.param("echo cd /a", "/s", "/s", id="an-argument-moves-nothing"),
    pytest.param('cd "$D"; printf z > f', "/s", "", id="a-variable"),
    pytest.param("cd `pwd`; printf z > f", "/s", "", id="a-substitution"),
    pytest.param("cd -; printf z > f", "/s", "", id="the-previous-directory"),
    pytest.param("cd", "/s", "", id="home-unnamed"),
    pytest.param("cd /a; cd /b", "/s", "", id="two-directories"),
    pytest.param("cd /a; cd /a", "/s", "/a", id="one-directory-twice"),
    pytest.param("popd", "/s", "", id="popd"),
])
def test_the_directory_a_command_s_text_settles(code: str, start: str, directory: str) -> None:
    """Asked of the function itself: for a file, an unsettled directory and a wrong one both end at
    a path that is not there, so the whole hook cannot tell these apart."""
    proc = subprocess.run(  # noqa: S603
        [str(program()), "written-paths", "--directory", start],
        input=code, capture_output=True, text=True, check=True, timeout=30,
        env={**os.environ, **hook_isolation_env(), "HOME": _extraction_home()},
    )

    assert proc.stdout.removesuffix("\n") == directory


class TestACandidateMustExist:
    """PostToolUse runs after the command: a file that was really written is there."""

    def test_a_word_that_names_no_file_is_not_a_write(self, stand: _Stand) -> None:
        assert stand.posted("printf z > never-written.md", expect=0) == []

    def test_a_file_the_same_command_removed_is_dropped(self, stand: _Stand) -> None:
        (stand.project / "gone.txt").write_text("x\n")
        (stand.project / "gone.txt").unlink()
        assert stand.posted("printf z > gone.txt && rm gone.txt", expect=0) == []


@pytest.mark.skipif(shutil.which("python3") is None, reason="no python3")
def test_the_python_fallback_reads_the_directory_too(stand: _Stand) -> None:
    """jq is a soft dependency: a directory read on one parser only is a defect on the other."""
    bin_dir = stand.tmp / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "jq").write_text("#!/bin/bash\nexit 1\n")
    (bin_dir / "jq").chmod(0o755)
    assert stand.posted("printf z > x.txt", cwd=stand.project / "services/a") == ["services/a/x.txt"]


class TestAFileOfTheSessionsOwnRepositoryElsewhere:
    """The other half of the same question: a clone of this repository IS this project's. Its file went
    in by its absolute path and `cited_files` dropped it, so the work left no link at all."""

    @staticmethod
    def _repositories(stand: _Stand) -> Path:
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
            subprocess.run(  # noqa: S603
                ["git", "-C", str(stand.project), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
                check=True, capture_output=True, timeout=30,
            )
        clone = stand.tmp / "copy"
        subprocess.run(["git", "clone", "-q", str(stand.project), str(clone)], check=True, timeout=30)  # noqa: S603, S607
        return clone

    def test_an_edit_there_is_named_from_the_repository_root(self, stand: _Stand) -> None:
        clone = self._repositories(stand)
        payload = {
            "hook_event_name": "PostToolUse", "tool_name": "Edit", "session_id": "s-clone",
            "tool_input": {"file_path": str(clone / "docs/setup-guide.md")}, "cwd": str(stand.project),
        }

        bodies = _run(payload, stand.tmp, env_extra={"CLAUDE_PROJECT_DIR": str(stand.project)})

        assert [body["payload"]["file_path"] for body in bodies] == ["docs/setup-guide.md"]

    def test_a_write_through_bash_there_is_too(self, stand: _Stand) -> None:
        clone = self._repositories(stand)

        assert stand.posted(f"cd {clone} && printf z > README.md") == ["README.md"]

    def test_a_foreign_repository_stays_absolute(self, stand: _Stand) -> None:
        """CONTROL: the question is git's, and a tree it does not recognise is not this project's."""
        self._repositories(stand)
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "another"]):
            subprocess.run(  # noqa: S603
                ["git", "-C", str(stand.foreign), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
                check=True, capture_output=True, timeout=30,
            )

        assert stand.posted(f"cd {stand.foreign} && printf z > README.md") == [str(stand.foreign / "README.md")]

    def test_another_repository_of_the_project_is_named_for_itself(self, stand: _Stand) -> None:
        """Multi-repo: the same answer `context.sh` gets, from the same function and the same cache."""
        self._repositories(stand)
        second = stand.tmp / "second"
        second.mkdir()
        (second / "y.py").write_text("x\n")
        for args in (
            ["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "second"],
            ["remote", "add", "origin", "git@h.test:a/second.git"],
        ):
            subprocess.run(  # noqa: S603
                ["git", "-C", str(second), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
                check=True, capture_output=True, timeout=30,
            )
        cache = hook_path("hook_project_cache_file", f"repositories-{COUNCIL_PROJECT_ID}")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text("h.test/a/second\tsecond-repo\n", encoding="utf-8")
        payload = {
            "hook_event_name": "PostToolUse", "tool_name": "Edit", "session_id": "s-second",
            "tool_input": {"file_path": str(second / "y.py")}, "cwd": str(stand.project),
        }

        bodies = _run(payload, stand.tmp, env_extra={"CLAUDE_PROJECT_DIR": str(stand.project)})

        assert [body["payload"]["file_path"] for body in bodies] == ["second-repo/y.py"]
