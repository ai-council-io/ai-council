"""Materialising a project's deployment secrets into a task stand.

The point of the whole feature: a worker in a fresh clone cannot run the project
because the files every developer receives out of band — a gitignored ``.env``, a
licence key — are, by definition, not in the repository. Observed 2026-07-29: the
worker hit a licence gate and started simulating a backend rather than verifying
its work.

So the stand is provisioned BEFORE the worker wakes. These tests pin the four
guards that keep a secret out of a commit and out of the diff, because both are
irreversible once they reach a forge.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    DeploymentItem,
    ProvisionDeploymentRequest,
)
from council_agent.handlers.provision_deployment import (
    STAGING_DIRNAME,
    provision_deployment,
)


def _run_git(cwd: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def stand(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """``<tmp>/work/task-abc`` as a git repo with one tracked file."""
    work_dir = tmp_path / "work"
    task_dir = work_dir / "task-abc"
    (task_dir / "infrastructure").mkdir(parents=True)
    _run_git(task_dir.parent, "init", str(task_dir), "--initial-branch=main")
    (task_dir / "README.md").write_text("hello\n")
    (task_dir / "infrastructure" / "compose.yml").write_text("services: {}\n")
    _run_git(task_dir, "add", "-A")
    _run_git(task_dir, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-m", "init")
    yield work_dir, task_dir


def _file(name: str, value: str, path: str = "") -> DeploymentItem:
    return DeploymentItem(kind="file", name=name, target_path=path, value=value)


def _var(name: str, value: str) -> DeploymentItem:
    return DeploymentItem(kind="variable", name=name, value=value)


@pytest.mark.asyncio
class TestFilePlacement:
    async def test_a_file_with_a_path_lands_there(
        self, stand: tuple[Path, Path],
    ) -> None:
        work_dir, task_dir = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc",
                items=[_file(".env", "LICENSE=abc\n", "infrastructure/.env")],
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        placed = task_dir / "infrastructure" / ".env"
        assert placed.read_text() == "LICENSE=abc\n"
        assert "infrastructure/.env" in out.response.placed_paths

    async def test_a_placed_file_can_never_be_committed(
        self, stand: tuple[Path, Path],
    ) -> None:
        """`.git/info/exclude` is per-clone and never itself committed."""
        work_dir, task_dir = stand
        await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc",
                items=[_file(".env", "LICENSE=abc\n", "infrastructure/.env")],
            ),
            work_dir=work_dir,
        )
        _run_git(task_dir, "add", "-A")
        staged = _run_git(task_dir, "diff", "--cached", "--name-only")
        assert "infrastructure/.env" not in staged

    async def test_a_placed_file_never_reaches_the_diff(
        self, stand: tuple[Path, Path],
    ) -> None:
        """The second leak channel: GetDiff expands untracked file CONTENTS, so
        without the exclude entry a licence key renders in the Files pane and
        travels through the API."""
        work_dir, task_dir = stand
        await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc",
                items=[_file(".env", "LICENSE=abc\n", "infrastructure/.env")],
            ),
            work_dir=work_dir,
        )
        untracked = _run_git(task_dir, "ls-files", "--others", "--exclude-standard")
        assert "infrastructure/.env" not in untracked

    async def test_nested_directories_are_created(
        self, stand: tuple[Path, Path],
    ) -> None:
        work_dir, task_dir = stand
        await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc",
                items=[_file("cert", "PEM", "deploy/certs/client.pem")],
            ),
            work_dir=work_dir,
        )
        assert (task_dir / "deploy" / "certs" / "client.pem").read_text() == "PEM"


@pytest.mark.asyncio
class TestRefusals:
    async def test_a_tracked_target_is_refused(
        self, stand: tuple[Path, Path],
    ) -> None:
        """``exclude`` does not cover tracked paths, and overwriting committed
        code with secret content is never what anyone means."""
        work_dir, task_dir = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc",
                items=[_file("readme", "SECRET", "README.md")],
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert (task_dir / "README.md").read_text() == "hello\n"  # untouched
        assert any("README.md" in r for r in out.response.refusals)
        assert out.response.placed_paths == []

    async def test_a_path_escaping_the_stand_is_refused(
        self, stand: tuple[Path, Path],
    ) -> None:
        work_dir, task_dir = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc",
                items=[
                    _file("evil", "x", "../../etc/passwd"),
                    _file("abs", "x", "/etc/passwd"),
                ],
            ),
            work_dir=work_dir,
        )
        assert out.response.placed_paths == []
        assert len(out.response.refusals) == 2

    async def test_one_refusal_does_not_block_the_rest(
        self, stand: tuple[Path, Path],
    ) -> None:
        """A misconfigured item must not cost the worker its whole environment."""
        work_dir, task_dir = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc",
                items=[
                    _file("readme", "SECRET", "README.md"),
                    _file(".env", "LICENSE=abc\n", "infrastructure/.env"),
                ],
            ),
            work_dir=work_dir,
        )
        assert out.response.placed_paths == ["infrastructure/.env"]
        assert len(out.response.refusals) == 1


@pytest.mark.asyncio
class TestStaging:
    async def test_a_file_without_a_path_is_staged_outside_the_worktree(
        self, stand: tuple[Path, Path],
    ) -> None:
        """Empty path = "nobody knows yet". It must still exist somewhere the
        agent can read, or there is nothing for it to place — and it must not be
        inside the worktree, where git could reach it."""
        work_dir, task_dir = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc", items=[_file("license.pem", "PEMDATA")],
            ),
            work_dir=work_dir,
        )
        staged = work_dir / STAGING_DIRNAME / "task-abc" / "license.pem"
        assert staged.read_text() == "PEMDATA"
        assert "license.pem" in out.response.staged_names
        # Outside the worktree by construction — git has nothing to ignore.
        assert task_dir not in staged.parents

    async def test_staged_items_are_not_in_the_worktree_at_all(
        self, stand: tuple[Path, Path],
    ) -> None:
        work_dir, task_dir = stand
        await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc", items=[_file("license.pem", "PEMDATA")],
            ),
            work_dir=work_dir,
        )
        assert _run_git(task_dir, "status", "--porcelain") == ""


@pytest.mark.asyncio
class TestVariables:
    async def test_variables_are_reported_for_export(
        self, stand: tuple[Path, Path],
    ) -> None:
        work_dir, _ = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc",
                items=[_var("LICENSE_KEY", "LIC-123"), _var("API_TOKEN", "t")],
            ),
            work_dir=work_dir,
        )
        assert sorted(out.response.exported_variables) == ["API_TOKEN", "LICENSE_KEY"]

    async def test_variable_values_are_never_echoed_back(
        self, stand: tuple[Path, Path],
    ) -> None:
        """The response travels to Council and into logs; only names may."""
        work_dir, _ = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(
                task_id="abc", items=[_var("LICENSE_KEY", "LIC-123")],
            ),
            work_dir=work_dir,
        )
        assert "LIC-123" not in str(out.response)


@pytest.mark.asyncio
class TestValidation:
    async def test_an_invalid_task_id_is_rejected(self, tmp_path: Path) -> None:
        out = await provision_deployment(
            ProvisionDeploymentRequest(task_id="../../etc", items=[]),
            work_dir=tmp_path,
        )
        assert out.error != ""

    async def test_a_missing_stand_is_reported(self, tmp_path: Path) -> None:
        out = await provision_deployment(
            ProvisionDeploymentRequest(task_id="abc", items=[_var("X", "y")]),
            work_dir=tmp_path,
        )
        assert out.error != ""

    async def test_no_items_is_a_no_op_not_an_error(
        self, stand: tuple[Path, Path],
    ) -> None:
        """Most projects have no deployment secrets; that is not a failure."""
        work_dir, _ = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(task_id="abc", items=[]),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.placed_paths == []


class TestStandArtifactsStayOutOfTheProjectDiff:
    """The stand's own tooling must not look like the worker's work.

    Measured 2026-07-29 on a real task: `git status` in the stand listed
    ``.council/`` and ``.pnpm-store/`` beside the two files the worker had actually
    written. The user builds this same project locally, sees neither, and read the
    extra rows as Council corrupting the checkout. Both are ours in effect —
    ``workspace-env`` writes the first, and pnpm falls back to a repo-root store
    because $HOME in a stand is on a different filesystem from the bind-mounted
    worktree.

    ``.git/info/exclude`` and not ``.gitignore``: the project's ignore file belongs
    to the project, and our stand layout is no business of its history.
    """

    @staticmethod
    def _exclude_text(task_dir: Path) -> str:
        path = task_dir / ".git" / "info" / "exclude"
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    async def test_written_even_when_the_project_configured_nothing(
        self, stand: tuple[Path, Path],
    ) -> None:
        """The unconfigured project is the COMMON case, and it used to return early
        before the excludes were written at all."""
        work_dir, task_dir = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(task_id="abc", items=[]),
            work_dir=work_dir,
        )
        assert out.error == ""
        text = self._exclude_text(task_dir)
        assert "/.council/" in text
        assert "/.pnpm-store/" in text

    async def test_written_alongside_a_real_placement(
        self, stand: tuple[Path, Path],
    ) -> None:
        work_dir, task_dir = stand
        out = await provision_deployment(
            ProvisionDeploymentRequest(task_id="abc", items=[
                DeploymentItem(
                    kind="file", name=".env", target_path="infrastructure/.env",
                    value="TOKEN=x\n",
                ),
            ]),
            work_dir=work_dir,
        )
        assert out.error == ""
        text = self._exclude_text(task_dir)
        assert "/.council/" in text
        assert "/infrastructure/.env" in text

    async def test_reprovisioning_does_not_duplicate_the_block(
        self, stand: tuple[Path, Path],
    ) -> None:
        """A stand can be provisioned more than once; the block is replaced, not
        appended, or the file grows without bound."""
        work_dir, task_dir = stand
        for _ in range(3):
            await provision_deployment(
                ProvisionDeploymentRequest(task_id="abc", items=[]),
                work_dir=work_dir,
            )
        text = self._exclude_text(task_dir)
        assert text.count("/.council/") == 1


class TestStackWarmUp:
    """The worker must not be the first thing that tries to raise the stack.

    Measured 2026-07-30: on a cold stand the worker wrote the feature, ran the
    tests, reached the browser check, found the compose stack still coming up and
    reported BLOCKED. That is correct behaviour and a useless outcome — what the
    user saw was an aborted task. Bringing 33 services up takes longer than a turn
    is willing to wait, so the clock has to start at CLONE time, while the human
    is still typing the prompt.

    Fire-and-forget on purpose: provisioning answers inside its dispatch budget,
    and a stack that fails to come up is the worker's to report, not a reason to
    fail files that are already on disk.
    """

    async def test_warms_when_the_project_has_a_recipe(
        self, stand: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        work_dir, task_dir = stand
        started: list[tuple[str, str]] = []

        async def _fake_up(name: str, *, project_path: str) -> bool:
            started.append((name, project_path))
            return True

        import council_agent.workspace_container as wc
        monkeypatch.setattr(wc, "workspace_env_up", _fake_up)

        out = await provision_deployment(
            ProvisionDeploymentRequest(task_id="abc", items=[], warm_stack=True),
            work_dir=work_dir,
        )
        assert out.error == ""
        # The bring-up is a background task; let the loop run it.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert started == [("task-abc", str(task_dir))]

    async def test_silent_when_nobody_recorded_how_to_run_it(
        self, stand: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """33 containers for a task that never needs them is not a saving."""
        work_dir, _ = stand
        started: list[str] = []

        async def _fake_up(name: str, *, project_path: str) -> bool:
            started.append(name)
            return True

        import council_agent.workspace_container as wc
        monkeypatch.setattr(wc, "workspace_env_up", _fake_up)

        await provision_deployment(
            ProvisionDeploymentRequest(task_id="abc", items=[]),
            work_dir=work_dir,
        )
        await asyncio.sleep(0)
        assert started == []

    async def test_a_failing_warm_up_does_not_fail_provisioning(
        self, stand: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The placed files are already useful; the stack is a bonus."""
        work_dir, task_dir = stand

        async def _boom(name: str, *, project_path: str) -> bool:
            raise RuntimeError("compose exploded")

        import council_agent.workspace_container as wc
        monkeypatch.setattr(wc, "workspace_env_up", _boom)

        out = await provision_deployment(
            ProvisionDeploymentRequest(task_id="abc", warm_stack=True, items=[
                DeploymentItem(
                    kind="file", name=".env", target_path="infrastructure/.env",
                    value="TOKEN=x\n",
                ),
            ]),
            work_dir=work_dir,
        )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert out.error == ""
        assert list(out.response.placed_paths) == ["infrastructure/.env"]
        assert (task_dir / "infrastructure" / ".env").is_file()
