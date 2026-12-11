"""The stored-connection reader tells "no row" from "could not read the row".

Before this reader existed, ``_fetch_runtime_sources`` swallowed every gRPC error
with ``except Exception: continue``, so a state-service that was restarting, or a
deployment whose encryption key could not decrypt the row, read exactly like a
deployment with no SonarQube connection at all. Two consumers act on that answer
and both act destructively on the wrong one: the pipeline silently skips the
external source (a green analysis with no findings), and the provisioner would
write a fresh connection over one it merely failed to read — including an
external SonarQube it must never touch.

Every test below drives the real reader against a fetch whose answers are the
state-service's own shapes (``GetSystemConfigResponse``, ``GRPCError``). The rule is
shared by analysis-worker and scan-service; each only supplies the fetch.
"""

from __future__ import annotations

import json

import pytest
from ai_council_plugins.providers.connection_store import (
    ConnectionStoreUnavailableError,
    ReadOutcome,
    read_source_connection,
    require_readable,
    usable_configs,
)
from ai_council_proto.ai_council.state.v1 import GetSystemConfigResponse
from grpclib import GRPCError, Status

_VALUE = json.dumps({
    "url": "http://sonarqube:9000",
    "token": "squ_secret",
    "edition": "community",
    "scan_self": True,
})


class _Stub:
    """A state-service answering ``GetSystemConfig`` with a scripted outcome."""

    def __init__(self, *outcomes: object) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0
        self.keys: list[str] = []

    async def fetch(self, key: str) -> GetSystemConfigResponse:
        self.calls += 1
        self.keys.append(key)
        outcome = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(outcome, BaseException):
            raise outcome
        assert isinstance(outcome, GetSystemConfigResponse)
        return outcome


async def test_a_stored_connection_is_found_and_parsed() -> None:
    stub = _Stub(GetSystemConfigResponse(found=True, value=_VALUE))

    stored = await read_source_connection("sonarqube", fetch=stub.fetch)

    assert stored.outcome is ReadOutcome.FOUND
    assert stored.config is not None
    assert stored.config.url == "http://sonarqube:9000"
    assert stored.config.token == "squ_secret"
    assert stored.config.scan_self is True
    assert stored.fingerprint, "a found row must carry a fingerprint to detect a concurrent edit"


async def test_no_row_is_absent() -> None:
    stored = await read_source_connection(
        "sonarqube", fetch=_Stub(GetSystemConfigResponse(found=False)).fetch)

    assert stored.outcome is ReadOutcome.ABSENT
    assert stored.config is None


async def test_an_unreachable_store_is_unreadable_not_absent() -> None:
    # Retries are part of the reader; the stub keeps failing on every attempt.
    stub = _Stub(GRPCError(Status.UNAVAILABLE, "connection refused"))

    stored = await read_source_connection("sonarqube", fetch=stub.fetch)

    assert stored.outcome is ReadOutcome.UNREADABLE
    assert stored.transient is True, "a peer that did not answer may answer later"
    assert "connection refused" in stored.detail
    assert stub.calls > 1, "a transient UNAVAILABLE deserves a retry before it is reported"


async def test_a_row_the_key_cannot_decrypt_is_unreadable_not_absent() -> None:
    stub = _Stub(GRPCError(
        Status.FAILED_PRECONDITION,
        "system_config[analysis_source.sonarqube] decryption failed: InvalidToken",
    ))

    stored = await read_source_connection("sonarqube", fetch=stub.fetch)

    assert stored.outcome is ReadOutcome.UNREADABLE
    assert stored.transient is False, "an undecryptable row does not heal by waiting"
    assert "decryption failed" in stored.detail
    assert stub.calls == 1, "a client-fault status is an answer, not a blip — no retry"


@pytest.mark.parametrize("value", [
    "not json",
    json.dumps(["a", "list"]),
    json.dumps({"url": "http://sonarqube:9000"}),  # no token
])
async def test_a_row_that_does_not_parse_is_malformed(value: str) -> None:
    stored = await read_source_connection(
        "sonarqube", fetch=_Stub(GetSystemConfigResponse(found=True, value=value)).fetch)

    assert stored.outcome is ReadOutcome.MALFORMED
    assert stored.config is None
    assert stored.fingerprint, "a malformed row still exists and can change under us"
    assert "squ_" not in stored.detail


async def test_the_detail_never_carries_the_secret() -> None:
    stored = await read_source_connection(
        "sonarqube", fetch=_Stub(GetSystemConfigResponse(found=True, value=_VALUE)).fetch)

    assert "squ_secret" not in stored.detail
    assert "squ_secret" not in repr(stored.fingerprint)


async def test_require_readable_refuses_when_any_row_is_unreadable() -> None:
    good = await read_source_connection(
        "sonarqube", fetch=_Stub(GetSystemConfigResponse(found=False)).fetch)
    bad = await read_source_connection(
        "other", fetch=_Stub(GRPCError(Status.FAILED_PRECONDITION, "no keys")).fetch)

    with pytest.raises(ConnectionStoreUnavailableError) as raised:
        require_readable([good, bad])

    assert "other" in str(raised.value)
    assert "no keys" in str(raised.value)


async def test_the_reader_asks_for_the_sources_own_key() -> None:
    stub = _Stub(GetSystemConfigResponse(found=False))

    await read_source_connection("sonarqube", fetch=stub.fetch)

    assert stub.keys == ["analysis_source.sonarqube"]


async def test_usable_configs_skips_malformed_and_keeps_found() -> None:
    found = await read_source_connection(
        "sonarqube", fetch=_Stub(GetSystemConfigResponse(found=True, value=_VALUE)).fetch)
    malformed = await read_source_connection(
        "other", fetch=_Stub(GetSystemConfigResponse(found=True, value="nope")).fetch)

    configs = usable_configs([found, malformed])

    assert [c.source_id for c in configs] == ["sonarqube"]


async def test_usable_configs_refuses_an_unreadable_store() -> None:
    bad = await read_source_connection(
        "sonarqube", fetch=_Stub(GRPCError(Status.UNAVAILABLE, "down")).fetch)

    with pytest.raises(ConnectionStoreUnavailableError):
        usable_configs([bad])


async def test_require_readable_passes_absent_and_malformed_through() -> None:
    absent = await read_source_connection(
        "sonarqube", fetch=_Stub(GetSystemConfigResponse(found=False)).fetch)
    malformed = await read_source_connection(
        "other", fetch=_Stub(GetSystemConfigResponse(found=True, value="nope")).fetch)

    assert require_readable([absent, malformed]) == [absent, malformed]
