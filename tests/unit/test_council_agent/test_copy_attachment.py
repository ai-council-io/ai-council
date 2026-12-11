"""Tests for the ``copy_attachment`` handler (T6.10.h, ADR-025)."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import CopyAttachmentRequest
from council_agent.handlers.copy_attachment import (
    CopyAttachmentOutcome,
    _sanitise_filename,
    copy_attachment,
)

# ---------------------------------------------------------------------------
# Validation guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        out = await copy_attachment(
            CopyAttachmentRequest(
                original_filename="x.png", mime_type="image/png", content=b"\x89PNG",
            ),
            work_dir=tmp_path,
        )
        assert isinstance(out, CopyAttachmentOutcome)
        assert "task_id is required" in out.error
        assert out.response.path == ""

    @pytest.mark.parametrize(
        "bad_id",
        ["..", "../escape", "/abs", "task/sub", "task\\sub", "with space"],
    )
    async def test_bad_task_id_rejected(self, tmp_path: Path, bad_id: str) -> None:
        out = await copy_attachment(
            CopyAttachmentRequest(
                task_id=bad_id, original_filename="x.png", content=b"\x89PNG",
            ),
            work_dir=tmp_path,
        )
        assert "disallowed" in out.error.lower()

    async def test_empty_filename_rejected(self, tmp_path: Path) -> None:
        (tmp_path / "task-abc").mkdir()
        out = await copy_attachment(
            CopyAttachmentRequest(task_id="abc", original_filename="", content=b"x"),
            work_dir=tmp_path,
        )
        assert "original_filename is required" in out.error

    async def test_filename_only_path_components_rejected(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / "task-abc").mkdir()
        # Sanitisation strips path components — `/etc/passwd` becomes
        # `passwd` which is a valid filename.  But pure `..` strips down
        # to empty after path-component strip + leading-dot strip.
        out = await copy_attachment(
            CopyAttachmentRequest(
                task_id="abc", original_filename="..", content=b"x",
            ),
            work_dir=tmp_path,
        )
        assert "original_filename is required" in out.error

    async def test_empty_content_rejected(self, tmp_path: Path) -> None:
        (tmp_path / "task-abc").mkdir()
        out = await copy_attachment(
            CopyAttachmentRequest(
                task_id="abc", original_filename="x.png", content=b"",
            ),
            work_dir=tmp_path,
        )
        assert "content is required" in out.error

    async def test_oversize_rejected(self, tmp_path: Path) -> None:
        (tmp_path / "task-abc").mkdir()
        # 11 MiB — over the 10 MiB defensive cap.
        oversize = b"x" * (11 * 1024 * 1024)
        out = await copy_attachment(
            CopyAttachmentRequest(
                task_id="abc", original_filename="big.bin", content=oversize,
            ),
            work_dir=tmp_path,
        )
        assert "exceeds agent-side cap" in out.error

    async def test_missing_task_dir_rejected(self, tmp_path: Path) -> None:
        out = await copy_attachment(
            CopyAttachmentRequest(
                task_id="never-cloned",
                original_filename="x.png",
                content=b"\x89PNG",
            ),
            work_dir=tmp_path,
        )
        assert "task directory does not exist" in out.error


# ---------------------------------------------------------------------------
# Happy path — bytes land on disk under .attachments
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestWriteBehaviour:
    async def test_bytes_written_under_attachments(self, tmp_path: Path) -> None:
        task_dir = tmp_path / "task-abc"
        task_dir.mkdir()
        payload = b"\x89PNG\r\n\x1a\n" + b"hello world"

        out = await copy_attachment(
            CopyAttachmentRequest(
                task_id="abc",
                original_filename="screenshot.png",
                mime_type="image/png",
                content=payload,
            ),
            work_dir=tmp_path,
        )

        assert out.error == ""
        assert out.response.size_bytes == len(payload)
        assert out.response.stored_filename.endswith("-screenshot.png")
        # Stored path is absolute and inside the task's .attachments dir.
        stored_path = Path(out.response.path)
        assert stored_path.is_absolute()
        assert stored_path.parent == task_dir / ".attachments"
        assert stored_path.read_bytes() == payload
        # Directory mode is 0o700 (owner-only) — defence-in-depth for PII.
        if os.geteuid() != 0:
            mode = (task_dir / ".attachments").stat().st_mode & 0o777
            assert mode == 0o700

    async def test_two_uploads_same_name_dont_collide(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / "task-abc").mkdir()
        first = await copy_attachment(
            CopyAttachmentRequest(
                task_id="abc", original_filename="dup.txt", content=b"first",
            ),
            work_dir=tmp_path,
        )
        second = await copy_attachment(
            CopyAttachmentRequest(
                task_id="abc", original_filename="dup.txt", content=b"second",
            ),
            work_dir=tmp_path,
        )
        assert first.error == ""
        assert second.error == ""
        # Different uuid prefixes → different paths.
        assert first.response.path != second.response.path
        assert Path(first.response.path).read_bytes() == b"first"
        assert Path(second.response.path).read_bytes() == b"second"

    async def test_idempotent_dir_create(self, tmp_path: Path) -> None:
        task_dir = tmp_path / "task-abc"
        task_dir.mkdir()
        # Pre-create .attachments — handler must not fail or change perms
        # on a pre-existing dir.
        (task_dir / ".attachments").mkdir(mode=0o700)
        out = await copy_attachment(
            CopyAttachmentRequest(
                task_id="abc", original_filename="x.txt", content=b"x",
            ),
            work_dir=tmp_path,
        )
        assert out.error == ""
        assert Path(out.response.path).read_bytes() == b"x"


# ---------------------------------------------------------------------------
# Filename sanitisation
# ---------------------------------------------------------------------------


class TestSanitiseFilename:
    @pytest.mark.parametrize(
        ("raw", "expected_suffix"),
        [
            # Path components stripped.
            ("/etc/passwd", "passwd"),
            ("..\\windows\\file.txt", "file.txt"),
            # Hostile chars replaced with `_`; spaces + dashes preserved.
            ("evil; rm -rf $HOME.txt", "evil_ rm -rf _HOME.txt"),
            # Leading dots stripped (no hidden files inside .attachments).
            ("...weird.txt", "weird.txt"),
            # Spaces preserved.
            ("my screenshot.png", "my screenshot.png"),
            # Unicode normalisation — accents collapse to NFC; non-ASCII
            # letters get replaced with `_` per the conservative
            # whitelist.
            ("résumé.pdf", "r_sum_.pdf"),
        ],
    )
    def test_sanitisation(self, raw: str, expected_suffix: str) -> None:
        assert _sanitise_filename(raw) == expected_suffix

    def test_empty_input_returns_empty(self) -> None:
        assert _sanitise_filename("") == ""
        assert _sanitise_filename("...") == ""
        assert _sanitise_filename("/") == ""

    def test_truncation_preserves_extension(self) -> None:
        # Filename = 250 chars + `.png`.  Result should keep `.png`
        # and trim the head so total length ≤ _MAX_FILENAME_LEN (200).
        long_head = "a" * 250
        out = _sanitise_filename(f"{long_head}.png")
        assert out.endswith(".png")
        assert len(out) <= 200


# ---------------------------------------------------------------------------
# Path-traversal defence: even a benign task_id whose dir resolves
# outside work_dir gets rejected.  This is the symlink case other
# handlers (delete_task, get_diff) document.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestPathTraversal:
    async def test_resolved_outside_work_dir_rejected(
        self, tmp_path: Path,
    ) -> None:
        # Two parallel work dirs.  task-abc is a symlink in `inside/`
        # pointing at `outside/`.  resolve() collapses through symlinks,
        # so the containment check catches the escape.
        inside = tmp_path / "inside"
        outside = tmp_path / "outside"
        inside.mkdir()
        outside.mkdir()
        (outside / "task-abc").mkdir()
        (inside / "task-abc").symlink_to(outside / "task-abc")

        out = await copy_attachment(
            CopyAttachmentRequest(
                task_id="abc", original_filename="x.txt", content=b"x",
            ),
            work_dir=inside,
        )
        assert "outside work_dir" in out.error
        # Nothing written.
        assert not (outside / "task-abc" / ".attachments").exists()
