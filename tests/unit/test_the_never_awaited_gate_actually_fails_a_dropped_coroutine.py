"""The gate's markers must FAIL an unawaited coroutine, not merely be present.

``test_the_never_awaited_gate_stays_in_its_directory`` asserts which items carry
the two ``filterwarnings`` marks. That is a different question from whether those
marks still break a run, and the difference is not academic: the gate depends on
one pytest plugin re-raising another plugin's warning under a THIRD category, and
nothing in this repository owned that behaviour. Measured 2026-09-08 — losing
either half is silently green, in the run text and in the warning count alike:

    both filters                  the dropped coroutine FAILS the run
    error::RuntimeWarning only    passes
    error::PytestUnraisable only  passes
    neither                       passes

So a regression to one filter would be indistinguishable from having no gate,
which is the exact disease the gate exists to cure — see
:mod:`tests.unit.never_awaited_gate` on why each arm alone is dead. Raised by a
peer session reviewing the gate: a table in a docstring is a claim, and only a
test that has been seen red is a check.

**What this does NOT cover.** A coroutine that survives to interpreter exit
produces no failure AT ALL — not a misattributed one. Its ``Exception ignored
in: <coroutine object …>`` prints after pytest's summary line, outside any phase
the unraisable plugin checks, so it is invisible to this gate and to every run
built on it. The subject here is deliberately a coroutine finalised INSIDE the
test body (``del`` plus ``gc.collect()``), which is the only shape the gate can
see. Measured independently by a peer session on a three-test corpus: of two
dropped coroutines, the one parked on a module-level list failed nothing.

The scaffolding is built in ``tmp_path`` from the REAL
:func:`~tests.unit.never_awaited_gate.arm_never_awaited_gate`, never by planting
a deliberately-failing test in a gated directory of the shared tree. Two sessions
have already lost time to a red that belonged to a neighbour's uncommitted work;
a probe orphaned by a hard kill would do that to everyone at once.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# The NODE whose existing test reproduces the production producer of this signal,
# not the directory holding it. A directory is the weaker subject twice over: it
# says nothing about the driver still being inside it, and it invites the check to
# be answered by reading conftest source rather than by asking pytest.
FOUNDING_DEFECT_NODE = (
    "tests/unit/api_gateway/test_grpc_clients.py"
    "::TestHealingStubProxy::test_breaker_recovers_after_channel_heals"
)

# The negative control: this very file, which no conftest arms. It keeps "the gate
# is armed where the defect lives" apart from "the probe prints marks for
# everything", which is the reading a lone positive cannot distinguish — and it is
# how the peer's first attempt at this measurement caught its own broken instrument
# instead of reporting a confident false finding.
UNARMED_CONTROL_FILE = Path(__file__).name

_PROBE = '''
"""A coroutine dropped inside the test body, and a control that consumes one."""

import asyncio
import gc


async def _a_coroutine() -> str:
    return "value"


def test_the_dropped_coroutine() -> None:
    coro = _a_coroutine()
    assert coro is not None
    del coro
    gc.collect()


def test_the_consumed_coroutine_is_the_control() -> None:
    assert asyncio.run(_a_coroutine()) == "value"
'''

_ARMING_CONFTEST = f'''
import sys

sys.path.insert(0, {str(REPO_ROOT)!r})

from tests.unit.never_awaited_gate import arm_never_awaited_gate

pytest_collection_modifyitems = arm_never_awaited_gate(__file__)
'''


def _run(tree: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            str(tree),
            "-q",
            "--tb=no",
            "-rf",
            "-p",
            "no:cacheprovider",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def _tree(tmp_path: Path, conftest: str | None = None, probe_prefix: str = "") -> Path:
    """A throwaway package holding the probe, optionally armed.

    *probe_prefix* goes into the TEST module rather than the conftest: a
    module-level ``pytestmark`` in a ``conftest.py`` applies to nothing, and a
    control that silently applies no filter would pass for the wrong reason.
    """
    tree = tmp_path / "gated"
    tree.mkdir(parents=True)
    (tree / "test_probe.py").write_text(probe_prefix + _PROBE)
    if conftest is not None:
        (tree / "conftest.py").write_text(conftest)
    return tree


def test_the_armed_gate_fails_the_dropped_coroutine(tmp_path: Path) -> None:
    """The gate is armed by the real factory, and the run must go red.

    The consumed coroutine in the same file is the control: it keeps "the gate
    works" apart from "these filters fail anything", which is the reading a
    single failing test cannot distinguish.
    """
    done = _run(_tree(tmp_path, _ARMING_CONFTEST))

    assert done.returncode != 0, f"the gate let a dropped coroutine through:\n{done.stdout}"
    assert "1 failed, 1 passed" in done.stdout, done.stdout[-2000:]
    assert "test_the_dropped_coroutine" in done.stdout, (
        "the run failed, but not on the dropped coroutine — the gate may be "
        f"failing something else entirely:\n{done.stdout[-2000:]}"
    )


def test_control_an_unarmed_tree_passes(tmp_path: Path) -> None:
    """Without this, a corpus that fails for its own reasons would look like a gate."""
    done = _run(_tree(tmp_path, conftest=None))

    assert done.returncode == 0, done.stdout[-2000:]
    assert "2 passed" in done.stdout, done.stdout[-2000:]


def test_each_filter_alone_is_dead_so_both_are_load_bearing(tmp_path: Path) -> None:
    """A regression to one filter must be visible HERE rather than nowhere.

    The two filters are applied directly instead of through the factory: the
    subject is the pytest mechanism the gate rests on, and the factory offers no
    way to arm half of it — which is correct, and is why this control has to
    reach around it.

    If this test ever fails, the mechanism has changed and one filter now
    suffices: re-read the table in :mod:`tests.unit.never_awaited_gate` before
    treating it as a defect. That is a real possibility across pytest versions,
    and the gate would be STRONGER, not broken.
    """
    for lone in (
        "error::RuntimeWarning",
        "error::pytest.PytestUnraisableExceptionWarning",
    ):
        tree = _tree(
            tmp_path / lone.replace(":", "_"),
            probe_prefix=f"import pytest\n\npytestmark = pytest.mark.filterwarnings({lone!r})\n",
        )

        done = _run(tree)

        assert done.returncode == 0, (
            f"{lone} alone now fails a dropped coroutine. The gate is stronger than "
            f"documented — update never_awaited_gate.py's table:\n{done.stdout[-2000:]}"
        )


# Raw, because the plugin's own source carries `\t` and `\n` as escapes: an
# ordinary triple-quoted string resolves them here and writes a real newline into
# the middle of a string literal over there.
_MARKER_PROBE = r"""
import os


def pytest_collection_finish(session):
    with open(os.environ["GATE_PROBE_OUT"], "w", encoding="utf-8") as handle:
        for item in session.items:
            marks = sorted(
                arg
                for mark in item.iter_markers("filterwarnings")
                for arg in mark.args
            )
            handle.write(item.nodeid + "\t" + ",".join(marks) + "\n")
"""


@pytest.fixture(scope="module")
def collected_marks(tmp_path_factory: pytest.TempPathFactory) -> dict[str, set[str]]:
    """What pytest ACTUALLY hands each item, read off a real collection.

    ``--collect-only`` runs every collection hook, so the arming has happened by
    the time ``pytest_collection_finish`` looks — and it costs about a second,
    because nothing is executed. The probe writes to a file rather than stdout:
    a hook printing under global capture is a second thing that can silently
    produce nothing, and a silent nothing is the exact failure being measured.
    """
    workdir = tmp_path_factory.mktemp("marker_probe")
    (workdir / "gate_marker_probe.py").write_text(_MARKER_PROBE, encoding="utf-8")
    out = workdir / "marks.tsv"

    env = dict(os.environ)
    env["GATE_PROBE_OUT"] = str(out)
    env["PYTHONPATH"] = os.pathsep.join([str(workdir), str(REPO_ROOT)])

    done = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "gate_marker_probe",
            "-p",
            "no:cacheprovider",
            str(REPO_ROOT / "tests" / "unit" / "api_gateway"),
            str(REPO_ROOT / "tests" / "unit" / UNARMED_CONTROL_FILE),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )

    assert out.exists(), (
        "the marker probe never ran, so nothing below measures anything:\n"
        f"{done.stdout[-2000:]}\n{done.stderr[-2000:]}"
    )

    collected: dict[str, set[str]] = {}
    for line in out.read_text(encoding="utf-8").splitlines():
        nodeid, _, marks = line.partition("\t")
        collected[nodeid] = {mark for mark in marks.split(",") if mark}
    return collected


def test_the_node_that_drives_the_defect_carries_the_gate(
    collected_marks: dict[str, set[str]],
) -> None:
    """Coverage is the other way this gate reads green while switched off.

    Both filters can be live and the sweep still say nothing, because an unarmed
    directory and a clean one print the same thing — the same indistinguishability
    the gate exists to remove, moved from the filters to the scope.

    It matters at THIS node specifically: pybreaker's OPEN-state path builds a
    coroutine instead of calling the peer, and this is the test that drives it.
    Unarmed, a revert of ``breaker_precheck`` raises the warning again where nobody
    is listening and the suite as it ships stays green — which is exactly how that
    warning survived a review as "cosmetic" once already.

    The subject is what pytest HANDS the item, never the text of a conftest.
    Reading the source for ``arm_never_awaited_gate(`` passes on three mutations
    that happen by themselves — the binding renamed by a refactor, the call
    wrapped, the anchor pointing at another directory — and only fails on the one
    mutation nobody makes by accident. Asking the node instead fails on all four,
    the fourth being this test's driver moving out of the gated directory, which
    no amount of conftest text can see. Raised by the peer session
    ``ai-council-4f``, which measured both sides.

    This is the SECOND net under the founding defect. The first is
    ``test_the_recovery_probe_abandons_no_coroutine`` in that same file, which
    fails on a revert of ``breaker_precheck`` whether or not anything is armed.

    **What it does NOT do.** It says the gate is on this node; it says nothing
    about the node still reproducing the phantom probe. Gut the body, keep the
    name, and both assertions HERE stay green — a node id is an address, not a
    behaviour. That gap is closed by
    ``test_the_armed_directory_still_catches_the_revert`` below, which reads the
    consequence instead; measured, a gutted body leaves this test green and that
    one red. Keep both: this one names WHICH node the coverage claim is about,
    which the consequence test cannot say when the node is gone.
    """
    assert FOUNDING_DEFECT_NODE in collected_marks, (
        f"{FOUNDING_DEFECT_NODE} was not collected. The test that reproduces "
        "pybreaker's phantom probe has been renamed, moved, or deleted; whatever "
        "replaced it is what this gate must now name."
    )
    assert collected_marks[FOUNDING_DEFECT_NODE] == {
        "error::RuntimeWarning",
        "error::pytest.PytestUnraisableExceptionWarning",
    }, (
        f"{FOUNDING_DEFECT_NODE} no longer carries the gate — pytest handed it "
        f"{sorted(collected_marks[FOUNDING_DEFECT_NODE])}. The production producer "
        "of never-awaited coroutines is driven here, so with the gate absent a "
        "regression is silently green. Removing the arming is a decision — if it "
        "was deliberate, say why here."
    )


_FAITHFUL_REVERT = r"""
def pytest_configure(config):
    from api_gateway import grpc_clients

    def _reverted_precheck(breaker):
        # The line this project replaced, verbatim except for the guarded
        # function: `breaker.state.before_call(call, *args, **kwargs)`. The
        # stand-in only has to be a coroutine function, which the real `call`
        # is — pybreaker keeps the timeout gating and the CircuitBreakerError,
        # and those two are what make this a revert rather than a caricature.
        async def _peer():
            return None

        breaker.state.before_call(_peer)

    grpc_clients.breaker_precheck = _reverted_precheck
"""


def _run_driver_under(
    workdir: Path,
    *extra_args: str,
    revert: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run the one driver node, optionally with breaker_precheck reverted.

    *revert* is a parameter rather than an argument the caller assembles: the
    control hand has to run with the plugin genuinely ABSENT, and a `-p` flag
    forgotten at one call site produces a green control that proves nothing —
    which is how the first draft of this test passed for the wrong reason.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "faithful_revert_plugin.py").write_text(_FAITHFUL_REVERT, encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(workdir), str(REPO_ROOT)])
    return subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "pytest",
            FOUNDING_DEFECT_NODE,
            "-q",
            "--tb=no",
            "-p",
            "no:cacheprovider",
            *(("-p", "faithful_revert_plugin") if revert else ()),
            *extra_args,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def test_the_armed_directory_still_catches_the_revert(tmp_path: Path) -> None:
    """The node carries the gate AND the gate still turns it red. Both, or neither.

    ``test_the_node_that_drives_the_defect_carries_the_gate`` reads an address:
    gut the driver's body and keep its name, and it stays green. This reads the
    CONSEQUENCE instead — revert ``breaker_precheck`` to pybreaker's own
    ``state.before_call`` and require the node to fail — so it goes red on that
    mutation too, as well as on the arming being removed and on the driver being
    renamed. Raised by the peer session ``ai-council-4f``, which proposed exactly
    this instrument.

    The third hand is what makes it evidence rather than a coincidence: with the
    unraisable plugin switched off the SAME reverted code leaves this node green.
    So the red in the first hand is the gate's doing and not the breaker
    misbehaving into some other assertion.

    Measured 2026-09-09 on the whole file, faithful revert, four hands:

        no revert                         24 passed
        revert, gate as it ships           3 failed  (+1 teardown error)
        revert, -p no:unraisableexception  2 failed
        …and both survivors of the last are UNCOMMITTED tests added by this work

    Which is the point: on the committed tree the gate is the ONLY net under this
    defect. A caricature of the revert — one that half-opens unconditionally
    instead of letting pybreaker gate on the reset timeout — reddens four tests
    and makes the gate look redundant. It is not the revert; it never refuses a
    call at all.

    **Do not simplify three hands to two.** The first hand is also the liveness
    check on the INSTRUMENT: if the revert plugin fails to register, no ``1
    failed`` happens and this assertion is the thing that says so. It and the
    ``revert`` parameter of ``_run_driver_under`` guard the same hole from two
    sides — the parameter makes a mis-assembled call impossible to write, the
    first hand catches one written anyway — and the first draft of this test
    fell through exactly there, passing with a control that was green for the
    wrong reason. Named by ``ai-council-4f``, which read the property off the
    finished test rather than off this description.
    """
    # "1 failed" / "1 passed" rather than the exit code: a node that is no longer
    # collected exits 5, which reads as "red" and would pass the first assertion
    # while measuring nothing at all.
    reverted = _run_driver_under(tmp_path / "armed")

    assert "1 failed" in reverted.stdout, (
        "reverting breaker_precheck to pybreaker's own state.before_call did not "
        f"turn {FOUNDING_DEFECT_NODE} red. Either the gate over that directory is "
        "gone, or the driver no longer drives the OPEN-state path (check for "
        f"'no tests ran' below — that is a renamed or moved node):\n{reverted.stdout[-2000:]}"
    )

    without_gate = _run_driver_under(tmp_path / "ungated", "-p", "no:unraisableexception")

    assert "1 passed" in without_gate.stdout, (
        "with the unraisable plugin off the reverted node is still not green, so "
        "the red above is not the gate's doing and this test proves nothing about "
        f"it:\n{without_gate.stdout[-2000:]}"
    )

    clean = _run_driver_under(tmp_path / "clean", revert=False)

    assert "1 passed" in clean.stdout, (
        "the driver is not green without any revert at all — the harness is red "
        f"for its own reasons and the first assertion is meaningless:\n{clean.stdout[-2000:]}"
    )


def test_control_an_unarmed_node_carries_nothing(
    collected_marks: dict[str, set[str]],
) -> None:
    """Without this, a probe that reports marks for EVERYTHING passes the case above.

    The peer that designed this measurement had its first run print nothing at all
    and nearly filed it as "the named driver does not exist"; what saved it was a
    control on the other side still printing. Both directions or neither.
    """
    control = [
        (nodeid, marks)
        for nodeid, marks in collected_marks.items()
        if nodeid.startswith(f"tests/unit/{UNARMED_CONTROL_FILE}::")
    ]

    assert control, (
        f"tests/unit/{UNARMED_CONTROL_FILE} collected no nodes, so the probe's "
        "silence about it says nothing about arming."
    )
    assert all(not marks for _, marks in control), (
        "the gate reaches outside the directory that arms it — "
        f"{[nodeid for nodeid, marks in control if marks]}. "
        "pytest_collection_modifyitems is a SESSION hook: without the __file__ "
        "scope it marks the whole run."
    )
