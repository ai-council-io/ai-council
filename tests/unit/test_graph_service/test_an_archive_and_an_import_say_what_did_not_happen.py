"""Two receipts that report a thing NOT done, and say so: unarchiving a live entry, and an import whose linking failed.

`unarchive_knowledge` on an entry that carries no archive stamp undid nothing, and its receipt says
`already_live` rather than `unarchived` — the same honest no-op `restore_knowledge` gives a live
entry (`tests/unit/test_contracts/test_a_refused_knowledge_write_says_so.py` pins that one, not
this one). And when the linker raises for an imported entry, the entry is written and the receipt
names why it holds no edges; `test_an_imported_entry_reaches_the_files_it_cites.py` pins how that
cause is joined with the citation's, not that `_link_imported` produces it.

What this does not see: the Cypher of either statement — the repository double answers whatever
is asked, so whether the archive stamp is really removed is held by the store.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.knowledge import archive as knowledge_archive
from graph_service.domain.knowledge import imports as knowledge_imports
from graph_service.domain.knowledge import queries as knowledge_queries

PID = "11111111-1111-1111-1111-111111111111"
FQN = f"{PID}::knowledge/note/0123456789abcdef0123456789abcdef"


class _Repo:
    """Finds the entry; the unarchive statement answers `unarchived_rows`."""

    def __init__(self, unarchived_rows: list[dict[str, Any]]) -> None:
        self._unarchived_rows = unarchived_rows

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if cypher == knowledge_queries.UNARCHIVE_KNOWLEDGE_CYPHER:
            return self._unarchived_rows
        return [{"is_draft": None, "draft_owner_id": None, "decided": False}]


@pytest.mark.asyncio
async def test_unarchiving_a_live_entry_is_said_as_a_no_op() -> None:
    result = await knowledge_archive.unarchive_knowledge(_Repo([]), PID, FQN)  # type: ignore[arg-type]
    assert result == {"unarchived": False, "already_live": True, "fqn": FQN}


@pytest.mark.asyncio
async def test_unarchiving_an_archived_entry_says_it_did() -> None:
    result = await knowledge_archive.unarchive_knowledge(_Repo([{"fqn": FQN}]), PID, FQN)  # type: ignore[arg-type]
    assert result == {"unarchived": True, "fqn": FQN}


@pytest.mark.asyncio
async def test_an_import_whose_linking_failed_names_the_cause(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refusing_linker(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Neo4j is gone")

    monkeypatch.setattr(knowledge_imports, "_link_and_record", refusing_linker)
    receipt = await knowledge_imports._link_imported(  # noqa: SLF001
        _Repo([]), PID, {"final_fqn": FQN, "was_unchanged": False}, ["graph_service.x"], None,  # type: ignore[arg-type]
    )
    assert receipt["relinked"] is False
    assert receipt["link_count"] == 0
    assert "linking failed" in receipt["link_error"], receipt
    assert "Neo4j is gone" in receipt["link_error"], "the cause the linker gave must reach the receipt"
