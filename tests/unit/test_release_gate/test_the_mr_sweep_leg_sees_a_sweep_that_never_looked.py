"""Smoke leg 16n (mr-sweep) must go red when the sweep's look does not reach the review page (ADR-147).

The REAL leg is ``source``-d under the smoke's ``set -euo pipefail``; only its two transports are
replaced — a stand-in ``docker`` on PATH (the schedule trigger) and a ``smoke_curl`` that serves
the page's answers in order.

## The answers are the gateway's, not this file's idea of them

Every answer is built with the route's own response model (``MrSweepResponse``) and dumped the
way FastAPI serialises it, so the keys the leg reads are the keys the route emits. A leg reading
``state`` where the route said ``status`` would fail here rather than on the stand.

## The cases

    looked, one no_forge repository, finished      control — three PASS
    never looked / only before watching / not JSON  FAIL mr-sweep[looked], the rest not evaluated
    unreadable repository / no repository           FAIL mr-sweep[names-the-repository]
    the pass stopped                                FAIL mr-sweep[finished], with its sentence
    no docker / no container / trigger refused      declared WARN, never PASS and never FAIL
    switched off                                    SKIP naming what was not verified
    a scheduled tick still running at the trigger   the look still arrives, and the running tick
                                                    is left alone

## A tick already running when the leg triggers

Measured on the full gate, 2026-09-24: watching switched on at 18:25:09.8 and the trigger landed
at 18:25:10.2, while the scheduled 18:25:00 tick was still waiting 17 s on a forge. The CLI's
``--overlap-policy`` defaults to ``Skip`` (``temporal schedule trigger --help`` in the stand's
container), so the scheduler ran ``WatchWorkflow`` and no ``StartWorkflow``: the trigger was
dropped with exit 0, the next tick was five minutes away, and the leg read "never looked" — a red
about the gate's own timing, with the sweep healthy. The stand-in ``docker`` below keeps that
behaviour: while ``FAKE_TICK_IN_FLIGHT`` is set, a trigger under ``Skip`` starts nothing, one that
cancels or terminates the running tick marks it killed, and any other policy starts a run.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import textwrap
from pathlib import Path

import pytest
from api_gateway.schemas.projects import (
    MrSweepMergeRequestSchema,
    MrSweepRepositorySchema,
    MrSweepResponse,
)

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "mr-sweep-leg.sh"

_PROJECT = "11111111-1111-1111-1111-111111111111"
_SINCE = "2026-09-23T14:05:20+00:00"
_AFTER = "2026-09-23T14:05:27+00:00"
_BEFORE = "2026-09-23T13:00:00+00:00"

_FAKE_DOCKER = """\
#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
log = os.environ["FAKE_DOCKER_LOG"]
with open(log, "a") as out:
    out.write(" ".join(args) + "\\n")
if args[:1] == ["ps"]:
    print(os.environ.get("FAKE_TEMPORAL_CID", ""))
elif args[:1] == ["inspect"]:
    print("172.30.1.29 ")
elif args[:1] == ["exec"]:
    assert "schedule" in args and "trigger" in args, args
    if os.environ.get("FAKE_TRIGGER_REFUSED"):
        sys.exit(1)
    # Exit 0 either way, as Temporal answers: whether a run STARTS is the overlap policy's call,
    # and the CLI's default is Skip.
    policy = args[args.index("--overlap-policy") + 1] if "--overlap-policy" in args else "Skip"
    if os.environ.get("FAKE_TICK_IN_FLIGHT"):
        if policy in ("CancelOther", "TerminateOther"):
            open(os.environ["FAKE_TICK_KILLED"], "w").close()
        if policy == "Skip":
            sys.exit(0)
    open(os.environ["FAKE_RUN_STARTED"], "w").close()
else:
    sys.exit(2)
"""


def _answer(
    *, swept: bool = True, swept_at: str | None = _AFTER, states: tuple[str, ...] = ("no_forge",),
    failure: str = "",
) -> str:
    return MrSweepResponse(
        swept=swept,
        swept_at=swept_at if swept else None,
        interval_seconds=300 if swept else None,
        failure=failure,
        repositories=[
            MrSweepRepositorySchema(repo_id=f"r{i}", state=state, cause="")
            for i, state in enumerate(states)
        ],
        merge_requests=[
            MrSweepMergeRequestSchema(repo_id="r0", provider_mr_id="1", outcome="opened_before_watch"),
        ] if "read" in states else [],
    ).model_dump_json()


_NEVER = MrSweepResponse(swept=False).model_dump_json()


def _run(
    tmp_path: Path, answers: list[str], *, docker: bool = True, cid: str = "abc123",
    refused: bool = False, switch: str | None = None, budget: str = "30",
    tick_in_flight: bool = False,
) -> str:
    """Source the real leg against the stand-ins; return what it printed.

    Answers are served in order and the last one repeats — except with ``tick_in_flight``, where
    the page shows the first answer until a run has STARTED and the last one after, because only a
    run that starts can leave a look.

    ``budget`` is generous by default because a case that ends on a look leaves the loop the moment
    the look arrives, and costs nothing for it. A case that must run the budget out says
    ``budget="0"``. The leg counts in bash's whole ``$SECONDS``, so "1" meant anything from a few
    milliseconds to a second: the control, whose look comes on the SECOND read, read "never looked"
    in 2 of 40 runs on an idle host (2026-10-24) and in the full suite, where judging the first
    answer in its own python3 takes longer.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = shutil.which("python3")
    assert python, "the leg judges the answer with python3"
    (bin_dir / "python3").symlink_to(python)
    for tool in ("sleep", "wc", "cat"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    if docker:
        fake = bin_dir / "docker"
        fake.write_text(_FAKE_DOCKER)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    answers_dir = tmp_path / "answers"
    answers_dir.mkdir()
    for i, body in enumerate(answers):
        (answers_dir / f"{i:03d}.json").write_text(body)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FAKE_", "SMOKE_"))}
    # The stand-in directory ALONE: this host has a real docker, and it must not answer.
    env["PATH"] = str(bin_dir)
    env["FAKE_TEMPORAL_CID"] = cid
    env["FAKE_DOCKER_LOG"] = str(tmp_path / "docker.log")
    env["FAKE_RUN_STARTED"] = str(tmp_path / "run-started")
    env["FAKE_TICK_KILLED"] = str(tmp_path / "tick-killed")
    if tick_in_flight:
        env["FAKE_TICK_IN_FLIGHT"] = "1"
    if refused:
        env["FAKE_TRIGGER_REFUSED"] = "1"
    if switch is not None:
        env["SMOKE_MR_SWEEP_LEG"] = switch
    env["SMOKE_MR_SWEEP_BUDGET"] = budget
    env["SMOKE_MR_SWEEP_POLL"] = "0.05"
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        BASE="http://stub"
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        # Serves the page's answers in order and keeps serving the last one, the way a page
        # that stopped changing would.
        smoke_curl() {{
          local url="${{@: -1}}" files=({answers_dir}/*.json) i
          echo "$url" >> {tmp_path}/urls.log
          if [ -n "${{FAKE_TICK_IN_FLIGHT:-}}" ]; then
            if [ -e "$FAKE_RUN_STARTED" ]; then cat "${{files[-1]}}"; else cat "${{files[0]}}"; fi
            return 0
          fi
          i=$(( $(wc -l < {tmp_path}/urls.log) - 1 ))
          [ "$i" -ge "${{#files[@]}}" ] && i=$(( ${{#files[@]}} - 1 ))
          cat "${{files[$i]}}"
        }}
        source {LEG}
        mr_sweep_leg {_PROJECT} {_SINCE}
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["/bin/bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
        timeout=60, check=False, env=env,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


class TestTheLookIsJudged:
    def test_a_look_since_watching_began_passes_all_three(self, tmp_path: Path) -> None:
        """The control. The look arrives on the second read, as a triggered tick's would."""
        out = _run(tmp_path, [_NEVER, _answer()])
        assert "PASS  mr-sweep[looked]" in out, out
        assert "PASS  mr-sweep[names-the-repository]" in out, out
        assert "PASS  mr-sweep[finished]" in out, out
        assert "TOTALS pass=3 fail=0 warn=0" in out and "exit=0" in out, out
        # The schedule itself was triggered — the road the product runs — and the page read.
        docker_log = (tmp_path / "docker.log").read_text()
        assert "schedule trigger --schedule-id mr-review-sweep" in docker_log, docker_log
        assert f"/api/v1/projects/{_PROJECT}/mr-watch/sweep" in (tmp_path / "urls.log").read_text()

    @pytest.mark.parametrize(
        "answers",
        [
            [_NEVER],
            [_answer(swept_at=_BEFORE)],
            ["<html>502 Bad Gateway</html>"],
        ],
        ids=["never-looked", "only-a-look-before-watching", "not-an-answer"],
    )
    def test_no_look_since_watching_began_is_red(self, tmp_path: Path, answers: list[str]) -> None:
        out = _run(tmp_path, answers, budget="0")
        assert "FAIL  mr-sweep[looked]" in out, out
        assert "not evaluated: there is no look to read" in out, out
        assert "TOTALS pass=0 fail=1 warn=0" in out and "exit=0" in out, out

    @pytest.mark.parametrize(
        "states", [("unreadable",), ()], ids=["unreadable-repository", "no-repository"],
    )
    def test_a_look_without_the_local_repository_as_no_forge_is_red(
        self, tmp_path: Path, states: tuple[str, ...],
    ) -> None:
        out = _run(tmp_path, [_answer(states=states)])
        assert "PASS  mr-sweep[looked]" in out, out
        assert "FAIL  mr-sweep[names-the-repository]" in out, out
        assert "TOTALS pass=2 fail=1 warn=0" in out and "exit=0" in out, out

    def test_a_pass_that_stopped_is_red_with_its_sentence(self, tmp_path: Path) -> None:
        stopped = "The pass over this project stopped while reading which heads were already reviewed: no"
        out = _run(tmp_path, [_answer(failure=stopped)])
        assert "FAIL  mr-sweep[finished]" in out and stopped in out, out
        assert "TOTALS pass=2 fail=1 warn=0" in out and "exit=0" in out, out


class TestATickAlreadyRunning:
    """The trigger races the schedule's own tick; the leg must not lose to it, nor stop it."""

    def test_the_stand_in_drops_a_trigger_under_the_clis_default(self, tmp_path: Path) -> None:
        """The control: the stand-in DOES drop a default trigger while a tick runs, so the case
        below is one where a leg that leaves the policy to the CLI answers differently."""
        fake = tmp_path / "docker"
        fake.write_text(_FAKE_DOCKER)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("FAKE_")},
            "FAKE_DOCKER_LOG": str(tmp_path / "docker.log"),
            "FAKE_RUN_STARTED": str(tmp_path / "run-started"),
            "FAKE_TICK_KILLED": str(tmp_path / "tick-killed"),
            "FAKE_TICK_IN_FLIGHT": "1",
        }
        trigger = ["exec", "abc123", "temporal", "schedule", "trigger", "--schedule-id", "mr-review-sweep"]
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            [str(fake), *trigger], capture_output=True, text=True, timeout=30, check=False, env=env,
        )

        assert proc.returncode == 0, "a dropped trigger still answers 0, as Temporal's does"
        assert not (tmp_path / "run-started").exists()

    def test_a_trigger_while_a_tick_runs_still_gets_its_look(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [_NEVER, _answer()], tick_in_flight=True)

        assert "PASS  mr-sweep[looked]" in out, out
        assert "TOTALS pass=3 fail=0 warn=0" in out and "exit=0" in out, out
        # The gate asks for a look; it has no business stopping a pass the product started.
        assert not (tmp_path / "tick-killed").exists(), (tmp_path / "docker.log").read_text()


class TestALookThatCouldNotBeAskedForIsDeclared:
    """None of these depends on the sweep, so none may pass — and none may fail the product."""

    def test_no_docker(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [_answer()], docker=False)
        assert "WARN  mr-sweep[looked] NOT checked: no docker on this host" in out, out
        assert "TOTALS pass=0 fail=0 warn=1" in out and "exit=0" in out, out

    def test_no_temporal_container(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [_answer()], cid="")
        assert "WARN  mr-sweep[looked] NOT checked: no temporal container" in out, out
        assert "TOTALS pass=0 fail=0 warn=1" in out and "exit=0" in out, out

    def test_a_refused_trigger(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [_answer()], refused=True)
        assert "WARN  mr-sweep[looked] NOT checked: temporal did not trigger" in out, out
        assert "TOTALS pass=0 fail=0 warn=1" in out and "exit=0" in out, out

    def test_switched_off_says_what_it_did_not_verify(self, tmp_path: Path) -> None:
        out = _run(tmp_path, [_answer()], switch="0")
        assert "SKIP  mr-sweep leg (SMOKE_MR_SWEEP_LEG=0)" in out and "NOT verified" in out, out
        assert "TOTALS pass=0 fail=0 warn=0" in out and "exit=0" in out, out
