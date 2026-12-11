"""A source snippet parser-service cannot read is refused with a status and a sentence, never an empty success.

Until 2026-11-19 every reason a snippet could not be read — a path outside the mounts, a file gone
from disk, a read error, an entity starting past the end of a changed file — answered
``content=""``, the same bytes as an empty file. The gateway turned that into ``source_snippet:
null`` and the Code screen into a missing "Source" card, so a person could not tell a defect from
a file with nothing to show (`knowledge/note/5856b95a1f65499b983143f4b5a8c57d`).

None of these refusals is parser-service failing: each is a client-fault status, so a project
whose files moved cannot open the gateway's breaker on the parser channel and take code search
down with it.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.parser.v1 import ReadSourceSnippetRequest
from ai_council_shared.grpc_client import is_upstream_fault
from grpclib import GRPCError, Status
from parser_service.servicer import ParserServiceImpl


async def _read(root: Path, file_path: str, *, start_line: int = 1, roots: tuple[Path, ...] | None = None):  # noqa: ANN202
    with patch("parser_service.servicer._ALLOWED_FILE_ROOTS", roots if roots is not None else (root,)):
        return await ParserServiceImpl().read_source_snippet(ReadSourceSnippetRequest(
            project_path=str(root), file_path=file_path, start_line=start_line, loc=0, max_lines=0,
        ))


async def _refusal(root: Path, file_path: str, **kwargs: object) -> GRPCError:
    with pytest.raises(GRPCError) as refused:
        await _read(root, file_path, **kwargs)  # type: ignore[arg-type]
    assert not is_upstream_fault(refused.value), "a file's state must not open the gateway's parser breaker"
    return refused.value


@pytest.mark.asyncio
async def test_an_empty_file_is_read_as_empty_not_refused(tmp_path: Path) -> None:
    # The control: an empty file is a true answer, and the only one that may carry no text.
    (tmp_path / "empty.py").write_text("")

    resp = await _read(tmp_path, "empty.py")

    assert (resp.content, resp.lines_returned, resp.total_lines) == ("", 0, 0)


@pytest.mark.asyncio
async def test_a_file_gone_from_disk_is_not_found_and_named(tmp_path: Path) -> None:
    refused = await _refusal(tmp_path, "pkg/gone.py")

    assert refused.status is Status.NOT_FOUND
    assert "pkg/gone.py" in str(refused.message)
    assert "not on disk" in str(refused.message)


@pytest.mark.asyncio
async def test_a_path_outside_the_mounts_is_denied_and_names_them(tmp_path: Path) -> None:
    (tmp_path / "x.py").write_text("print(1)\n")

    refused = await _refusal(tmp_path, "x.py", roots=(tmp_path / "elsewhere",))

    assert refused.status is Status.PERMISSION_DENIED
    assert str(tmp_path / "elsewhere") in str(refused.message)


@pytest.mark.asyncio
async def test_an_entity_past_the_end_of_a_changed_file_says_so(tmp_path: Path) -> None:
    (tmp_path / "short.py").write_text("a = 1\nb = 2\n")

    refused = await _refusal(tmp_path, "short.py", start_line=40)

    assert refused.status is Status.FAILED_PRECONDITION
    message = str(refused.message)
    assert "line 40" in message and "2 lines" in message


@pytest.mark.asyncio
async def test_a_file_that_cannot_be_read_names_the_error(tmp_path: Path) -> None:
    (tmp_path / "locked.py").write_text("secret = 1\n")

    with patch.object(Path, "read_text", side_effect=PermissionError(13, "Permission denied")):
        refused = await _refusal(tmp_path, "locked.py")

    assert refused.status is Status.FAILED_PRECONDITION
    assert "Permission denied" in str(refused.message)
