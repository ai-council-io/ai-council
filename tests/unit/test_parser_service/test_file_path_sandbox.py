"""Tests for parser-service's filesystem sandbox check.

The path-traversal guard at ``_is_allowed_file_path`` controls which
directories ``read_source_snippet`` and ``code_search`` can read from.
It must permit both legitimate roots:

* ``/projects`` — host-mounted local-flow projects (provider=local).
* ``/clones``  — orchestrator-written forge clones (provider=gitlab/github).

Without ``/clones`` in the allow-list, the EntityDetailPanel returns an
empty source snippet for every file in a forge project — that's the
exact regression these tests pin.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from parser_service.servicer import _is_allowed_file_path


class TestIsAllowedFilePath:
    """Sandbox primitive used by both ``read_source_snippet`` and
    ``code_search``.  Each new mount needs a corresponding test here.
    """

    def test_path_under_projects_is_allowed(self, tmp_path: Path) -> None:
        # Use tmp_path as the synthetic /projects mount so we don't
        # depend on a real /projects existing on the test box.
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS",
            (tmp_path,),
        ):
            assert _is_allowed_file_path(tmp_path / "alpha" / "main.py")

    def test_path_under_clones_is_allowed(self, tmp_path: Path) -> None:
        clones = tmp_path / "clones"
        clones.mkdir()
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS",
            (clones,),
        ):
            assert _is_allowed_file_path(clones / "uuid" / "1.txt")

    def test_path_outside_all_roots_is_rejected(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        clones = tmp_path / "clones"
        projects.mkdir()
        clones.mkdir()
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS",
            (projects, clones),
        ):
            # /etc/passwd-style traversal must not slip through.
            assert not _is_allowed_file_path(tmp_path / "elsewhere" / "secret.txt")

    def test_both_roots_in_default_tuple(self) -> None:
        """Regression: the production allow-list must keep both roots so
        forge-clone snippets don't get sandboxed out.  Without /clones
        the user sees empty source previews on every forge project file.
        """
        from parser_service.servicer import _ALLOWED_FILE_ROOTS

        roots = {str(r) for r in _ALLOWED_FILE_ROOTS}
        assert "/projects" in roots
        assert "/clones" in roots


# ---------------------------------------------------------------------------
# M8: read_source_snippet must honor max_lines even when loc is known
# ---------------------------------------------------------------------------


class TestSnippetMaxLines:
    """The MCP tool documents snippet_lines as a hard cap; the old
    "never truncate entity code" branch ignored it whenever loc was
    known, returning 235-line classes for snippet_lines=10."""

    @pytest.mark.asyncio
    async def test_max_lines_caps_known_loc(self, tmp_path: Path) -> None:
        from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetRequest
        from parser_service.servicer import ParserServiceImpl

        src = tmp_path / "big.py"
        src.write_text("\n".join(f"line{i}" for i in range(1, 201)))
        svc = ParserServiceImpl()
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,),
        ):
            resp = await svc.read_source_snippet(ReadSourceSnippetRequest(
                project_path=str(tmp_path), file_path="big.py",
                start_line=1, loc=200, max_lines=10,
            ))
        assert resp.lines_returned == 10
        assert resp.content.splitlines()[-1] == "line10"

    @pytest.mark.asyncio
    async def test_loc_bounds_when_smaller_than_cap(self, tmp_path: Path) -> None:
        from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetRequest
        from parser_service.servicer import ParserServiceImpl

        src = tmp_path / "small.py"
        src.write_text("\n".join(f"line{i}" for i in range(1, 51)))
        svc = ParserServiceImpl()
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,),
        ):
            resp = await svc.read_source_snippet(ReadSourceSnippetRequest(
                project_path=str(tmp_path), file_path="small.py",
                start_line=5, loc=3, max_lines=100,
            ))
        assert resp.lines_returned == 3
        assert resp.content.splitlines() == ["line5", "line6", "line7"]


# ---------------------------------------------------------------------------
# No cap asked for -> the whole entity, and the extent is always reported
# ---------------------------------------------------------------------------


class TestSnippetWithoutCap:
    """``max_lines=0`` means the caller set no cap of its own.

    The code viewer reads whole files through this path. It used to get 50
    lines because "no cap" fell back to a default cap, so every file over 50
    lines was cut mid-function with nothing on screen saying so.
    """

    @pytest.mark.asyncio
    async def test_no_cap_reads_whole_file(self, tmp_path: Path) -> None:
        from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetRequest
        from parser_service.servicer import ParserServiceImpl

        src = tmp_path / "whole.py"
        src.write_text("\n".join(f"line{i}" for i in range(1, 183)))
        svc = ParserServiceImpl()
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,),
        ):
            resp = await svc.read_source_snippet(ReadSourceSnippetRequest(
                project_path=str(tmp_path), file_path="whole.py",
                start_line=1, loc=0, max_lines=0,
            ))
        assert resp.lines_returned == 182
        assert resp.total_lines == 182
        assert resp.content.splitlines()[-1] == "line182"

    @pytest.mark.asyncio
    async def test_total_lines_reports_extent_when_capped(self, tmp_path: Path) -> None:
        from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetRequest
        from parser_service.servicer import ParserServiceImpl

        src = tmp_path / "big.py"
        src.write_text("\n".join(f"line{i}" for i in range(1, 201)))
        svc = ParserServiceImpl()
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,),
        ):
            resp = await svc.read_source_snippet(ReadSourceSnippetRequest(
                project_path=str(tmp_path), file_path="big.py",
                start_line=1, loc=200, max_lines=30,
            ))
        assert resp.lines_returned == 30
        assert resp.total_lines == 200

    @pytest.mark.asyncio
    async def test_stale_loc_never_runs_past_eof(self, tmp_path: Path) -> None:
        """A loc written at analysis time may outlive the lines it counted."""
        from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetRequest
        from parser_service.servicer import ParserServiceImpl

        src = tmp_path / "shrunk.py"
        src.write_text("\n".join(f"line{i}" for i in range(1, 11)))
        svc = ParserServiceImpl()
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,),
        ):
            resp = await svc.read_source_snippet(ReadSourceSnippetRequest(
                project_path=str(tmp_path), file_path="shrunk.py",
                start_line=1, loc=500, max_lines=0,
            ))
        assert resp.lines_returned == 10
        assert resp.total_lines == 10

    @pytest.mark.asyncio
    async def test_ceiling_bounds_an_uncapped_read(self, tmp_path: Path) -> None:
        from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetRequest
        from parser_service.servicer import _MAX_SNIPPET_LINES, ParserServiceImpl

        src = tmp_path / "generated.py"
        src.write_text("\n".join(f"line{i}" for i in range(1, _MAX_SNIPPET_LINES + 101)))
        svc = ParserServiceImpl()
        with patch(
            "parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,),
        ):
            resp = await svc.read_source_snippet(ReadSourceSnippetRequest(
                project_path=str(tmp_path), file_path="generated.py",
                start_line=1, loc=0, max_lines=0,
            ))
        assert resp.lines_returned == _MAX_SNIPPET_LINES
        # The extent is still the truth — the caller can tell it was trimmed.
        assert resp.total_lines == _MAX_SNIPPET_LINES + 100
