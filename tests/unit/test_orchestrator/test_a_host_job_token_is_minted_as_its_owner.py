"""The owner token a host job carries is minted in-stack, as the person it acts for (ADR-055)."""

from __future__ import annotations

import jwt
import pytest
from orchestrator_service.activities.host_job_token import mint_ingest_token
from orchestrator_service.config import settings

_SECRET = "deployment-jwt-secret-at-least-32-bytes!!"


@pytest.mark.asyncio
async def test_mint_ingest_token_carries_owner_claims(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # In-stack minting AS the person the job acts for — the host worker never
    # holds the secret, it gets this ready token.
    monkeypatch.setattr(settings, "jwt_secret", _SECRET)
    tok = await mint_ingest_token("owner-9", "admin", "comp-7")
    claims = jwt.decode(tok, _SECRET, algorithms=["HS256"])
    assert claims["sub"] == "owner-9"
    assert claims["role"] == "admin"
    assert claims["company_id"] == "comp-7"
    assert claims["type"] == "session"
    # Same posture as the ticket distiller: host-side, staging directory, no hooks,
    # so no branch can ever be measured for it. See that minter's test for what an
    # unsatisfiable refusal was measured to make such an agent do.
    assert claims["treeless"] is True


@pytest.mark.asyncio
async def test_mint_ingest_token_empty_without_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No secret ⇒ empty token ⇒ the host job fails closed (never a silent
    # unauthenticated run).
    monkeypatch.setattr(settings, "jwt_secret", "")
    assert await mint_ingest_token("owner-9", "admin", "comp-7") == ""
