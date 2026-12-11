"""A connection that died with its Postgres must be replaced, not served.

## What broke, measured

2026-09-09, `scripts/run-tests.sh e2e` on the local stand, two assertions red:

    a commit in the second repo opens from the timeline: expected 200, got 500
    the second repo commit's own file is in the diff: expected ['web/timeline.txt'], got []

The second is a consequence of the first. The first, to the millisecond:

    13:12:11.7019  task-workspace-service  asyncpg.exceptions._base.InterfaceError:
                                           connection is closed
    13:12:11.7027  api-gateway             GET /tasks/<id>/diff -> 500 (371.1ms)
    13:12:11.9642  api-gateway             GET /tasks/<id>/diff -> 200

The NEXT request succeeded. That is the whole signature: SQLAlchemy handed out a
pooled connection whose server had gone away, the query raised, and the pool then
discarded it — so exactly one request per stale connection is destroyed, and the
retry hides the cause from whoever looks afterwards.

Postgres restarts on every deploy of this stack: ADR-086's generation gate brings
`postgres-preflight` up by name and recreates the server. So each deploy owes each of
these four services one unexplained 500, on whichever route asks first.

## Why a shared helper rather than four keyword arguments

The four builders were byte-identical copies. This is the same shape the project
already settled for gRPC — `gRPC channels only via shared helpers` (ADR-022) — and for
the same stated reason: a transport concern must be changed in ONE place and reach
every caller. `pool_pre_ping` is the instance; the next one (a statement timeout, an
application_name, a pool recycle) must not need four edits and a memory.

## What this gate does NOT establish

That the ping works against a real Postgres. It asserts the pool is CONFIGURED to
pre-ping and that no production path skips the helper. The behaviour itself is
SQLAlchemy's, and re-testing a library against a live server is a different, slower
check — named here rather than implied.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import cast

from ai_council_shared.db import create_service_engine
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import QueuePool

REPO_ROOT = Path(__file__).resolve().parents[3]

#: Everything that is not a test. `scripts/` is in scope because the reader of "no
#: offenders" reads it as "nowhere", and two engines in `scripts/dev/pii_audit.py` sat
#: outside the first version of this list — found by a peer measuring the population
#: rather than reading the change. A dev script is low stakes and exactly the shape the
#: helper exists for: the next setting (`application_name`, which is what would make
#: that script distinguishable in `pg_stat_activity`) would not have reached it.
#:
#: `tests/` stays out for the same reason the gRPC gate exempts it: a test may build an
#: engine directly to isolate what it is testing.
SCANNED_ROOTS = ("services", "packages", "scripts")

#: The one module allowed to call SQLAlchemy's constructor. Everything else goes
#: through it, which is what makes "change the transport in one place" true rather
#: than aspirational.
HELPER = "packages/shared/src/ai_council_shared/db.py"

#: A value-position call, the shape that actually builds an engine. An import line or
#: a type annotation is not one, and flagging those would make the gate noisy enough
#: that somebody widens the exemption list instead of the rule.
FORBIDDEN = re.compile(r"(?:=|return)\s*create_async_engine\(")


def _sources() -> list[Path]:
    files: list[Path] = []
    for root in SCANNED_ROOTS:
        files.extend((REPO_ROOT / root).rglob("*.py"))
    return files


def _offenders() -> list[str]:
    allowed = (REPO_ROOT / HELPER).resolve()
    found: list[str] = []
    for path in _sources():
        if path.resolve() == allowed:
            continue
        if FORBIDDEN.search(path.read_text(encoding="utf-8")):
            found.append(str(path.relative_to(REPO_ROOT)))
    return sorted(found)


class TestTheHelperIsTheOnlyDoor:
    def test_the_sweep_can_see_a_call_at_all(self) -> None:
        """The anti-vacuum control, and it is not decoration.

        Every assertion below is "the sweep found nothing". A sweep that finds nothing
        because its regex, its roots or its file glob broke reports perfect health —
        so one call whose presence is known in advance has to be found: the helper's
        own, which is the single place the constructor may appear.
        """
        helper_text = (REPO_ROOT / HELPER).read_text(encoding="utf-8")
        assert FORBIDDEN.search(helper_text), (
            f"{HELPER} does not call create_async_engine in a shape this sweep can "
            "see — every 'no offenders' result below is then meaningless"
        )
        assert len(_sources()) > 500, (
            f"only {len(_sources())} python files under {SCANNED_ROOTS} — the sweep is "
            "looking at the wrong tree"
        )
        # Each root must actually contribute, or a root that silently resolved to
        # nothing would shrink the population without shrinking the claim.
        for root in SCANNED_ROOTS:
            assert list((REPO_ROOT / root).rglob("*.py")), f"{root}/ contributed nothing"

    def test_no_service_builds_its_own_engine(self) -> None:
        offenders = _offenders()
        assert not offenders, (
            "these build a SQLAlchemy engine without the shared helper, so a "
            "transport setting fixed once does not reach them — the defect this gate "
            f"exists for was `pool_pre_ping`, absent from all four: {offenders}"
        )


class TestTheHelperReplacesADeadConnection:
    def test_the_pool_pre_pings(self) -> None:
        """EXECUTED against the real SQLAlchemy, not asserted from the source text.

        `pool_pre_ping` defaults to False, and a helper that merely MENTIONS it — in a
        docstring, in a comment, in a keyword it forwards but never sets — reads
        identical to one that sets it. The engine's own pool is the only witness.
        """
        engine = create_service_engine("postgresql+asyncpg://u:p@h/db")
        bare = create_async_engine("postgresql+asyncpg://u:p@h/db")

        # Read out of the instance dict rather than as an attribute: the flag is
        # private, so pyright cannot see it on the declared `Pool` type, and a
        # `getattr` default would turn a RENAMED flag into a silent pass. `.get`
        # returning None fails, which is the direction a rename should fail in.
        assert vars(engine.pool).get("_pre_ping") is True, (
            "the pool does not pre-ping, so the first request after any Postgres "
            "restart is served a dead connection and answers 500 — or SQLAlchemy "
            f"renamed the flag: {sorted(vars(engine.pool))}"
        )
        # The control that makes the line above mean something: this is the key that
        # MOVES. Without it, a flag that were True on every engine ever built would
        # satisfy the assertion while the helper did nothing.
        assert vars(bare.pool).get("_pre_ping") is False, (
            "SQLAlchemy now pre-pings by default, so this helper's reason for "
            "existing has changed and the module docstring is stale"
        )

    def test_the_callers_pool_settings_still_reach_the_engine(self) -> None:
        """The control that keeps the helper from being a silent narrowing.

        Four services pass their own pool size, overflow and timeout. A helper that
        accepted them and dropped them would fix the ping and quietly reset every
        service's capacity to SQLAlchemy's defaults — a regression with no symptom
        until load.
        """
        engine = create_service_engine(
            "postgresql+asyncpg://u:p@h/db",
            pool_size=7,
            max_overflow=3,
            pool_timeout=11,
        )

        # `engine.pool` is declared as the base `Pool`, which has no `size()`. The
        # cast is narrowing rather than a claim: if the engine ever stops using a
        # QueuePool the call raises AttributeError here, loudly, instead of the test
        # quietly checking something else.
        assert cast("QueuePool", engine.pool).size() == 7
        assert vars(engine.pool).get("_max_overflow") == 3
        assert vars(engine.pool).get("_timeout") == 11
