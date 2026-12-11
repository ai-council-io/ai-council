"""The series' hidden tests, run after the series: what a task's evaluation says, and what it must not confuse.

A build that failed, tests that never ran (the agent's own tests do not compile, or the pattern matched nothing)
and tests that ran red are three different findings; reading any one as another is the defect this guards. The
reports are surefire's own XML shape; the machine is a double that hands back the archive the VM would.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval.dev_bench import evaluation, series_cli, vm
from ai_council_eval.dev_bench.evaluation import EvalTask
from ai_council_eval.dev_bench.series import Prepared, SeriesRefusedError

BASE = "a0f30208364612f85cdbd10ac60b2394d040ff88"


def _suite(cls: str, cases: dict[str, str]) -> str:
    """Surefire's report: each case passed, or failed, errored or skipped by its child element."""
    body = "".join(
        f'<testcase name="{name}" classname="org.keycloak.tests.{cls}" time="1.0">'
        + {"pass": "", "fail": '<failure message="expected 403">at line 1</failure>',
           "error": '<error message="boom" type="java.lang.IllegalStateException"/>', "skip": "<skipped/>"}[how]
        + "</testcase>" for name, how in cases.items())
    return (f'<?xml version="1.0" encoding="UTF-8"?><testsuite name="org.keycloak.tests.{cls}" tests="{len(cases)}">'
            f"{body}</testsuite>")


def _archive(to: Path, files: dict[str, str]) -> None:
    with tarfile.open(to, "w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


GREEN_AND_RED = {
    "build.rc": "0", "hidden.rc": "1", "regression.rc": "0",
    "hidden/TEST-org.keycloak.tests.ManageCredentialsAcceptanceTest.xml": _suite(
        "ManageCredentialsAcceptanceTest", {"allowed": "pass", "denied": "fail", "fallback": "pass"}),
    "hidden/TEST-org.keycloak.tests.ManageCredentialsMigrationAcceptanceTest.xml": _suite(
        "ManageCredentialsMigrationAcceptanceTest", {"migrated": "error"}),
    "regression/TEST-org.keycloak.tests.PermissionRESTTest.xml": _suite(
        "PermissionRESTTest", {"a": "pass", "b": "skip"}),
}


class TestReadingOneTask:
    def test_each_case_is_named_by_what_happened_to_it(self, tmp_path: Path) -> None:
        _archive(tmp_path / "e.tgz", GREEN_AND_RED)

        read = evaluation.read_evaluation(tmp_path / "e.tgz")

        hidden = read["hidden"]
        assert hidden["outcome"] == "ran" and hidden["tests"] == 4
        assert hidden["passed"] == ["ManageCredentialsAcceptanceTest.allowed",
                                    "ManageCredentialsAcceptanceTest.fallback"]
        assert hidden["failed"] == ["ManageCredentialsAcceptanceTest.denied"]
        assert hidden["errored"] == ["ManageCredentialsMigrationAcceptanceTest.migrated"]
        assert (read["regression"]["passed"], read["regression"]["skipped"]) == (["PermissionRESTTest.a"], 1)

    def test_a_build_that_failed_is_not_read_as_red_tests(self, tmp_path: Path) -> None:
        _archive(tmp_path / "e.tgz", {"build.rc": "1"})

        read = evaluation.read_evaluation(tmp_path / "e.tgz")

        assert read["build"]["outcome"] == "failed"
        assert read["hidden"]["outcome"] == read["regression"]["outcome"] == "not run: the build failed"
        assert "failed" not in read["hidden"], "no test is named failed when no test ran"

    def test_tests_that_never_ran_are_not_read_as_green_or_red(self, tmp_path: Path) -> None:
        _archive(tmp_path / "e.tgz", {"build.rc": "0", "hidden.rc": "1", "regression.rc": "0"})

        read = evaluation.read_evaluation(tmp_path / "e.tgz")

        assert read["hidden"]["outcome"] == "did not run (exit 1, no report)"
        assert read["regression"]["outcome"] == "did not run (exit 0, no report)"

    def test_the_task_s_own_tests_on_the_base_are_read_with_red_meaning_they_test_the_change(
        self, tmp_path: Path,
    ) -> None:
        files = GREEN_AND_RED | {"own.rc": "1", "own/TEST-org.keycloak.tests.SessionPredicatesTest.xml": _suite(
            "SessionPredicatesTest", {"expiresByLifespan": "fail", "keepsALiveSession": "pass"})}
        _archive(tmp_path / "e.tgz", files)

        own = evaluation.read_evaluation(tmp_path / "e.tgz")["own"]

        assert own["outcome"] == "ran" and own["tests"] == 2
        assert own["failed"] == ["SessionPredicatesTest.expiresByLifespan"], "red on the base: it tests the change"
        assert own["passed"] == ["SessionPredicatesTest.keepsALiveSession"], "green on the base: it does not"

    def test_a_task_that_wrote_no_tests_is_named_and_not_read_as_tests_that_did_not_run(
        self, tmp_path: Path,
    ) -> None:
        _archive(tmp_path / "e.tgz", GREEN_AND_RED | {"own.none": ""})

        assert evaluation.read_evaluation(tmp_path / "e.tgz")["own"] == {
            "outcome": "the task added or changed no tests"}


class FakeMachine:
    def __init__(self, archives: dict[str, dict[str, str]]) -> None:
        self.archives = archives
        self.prepared: list[tuple[str, bool]] = []
        self.loaded: list[Path] = []
        self.evaluated: list[EvalTask] = []

    async def prepare(self, snapshot: str, council: bool) -> Prepared:
        self.prepared.append((snapshot, council))
        return Prepared(manifest={}, claude_version="", b={}, check="")

    async def load_bundle(self, bundle: Path) -> None:
        self.loaded.append(bundle)

    async def evaluate_task(self, task: EvalTask, to: Path) -> None:
        self.evaluated.append(task)
        _archive(to, self.archives[task.ticket])


def _series(tmp_path: Path, accepted: dict[str, str]) -> Path:
    """A series of two tasks, the given ones accepted at the given commits; the kit names hidden tests for one."""
    kit = tmp_path / "kit"
    (kit / "tasks" / "54280").mkdir(parents=True)
    (kit / "tasks" / "52912").mkdir(parents=True)
    (kit / "tasks" / "kit.json").write_text(json.dumps(
        {"vm": "kc-bench-ref", "base": BASE, "reference_snapshot": "ref-a0f30208", "tree": "/home/dev/keycloak"}))
    (kit / "tasks" / "54280" / "task.json").write_text(json.dumps(
        {"ticket": "54280", "title": "t", "hidden": {"tests": "ManageCredentials*AcceptanceTest", "files": {}},
         "regression": "PermissionRESTTest"}))
    (kit / "tasks" / "52912" / "task.json").write_text(json.dumps({"ticket": "52912", "title": "t"}))
    series_dir = tmp_path / "runs" / "s1"
    series_dir.mkdir(parents=True)
    (series_dir / "series.json").write_text(json.dumps(
        {"id": "s1", "variant": "a", "kit": str(kit), "base": BASE, "tasks": ["54280", "52912"]}))
    start = BASE
    for ticket, commit in accepted.items():
        (series_dir / ticket).mkdir()
        (series_dir / ticket / "accepted.bundle").write_bytes(b"bundle")
        (series_dir / ticket / "run.json").write_text(json.dumps(
            {"previous": start, "calls": [{}], "accepted": {"commit": commit}}))
        start = commit
    return series_dir


@pytest.mark.asyncio
class TestEvaluatingASeries:
    async def test_the_series_is_judged_on_a_fresh_reference_vm_task_by_task_at_each_accepted_commit(
        self, tmp_path: Path,
    ) -> None:
        series_dir = _series(tmp_path, {"54280": "1" * 40, "52912": "2" * 40})
        machine = FakeMachine({"54280": GREEN_AND_RED, "52912": GREEN_AND_RED})

        summary = await evaluation.evaluate_series(machine, series_dir)

        assert machine.prepared == [("ref-a0f30208", False)], "never in the VM an agent worked in"
        assert machine.loaded == [series_dir / "52912" / "accepted.bundle"], "the last bundle carries every result"
        assert [(t.ticket, t.commit) for t in machine.evaluated] == [("54280", "1" * 40)]
        written: dict[str, Any] = json.loads((series_dir / "54280" / "evaluation.json").read_text())
        assert written["commit"] == "1" * 40
        assert written["hidden"]["failed"] == ["ManageCredentialsAcceptanceTest.denied"]
        assert summary["tasks"]["52912"] == "no hidden tests in the kit"

    async def test_an_evaluation_puts_on_record_that_the_vm_no_longer_holds_the_agent_s_work(
        self, tmp_path: Path,
    ) -> None:
        series_dir = _series(tmp_path, {"54280": "1" * 40})
        recorded = json.loads((series_dir / "series.json").read_text())
        (series_dir / "series.json").write_text(json.dumps(recorded | {"vm_left": {"task": "54280",
                                                                                  "commit": "1" * 40}}))

        await evaluation.evaluate_series(FakeMachine({"54280": GREEN_AND_RED}), series_dir)

        assert json.loads((series_dir / "series.json").read_text())["vm_left"] is None, (
            "the next task must get the VM back, the agent's memory with it")

    async def test_a_task_not_accepted_is_named_and_not_judged(self, tmp_path: Path) -> None:
        series_dir = _series(tmp_path, {"54280": "1" * 40})
        machine = FakeMachine({"54280": GREEN_AND_RED})

        summary = await evaluation.evaluate_series(machine, series_dir)

        assert summary["tasks"]["52912"] == "not accepted"
        assert [t.ticket for t in machine.evaluated] == ["54280"]

    async def test_a_series_with_nothing_accepted_is_refused_before_the_vm_is_touched(self, tmp_path: Path) -> None:
        machine = FakeMachine({})
        with pytest.raises(SeriesRefusedError, match="nothing accepted"):
            await evaluation.evaluate_series(machine, _series(tmp_path, {}))
        assert machine.prepared == []

    async def test_a_task_s_own_tests_are_judged_on_the_commit_its_agent_started_from(self, tmp_path: Path) -> None:
        series_dir = _series(tmp_path, {"54280": "1" * 40, "52912": "2" * 40})
        kit = tmp_path / "kit" / "tasks" / "52912" / "task.json"
        kit.write_text(json.dumps({"ticket": "52912", "title": "t", "hidden": {"tests": "X*Test", "files": {}}}))
        machine = FakeMachine({"54280": GREEN_AND_RED, "52912": GREEN_AND_RED})

        await evaluation.evaluate_series(machine, series_dir)

        assert [(t.ticket, t.start) for t in machine.evaluated] == [("54280", BASE), ("52912", "1" * 40)], (
            "task 2's tests are red or green against task 1's result, not against a base that lacks it")
        assert {t.base for t in machine.evaluated} == {BASE}, "the modules to build are still counted from the base"

    async def test_a_task_that_does_not_say_where_its_agent_started_is_refused_before_the_vm_is_touched(
        self, tmp_path: Path,
    ) -> None:
        series_dir = _series(tmp_path, {"54280": "1" * 40})
        record = json.loads((series_dir / "54280" / "run.json").read_text())
        (series_dir / "54280" / "run.json").write_text(json.dumps({k: v for k, v in record.items() if k != "previous"}))
        machine = FakeMachine({"54280": GREEN_AND_RED})

        with pytest.raises(SeriesRefusedError, match="54280.*started from"):
            await evaluation.evaluate_series(machine, series_dir)
        assert machine.prepared == []


def _with_hidden_tests(tmp_path: Path, ticket: str) -> None:
    (tmp_path / "kit" / "tasks" / ticket / "task.json").write_text(json.dumps(
        {"ticket": ticket, "title": "t", "hidden": {"tests": "X*Test", "files": {}}}))


@pytest.mark.asyncio
class TestEvaluatingOneTaskOfASeries:
    """A measure corrected after the series was evaluated is run again on the task it judges, not on every task."""

    async def test_the_named_task_alone_is_judged_as_the_series_evaluation_judges_it(self, tmp_path: Path) -> None:
        series_dir = _series(tmp_path, {"54280": "1" * 40, "52912": "2" * 40})
        _with_hidden_tests(tmp_path, "52912")
        earlier = series_dir / "54280" / "evaluation.json"
        earlier.write_text('{"commit": "kept"}\n')
        machine = FakeMachine({"52912": GREEN_AND_RED})

        summary = await evaluation.evaluate_series(machine, series_dir, task="52912")

        assert machine.prepared == [("ref-a0f30208", False)], "never in the VM an agent worked in"
        assert machine.loaded == [series_dir / "52912" / "accepted.bundle"], "the last bundle carries every result"
        assert [(t.ticket, t.commit, t.start, t.base) for t in machine.evaluated] == [
            ("52912", "2" * 40, "1" * 40, BASE)], "its commit, its agent's start, its modules counted from the base"
        assert list(summary["tasks"]) == ["52912"]
        assert json.loads((series_dir / "52912" / "evaluation.json").read_text())["commit"] == "2" * 40
        assert earlier.read_text() == '{"commit": "kept"}\n', "a task not named keeps its evaluation"

    async def test_a_task_not_in_the_series_is_refused_before_the_vm_is_touched(self, tmp_path: Path) -> None:
        machine = FakeMachine({})
        with pytest.raises(SeriesRefusedError, match="gnap is not a task of the series s1"):
            await evaluation.evaluate_series(machine, _series(tmp_path, {"54280": "1" * 40}), task="gnap")
        assert machine.prepared == []

    async def test_a_task_not_accepted_is_refused_before_the_vm_is_touched(self, tmp_path: Path) -> None:
        series_dir = _series(tmp_path, {"54280": "1" * 40})
        _with_hidden_tests(tmp_path, "52912")
        machine = FakeMachine({})
        with pytest.raises(SeriesRefusedError, match="52912 is not accepted in the series s1"):
            await evaluation.evaluate_series(machine, series_dir, task="52912")
        assert machine.prepared == []

    async def test_a_task_the_kit_has_no_hidden_tests_for_is_refused_before_the_vm_is_touched(
        self, tmp_path: Path,
    ) -> None:
        machine = FakeMachine({})
        with pytest.raises(SeriesRefusedError, match="the kit has no hidden tests for 52912"):
            await evaluation.evaluate_series(machine, _series(tmp_path, {"54280": "1" * 40, "52912": "2" * 40}),
                                             task="52912")
        assert machine.prepared == []


@pytest.mark.asyncio
class TestTheCommandLineEvaluatesOneTaskOrAll:
    @staticmethod
    def _args(series_dir: Path, *extra: str) -> argparse.Namespace:
        parser = argparse.ArgumentParser()
        series_cli.add_series_commands(parser.add_subparsers(dest="command"))
        return parser.parse_args(["series", "evaluate", "--id", series_dir.name, "--root", str(series_dir.parent),
                                  *extra])

    @pytest.mark.parametrize(("extra", "judged"), [(("--task", "52912"), ["52912"]), ((), ["54280", "52912"])])
    async def test_evaluate_judges_the_task_it_is_given_or_every_accepted_task(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...], judged: list[str],
    ) -> None:
        series_dir = _series(tmp_path, {"54280": "1" * 40, "52912": "2" * 40})
        _with_hidden_tests(tmp_path, "52912")
        machine = FakeMachine({"54280": GREEN_AND_RED, "52912": GREEN_AND_RED})
        monkeypatch.setattr(series_cli, "_machine", lambda _series_dir: machine)

        assert await series_cli.run_series(self._args(series_dir, *extra)) == 0

        assert [t.ticket for t in machine.evaluated] == judged


class TestTheVmHandsTheKitScriptWhereTheAgentStarted:
    def test_the_start_reaches_evaluate_sh_after_the_base(self, tmp_path: Path) -> None:
        stubs = tmp_path / "bin"
        stubs.mkdir()
        seen = tmp_path / "systemd-run.args"
        for name, body in {"install": "exit 0", "systemctl": "echo inactive",
                           "systemd-run": f'printf "%s\\n" "$@" > {seen}'}.items():
            (stubs / name).write_text(f"#!/bin/bash\n{body}\n")
            (stubs / name).chmod(0o755)

        done = subprocess.run(
            ["bash", "-s", "--", "kc-bench-eval-52912", "/home/dev/keycloak", "2" * 40, "52912", BASE, "1" * 40],
            input=vm._EVAL_START, capture_output=True, text=True, check=False,
            env={"PATH": f"{stubs}:/usr/bin:/bin"})

        assert done.returncode == 0, done.stderr
        assert seen.read_text().splitlines()[-2:] == [BASE, "1" * 40]

