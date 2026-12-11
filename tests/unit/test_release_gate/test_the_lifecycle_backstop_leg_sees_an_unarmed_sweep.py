"""Smoke leg 17b must go red when nothing is armed to end what a delete leaves behind (ADR-145, ADR-164).

Two backstops, one row each: the lifecycle sweep ends a deleted task's workflow, the analysis-queue
sweep a deleted project's immortal queue. Each is judged on its own and fails on its own marker.

The leg reads Temporal's schedule listing through ``docker exec … temporal schedule list``, so it
is driven here with a stand-in ``docker`` on PATH and the REAL leg ``source``-d under the smoke's
``set -euo pipefail``. Only the transport is replaced.

## The listing the stand-in serves is Temporal's, not this file's idea of it

Every row is built from Temporal's own proto (``ScheduleListEntry`` / ``ScheduleListInfo``) and
serialised with protobuf's JSON mapping — the same mapping the CLI prints with. The live CLI was
read once to confirm it (2026-09-23, local stand): ``scheduleId``, ``info.workflowType.name``,
``info.futureActionTimes``; ``paused`` appears only when true, as protobuf JSON omits defaults.

## The cases

    armed                      control — PASS
    absent                     FAIL — what an install with the switch off looked like
    paused / idle / other wf   FAIL, each naming its cause
    empty listing, no docker,
    no temporal container      declared WARN, never PASS and never FAIL — none of them depends
                               on the switch, and an empty listing is a broken instrument
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest
from google.protobuf.json_format import MessageToDict
from google.protobuf.timestamp_pb2 import Timestamp
from temporalio.api.common.v1 import WorkflowType
from temporalio.api.schedule.v1 import ScheduleListEntry, ScheduleListInfo

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "lifecycle-backstop-leg.sh"

_SWEEP = "TaskLifecycleReconciliationSweepWorkflow"
_ID = "task-lifecycle-reconciliation"

#: (schedule id, sweep workflow, marker, switch) — every backstop the leg judges.
_BACKSTOPS = [
    (_ID, _SWEEP, "backstop[armed]", "AI_COUNCIL_TASK_LIFECYCLE_RECONCILIATION_ENABLED"),
    (
        "analysis-queue-reconciliation", "AnalysisQueueReconciliationSweepWorkflow",
        "backstop[queue-armed]", "AI_COUNCIL_ANALYSIS_QUEUE_RECONCILIATION_ENABLED",
    ),
]
_BACKSTOP_IDS = [row[0] for row in _BACKSTOPS]

#: The red line each backstop prints, spelled out rather than built from `_BACKSTOPS`: the smoke
#: marker gate (test_every_smoke_marker_has_a_mutation_that_reddens_it.py) reads coverage from a
#: literal `"FAIL <marker>` in this directory, and an f-string is invisible to it — so the
#: mutations below were real and counted for neither marker until 2026-09-24.
#: `test_the_red_lines_are_the_table_s` keeps the two from drifting apart.
_RED = {
    "backstop[armed]": "FAIL  backstop[armed]",
    "backstop[queue-armed]": "FAIL  backstop[queue-armed]",
}


def _entry(
    schedule_id: str, workflow: str, *, paused: bool = False, next_runs: int = 2,
) -> dict[str, object]:
    times = []
    for hour in range(10, 10 + next_runs):
        stamp = Timestamp()
        stamp.FromJsonString(f"2026-09-23T{hour:02d}:00:00Z")
        times.append(stamp)
    entry = ScheduleListEntry(
        schedule_id=schedule_id,
        info=ScheduleListInfo(
            workflow_type=WorkflowType(name=workflow), paused=paused, future_action_times=times,
        ),
    )
    return MessageToDict(entry)


#: A schedule every install has, so a listing WITHOUT the sweep still proves the CLI answered.
_NEIGHBOUR = _entry("close-stale-sessions", "CloseStaleSessionsWorkflow")


def _armed_except(schedule_id: str | None = None) -> list[dict[str, object]]:
    """Every backstop armed, but for the one named — the listing a single broken sweep leaves."""
    return [_entry(sid, wf) for sid, wf, _, _ in _BACKSTOPS if sid != schedule_id]

_FAKE_DOCKER = """\
#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
if args[:1] == ["ps"]:
    print(os.environ.get("FAKE_TEMPORAL_CID", ""))
elif args[:1] == ["inspect"]:
    print("172.30.1.29 ")
elif args[:1] == ["exec"]:
    assert "schedule" in args and "list" in args and "describe" not in args, args
    path = os.environ.get("FAKE_LISTING", "")
    if not path:
        sys.stderr.write("Error: failed listing schedules\\n")
        sys.exit(1)
    sys.stdout.write(open(path).read())
else:
    sys.exit(2)
"""


def _run(
    tmp_path: Path, listing: object | None, *, cid: str = "abc123", docker: bool = True,
    switch: str | None = None,
) -> str:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = shutil.which("python3")
    assert python, "the leg judges the listing with python3"
    (bin_dir / "python3").symlink_to(python)
    if docker:
        fake = bin_dir / "docker"
        fake.write_text(_FAKE_DOCKER)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    env = {k: v for k, v in os.environ.items() if k not in {"FAKE_LISTING", "FAKE_TEMPORAL_CID"}}
    # The stand-in directory ALONE: this host has a real docker in /usr/bin, and it must not
    # answer for the missing-docker case.
    env["PATH"] = str(bin_dir)
    env["FAKE_TEMPORAL_CID"] = cid
    env.pop("SMOKE_LIFECYCLE_BACKSTOP_LEG", None)
    if switch is not None:
        env["SMOKE_LIFECYCLE_BACKSTOP_LEG"] = switch
    if listing is not None:
        path = tmp_path / "listing.json"
        path.write_text(json.dumps(listing))
        env["FAKE_LISTING"] = str(path)
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        source {LEG}
        lifecycle_backstop_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["/bin/bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
        timeout=60, check=False, env=env,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_the_stand_in_serves_the_shape_the_cli_prints() -> None:
    """The keys the leg reads are the ones protobuf's JSON mapping produces for the real message."""
    armed = _entry(_ID, _SWEEP)
    assert set(armed) == {"scheduleId", "info"}
    assert set(armed["info"]) == {"workflowType", "futureActionTimes"}  # type: ignore[arg-type]
    assert "paused" in _entry(_ID, _SWEEP, paused=True)["info"]  # type: ignore[operator]


def test_the_red_lines_are_the_table_s() -> None:
    """One red line per backstop, and each is exactly what the leg prints for its marker."""
    assert set(_RED) == {marker for _, _, marker, _ in _BACKSTOPS}
    for marker, red in _RED.items():
        assert red == f"FAIL  {marker}"


class TestTheBackstopIsJudged:
    def test_every_armed_sweep_passes(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [_NEIGHBOUR, *_armed_except()])
        for _, _, marker, _ in _BACKSTOPS:
            assert f"PASS  {marker}" in out, out
        assert "2026-09-23T10:00:00Z" in out, out
        assert f"TOTALS pass={len(_BACKSTOPS)} fail=0 warn=0" in out and "exit=0" in out, out

    @pytest.mark.parametrize(("schedule_id", "workflow", "marker", "switch"), _BACKSTOPS, ids=_BACKSTOP_IDS)
    def test_a_sweep_nobody_created_fails(
        self, tmp_path: Path, schedule_id: str, workflow: str, marker: str, switch: str,
    ) -> None:
        """What every install with the switch off looked like: the other schedules, not this one."""
        out = _run(tmp_path, [_NEIGHBOUR, *_armed_except(schedule_id)])
        assert _RED[marker] in out, out
        assert "does not exist" in out and switch in out, out
        assert f"TOTALS pass={len(_BACKSTOPS) - 1} fail=1 warn=0" in out and "exit=0" in out, out

    @pytest.mark.parametrize(("schedule_id", "workflow", "marker", "switch"), _BACKSTOPS, ids=_BACKSTOP_IDS)
    @pytest.mark.parametrize(
        ("paused", "next_runs", "other_workflow", "cause"),
        [
            (True, 2, None, "is paused"),
            (False, 0, None, "no next action time"),
            (False, 2, "SomethingElseWorkflow", "starts SomethingElseWorkflow"),
        ],
        ids=["paused", "idle", "another-workflow"],
    )
    def test_a_sweep_that_will_not_run_fails_naming_why(  # noqa: PLR0913 — two parametrize axes
        self, tmp_path: Path, schedule_id: str, workflow: str, marker: str, switch: str,
        paused: bool, next_runs: int, other_workflow: str | None, cause: str,
    ) -> None:
        broken = _entry(schedule_id, other_workflow or workflow, paused=paused, next_runs=next_runs)
        out = _run(tmp_path, [_NEIGHBOUR, *_armed_except(schedule_id), broken])
        assert _RED[marker] in out and cause in out, out
        assert f"TOTALS pass={len(_BACKSTOPS) - 1} fail=1 warn=0" in out and "exit=0" in out, out

    def test_the_leg_judges_the_schedules_the_orchestrator_creates(self) -> None:
        """The ids are the orchestrator's constants, not two strings that happen to agree today."""
        main = (REPO / "services" / "orchestrator" / "src" / "orchestrator_service" / "main.py").read_text()
        created = set(re.findall(
            r'^(?:TASK_LIFECYCLE|ANALYSIS_QUEUE)_RECONCILIATION_SCHEDULE_ID = "([^"]+)"$', main, re.MULTILINE,
        ))
        assert created == set(_BACKSTOP_IDS), created
        leg = LEG.read_text()
        for schedule_id, workflow, marker, switch in _BACKSTOPS:
            assert f'"{schedule_id}|{workflow}|{switch}|{marker}|' in leg, schedule_id


class TestAnUnreadListingIsDeclaredNotJudged:
    """None of these depends on the switch, so none may pass — and none may fail the product."""

    def test_an_empty_listing_is_a_broken_instrument(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [])
        assert "WARN  backstop[armed] NOT checked" in out, out
        assert "TOTALS pass=0 fail=0 warn=1" in out and "exit=0" in out, out

    def test_a_cli_that_failed_is_declared(self, tmp_path: Path) -> None:
        out = _run(tmp_path, None)
        assert "WARN  backstop[armed] NOT checked" in out, out
        assert "TOTALS pass=0 fail=0 warn=1" in out and "exit=0" in out, out

    def test_no_temporal_container(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [_NEIGHBOUR, *_armed_except()], cid="")
        assert "WARN  backstop[armed] NOT checked: no temporal container" in out, out
        assert "TOTALS pass=0 fail=0 warn=1" in out and "exit=0" in out, out

    def test_no_docker(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [_NEIGHBOUR, *_armed_except()], docker=False)
        assert "WARN  backstop[armed] NOT checked: no docker" in out, out
        assert "TOTALS pass=0 fail=0 warn=1" in out and "exit=0" in out, out

    def test_switched_off_says_what_it_did_not_verify(self, tmp_path: Path) -> None:
        """A SKIP, not a WARN: the whole-smoke fixture switches this leg off, and its degradation
        scenarios assert an exact warning count — a leg adding one there broke two of them."""
        out = _run(tmp_path, [_NEIGHBOUR], switch="0")
        assert "SKIP  lifecycle backstop leg (SMOKE_LIFECYCLE_BACKSTOP_LEG=0)" in out, out
        assert "NOT verified" in out, out
        assert "TOTALS pass=0 fail=0 warn=0" in out and "exit=0" in out, out
