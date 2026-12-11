"""A render report reaches the wire even when its own session's Stop hook never fires.

`render-outbox/` holds reports whose TEXT the reader already received. Until now exactly
one process could send them: the Stop hook of the session that wrote them. That makes the
whole read-through signal hostage to one client event, and the event is not reliable.

## The measurement that forced this

2026-09-09, live stand, four sessions over a 4h23m window
(`knowledge/note/0db283c07b70474b89d14fb90a8cf100`):

    session     prompts   completion-check   knowledge-render-report
    02e8ccc2       39            26                   15
    a2bbc0e8       19             0                    0
    eb5ea05d       28             1                    0
    884d2276       25            25                    7

`a2bbc0e8` ran NEITHER Stop hook, while its writer kept filing reports: 28 in its outbox,
the oldest 9h49m old, the newest three minutes old. Two explanations were killed by
measurement — it started ten seconds before a session whose hooks do work, off the same
`settings.json`, and its interrupt count was zero. So the cause is upstream of every script
here, and the same peer session recorded 474 knowledge deliveries from it with zero reports.

Every one of those deliveries sits in `hook_count - reported`: the residual the panel reads
as "the client was asked and said nothing". A delivery that demonstrably reached a reader,
filed as evidence that one did not.

## Why adoption rather than a diagnosis

Nobody has established why one client's Stop event does not fire, and the answer is in the
client, not in this repository. A sender that only works when its own session cooperates has
a single point of failure per session; one that adopts what any session left stranded has
none. The report does not need its author: it carries `delivery_id`, which `rollup.fold_day`
deduplicates on, and `occurred_at_ms` stamped at RENDER time, so a report posted hours later
by a different session folds into the day it belongs to and is counted exactly once.

This is the same rescue `hook_purge_session_state` already performs for a session that ENDS
(`test_a_delivered_report_survives_the_session_that_made_it.py`). The hole it left is the
session that never ends and never sends.

## What decides "stranded", and which way it errs

File mtime, not directory mtime, and not the owner's liveness. `a2bbc0e8` is the case that
rules the others out: its directory is fresh (the writer is working) while its oldest report
is ten hours old. A report still unsent an hour after its render is stranded whether or not
anyone is alive to explain it.

It errs toward adopting too EARLY — a sender that is merely slow can have a report taken
from under it. The cost of that direction is one duplicate POST, which `fold_day` folds to
one row. The other direction costs the measurement, permanently.

## What these tests do not establish

That the adopted report is TRUE — that is the writer's business, pinned where the report is
written. Only that a report nobody sent stops being invisible.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from tests.unit.test_hooks.render_sender import SENDER_SOURCE, run_sender, sink_url
from tests.waiting import json_records, wait_for_value_blocking

ROOT = Path(__file__).resolve().parents[3]
HOOKS = ROOT / "scripts/hooks/ai-council-conventions"

PROJECT = "a1000000-0000-4000-8000-000000000001"

#: Older than the sender's own threshold, in seconds. Set from the mtime rather than by
#: waiting: a test that slept past a real threshold would be an hour long, and one that
#: shortened the threshold would be testing a constant it had just chosen.
LONG_AGO = 6 * 60 * 60


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A private state root.

    `AI_COUNCIL_STATE_ROOT` rather than the real one, and this is not tidiness: the sweep
    under test walks EVERY session directory it finds. Against the live root it would carry
    off the stranded reports of whatever sessions are running on this machine and post them
    to a stand-in `curl` — destroying exactly the measurement it exists to save.
    """
    state = tmp_path / "state"
    state.mkdir()
    return state


def _session(root_dir: Path, name: str) -> Path:
    directory = root_dir / name
    (directory / "seen").mkdir(parents=True, exist_ok=True)
    return directory


def _report(session_dir: Path, name: str, delivery_id: str, *, age_s: float = 0) -> Path:
    """A complete POST body, the shape `_render_report` writes, aged on demand."""
    outbox = session_dir / "render-outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"{name}.json"
    path.write_text(
        json.dumps(
            {
                "session_id": session_dir.name,
                "event_type": "knowledge_rendered",
                "occurred_at_ms": 1_788_900_000_000,
                "payload": {
                    "project_id": PROJECT,
                    "delivery_id": delivery_id,
                    "whole": "knowledge/note/a",
                },
            },
        ),
        encoding="utf-8",
    )
    if age_s:
        when = time.time() - age_s
        os.utime(path, (when, when))
    return path


def _env(root_dir: Path, sink: Path) -> dict[str, str]:
    """The sender's world: a stand-in Council that records bodies, and a private root."""
    env = dict(os.environ)
    env["AI_COUNCIL_TOKEN"] = "t"
    env["AI_COUNCIL_URL"] = sink_url(sink)
    env["AI_COUNCIL_STATE_ROOT"] = str(root_dir)
    env["AI_COUNCIL_HOOK_LOG_FILE"] = str(root_dir.parent / "hooks.log")
    return env


def _run_sender(session_id: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return run_sender(session_id, env)


def _posted(sink: Path, *, expect: int = 1) -> list[dict]:
    """The bodies the detached POST sent, once `expect` of them have — the send is `setsid nohup … &`.

    `expect` is how many the CALLER is waiting for, and it is not a convenience. This
    used to break as soon as the sink was non-empty, which reads as "wait for the send"
    and actually means "wait for the FIRST send". Every test here but one expects a
    single body, so the difference was invisible; the one that expects two read the first
    line 0.16 s in, while the second POST was still in flight, and passed or failed on
    timing. A poll that stops at "something arrived" cannot answer "did everything
    arrive" — which is the only question a report-loss test is asking.

    A report that genuinely never lands now spends the whole deadline and fails on the
    count, rather than being decided by whichever process won the race.

    A check that a report was NOT sent does not wait here: it gives the sender a quiet window
    and reads the sink once (`json_records`), because nothing arriving can end such a wait early.
    """
    return wait_for_value_blocking(
        lambda: json_records(sink), lambda posted: len(posted) >= expect,
        f"{expect} report(s) on the wire",
    )


def _delivery_ids(bodies: list[dict]) -> set[str]:
    return {str(body["payload"]["delivery_id"]) for body in bodies}


class TestAReportNobodySentIsAdopted:
    def test_a_stale_report_in_another_session_reaches_the_wire(
        self, root: Path, tmp_path: Path,
    ) -> None:
        """The measured case: a live session that files reports and never sends them."""
        silent = _session(root, "silent-" + uuid.uuid4().hex[:8])
        _report(silent, "context-old", "stranded-1", age_s=LONG_AGO)
        working = _session(root, "working-" + uuid.uuid4().hex[:8])
        sink = tmp_path / "sent.txt"

        _run_sender(working.name, _env(root, sink))

        assert "stranded-1" in _delivery_ids(_posted(sink)), (
            "a report six hours old in another session's outbox never reached the wire — "
            "its delivery stays in the residual the panel reads as a lost report"
        )
        assert not sorted((silent / "render-outbox").glob("*.json")), (
            "the report was posted and left behind, so the next Stop posts it again"
        )

    def test_a_fresh_report_in_another_session_is_left_alone(
        self, root: Path, tmp_path: Path,
    ) -> None:
        """The positive control, and the one that decides the design.

        Without it a sweep that carried off EVERY other session's outbox would pass the
        test above — and every live session would race every other for reports their own
        senders were about to post. The threshold is the whole mechanism; this is the input
        on which a version without one answers differently.
        """
        busy = _session(root, "busy-" + uuid.uuid4().hex[:8])
        _report(busy, "context-new", "fresh-1")
        working = _session(root, "working-" + uuid.uuid4().hex[:8])
        sink = tmp_path / "sent.txt"

        _run_sender(working.name, _env(root, sink))
        time.sleep(0.7)

        assert "fresh-1" not in _delivery_ids(json_records(sink)), (
            "a report written moments ago was taken from a session whose own sender had "
            "not had its turn yet"
        )
        assert [p.name for p in sorted((busy / "render-outbox").glob("*.json"))] == [
            "context-new.json",
        ]

    def test_the_senders_own_fresh_outbox_is_still_sent(
        self, root: Path, tmp_path: Path,
    ) -> None:
        """The sweep must not shadow the path that already worked.

        A version that routed everything through the staleness threshold would delay every
        session's own reports by an hour, which is a regression wearing the fix's clothes.
        """
        mine = _session(root, "mine-" + uuid.uuid4().hex[:8])
        _report(mine, "context-mine", "own-1")
        sink = tmp_path / "sent.txt"

        _run_sender(mine.name, _env(root, sink))

        assert "own-1" in _delivery_ids(_posted(sink))

    def test_two_sessions_stranded_under_one_name_both_survive(
        self, root: Path, tmp_path: Path,
    ) -> None:
        """`context-<key>.json` repeats across sessions by construction.

        The key is a hash of the delivery's target, so two sessions reading one file produce
        the same file name. A rescue that did not prefix the owner would leave one file where
        two deliveries were, and the loss would be invisible — one report, no error.
        """
        first = _session(root, "a-" + uuid.uuid4().hex[:8])
        second = _session(root, "b-" + uuid.uuid4().hex[:8])
        _report(first, "context-same", "from-a", age_s=LONG_AGO)
        _report(second, "context-same", "from-b", age_s=LONG_AGO)
        working = _session(root, "working-" + uuid.uuid4().hex[:8])
        sink = tmp_path / "sent.txt"

        _run_sender(working.name, _env(root, sink))

        assert {"from-a", "from-b"} <= _delivery_ids(_posted(sink, expect=2)), (
            "two stranded reports sharing a file name collapsed into one"
        )

    def test_a_batch_another_sender_is_posting_is_not_taken(
        self, root: Path, tmp_path: Path,
    ) -> None:
        """A sender claims its outbox by RENAMING it to `render-sending-*`.

        That rename is what makes the claim atomic, and it is also what must keep this sweep
        out: a report already being posted by its owner is not stranded. Pinned because the
        obvious implementation — walk every directory named `render-*` — would take it.
        """
        sending = _session(root, "sending-" + uuid.uuid4().hex[:8])
        batch = sending / "render-sending-1234-1788900000"
        batch.mkdir(parents=True)
        claimed = batch / "context-inflight.json"
        claimed.write_text(
            json.dumps({"payload": {"delivery_id": "inflight-1"}}), encoding="utf-8",
        )
        when = time.time() - LONG_AGO
        os.utime(claimed, (when, when))
        working = _session(root, "working-" + uuid.uuid4().hex[:8])
        sink = tmp_path / "sent.txt"

        _run_sender(working.name, _env(root, sink))
        time.sleep(0.7)

        assert "inflight-1" not in _delivery_ids(json_records(sink))
        assert claimed.exists(), "a batch its owner is posting was taken from under it"

    def test_the_orphan_store_is_not_read_as_a_session(
        self, root: Path, tmp_path: Path,
    ) -> None:
        """`orphaned-render-outbox` lives beside the sessions and is not one.

        It has no `render-outbox` child, so a sweep that mistook it for a session would find
        nothing and look correct — until someone gives it one. Skipping it BY NAME is what
        the purge sweep already does, and the two must agree.
        """
        orphan = root / "orphaned-render-outbox"
        (orphan / "render-outbox").mkdir(parents=True)
        working = _session(root, "working-" + uuid.uuid4().hex[:8])
        sink = tmp_path / "sent.txt"

        _run_sender(working.name, _env(root, sink))

        assert orphan.is_dir(), "the shared orphan store was consumed as a session"


class TestTheLogCanAnswerWhy:
    """Every early exit names its session, or the log cannot tell absence from silence.

    Measured 2026-09-09: 73 of 161 runs in one window printed no identifiable line, because
    `session=$SESSION_ID` appeared only on the success path. Grepping the log for a session
    id therefore could not distinguish "the hook never ran" from "it ran and left early" —
    and a claim of the first was made on that grep and had to be withdrawn.
    """

    #: The one branch that cannot name a session: it is the branch taken BECAUSE there is
    #: no session id in the payload. Exempted by name so the sweep below stays derived.
    NAMELESS = ("no session id in payload", "no payload")

    def test_every_logged_step_carries_its_session(self) -> None:
        text = SENDER_SOURCE.read_text(encoding="utf-8")
        steps = re.findall(r'log\.step\(\s*(?:&format!\(\s*)?"([^"]*)"', text)
        assert len(steps) >= 5, f"only {len(steps)} steps found — the sweep is broken"
        unnamed = [
            step for step in steps
            if "session=" not in step and step not in self.NAMELESS
        ]
        assert not unnamed, (
            "these steps do not name their session, so a grep for a session id reads "
            f"'the hook never ran': {unnamed}"
        )

    def test_the_empty_outbox_branch_names_the_session_it_had_nothing_for(
        self, root: Path, tmp_path: Path,
    ) -> None:
        """The commonest branch of all — most turns touch no file carrying knowledge."""
        working = _session(root, "working-" + uuid.uuid4().hex[:8])
        env = _env(root, tmp_path / "sent.txt")

        _run_sender(working.name, env)

        log = Path(env["AI_COUNCIL_HOOK_LOG_FILE"]).read_text(encoding="utf-8")
        assert working.name in log, (
            "a Stop with nothing to send left no trace naming the session, which is what "
            "made 'this session never ran the sender' unfalsifiable"
        )
