"""Turns "a coroutine was never awaited" into a failure for one directory.

**What it does NOT do**, in two degrees, and the second is worse than the first.

Attribution follows where the coroutine DIES, not where it was made: one dropped
inside a test fails that test, but one held by a fixture until teardown, or parked
on a mock's ``return_value`` cache, dies later, and the unraisable plugin checks at
the end of each phase — so the failure lands on whichever test was running then.
Sound as a build-breaker, unreliable as a finger pointer, and worth knowing because
a red in the wrong file is exactly how a gate gets switched off by the next person.

And a coroutine that survives to INTERPRETER EXIT is not misattributed — it is not
reported at all. Its ``Exception ignored in: <coroutine object …>`` prints after
pytest's summary line, outside every phase the plugin checks, so nothing counts it.
Measured by a peer session on a three-test corpus: of two dropped coroutines, the
one parked on a module-level list failed nothing in any of the four filter arms.
So "this directory has no abandoned coroutines" is only ever a claim about those
finalised WITHIN a test — which is the bound every sweep built on this gate
inherits, including the four-directory run recorded below. It also says nothing about a road that never
creates the coroutine at all; that half is the refusal in
:mod:`tests.unit.gateway_double`.

## Why BOTH filters, when either looks sufficient

Measured 2026-09-08 on this venv's pytest, on a real unawaited coroutine, with a
properly-awaited control:

    error::RuntimeWarning                            2 passed, exit 0   gate dead
    error::pytest.PytestUnraisableExceptionWarning   2 passed, exit 0   gate dead
    both together                                    1 FAILED, exit 1   works
    both, on a file that awaits properly             2 passed, exit 0   no false red

The warning is emitted from the coroutine's ``__del__``, where an exception cannot
propagate. So ``error::RuntimeWarning`` alone turns it into an *unraisable*, which
pytest's plugin re-reports under a DIFFERENT category the filter does not match;
and ``error::PytestUnraisableExceptionWarning`` alone never gets an unraisable to
report, because nothing made the ``RuntimeWarning`` an error in the first place.
The first manufactures it, the second fails on it. Found by `ai-council-4f`,
reproduced here before it was adopted.

## The two dead arms are not equally dead, and only one is invisible

Both let the build pass, so the table above collapses them — but they leave
different evidence, which decides whether anyone would ever notice. Measured the
same day on six tests each dropping one coroutine at the same source line,
comparing the whole run text with addresses and timings normalised:

    no gate                       6 passed, 6 warnings
    PytestUnraisable-only         6 passed, 6 warnings   output BYTE-IDENTICAL to no gate
    RuntimeWarning-only           6 passed, 6 warnings   output differs by 43 lines
    both                          6 FAILED

``error::RuntimeWarning`` alone still changes what is printed: each warning is
re-categorised and arrives with a traceback naming the coroutine object, instead of
one line attributed to the test's own source line. Dead, but loud enough to be
followed. ``error::PytestUnraisableExceptionWarning`` alone produces a run nothing
can tell apart from having no gate at all.

Note what the counts do NOT do here: all three non-failing arms report **6
warnings**. A warning count is subject-dependent and is not the discriminator —
`ai-council-4f` measured 27 against 18 on the real directories, which is a fact
about that subject rather than about the filters. The text difference is the
structural one.

Armed by a two-line ``conftest.py`` calling :func:`arm_never_awaited_gate`, rather
than by a ``pytestmark`` in each file, so a test module added to that directory
later inherits the gate without anyone remembering it exists.

## Why the arming takes an anchor instead of being a bare hook

``pytest_collection_modifyitems`` is a SESSION hook. A conftest that exports one
is not handed its own directory's items — it is handed every item collected in the
run, wherever it came from. So the first cut of this gate, a bare hook re-exported
by two conftests, armed the ENTIRE suite: the whole-unit run of 2026-09-08 failed
one test in ``api_gateway`` and one in ``test_orchestrator`` on unraisables
belonging to neither directory. Measured with a control, since "no marks" and "the
hook never ran" look identical::

    pytest <probe>                          MARKS=[]
    pytest tests/unit/test_mcp <probe>      MARKS=['filterwarnings', 'filterwarnings']

That is this module's own stated failure mode — a red in a file nobody can act on
— arriving through the ARMING rather than through the attribution. Passing
``__file__`` gives the hook the one thing the hook signature does not carry: which
directory asked for it. Found and fixed by the peer session
``knowledge-context-optimization``, whose control ran the probe alone
(``MARKS=[]``) against the same probe collected beside ``tests/unit/test_mcp``
(``MARKS=['filterwarnings','filterwarnings']``); verified here in both directions
before it was relied on. Pinned by
``tests/unit/test_the_never_awaited_gate_stays_in_its_directory.py``, which runs
the real conftest in a subprocess and carries a probe inside the gated directory
as its positive control.

## The sweep that says nothing is hidden, and how it was made discriminating

Two arms over ``test_mcp_server``, ``test_mcp``, ``test_shared`` and
``test_hooks``, with a PLANTED unawaited coroutine in each of the four — because
an instrument that is switched OFF and one that finds nothing print the same
green, and the first cut of this measurement could not tell them apart:

                             planted probe:  test_mcp_server  test_mcp  test_shared  test_hooks
    A  gate scoped, as ships                       RED          RED        green        green
       2 failed, 4889 passed, 11 skipped, 3 xfailed
    B  both filters forced on EVERYTHING            RED          RED        RED          RED
       4 failed, 4887 passed, 11 skipped, 3 xfailed

Cell B/test_shared is the one that makes arm B evidence: forcing the filters over
the whole run really does fail a dropped coroutine outside the gate, so arm B was
an instrument that was ON. The passing counts then settle the rest by arithmetic —
4889 in A is 4887 plus the two ungated probes, 4887 in B is the original
population exactly — which leaves the probes as the only difference between the
arms.

That table supports TWO claims, not one, and reading them as one is how coverage
gets overstated. For ``test_mcp_server`` and ``test_mcp`` it says: nothing is
abandoned there, and an instrument stands behind that permanently. For
``test_shared`` and ``test_hooks`` it says only: nothing was abandoned there at
the moment of this run, measured by arm B, whose forced filters are NOT what
ships — those two directories carry no gate, so tomorrow's dropped coroutine in
them raises nothing. Both claims live WITHIN the bound stated at the top of this
docstring.

Two mechanisms were ruled out by reading rather than by running, and are recorded
so the next reader need not re-check them: pytest-xdist is not installed, so there
are no workers for the argument to fail to reach; and at the time of this sweep
``pyproject.toml`` declared no ``filterwarnings`` key at all. It has carried one
since 2026-09-21 (ADR-122) — three categories a test earns only by being written
wrong — and none of them is ``RuntimeWarning`` or
``PytestUnraisableExceptionWarning``. Nor could an ini line out-vote this gate if it
named them: pytest applies the ini filters first, ``-W`` after them and the marks
last, and the last filter applied wins.

## Coverage is the second way this reads green while switched off

The filters can both be live and the sweep still say nothing, because an UNARMED
directory and a clean one print the same thing — the same indistinguishability
this gate exists to remove, moved from the filters to the scope. Arm A above
states it plainly: ``test_shared`` and ``test_hooks`` are green WITH a planted
coroutine in them.

Found by the peer session ``ai-council-4f``, and it was pointing at a real hole:
the gate was armed in two directories that merely must not regress, and absent
from the one where the production producer is already driven —
``test_grpc_clients.py::test_breaker_recovers_after_channel_heals`` in
``tests/unit/api_gateway``, where pybreaker's OPEN state answers a coroutine
function by BUILDING a coroutine rather than calling the peer. Unarmed, a revert
of ``breaker_precheck`` would raise that warning again into a directory nobody
was listening to, and the COMMITTED suite would stay green — which is how the
same warning survived a code review labelled "cosmetic" once already
(``knowledge/note/code-review-adr-032-…``, item 3).

``tests/unit/api_gateway`` now arms the gate. Measured before arming, 2026-09-09:
clean under both filters forced, 1664 passed; and again by ``ai-council-4f``
AFTER arming, as it ships, 1664 passed. One number from both sides — the arming
refuses a regression and costs nothing today.

**How much work the arming actually does**, measured the same day by reverting
``breaker_precheck`` to the line it replaced — ``breaker.state.before_call(call,
*args, **kwargs)`` — with only the guarded function stood in for:

    no revert                            24 passed
    revert, gate as it ships              3 failed  (+1 teardown error)
    revert, ``-p no:unraisableexception``  2 failed

and both survivors of the third hand are tests added by the change that fixed
this. So on the COMMITTED tree the gate is the only net under this defect, which
is what justifies arming a directory for it. On the WORKING tree those two are
present, so stripping the arming there reddens two — that is not this paragraph
going stale, it is the other tree.

That number is easy to get wrong in the reassuring direction. A caricature of the
revert — one that calls ``breaker.half_open()`` unconditionally instead of letting
pybreaker gate on the reset timeout — reddens FOUR tests with the gate switched
off, and makes the arming look redundant. It is not the revert: it never refuses a
call at all, so it breaks assertions about refusal that the real defect leaves
alone. The discriminator is the driver itself, which fails under the real revert
only while the gate is live.

That the gate STAYS on that node is itself a test —
``test_the_node_that_drives_the_defect_carries_the_gate`` — and what it asks is
worth stating, because the first version of it asked the wrong thing. It read the
conftest SOURCE for ``arm_never_awaited_gate(``, which is text, not behaviour.
Text goes red only on the mutation nobody makes by accident (deleting the
conftest) and stays green on three that happen by themselves: the binding renamed
by a refactor, the call wrapped, the anchor pointing at another directory —
``arm_never_awaited_gate(str(somewhere_else))`` matches the same substring while
covering the wrong tree. It could not see a fourth at all: the driver moving out
of the gated directory, which no conftest text mentions.

So the test asks PYTEST instead — ``--collect-only`` under a plugin reading
``item.iter_markers("filterwarnings")`` off the real node, with an unarmed file
in the same run as the negative control. One assertion, four mutations, about a
second. Both halves seen red here: the binding renamed (``pytest handed it []``)
and the driver renamed (``was not collected``). Designed and measured on both
sides by ``ai-council-4f``, whose own first run of it printed nothing and would
have been filed as a confident false finding had the control not still been
printing — which is the whole argument for keeping the control.

This is the SECOND net under the founding defect, and the weaker one. The first
is ``test_the_recovery_probe_abandons_no_coroutine``, in that same file, which
catches the warning in its own body and so goes red on a revert of
``breaker_precheck`` whether or not anything is armed. It was seen red on a
mutation reproducing pybreaker exactly — ``half_open()`` then ``breaker.call``
on a coroutine function, object built and dropped: ``GHOSTS=1``.

## The gate's own liveness is a test, not this table

Losing either filter is silently green — in the run text and in the warning count
alike — so a regression to one filter would be indistinguishable from having no
gate, which is precisely the disease this module exists to cure. Raised by
``ai-council-4f``; pinned by
``tests/unit/test_the_never_awaited_gate_actually_fails_a_dropped_coroutine.py``,
which builds a throwaway tree from :func:`arm_never_awaited_gate` itself and
asserts the run goes RED. Seen red on two mutations: dropping the
``PytestUnraisable`` filter (``2 passed, 1 warning``), and consuming the probe's
coroutine so the subject is gone.

That test deliberately does NOT plant a failing probe in a gated directory of the
shared tree. Several sessions work in this checkout at once, and an orphaned
always-failing test would break every one of their runs — a cost already paid
twice here in the other direction, where a red belonged to a neighbour's
uncommitted work and was read as one's own.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

_NEVER_AWAITED = (
    pytest.mark.filterwarnings("error::RuntimeWarning"),
    pytest.mark.filterwarnings("error::pytest.PytestUnraisableExceptionWarning"),
)


def arm_never_awaited_gate(anchor: str) -> Callable[[list[pytest.Item]], None]:
    """Build the collection hook a conftest at *anchor* should export.

    *anchor* is the arming conftest's ``__file__``; its directory, and everything
    under it, is what the gate covers. Items from anywhere else in the session are
    left alone.
    """
    root = Path(anchor).resolve().parent

    def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
        for item in items:
            if not item.path.resolve().is_relative_to(root):
                continue
            for mark in _NEVER_AWAITED:
                item.add_marker(mark)

    return pytest_collection_modifyitems
