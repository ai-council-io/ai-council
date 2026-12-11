"""An attachment the staging could not prepare is NAMED in the prompt, with its reason.

## What it used to do instead

List the survivors. `_stage_ticket_attachments` returned `{ticket_id: [filenames]}` — a map
of what reached disk — so an attachment that was skipped left no trace anywhere the model
could see. A ticket whose only attachment was a Cyrillic-named PDF the gateway could not
serve (measured on prod: the header was built by hand and raised inside the ASGI server)
looked, to the model, exactly like a ticket with no attachments.

The answer written in those two cases is the same answer. Nobody downstream — not the
operator reading the note, not the next agent recalling it — can tell which one it is.

## The zip half

A specification arrives zipped more often than not, and skipping the archive threw away the
thing the ticket was about. Unpacking it is worth doing; every bound in `_extract_zip` exists
because the archive is a file somebody else chose, and the two that matter are the ones a
test has to prove: a member cannot be written outside its directory, and a bomb cannot spend
the allowance.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from agent_job_worker.activities.ticket_distill import (
    StagedAttachment,
    _extract_zip,
    build_ticket_distill_prompt,
)

PID = "11111111-1111-1111-1111-111111111111"
TICKETS = [{"external_id": "10542", "subject": "Спецификация"}]


def _prompt(staged: list[StagedAttachment]) -> str:
    return build_ticket_distill_prompt(PID, "redmine", TICKETS, staged_attachments=staged)


class TestWhatThePromptSays:
    def test_a_staged_file_is_offered_by_path(self) -> None:
        out = _prompt([StagedAttachment("10542", "spec.pdf")])

        assert "attachments/10542/spec.pdf" in out

    def test_a_skipped_file_is_named_with_its_reason(self) -> None:
        out = _prompt([
            StagedAttachment("10542", "спека.pdf", "the download failed (HTTP 500)"),
        ])

        assert "спека.pdf" in out
        assert "NOT AVAILABLE" in out
        assert "HTTP 500" in out

    def test_the_model_is_told_to_say_so(self) -> None:
        """A name in a list is not an instruction. Without this line the model sees that
        something was missing and still writes a note that reads like a complete one."""
        out = _prompt([StagedAttachment("10542", "x.pdf", "too large")])

        assert "must not read like one written with it" in out

    def test_a_ticket_whose_attachments_are_unknown_says_that_too(self) -> None:
        """"The ticket could not be read" is a third state: not "no attachments", not "this
        attachment failed" — nobody knows what it had."""
        out = _prompt([StagedAttachment("10542", "", "the ticket could not be read (HTTP 503)")])

        assert "attachments of ticket #10542" in out
        assert "HTTP 503" in out

    def test_a_clean_run_carries_no_warning(self) -> None:
        """The control. A prompt that always warns teaches the model to skip the warning."""
        out = _prompt([StagedAttachment("10542", "spec.pdf")])

        assert "NOT AVAILABLE" not in out
        assert "must not read like one written with it" not in out

    def test_nothing_staged_leaves_the_section_out(self) -> None:
        """The second control: a pass that looked at no attachments must not print a section
        about them, or an empty list starts reading as a finding."""
        assert "Attachments (local files" not in _prompt([])


def _zip_of(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, body in members.items():
            zf.writestr(name, body)
    return buf.getvalue()


class TestWhatComesOutOfAnArchive:
    def test_readable_members_are_written(self, tmp_path: Path) -> None:
        written, _ = _extract_zip(
            _zip_of({"spec.md": b"# spec", "notes.txt": b"hi"}), str(tmp_path / "a"),
        )

        assert sorted(written) == ["notes.txt", "spec.md"]
        assert (tmp_path / "a" / "spec.md").read_bytes() == b"# spec"

    def test_a_member_cannot_be_written_outside_its_directory(self, tmp_path: Path) -> None:
        """`../../etc/cron.d/x` is a legal zip member name, and `os.path.join` with it walks
        out of the directory it was given. The name is used only to make a basename."""
        out = tmp_path / "nested" / "a"
        written, _ = _extract_zip(_zip_of({"../../escaped.txt": b"x"}), str(out))

        assert written == ["escaped.txt"]
        assert (out / "escaped.txt").exists()
        assert not (tmp_path / "escaped.txt").exists()

    def test_a_bomb_cannot_spend_the_allowance(self, tmp_path: Path) -> None:
        """Checked against the DECLARED size before anything is written: a bomb is small on
        disk and enormous unpacked, so a check after the write is a check after the damage."""
        huge = _zip_of({f"f{i}.txt": b"A" * (3 * 1024 * 1024) for i in range(6)})
        written, dropped = _extract_zip(huge, str(tmp_path / "a"))

        assert written == [], f"an oversized member was written: {written}"
        assert dropped
        assert sum(f.stat().st_size for f in (tmp_path / "a").rglob("*") if f.is_file()) == 0 \
            if (tmp_path / "a").exists() else True

    def test_binaries_are_left_in_the_archive(self, tmp_path: Path) -> None:
        """Unpacking does not make a `.exe` readable; it only spends the allowance."""
        written, dropped = _extract_zip(
            _zip_of({"tool.exe": b"MZ", "readme.md": b"x"}), str(tmp_path / "a"),
        )

        assert written == ["readme.md"]
        assert "tool.exe" in dropped

    def test_a_corrupt_archive_raises_rather_than_returning_nothing(self) -> None:
        """The caller turns this into a named reason. Returning an empty list here would make
        "corrupt" and "held nothing readable" the same answer."""
        with pytest.raises(zipfile.BadZipFile):
            _extract_zip(b"not a zip at all", "/tmp/never-written")
