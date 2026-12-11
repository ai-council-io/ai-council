"""Smoke leg 16zi must go red on each of the two promises it makes (ADR-207).

The leg drives one real AI Chat turn per promise, in-process through
``BridgeServer._handle_user_message`` with the host's real ``claude``. That road cannot be
taken here: this gate runs on a machine that may have no CLI, and a mutation must not need
one. So the leg is driven the way ``test_the_orphan_stand_sweep_leg_sees_its_own_defect.py``
drives its own — a real bash ``source``, the real ``chat_model_leg``, the real judgement and
the real PASS/FAIL lines — and only the one call that leaves the machine is replaced, with
recorded evidence.

## What is real here, and what stands in

* **The JUDGEMENT is the product of this leg.** ``_chat_model_judge`` reads the evidence,
  decides ``runs ok`` / ``runs bad`` / ``stale ok`` / ``stale bad``, and ``chat_model_leg``
  turns that into the marker and its text. A mutation changes nothing but the evidence, so a
  marker that stays green here would stay green on a broken turn.
* **The evidence carries no product code at all** — that is the deliberate limit. The
  driver's own halves (the second-model pick, the real ``--model`` in the CLI's
  ``init.model``, the refusal before spawn) were seen red against a mutated copy of
  ``claude_bridge.main`` (``_resolve_chat_model`` returning ``offer.default``), and a copy
  of the driver's turn is what a future mutation of those halves would need. This module
  pins the leg's ability to REPORT them, which is the part the smoke reads.

## The mutations, each run below, each asserted to redden exactly one marker

    chat-model[runs-the-projects-model]   the turn ran the offer's default, not the choice
    chat-model[stale-choice-is-refused]   a stale choice let the turn start

Each test asserts BOTH that its marker fails AND that its neighbour passes: red from an
adjacent guard reads identically to red from the one under test.
"""
from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "chat-model-leg.sh"

_CHOSEN = "model-b"
_DEFAULT = "model-a"
_STALE = "not-offered-by-this-installation"

_MARKERS = (
    "chat-model[runs-the-projects-model]",
    "chat-model[stale-choice-is-refused]",
)

#: The leg's judgement, one evidence file per mode. ``auto`` records the model the CLI
#: echoed in ``session_started``; ``stale`` records the refusal the turn sent.
_HEALTHY = {
    "auto": {
        "mode": "auto",
        "chosen": _CHOSEN,
        "frames": [{"type": "session_started", "model": _CHOSEN}],
    },
    "stale": {
        "mode": "stale",
        "chosen": _STALE,
        "frames": [
            {"type": "error", "code": "chat_model_unusable", "message": "choose another"},
        ],
    },
}

#: The turn ignored the project's choice and ran the offer's first model. Before ADR-207
#: every turn did exactly this, because the model was an installation-wide variable.
_RAN_THE_DEFAULT = {
    "auto": {
        "mode": "auto",
        "chosen": _CHOSEN,
        "frames": [{"type": "session_started", "model": _DEFAULT}],
    },
    "stale": _HEALTHY["stale"],
}

#: The stale choice did not stop the turn: the CLI was spawned with the offer's default.
_STALE_RAN = {
    "auto": _HEALTHY["auto"],
    "stale": {
        "mode": "stale",
        "chosen": _STALE,
        "frames": [{"type": "session_started", "model": _DEFAULT}],
    },
}


def _run(tmp_path: Path, evidence: dict[str, dict[str, object]]) -> str:
    """Source the real leg with the driver replaced; return everything it printed."""
    recorded = tmp_path / "evidence"
    recorded.mkdir()
    for mode, payload in evidence.items():
        (recorded / f"{mode}.json").write_text(json.dumps(payload))

    # The leg skips loudly when the machine has no CLI. This gate is about the leg's
    # judgement, so the binary only has to exist for `command -v` — it is never executed.
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    claude = fake_bin / "claude"
    claude.write_text("#!/bin/sh\nexit 0\n")
    claude.chmod(0o755)

    driver = tmp_path / "driver.sh"
    # `_chat_model_drive` is defined by the leg and overridden here: shell functions are
    # late-bound, so the leg's call reaches this copy. `$1` is the evidence path and `$2`
    # the mode; the third argument (the leg's work dir) is unused by this stand-in.
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        PASS=0; FAIL=0; ERRORS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN: $*"; }}
        source {LEG}
        _chat_model_drive() {{
          cp "{recorded}/$2.json" "$1"
          return 0
        }}
        export PATH="{fake_bin}:$PATH"
        chat_model_leg || true
        echo "TOTALS pass=$PASS fail=$FAIL"
        echo "ERRORS:$ERRORS"
    """))

    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
        timeout=120, check=False, env={**os.environ, "TMPDIR": str(tmp_path)},
    )
    return proc.stdout + proc.stderr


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
    assert "TOTALS pass=1 fail=1" in out, out


class TestTheLegPassesOnAHealthyTurn:
    def test_every_marker_passes_and_the_leg_returns_zero(self, tmp_path: Path) -> None:
        """The anti-vacuum control: red below means nothing unless green is reachable."""
        out = _run(tmp_path, _HEALTHY)

        assert "TOTALS pass=2 fail=0" in out, out
        for marker in _MARKERS:
            assert f"PASS  {marker}" in out, f"{marker} did not pass:\n{out}"


class TestEachDefectReddensExactlyItsOwnMarker:
    def test_the_turn_ran_the_default_instead_of_the_projects_choice(
        self, tmp_path: Path,
    ) -> None:
        out = _run(tmp_path, _RAN_THE_DEFAULT)

        _assert_only(out, "FAIL  chat-model[runs-the-projects-model]")
        # Both the observed and the stored model are in the line, so a reader knows what
        # ran and what the project had chosen rather than only that they disagreed.
        assert _DEFAULT in out and _CHOSEN in out, out

    def test_a_stale_choice_let_the_turn_start(self, tmp_path: Path) -> None:
        out = _run(tmp_path, _STALE_RAN)

        _assert_only(out, "FAIL  chat-model[stale-choice-is-refused]")
        assert _STALE in out, out
