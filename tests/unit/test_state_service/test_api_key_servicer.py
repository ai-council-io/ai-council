"""The API-key servicer: a revoke names its owner, says when it changed nothing, and a clean-up of
revoked keys reports how many it removed.

The repository is a stand-in; what its WHERE clauses match is pinned on PostgreSQL in
``tests/integration/test_api_keys_postgres.py``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import DeleteRevokedApiKeysRequest, RevokeApiKeyRequest
from state_service.api_key_storage import KeyRevocation
from state_service.servicer import StateServiceImpl

_UID = "11111111-1111-1111-1111-111111111111"
_KEY = "22222222-2222-2222-2222-222222222222"


def _servicer(outcome: KeyRevocation = KeyRevocation.REVOKED) -> tuple[StateServiceImpl, MagicMock]:
    repo = MagicMock()
    repo.revoke_api_key = AsyncMock(return_value=outcome)
    repo.delete_revoked_api_keys = AsyncMock(return_value=3)
    return StateServiceImpl(repo), repo


async def test_a_revoke_is_scoped_to_the_callers_own_key() -> None:
    servicer, repo = _servicer()
    resp = await servicer.revoke_api_key(RevokeApiKeyRequest(key_id=_KEY, user_id=_UID))
    repo.revoke_api_key.assert_awaited_once_with(_KEY, user_id=_UID)
    assert resp.already_revoked is False


async def test_a_revoke_without_an_owner_is_refused_before_the_store() -> None:
    servicer, repo = _servicer()
    with pytest.raises(grpclib.GRPCError) as exc:
        await servicer.revoke_api_key(RevokeApiKeyRequest(key_id=_KEY))
    assert exc.value.status is grpclib.const.Status.INVALID_ARGUMENT
    repo.revoke_api_key.assert_not_awaited()


@pytest.mark.parametrize("key_id", ["key-1", "", "revoked"])
async def test_a_key_id_that_is_no_uuid_is_not_found_without_asking_the_store(key_id: str) -> None:
    servicer, repo = _servicer()
    with pytest.raises(grpclib.GRPCError) as exc:
        await servicer.revoke_api_key(RevokeApiKeyRequest(key_id=key_id, user_id=_UID))
    assert exc.value.status is grpclib.const.Status.NOT_FOUND
    repo.revoke_api_key.assert_not_awaited()


async def test_a_key_that_is_not_the_callers_is_not_found() -> None:
    servicer, _repo = _servicer(KeyRevocation.NOT_FOUND)
    with pytest.raises(grpclib.GRPCError) as exc:
        await servicer.revoke_api_key(RevokeApiKeyRequest(key_id=_KEY, user_id=_UID))
    assert exc.value.status is grpclib.const.Status.NOT_FOUND


async def test_a_second_revoke_says_it_changed_nothing() -> None:
    servicer, _repo = _servicer(KeyRevocation.ALREADY_REVOKED)
    resp = await servicer.revoke_api_key(RevokeApiKeyRequest(key_id=_KEY, user_id=_UID))
    assert resp.already_revoked is True


async def test_the_clean_up_reports_what_the_store_removed() -> None:
    servicer, repo = _servicer()
    resp = await servicer.delete_revoked_api_keys(DeleteRevokedApiKeysRequest(user_id=_UID))
    repo.delete_revoked_api_keys.assert_awaited_once_with(_UID)
    assert resp.deleted == 3


async def test_the_clean_up_without_an_owner_is_refused_before_the_store() -> None:
    servicer, repo = _servicer()
    with pytest.raises(grpclib.GRPCError) as exc:
        await servicer.delete_revoked_api_keys(DeleteRevokedApiKeysRequest())
    assert exc.value.status is grpclib.const.Status.INVALID_ARGUMENT
    repo.delete_revoked_api_keys.assert_not_awaited()
