"""The attribution leg must name the verdict its recorder log can support.

2026-09-09, section 16l went red once and green on the next run with no code
between them. Its failure line read:

    FAIL  --continue sent something other than the conversation's id
          seen:         |none |none |none
          This is what a bridge reading CLAUDE_CODE_SESSION_ID would produce:
          under --continue that variable holds a per-run id with no transcript.

**The evidence contradicts the diagnosis.** `|none` means no id travelled at all.
A bridge reading its own environment would have sent the per-run id — non-EMPTY
and wrong. So the one thing those three rows rule out is the very defect the text
blames, and a reader who trusts the message goes looking at the bridge. (It cost
exactly that here.)

The cause is one dropped field: the recorder writes `method` for every request
(`_mcp_attr_recorder`), and `_attr_seen_sessions` printed only `session|source`.
Without the method the leg cannot tell a request made at client startup — before
the SessionStart hook has written the marker the bridge reads — from a tool call
made long after it, and it judged both alike.

## The four verdicts, and why the split is not cosmetic

    named              some request carried the conversation's id, from the marker
    misnamed <id>      some request carried a DIFFERENT non-empty id
                       -> the env-reading signature: the defect this cell exists for
    unverified-source  the right id arrived from somewhere the bridge cannot vouch for
    unnamed            requests arrived, none carried any id
                       -> NOT the env-reading signature; it rules that defect OUT

`unnamed` is the one that was being reported as `misnamed`. It is also the one a
caller must qualify: on its own it cannot tell "the bridge never finds a marker"
(a real defect) from "these requests happened before the marker existed" (timing).
Until 2026-09-15 cell A's `named` was that qualification for cell C, and cell A
itself had none, so a model that never answered stopped a release. The
qualification is now the client's own transcript — did it call the tool it was
offered? — pinned by test_the_attribution_leg_tells_a_silent_model_from_a_silent_bridge.py.
"""
from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "mcp-attribution-leg.sh"

CONV = "3c6f210c-06ee-43c8-88fa-32de33607ba7"
OTHER = "9b15b024-1237-412c-ad14-f8def1f244d9"


def _row(method: str, session: str = "", source: str = "") -> str:
    return json.dumps({"method": method, "session": session, "source": source})


def _verdict(tmp_path: Path, rows: list[str], conv: str = CONV) -> str:
    """Call the real function in the real file, with a scripted recorder log."""
    log = tmp_path / "seen.jsonl"
    log.write_text("".join(r + "\n" for r in rows))
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        source {LEG}
        _attr_attribution_verdict {log} {conv!r}
    """))
    proc = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout.strip()


class TestTheVerdictNamesWhatHappened:
    def test_the_conversation_s_id_from_the_marker_is_named(self, tmp_path: Path) -> None:
        out = _verdict(tmp_path, [_row("tools/call", CONV, "hook")])
        assert out.split()[0] == "named", out

    def test_a_different_id_is_misnamed_and_the_id_is_printed(
        self, tmp_path: Path,
    ) -> None:
        """The env-reading signature — the only shape that justifies blaming the
        bridge's own environment, and the one the leg used to report for `|none`."""
        out = _verdict(tmp_path, [_row("tools/call", OTHER, "hook")])

        assert out.split()[0] == "misnamed", out
        assert OTHER in out, out

    def test_no_id_at_all_is_unnamed_not_misnamed(self, tmp_path: Path) -> None:
        """The defect this file exists for: three empty rows used to be reported as
        the env-reading bridge, which is the one explanation they rule out."""
        out = _verdict(tmp_path, [_row("initialize"), _row("tools/list")])

        assert out.split()[0] == "unnamed", out

    def test_the_right_id_from_an_unvouched_source_is_its_own_verdict(
        self, tmp_path: Path,
    ) -> None:
        out = _verdict(tmp_path, [_row("tools/call", CONV, "env")])
        assert out.split()[0] == "unverified-source", out

    def test_nothing_recorded_is_its_own_verdict(self, tmp_path: Path) -> None:
        """Distinct from `unnamed`: the client never reached the bridge at all."""
        out = _verdict(tmp_path, [])
        assert out.split()[0] == "no-requests", out


class TestOneGoodRequestIsEnough:
    def test_a_startup_request_with_no_id_does_not_mask_a_named_tool_call(
        self, tmp_path: Path,
    ) -> None:
        """The real shape of a passing run: the client connects before the marker
        exists, then calls a tool after it. The verdict is about what the run
        PROVED, and one proof is enough."""
        out = _verdict(tmp_path, [
            _row("initialize"), _row("tools/list"), _row("tools/call", CONV, "hook"),
        ])
        assert out.split()[0] == "named", out

    def test_a_wrong_id_outranks_empty_rows(self, tmp_path: Path) -> None:
        """A wrong id is a finding whatever else the run contains — it cannot be
        produced by a bridge that reads the marker."""
        out = _verdict(tmp_path, [_row("initialize"), _row("tools/call", OTHER, "hook")])
        assert out.split()[0] == "misnamed", out


class TestAPassingRunIsEvidenceToo:
    """The comments in this leg now assert that a client's opening requests cannot
    carry an id — the marker does not exist yet when they are made. That claim was
    INFERRED, not measured, and a PASS that only says "named" can never confirm or
    refute it. So the verdict names WHICH request carried the id and lists them all:
    the next green run measures the premise instead of restating it."""

    def test_a_named_verdict_says_which_request_carried_the_id(
        self, tmp_path: Path,
    ) -> None:
        out = _verdict(tmp_path, [
            _row("initialize"), _row("tools/list"), _row("tools/call", CONV, "hook"),
        ])

        verdict, carrier, methods = out.split(maxsplit=2)
        assert verdict == "named", out
        assert carrier == "tools/call", out
        # …and the whole sequence, so "the opening requests carried nothing" is
        # readable off a passing run rather than taken on trust.
        assert methods == "initialize,tools/list,tools/call", out

    def test_the_carrier_is_the_first_request_that_actually_carried_it(
        self, tmp_path: Path,
    ) -> None:
        out = _verdict(tmp_path, [
            _row("tools/call", CONV, "hook"), _row("tools/call", CONV, "hook"),
        ])
        assert out.split()[1] == "tools/call", out


class TestTheEvidenceTravelsWithTheVerdict:
    def test_the_methods_are_printed_so_a_red_gate_is_diagnosable(
        self, tmp_path: Path,
    ) -> None:
        """The dropped field. Without it the reader cannot tell a run that only
        connected from one that called a tool, and those need different fixes."""
        out = _verdict(tmp_path, [_row("initialize"), _row("tools/list")])

        assert "initialize" in out, out
        assert "tools/list" in out, out

    def test_a_malformed_log_is_no_requests_rather_than_a_crash(
        self, tmp_path: Path,
    ) -> None:
        """A leg may never return non-zero — under `set -euo pipefail` that ends the
        whole gate. Garbage in the log must produce a verdict, not an exception."""
        log = tmp_path / "seen.jsonl"
        log.write_text("{not json\n")
        driver = tmp_path / "driver.sh"
        driver.write_text(textwrap.dedent(f"""\
            set -uo pipefail
            source {LEG}
            _attr_attribution_verdict {log} {CONV!r}
        """))
        proc = subprocess.run(  # noqa: S603
            ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
        )

        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert proc.stdout.split()[0] == "no-requests", proc.stdout
