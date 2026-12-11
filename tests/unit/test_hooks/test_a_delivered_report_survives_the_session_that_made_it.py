"""A render report outlives the conversation that produced it, or the loss bucket lies.

`render-outbox/` holds reports whose TEXT the reader already received — the delivery
hook (`council-hooks deliver-to-agent`) promotes `render-parked/` into it at the moment
the text goes into the prompt. The only reason such a report is still on disk is that the
Stop hook's POST has not succeeded yet: the render-report sender deletes each file only
once its POST succeeded.

The purge of a session's state (`council-hooks/src/purge.rs`, run by `council-hooks
cleanup-dedup`) removes the whole session directory on SessionEnd — and again, for any
directory untouched for two hours, on its stale sweep. Removing the outbox with it
destroys reports about deliveries that DID happen.

## Why that is worse than losing a telemetry row

The four render tiers are the client's account of what it did with a push. A report
that never reaches the server can never raise any of them, so its delivery stays among the
deliveries counted and never reported, forever — the residual the panel reads as "the
client was asked and said nothing". A delivery that demonstrably happened is filed as evidence
that one did not. Measured on this installation 2026-09-09: one live session held 28
such reports, the oldest 9h49m old
(`knowledge/note/0db283c07b70474b89d14fb90a8cf100`).

## Why rescuing is correct rather than merely kind

The report is TRUE independently of its session. It carries `delivery_id`, which
`rollup.fold_day` deduplicates on, and `occurred_at_ms` stamped at RENDER time — so
a report sent hours later by a different session folds into the day it belongs to
and is counted exactly once. Nothing about its correctness depends on the
conversation still existing.

The `per-session-hook-state-must-be-keyed-by-session-id` convention is not violated
by moving it out: that rule governs state answering "has this CONVERSATION seen X?".
A render report answers "what did a client do with this delivery" — a fact about a
delivery, which its rule 3 puts in the shared class explicitly.
"""

from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest

from tests import council_hooks_program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.render_sender import run_sender, sink_url
from tests.waiting import file_text, wait_for_value_blocking


def _purge(root: Path, session_id: str) -> subprocess.CompletedProcess[str]:
    """Drive the REAL purge, with the state root redirected away from live sessions.

    Redirected rather than mocked: the sweep deletes any directory older than two
    hours, so a test run against the real root would destroy the state of whatever
    sessions happen to be idle on the machine.
    """
    return council_hooks_program.purge(
        {"PATH": "/usr/bin:/bin", **hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(root)}, session_id)


def _report(outbox: Path, name: str, delivery_id: str) -> Path:
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"{name}.json"
    path.write_text(json.dumps({"delivery_id": delivery_id, "kinds": "knowledge"}))
    return path


def _rescued_bodies(root: Path) -> list[dict[str, str]]:
    rescued = root / "orphaned-render-outbox"
    if not rescued.is_dir():
        return []
    return [json.loads(p.read_text()) for p in sorted(rescued.glob("*.json"))]


class TestSessionEndDoesNotDestroyADeliveredReport:
    def test_an_unsent_report_survives_the_purge_of_its_session(
        self, tmp_path: Path,
    ) -> None:
        root = tmp_path / "state"
        session = str(uuid.uuid4())
        _report(root / session / "render-outbox", "context-abc", "d-1")

        result = _purge(root, session)

        assert result.returncode == 0, result.stderr
        assert not (root / session).exists(), "the session's own state still goes"
        assert [b["delivery_id"] for b in _rescued_bodies(root)] == ["d-1"], (
            "the report describes a delivery that HAPPENED; destroying it files "
            "that delivery under 'nobody reported', which is the opposite claim"
        )

    def test_a_report_still_being_sent_survives_the_purge_of_its_session(
        self, tmp_path: Path,
    ) -> None:
        """The sender claims the outbox by renaming it to `render-sending-*` and posts from there.

        `claude -p` runs SessionEnd right after Stop — measured 2026-11-23, 260 ms after the sender
        started — so the purge meets a batch still being sent. Rescuing only `render-outbox` deleted
        the batch with the session: a report the POST had not carried yet was gone, and the
        delivery it describes filed under "nobody reported".
        """
        root = tmp_path / "state"
        session = str(uuid.uuid4())
        _report(root / session / "render-sending-4242-1795000000", "context-inflight", "d-inflight")

        result = _purge(root, session)

        assert result.returncode == 0, result.stderr
        assert not (root / session).exists(), "the session's own state still goes"
        assert [b["delivery_id"] for b in _rescued_bodies(root)] == ["d-inflight"], (
            "a report the sender had claimed and not yet sent was destroyed with its session"
        )

    def test_a_parked_report_is_not_rescued(self, tmp_path: Path) -> None:
        """The discriminating control, and it must not be dropped.

        A parked report's delivery never drained — the text sat in
        `pending-delivery/` and no reader ever saw it. Rescuing it would post a
        render that did not happen, which is the same defect with the sign flipped
        and harder to notice, because it inflates the tiers rather than the residual.
        """
        root = tmp_path / "state"
        session = str(uuid.uuid4())
        _report(root / session / "render-parked", "context-xyz", "d-parked")

        _purge(root, session)

        assert _rescued_bodies(root) == [], (
            "a parked report is a render nobody received; sending it would claim "
            "a delivery that did not occur"
        )

    def test_the_two_hour_sweep_rescues_too(self, tmp_path: Path) -> None:
        """The second destroying path, and the one nobody would think to check.

        SessionEnd is not the only `rm -rf`: a directory untouched for two hours is
        swept whoever calls the helper. An abandoned session is exactly the one whose
        Stop hook never ran, so its outbox is the fullest.
        """
        root = tmp_path / "state"
        stale = str(uuid.uuid4())
        outbox = root / stale / "render-outbox"
        _report(outbox, "context-old", "d-stale")
        old = 1_600_000_000  # far past the two-hour horizon
        for path in (outbox, root / stale):
            os.utime(path, (old, old))

        _purge(root, str(uuid.uuid4()))  # a DIFFERENT session ends

        assert not (root / stale).exists(), "the stale sweep still collects"
        assert [b["delivery_id"] for b in _rescued_bodies(root)] == ["d-stale"]

    def test_two_sessions_reports_do_not_collide(self, tmp_path: Path) -> None:
        """Report names are `context-<key>.json` and repeat across sessions.

        Without a per-session prefix the second rescue silently overwrites the first,
        and the loss is invisible: one file where two deliveries were.
        """
        root = tmp_path / "state"
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        _report(root / first / "render-outbox", "context-same", "d-first")
        _report(root / second / "render-outbox", "context-same", "d-second")

        _purge(root, first)
        _purge(root, second)

        assert sorted(b["delivery_id"] for b in _rescued_bodies(root)) == [
            "d-first",
            "d-second",
        ]


@pytest.mark.parametrize("missing", ["render-outbox", ""])
def test_a_session_with_nothing_to_rescue_still_purges(
    tmp_path: Path, missing: str,
) -> None:
    """The common case must stay free of cost and free of surprises."""
    root = tmp_path / "state"
    session = str(uuid.uuid4())
    (root / session / missing).mkdir(parents=True, exist_ok=True)

    result = _purge(root, session)

    assert result.returncode == 0, result.stderr
    assert not (root / session).exists()
    assert _rescued_bodies(root) == []


# ---------------------------------------------------------------------------
# Rescued, and then actually sent — the second half, without which the first
# only moves the loss one hop along
# ---------------------------------------------------------------------------

def _sender_env(root: Path, sink: Path) -> dict[str, str]:
    """A stand-in Council that records every body, on an isolated state root."""
    env = dict(os.environ)
    env["AI_COUNCIL_STATE_ROOT"] = str(root)
    env["AI_COUNCIL_TOKEN"] = "t"
    env["AI_COUNCIL_URL"] = sink_url(sink)
    env["AI_COUNCIL_HOOK_LOG_FILE"] = str(root.parent / "sender-hooks.log")
    return env


def _run_sender(session_id: str, env: dict[str, str]) -> None:
    run_sender(session_id, env)


def test_a_rescued_report_is_picked_up_by_the_next_session(tmp_path: Path) -> None:
    """Rescuing without draining is the same loss with an extra hop.

    The report survives its own session's SessionEnd; nothing else in the system will
    ever look at it unless a later Stop hook does. So the sender takes the orphaned
    outbox as its own — one sender, one path, no second mechanism to keep in step.
    """
    root = tmp_path / "state"
    sink = tmp_path / "wire.log"
    dead, alive = str(uuid.uuid4()), str(uuid.uuid4())

    _report(root / dead / "render-outbox", "context-abc", "d-rescued")
    _purge(root, dead)
    assert [b["delivery_id"] for b in _rescued_bodies(root)] == ["d-rescued"]

    (root / alive).mkdir(parents=True, exist_ok=True)
    _run_sender(alive, _sender_env(root, sink))

    wait_for_value_blocking(
        lambda: file_text(sink), lambda sent: "d-rescued" in sent,
        "the rescued report to reach the wire — a rescued report nobody sends is the delivery "
        "still filed as unreported, the defect this fix exists to remove, one hop further along",
    )
    assert _rescued_bodies(root) == [], "a sent report is not left to be sent again"


def test_a_rescue_that_cannot_happen_blocks_the_delete(tmp_path: Path) -> None:
    """The failure direction, stated in the helper and therefore owed a check.

    A rescue can fail — the state root read-only, another uid owning the path, a FILE
    where the directory goes. Whatever the cause, deleting the session afterwards
    destroys the report anyway, and the fix would have bought nothing on precisely
    the day it mattered.

    The discriminating input is a file occupying the rescue path: creating the directory
    fails, the move fails, and a version that ignores the outcome goes on to delete.
    """
    root = tmp_path / "state"
    session = str(uuid.uuid4())
    _report(root / session / "render-outbox", "context-abc", "d-stuck")
    (root / "orphaned-render-outbox").write_text("not a directory", encoding="utf-8")

    result = _purge(root, session)

    assert result.returncode == 0, result.stderr
    assert (root / session / "render-outbox" / "context-abc.json").exists(), (
        "the rescue could not happen, so the delete must not either — losing the "
        "cleanup is recoverable, losing a delivery that happened is not"
    )
