"""Tests for ``save_attachment`` path-traversal hardening.

Audit finding N1: a hostile ``attachment["name"]`` field used to flow
straight into the on-disk filename suffix.  ``rsplit(".", 1)[-1]`` would
return ``"txt/../../etc/passwd"`` for ``name="x.txt/../../etc/passwd"``,
and the subsequent ``open(path, "wb")`` would happily walk outside the
attachment directory.  These tests pin the new behavior:

* The extension is restricted to ``[A-Za-z0-9]{1,8}`` — anything else
  collapses to the MIME fallback or ``"bin"``.
* The realpath of the written file MUST be inside ``att_dir`` even after
  symlink / `..` collapse — the defence-in-depth assert in the code
  raises if a future regression in ``_safe_extension`` lets a bad ext
  slip through.
"""

from __future__ import annotations

import base64
import os
from pathlib import Path

import pytest
from claude_bridge.attachments import safe_extension, save_attachment


class TestSafeExtension:
    """Pure tests on the extension whitelist — no FS touching."""

    @pytest.mark.parametrize("name,mime,expected", [
        ("photo.png", "image/png", "png"),
        ("CODE.PY", "text/x-python", "py"),
        ("script.tar.gz", "application/gzip", "gz"),
        ("no-ext", "image/jpeg", "jpeg"),
        ("", "application/octet-stream", "octet-stream"[:8]),  # truncated by regex
    ])
    def test_safe_extensions_pass_through(self, name: str, mime: str, expected: str) -> None:
        # Permissive whitelist accepts up to 8 alphanumerics; "octet-stream"
        # contains "-" so it's rejected and we fall back to "bin" — adjust
        # the expectation accordingly.
        if expected == "octet-stream"[:8]:
            assert safe_extension(name, mime) == "bin"
        else:
            assert safe_extension(name, mime) == expected

    @pytest.mark.parametrize("hostile_name", [
        "x.txt/../../etc/passwd",
        "x.txt/../../../root/.ssh/authorized_keys",
        "evil..py",
        "evil.\x00sh",
        "evil.py;rm -rf /",
        "evil.․py",       # unicode dot
        ".." * 50 + ".sh",
        "x." + "a" * 200,      # extension too long
    ])
    def test_hostile_names_collapse_to_safe(self, hostile_name: str) -> None:
        """Any payload trying to inject path separators / shell metacharacters
        is filtered out — falls back to MIME or ``"bin"``."""
        ext = safe_extension(hostile_name, "application/octet-stream")
        # Result must be the bare fallback (mime fails because of `-`)
        # OR a whitelisted alphanumeric string of length 1..8.
        import re
        assert re.fullmatch(r"[A-Za-z0-9]{1,8}", ext) is not None, (
            f"hostile ext leaked: {ext!r}"
        )

    def test_hostile_mime_also_filtered(self) -> None:
        """``mime_type`` is user-controlled and goes through the same gate.

        After ``rsplit('/', 1)`` we keep only the rightmost segment and
        regex-filter it.  In every case the result is either a safe
        alphanumeric token or the ``"bin"`` fallback — never anything
        that could escape the attachment directory.
        """
        import re
        for hostile_mime in [
            "image/png; charset=../etc",
            "image/../../passwd",
            "../etc/passwd",
            "evil/png\x00/bin",
            "image/png/../sh",
        ]:
            ext = safe_extension("noext", hostile_mime)
            assert re.fullmatch(r"[A-Za-z0-9]{1,8}", ext), (
                f"hostile mime leaked: ext={ext!r} for mime={hostile_mime!r}"
            )


class TestSaveAttachmentPathTraversal:
    """End-to-end: even a perfectly hostile (name, mime) pair must
    produce an on-disk path strictly inside the attachment directory.

    The directory is a ``tmp_path``, not the process-wide temp directory: the
    staging directory is a PARAMETER of ``_save_attachment`` (it comes from
    ``BridgeSettings.attachments_dir``, which the sweep in
    ``SessionManager.cleanup_stale_attachments`` reads from the same place),
    and these tests must not write a person-shaped payload into a
    world-writable path just to check the name sanitiser.
    """

    @pytest.mark.parametrize("hostile_name", [
        "x.txt/../../../../etc/passwd",
        "../../etc/shadow.png",
        "x.txt\x00.sh",
        ".." * 50 + ".sh",
    ])
    def test_traversal_name_writes_inside_att_dir(
        self, hostile_name: str, tmp_path: Path,
    ) -> None:
        """A hostile ``name`` field MUST NOT influence the on-disk path.

        Pre-fix this would walk outside the attachment directory and let an
        attacker overwrite any file the bridge user can write.  Post-fix:
        ``_safe_extension`` collapses hostile suffixes to a whitelisted
        alphanumeric token (or ``"bin"``) so the resulting path is always
        ``{att_dir}/{uuid4}.{safe-ext}``.
        """
        payload = b"hello"
        attachment = {
            "data": base64.b64encode(payload).decode("ascii"),
            "mime_type": "application/octet-stream",
            "name": hostile_name,
        }
        att_dir = tmp_path / "attachments"
        path, mime, name = save_attachment(attachment, str(att_dir))

        att_dir_real = os.path.realpath(att_dir)
        file_real = os.path.realpath(path)
        common = os.path.commonpath([file_real, att_dir_real])
        assert common == att_dir_real, (
            f"path traversal: {file_real} escaped {att_dir_real}"
        )
        # The label is preserved as-is for the model prompt; only
        # the storage path is sanitised.
        assert name == hostile_name
        assert mime == "application/octet-stream"

    def test_normal_attachment_round_trip(self, tmp_path: Path) -> None:
        """Happy path: a benign image lands on disk readably."""
        payload = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
        attachment = {
            "data": base64.b64encode(payload).decode("ascii"),
            "mime_type": "image/png",
            "name": "logo.png",
        }
        att_dir = tmp_path / "attachments"
        path, mime, name = save_attachment(attachment, str(att_dir))

        assert path.endswith(".png")
        assert mime == "image/png"
        assert name == "logo.png"
        assert Path(path).read_bytes() == payload
