"""The inventory is usable before the current schema and encryption keys are available."""
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import ListForgeDestinationsRequest
from sqlalchemy.ext.asyncio import AsyncSession
from state_service.forge_destinations import PAGE_SIZE
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl


@pytest.mark.asyncio
async def test_only_origins_and_page_boundaries_leave_storage() -> None:
    async def partitions(size: int) -> AsyncIterator[list[tuple[str, str | None]]]:
        assert size == PAGE_SIZE
        yield [("gitlab", "https://GIT.example:443/private-project"), ("github", None)]
        yield [("gitlab", None), ("gitlab", "https://private:secret@host.test")]
        yield [("bitbucket", "https://dc.example/?secret=secret"), ("secret", "http://secret")]

    factory = MagicMock()
    session = AsyncMock(spec=AsyncSession)
    factory.return_value.__aenter__.return_value = session
    session.scalar.return_value = True
    session.stream.return_value = MagicMock()
    session.stream.return_value.partitions.side_effect = partitions
    rpc = StateServiceImpl(StateRepository(factory))
    pages = [page async for page in rpc.list_forge_destinations(ListForgeDestinationsRequest())]
    assert [page.sequence for page in pages] == [1, 2, 3, 4]
    assert [page.last for page in pages] == [False, False, False, True]
    assert [d.origin for p in pages for d in p.destinations] == ["https://git.example"]
    assert {issue for p in pages for issue in p.issues} == {"legacy_gitlab", "invalid_address"}
    wire = b"".join(bytes(page) for page in pages)
    assert b"secret" not in wire and b"private" not in wire
    query = str(session.stream.call_args.args[0])
    assert "SELECT DISTINCT forge_credential.provider, forge_credential.base_url" in query
    assert "READ ONLY" in str(session.execute.call_args_list[0].args[0])
    assert "system_config.key" in str(session.scalar.call_args.args[0])
    for column in ("value_enc", "user_id", "client_id", "secret", "token"):
        assert column not in query + str(session.scalar.call_args.args[0])
