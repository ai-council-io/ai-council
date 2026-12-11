"""Smoke leg 16s must go red on each of the four defects it exists for.

Production, 2026-09-11 → 2026-09-14, one VM: the orphan-stand sweep asked Council about
``<uuid>.claude`` — a task's private agent HOME (ADR-084) read as a stand whose id is
``<uuid>.claude``, because three listings in ``dispatcher.py`` each cut the ``task-`` prefix
themselves. state-service refused the malformed UUID 2344 times, the agent-gateway handler
raised 586 times, and since an unanswered question reclaims nothing BY DESIGN, **no orphan
stand was reclaimed and no finished task's container stack was stopped for three days.**

The leg lives inside the smoke's workspace section, where a REAL agent, a REAL
ControlChannel and a REAL state-service answer it. That is where it belongs and it is not
where a mutation can be made cheaply: the offline fixture in
``test_the_smoke_fails_when_the_product_is_broken.py`` is a stub HTTP API with
``SMOKE_WORKSPACE_LEG=0``, so the leg never runs there at all. So the leg is driven here the
way ``test_commit_timeline_leg_reads_a_real_handler.py`` drives its own: a real bash
``source``, the real function, and only the TRANSPORT replaced.

## What is real here, and what stands in

* **The DISK half is the product.** The leg runs ``council_agent.work_dir_layout.tasks_on_disk``
  — the production listing — over a real directory holding a stand, its home and a
  suffixed non-id.
* **The WIRE half runs the real handler.** The responder below executes
  ``agent_gateway.handlers.filter_live_tasks.make_filter_live_tasks_handler`` and maps its
  outcome the way ``agent_rpc_hub`` (``str(exc)``) and the agent's ``AgentRpcDispatcher``
  (``AgentRpcError(response.error)``) do. A fixture that answered from this file's own idea
  of a refusal would assert on the author's belief, and the author's belief is the thing
  that was wrong.
* **state-service stands in, and its refusal carries NO message.** That is deliberate: a
  fake whose own error text names the id would satisfy ``sweep[malformed-named]`` with the
  handler's fix removed — measured, and it is how the first version of the handler's unit
  test passed against the broken handler. With an empty message, only the handler can
  supply the id.

## The mutations, each run below, each asserted to redden exactly one marker

    sweep[home-not-a-stand]   task_id_of cuts the prefix and validates nothing (production)
    sweep[live-answered]      Council omits a task that exists
    sweep[dead-omitted]       Council vouches for an id naming no task
    sweep[malformed-named]    the handler re-raises state-service's error unwrapped (pre-fix)

Each test asserts BOTH that its marker fails AND that its three neighbours pass: red from an
adjacent guard reads identically to red from the one under test.

The listing mutation is armed through ``sitecustomize`` in the leg's own subprocess rather
than by editing ``work_dir_layout.py``: several sessions share this checkout, and a test that
rewrites a production file mid-run breaks whoever is reading it.
"""
from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "stand-sweep-leg.sh"

#: The live task the stand belongs to. Short rather than a UUID on purpose: the id whitelist
#: is `[A-Za-z0-9_-]+`, so `t1` is valid and `t1.claude` is not — which is the whole
#: distinction the wire half turns on.
_LIVE = "t1"

#: Runs the REAL agent-gateway handler against a scripted state-service, and answers the
#: leg's file trigger the way the hub + the agent's dispatcher would.
_RESPONDER = r'''
import asyncio, json, os, sys, time
from pathlib import Path

from ai_council_proto.ai_council.agent.v1 import FilterLiveTasksRequest
from ai_council_proto.ai_council.state.v1 import GetTaskRequest, GetTaskResponse, Task
from grpclib import GRPCError
from grpclib import Status as GRPCStatus

from agent_gateway.handlers.filter_live_tasks import make_filter_live_tasks_handler
from council_agent.task_id_validation import validate_task_id

LIVE = sys.argv[1]
ASK_DIR = Path(sys.argv[2])


class _State:
    """state-service as this sweep actually meets it.

    A well-formed id naming no task answers NOT_FOUND — that is the ANSWER, and the handler
    reads it as "dead". A MALFORMED id never reaches a row: Postgres refuses the uuid cast and
    grpclib flattens the DataError into UNKNOWN. The message is EMPTY here on purpose; see the
    module docstring.
    """

    async def get_task(self, request: GetTaskRequest, /) -> GetTaskResponse:
        task_id = request.task_id
        if task_id == LIVE:
            return GetTaskResponse(task=Task(id=task_id, status="working"))
        if validate_task_id(task_id) is None:
            raise GRPCError(GRPCStatus.NOT_FOUND, f"Task not found: {task_id}")
        raise GRPCError(GRPCStatus.UNKNOWN, "")


_handle = make_filter_live_tasks_handler(state_client=_State())


async def _answer(asked):
    try:
        response = await _handle(FilterLiveTasksRequest(task_ids=asked), "vm-fixture")
    except GRPCError as exc:
        if os.environ.get("MUTATE_REFUSAL_UNNAMED") == "1":
            # The PRE-FIX handler: propagate state-service's own error untouched. The id then
            # lives only in state-service's log, which is exactly what made three days of
            # production failures unreadable.
            if isinstance(exc.__cause__, GRPCError):
                exc = exc.__cause__
        # `agent_rpc_hub` pushes `str(exc)`; the agent's dispatcher raises
        # `AgentRpcError(response.error)`; `fake_agent` writes `<type>: <exc>`.
        return {"error": f"AgentRpcError: {exc!s}"}
    live = list(response.live_task_ids)
    if os.environ.get("MUTATE_LIVE_OMITTED") == "1":
        live = [task_id for task_id in live if task_id != LIVE]
    if os.environ.get("MUTATE_DEAD_VOUCHED") == "1":
        live = list(asked)
    return {"live": live, "finished": list(response.finished_task_ids)}


async def main():
    trigger = ASK_DIR / ".ask-live"
    result = ASK_DIR / ".ask-live.result"
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if not trigger.exists():
            await asyncio.sleep(0.1)
            continue
        asked = [line.strip() for line in trigger.read_text().splitlines() if line.strip()]
        trigger.unlink(missing_ok=True)
        result.write_text(json.dumps(await _answer(asked)))


asyncio.run(main())
'''

#: Armed in the LEG's listing subprocess, not on disk. Reproduces the production listing:
#: `name.removeprefix("task-")` with nothing checking that what is left is an id.
_SITECUSTOMIZE = '''
import os

if os.environ.get("MUTATE_TASK_ID_OF") == "1":
    import council_agent.work_dir_layout as layout

    def _prefix_cut(name):
        if not name.startswith(layout.STAND_PREFIX):
            return None
        return name[len(layout.STAND_PREFIX):]

    layout.task_id_of = _prefix_cut
'''

_MARKERS = (
    "sweep[home-not-a-stand]",
    "sweep[live-answered]",
    "sweep[dead-omitted]",
    "sweep[malformed-named]",
)


def _run(tmp_path: Path, **mutations: bool) -> str:
    """Source the real leg over a real stand; return everything it printed."""
    stands = tmp_path / "stands"
    (stands / f"task-{_LIVE}").mkdir(parents=True)
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(_SITECUSTOMIZE)
    responder = tmp_path / "responder.py"
    responder.write_text(_RESPONDER)
    noise = tmp_path / "responder.log"

    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        PASS=0; FAIL=0; ERRORS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN: $*"; }}
        export SMOKE_SWEEP_BUDGET=90
        ( uv run python {responder} {_LIVE} {stands} ) >>{noise} 2>&1 &
        responder=$!
        trap 'kill $responder 2>/dev/null || true' EXIT
        source {LEG}
        stand_sweep_leg {stands} {_LIVE} || true
        echo "TOTALS pass=$PASS fail=$FAIL"
    """))

    existing = os.environ.get("PYTHONPATH")
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(site), *([existing] if existing else [])]),
        "MUTATE_TASK_ID_OF": "1" if mutations.get("listing") else "0",
        "MUTATE_LIVE_OMITTED": "1" if mutations.get("live_omitted") else "0",
        "MUTATE_DEAD_VOUCHED": "1" if mutations.get("dead_vouched") else "0",
        "MUTATE_REFUSAL_UNNAMED": "1" if mutations.get("refusal_unnamed") else "0",
    }
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
        timeout=600, check=False, env=env,
    )
    # The responder's own output is folded in: when it dies, the reason belongs in the
    # failure the reader sees, not in a file nobody opens.
    died = noise.read_text() if noise.exists() else ""
    return proc.stdout + proc.stderr + (f"\n--- responder ---\n{died}" if died else "")


def _assert_only(out: str, red: str) -> None:
    """`red` is the LINE the leg prints on failure — "FAIL  <family>[<case>]".

    Spelled out at each call site rather than composed from a marker name, because
    `test_every_smoke_marker_has_a_mutation_that_reddens_it` derives its coverage set from
    that literal: a mutation whose expected failure is assembled at runtime is a mutation
    the gate cannot attribute to any marker, and the marker then reads as unproven.
    """
    assert red in out, out
    reddened = red.split("FAIL", 1)[1].strip()
    assert reddened in _MARKERS, f"{reddened!r} is not one of the leg's markers"
    for marker in _MARKERS:
        if marker == reddened:
            continue
        assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"
    assert "TOTALS pass=3 fail=1" in out, out


class TestTheLegPassesOnAHealthyProduct:
    def test_every_marker_passes_and_the_leg_returns_zero(self, tmp_path: Path) -> None:
        """The anti-vacuum control: red below means nothing unless green is reachable."""
        out = _run(tmp_path)

        assert "TOTALS pass=4 fail=0" in out, out
        for marker in _MARKERS:
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"


class TestEachDefectReddensExactlyItsOwnMarker:
    def test_a_task_home_read_as_a_stand(self, tmp_path: Path) -> None:
        """THE production defect. `task-<id>.claude` becomes a task called `<id>.claude`."""
        out = _run(tmp_path, listing=True)

        _assert_only(out, "FAIL  sweep[home-not-a-stand]")
        # The reported value is in the failure, so a reader learns WHAT the listing said
        # rather than only that it disagreed.
        assert f"{_LIVE}.claude" in out, out

    def test_council_omitting_a_live_task(self, tmp_path: Path) -> None:
        """An omission is an instruction to delete, so this is the dangerous direction."""
        out = _run(tmp_path, live_omitted=True)

        _assert_only(out, "FAIL  sweep[live-answered]")

    def test_council_vouching_for_a_task_that_does_not_exist(self, tmp_path: Path) -> None:
        """The other direction: nothing is ever reclaimed and stands accumulate."""
        out = _run(tmp_path, dead_vouched=True)

        _assert_only(out, "FAIL  sweep[dead-omitted]")

    def test_a_refusal_that_names_no_id(self, tmp_path: Path) -> None:
        """The pre-fix handler: 586 failures over three days, and no log said which id."""
        out = _run(tmp_path, refusal_unnamed=True)

        _assert_only(out, "FAIL  sweep[malformed-named]")
