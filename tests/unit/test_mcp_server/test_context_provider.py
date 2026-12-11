"""Unit tests for :class:`TelemetryContextProvider`."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

from mcp_server.telemetry.context import (
    TelemetryContextProvider,
)


def _patch_bearer(value: str | None):  # noqa: ANN202
    return patch("mcp_server.incoming.incoming_bearer", return_value=value)


def _patch_whoami(data: dict | None = None, *, raises: Exception | None = None):  # noqa: ANN202
    fake_client = AsyncMock()
    fake_client.whoami = AsyncMock(side_effect=raises, return_value=data)
    return patch("mcp_server.client.get_client", return_value=fake_client), fake_client


# ---------------------------------------------------------------------------
# Per-request identity resolution (forwarded bearer → gateway /whoami, cached)
# ---------------------------------------------------------------------------


async def test_resolve_identity_no_bearer_is_anonymous_and_skips_gateway():
    provider = TelemetryContextProvider()
    whoami_patch, fake = _patch_whoami({"user_id": "u"})
    with _patch_bearer(None), whoami_patch:
        identity = await provider.resolve_identity_cached()
    assert identity == (None, None, None)
    fake.whoami.assert_not_awaited()


async def test_resolve_identity_resolves_from_whoami():
    provider = TelemetryContextProvider()
    whoami_patch, _fake = _patch_whoami(
        {"user_id": "user-42", "user_email": "a@b.c", "company_id": "co-7"},
    )
    with _patch_bearer("aic_token"), whoami_patch:
        identity = await provider.resolve_identity_cached()
    assert identity == ("user-42", "a@b.c", "co-7")


async def test_resolve_identity_cache_hit_skips_second_gateway_call():
    provider = TelemetryContextProvider()
    whoami_patch, fake = _patch_whoami(
        {"user_id": "user-42", "user_email": "a@b.c", "company_id": "co-7"},
    )
    with _patch_bearer("aic_token"), whoami_patch:
        first = await provider.resolve_identity_cached()
        second = await provider.resolve_identity_cached()
    assert first == second == ("user-42", "a@b.c", "co-7")
    assert fake.whoami.await_count == 1  # second served from cache


async def test_resolve_identity_cache_key_is_hashed_not_raw_token():
    provider = TelemetryContextProvider()
    whoami_patch, _fake = _patch_whoami(
        {"user_id": "user-42", "user_email": "a@b.c", "company_id": "co-7"},
    )
    with _patch_bearer("aic_supersecret"), whoami_patch:
        await provider.resolve_identity_cached()
    assert provider._identity_cache  # populated
    assert all("aic_supersecret" not in key for key in provider._identity_cache)


async def test_resolve_identity_gateway_failure_is_anonymous():
    provider = TelemetryContextProvider()
    whoami_patch, _fake = _patch_whoami(raises=RuntimeError("gateway down"))
    with _patch_bearer("aic_token"), whoami_patch:
        identity = await provider.resolve_identity_cached()
    assert identity == (None, None, None)


def test_a_call_nobody_named_is_unattributed():
    """No session is reported as no session.

    This used to return a per-process hash — the worst granularity available: it
    merged every unidentified client on the machine into one "session", filled
    the sessions list with rows nobody made, and defeated `decide_link`'s
    ambiguity refusal (it dedupes candidates into a set, so one shared id reads
    as one unambiguous candidate and the link is written WRONG). A fabricated
    identity is worse than none.
    """
    provider = TelemetryContextProvider()
    assert provider.extract_session_id() == ""


def test_an_environment_variable_is_not_an_identity():
    """AI_COUNCIL_SESSION_ID was in the resolution order and nobody ever set it.

    It read as a supported way to name a session while being dead code, which is
    how "identity exists" stayed believable for a year. The spawner sets a
    header (ai_council_shared.mcp_config) — that is the one path.
    """
    import os
    os.environ["AI_COUNCIL_SESSION_ID"] = "from-env"
    try:
        assert TelemetryContextProvider().extract_session_id() == ""
    finally:
        del os.environ["AI_COUNCIL_SESSION_ID"]


def test_extract_session_id_custom_header_takes_priority(monkeypatch):
    """X-AI-Council-Session-ID header takes priority over mcp-session-id."""
    provider = TelemetryContextProvider()

    class FakeRequest:
        headers = {
            "X-AI-Council-Session-ID": "custom-sess",
            "mcp-session-id": "mcp-proto-sess",
        }

    assert provider.extract_session_id(FakeRequest()) == "custom-sess"


def test_extract_session_id_mcp_protocol_header(monkeypatch):
    """mcp-session-id header is used when the spawner named nothing.

    A legacy path now: protocol 2026-07-28 made requests self-contained and
    removed the transport session, so only an older client still sends this.
    """
    provider = TelemetryContextProvider()

    class FakeRequest:
        headers = {"mcp-session-id": "abc123def456"}

    assert provider.extract_session_id(FakeRequest()) == "abc123def456"


def test_extract_session_id_mcp_header_beats_env_var(monkeypatch):
    """mcp-session-id header takes priority over env var."""
    monkeypatch.setenv("AI_COUNCIL_SESSION_ID", "from-env")
    provider = TelemetryContextProvider()

    class FakeRequest:
        headers = {"mcp-session-id": "mcp-wins"}

    assert provider.extract_session_id(FakeRequest()) == "mcp-wins"


def test_a_request_with_no_session_header_is_unattributed():
    """The 2026-08-18 shape: a live request, a real user, and no session named.

    Protocol 2026-07-28 requests are self-contained, so this is now the ORDINARY
    case for any client whose spawner did not name the run — not an anomaly to
    paper over with an invented id.
    """
    provider = TelemetryContextProvider()

    class FakeRequest:
        headers: dict = {}

    assert provider.extract_session_id(FakeRequest()) == ""


def test_no_request_at_all_is_unattributed():
    provider = TelemetryContextProvider()
    assert provider.extract_session_id(None) == ""


def test_get_context_composes_fields():
    provider = TelemetryContextProvider(
        user_id="user-42",
        feature_flags={"x": "on"},
        mcp_profile="dev",
    )
    ctx = provider.get_context(session_id="sess-1")
    assert ctx.session_id == "sess-1"
    assert ctx.user_id == "user-42"
    # Outside a request no client named itself: nothing is invented (the server's own name
    # and version stood here until 2026-11-17 — knowledge/note/a209b92adb1b4e538b90c66135de8fa9).
    assert (ctx.client_name, ctx.client_version) == ("", "")
    assert ctx.active_feature_flags == {"x": "on"}
    assert ctx.mcp_profile == "dev"


def test_each_call_is_stamped_with_the_view_of_its_own_connection(monkeypatch):
    """Modes belong to connections (ADR-192). Stamped from a process-wide value, every row
    on production 2026-09-28..30 carried ONE agent's `review`, whoever made the call."""
    import mcp_server.incoming as incoming
    import mcp_server.mode_manager as mode_manager

    manager = mode_manager.ModeManager(
        _marker_registry=mode_manager.marker_registry(),
        _default_profile="dev",
        _contexts=mode_manager.load_modes_config()[0],
        _mode_configs=mode_manager.load_modes_config()[1],
        _protected_tools=frozenset({"switch_mode"}),
    )
    monkeypatch.setattr(mode_manager, "_mode_manager", manager)

    class _Connection:
        pass

    reviewing, narrowed, untouched = _Connection(), _Connection(), _Connection()
    manager.set_view(reviewing, manager.resolve(manager.default_view, modes=["review"]))
    manager.set_view(narrowed, manager.resolve(manager.default_view, context="ide-assistant"))

    provider = TelemetryContextProvider(mcp_profile="dev")
    stamped = {}
    for name, connection in (("reviewing", reviewing), ("narrowed", narrowed), ("untouched", untouched)):
        monkeypatch.setattr(incoming, "incoming_connection", lambda ctx=None, c=connection: c)
        ctx = provider.get_context(session_id=name)
        stamped[name] = (ctx.active_modes, ctx.mcp_profile)

    assert stamped == {
        "reviewing": (["review"], "dev"),
        "narrowed": ([], "review"),
        "untouched": ([], "dev"),
    }
