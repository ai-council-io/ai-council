"""A correction appended past the indexed window is reported to the author who appended it.

The seam this pins is the one that has eaten keys here before: the verdict is computed in
graph-service, travels as JSON, and is rendered by the MCP tool. A test of either half alone
passes while the other half is missing, so both are exercised — the producer's key feeding
the renderer directly, never a literal dict written by hand to match.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from ai_council_shared.embedding_text import body_budget_for
from ai_council_shared.vector_collections import ARCHITECTURE_INSIGHTS


@pytest.fixture
def mock_repo() -> AsyncMock:
    return AsyncMock()


TITLE = "The pairing measure and what it separates"
LONG_HEAD = "The measured value is 15.3 %.\n" + "filler line\n" * 400


def _rows(content_title: str = TITLE, old: str = LONG_HEAD) -> list[list[dict[str, object]]]:
    return [
        [{
            "fqn": "p::knowledge/decision/x",
            "type": "decision",
            "title": content_title,
            "author_ids": "[]",
            "content": old,
        }],
        [{
            "fqn": "p::knowledge/decision/x",
            "type": "decision",
            "title": content_title,
            "tags": "[]",
        }],
        [{"linked": 3}],
    ]


async def _update(mock_repo: AsyncMock, new_body: str, old: str = LONG_HEAD) -> dict[str, object]:
    from graph_service.domain.knowledge.entries import update_knowledge

    mock_repo.query.side_effect = _rows(old=old)
    return await update_knowledge(
        mock_repo, "proj", "p::knowledge/decision/x", content=new_body,
    )


@pytest.mark.asyncio
async def test_the_producer_reports_the_offset_and_the_window(mock_repo: AsyncMock) -> None:
    new_body = LONG_HEAD + "\n## Correction\n\nThat cell does not reproduce.\n"

    result = await _update(mock_repo, new_body)

    placement = result["correction_placement"]
    assert isinstance(placement, dict)
    assert placement["at"] > len(LONG_HEAD)
    # The window is the indexer's, derived here the same way the advice derives it — and a
    # long title genuinely narrows it, which is why this is not a constant.
    assert placement["indexed_through"] == body_budget_for(
        ARCHITECTURE_INSIGHTS, TITLE, "type: decision",
    )
    assert "correction" in placement["markers"]


@pytest.mark.asyncio
async def test_an_ordinary_append_says_nothing(mock_repo: AsyncMock) -> None:
    """Control: the key is absent, so a renderer cannot print an empty warning."""
    result = await _update(mock_repo, LONG_HEAD + "\nAlso worth recording: it took 8 min.\n")

    assert "correction_placement" not in result


@pytest.mark.asyncio
async def test_the_renderer_prints_what_the_producer_emitted(mock_repo: AsyncMock) -> None:
    """The whole seam: producer's dict → renderer, with no hand-written stand-in."""
    from mcp_server.tools.knowledge_tool import _correction_placement_notice

    new_body = LONG_HEAD + "\n## Поправка\n\nЯчейка снята.\n"
    result = await _update(mock_repo, new_body)

    rendered = "\n".join(_correction_placement_notice(result))

    placement = result["correction_placement"]
    assert isinstance(placement, dict)
    assert f'at="{placement["at"]}"' in rendered
    assert f'indexed_through="{placement["indexed_through"]}"' in rendered
    assert "поправка" in rendered
    # It has to say what to DO, not merely that something is wrong — and name a road that does
    # not cost resending the body: an in-place replacement (2026-11-12).
    assert "update_knowledge(old_text=" in rendered


@pytest.mark.asyncio
async def test_the_renderer_is_silent_on_an_ordinary_update(mock_repo: AsyncMock) -> None:
    from mcp_server.tools.knowledge_tool import _correction_placement_notice

    result = await _update(mock_repo, LONG_HEAD + "\nAn ordinary addition.\n")

    assert _correction_placement_notice(result) == []


@pytest.mark.asyncio
async def test_the_store_path_carries_it_too(mock_repo: AsyncMock) -> None:
    """`store_knowledge` upserts by (title, type), so re-storing a body with a correction
    appended is the ORDINARY way a correction gets written here — and that path builds its
    own result dict, which is exactly how a computed key gets dropped on one road only."""
    from graph_service.domain.knowledge.entries import _upsert_existing_entry
    from graph_service.domain.knowledge.rows import _TitleLookup

    mock_repo.query.side_effect = [
        [{"was": len(LONG_HEAD)}],          # previous_length probe
        *_rows(),                            # the update_knowledge call inside
        [{"names": ["stable"]}],             # current branches
    ]

    result = await _upsert_existing_entry(
        mock_repo, "proj", "p::knowledge/decision/x",
        title=TITLE,
        entry_type="decision",
        content=LONG_HEAD + "\n## Correction\n\nRetracted — it does not reproduce.\n",
        fmt="markdown",
        tags=[],
        affected_patterns=[],
        author_ids=[],
        validator=None,
        applies_when="",
        rationale=None,
        found=_TitleLookup(),
    )

    placement = result["correction_placement"]
    assert isinstance(placement, dict)
    assert placement["at"] > len(LONG_HEAD)


@pytest.mark.asyncio
async def test_renaming_a_correction_heading_in_place_says_nothing(mock_repo: AsyncMock) -> None:
    """The producer's road for an in-place replacement: the body carried «## Поправка …» past the
    window before the edit, and the edit only renamed what follows the word."""
    old = LONG_HEAD + "\n## Поправка 2026-11-10: списки порядка\n\nтекст\n"
    new = old.replace("списки порядка", "что в ней осталось")

    result = await _update(mock_repo, new, old=old)

    assert "correction_placement" not in result
