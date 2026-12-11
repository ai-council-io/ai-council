"""The reachability probe must not become an internal port scanner (AM-1.6.c-1).

A forge's probe (`probe_github`, and the one each forge's edition carries) exists to
answer "is there really a forge at the address you gave me?", and it answers by
fetching that address. The address
comes from the user (`forge_credential.base_url`, ADR-062), so without a check the
probe answers a different question very usefully: "is there anything listening
here, inside the server's network?" — with a distinguishable result per outcome
(200, 401, a connection error, a timeout).

The guard belongs before the request, not around its result: a refusal after the
fetch has already leaked the answer.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from forge_service import connection_test


def _resolver(mapping: dict[str, list[str]]):
    def resolve(host: str) -> list[str]:
        if host not in mapping:
            msg = f"unknown host {host}"
            raise OSError(msg)
        return mapping[host]

    return resolve


INTERNAL = _resolver({"neo4j": ["172.18.0.5"]})


@pytest.mark.asyncio
async def test_the_github_probe_is_guarded_too() -> None:
    """GitHub Enterprise takes a user-supplied api_base_url, so same exposure."""
    http = MagicMock()
    http.get = AsyncMock()

    result = await connection_test.probe_github(
        api_base_url="http://neo4j:7474",
        app_id="123",
        private_key_pem="not-a-real-key",
        http=http,
        resolver=INTERNAL,
    )

    assert not result.ok
    http.get.assert_not_awaited()
