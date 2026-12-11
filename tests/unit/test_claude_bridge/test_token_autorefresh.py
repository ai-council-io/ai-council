"""Tests for on-demand OAuth token refresh before a turn (401-after-idle fix).

``ClaudeCodeRunner._ensure_oauth_token_fresh`` must:
  * no-op when the token is healthy (one file read, no subprocess);
  * no-op in API-key mode (no ``claudeAiOauth`` block) or when the creds
    file is absent / when the feature flag is off;
  * when the token is expired, DRIVE a throwaway ``claude --print`` (retried
    up to ``claude_token_refresh_max_attempts``, since the trigger is racy)
    until the credentials file's ``expiresAt`` advances.

These cover the decision + polling logic deterministically; the actual
Claude-CLI refresh behaviour is exercised at runtime (and recorded in the
``auth-retry-guard`` knowledge saga).
"""

from __future__ import annotations

import asyncio
import io
import json
import socket
import time
import urllib.error
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from claude_bridge import claude_code_runner
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings


def _write_creds(path: Path, expires_at_ms: int | None) -> None:
    """Write a creds file. ``None`` → API-key-shaped (no ``claudeAiOauth``)."""
    if expires_at_ms is None:
        path.write_text(json.dumps({"someApiKeyState": True}))
    else:
        path.write_text(json.dumps({"claudeAiOauth": {"expiresAt": expires_at_ms}}))


def _settings(creds: Path, **over: object) -> BridgeSettings:
    over.setdefault("claude_token_refresh_wait_seconds", 5)
    return BridgeSettings(claude_credentials_path=str(creds), **over)  # type: ignore[arg-type]


async def test_healthy_token_is_noop(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_creds(creds, int((time.time() + 3600) * 1000))  # 1h ahead
    runner = ClaudeCodeRunner(_settings(creds))
    with patch.object(asyncio, "create_subprocess_exec", new=AsyncMock()) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    spawn.assert_not_called()


async def test_api_key_mode_is_noop(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_creds(creds, None)  # no claudeAiOauth block
    runner = ClaudeCodeRunner(_settings(creds))
    with patch.object(asyncio, "create_subprocess_exec", new=AsyncMock()) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    spawn.assert_not_called()


async def test_missing_creds_file_is_noop(tmp_path: Path) -> None:
    creds = tmp_path / ".does-not-exist.json"
    runner = ClaudeCodeRunner(_settings(creds))
    with patch.object(asyncio, "create_subprocess_exec", new=AsyncMock()) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    spawn.assert_not_called()


async def test_disabled_flag_is_noop_even_when_expired(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_creds(creds, int((time.time() - 3600) * 1000))  # expired
    runner = ClaudeCodeRunner(
        _settings(creds, claude_token_autorefresh_enabled=False),
    )
    with patch.object(asyncio, "create_subprocess_exec", new=AsyncMock()) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    spawn.assert_not_called()


async def test_expired_token_triggers_refresh_and_returns_when_landed(
    tmp_path: Path,
) -> None:
    creds = tmp_path / ".credentials.json"
    # Refresh token present (recoverable) but direct endpoint disabled → the
    # flow reaches the ``claude --print`` probe loop.
    _write_oauth_creds(
        creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-old",
    )
    runner = ClaudeCodeRunner(_settings(creds, claude_token_direct_refresh_enabled=False))

    # Fake `claude --print` whose completion writes a fresh token, mimicking
    # the CLI's OAuth refresh landing on the credentials file.
    def _land_refresh() -> int:
        _write_creds(creds, int((time.time() + 8 * 3600) * 1000))
        return 0

    proc = MagicMock()
    proc.returncode = 0
    proc.wait = AsyncMock(side_effect=_land_refresh)

    with patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
    ) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")

    spawn.assert_called_once()
    # The throwaway invocation is `claude --print ok ...` — assert it is the warm
    # call, not a real turn (no --output-format stream-json / --mcp-config).
    args = spawn.call_args.args
    assert args[0] == runner._settings.claude_binary
    assert "--print" in args
    assert "--output-format" not in args
    # Token is fresh again.
    assert runner._oauth_expires_at_ms() > int(time.time() * 1000)


async def test_expired_but_refresh_never_lands_still_returns(tmp_path: Path) -> None:
    """If the refresh never writes a new token, the method must still return
    within the wait budget (the post-turn 401 retry is the backstop)."""
    creds = tmp_path / ".credentials.json"
    # Refresh token present (recoverable) but it never lands; direct endpoint
    # disabled so the probe loop is the path under test.
    _write_oauth_creds(
        creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-old",
    )
    runner = ClaudeCodeRunner(
        _settings(
            creds, claude_token_refresh_wait_seconds=2,
            claude_token_direct_refresh_enabled=False,
        ),
    )

    proc = MagicMock()
    proc.returncode = 0
    proc.wait = AsyncMock(return_value=0)  # refresh does NOT land

    t0 = time.time()
    with patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
    ):
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    # Returned, and respected the (short) wait budget rather than hanging.
    assert time.time() - t0 < 10


async def test_retries_probe_until_refresh_lands(tmp_path: Path) -> None:
    """The trigger is racy — a probe may not refresh. The loop must retry
    the probe until ``expiresAt`` advances (here: only the 2nd probe lands)."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(
        creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-old",
    )
    runner = ClaudeCodeRunner(
        _settings(
            creds, claude_token_refresh_max_attempts=4,
            claude_token_direct_refresh_enabled=False,
        ),
    )
    calls = {"n": 0}

    def _land_on_second() -> int:
        calls["n"] += 1
        if calls["n"] >= 2:  # refresh lands only on the 2nd probe
            _write_creds(creds, int((time.time() + 8 * 3600) * 1000))
        return 0

    proc = MagicMock()
    proc.returncode = 0
    proc.wait = AsyncMock(side_effect=_land_on_second)

    with patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
    ) as spawn, patch.object(asyncio, "sleep", new=AsyncMock()):
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")

    assert spawn.call_count == 2  # retried once, then landed
    assert runner._oauth_expires_at_ms() > int(time.time() * 1000)


async def test_gives_up_after_max_attempts(tmp_path: Path) -> None:
    """If the refresh never lands, the loop spends at most
    ``claude_token_refresh_max_attempts`` probes, then returns (the
    post-turn 401 retry is the backstop)."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(
        creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-old",
    )
    runner = ClaudeCodeRunner(
        _settings(
            creds,
            claude_token_refresh_wait_seconds=60,  # attempts bound it, not the budget
            claude_token_refresh_max_attempts=3,
            claude_token_direct_refresh_enabled=False,
        ),
    )
    proc = MagicMock()
    proc.returncode = 0
    proc.wait = AsyncMock(return_value=0)  # never lands

    with patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
    ) as spawn, patch.object(asyncio, "sleep", new=AsyncMock()):
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")

    assert spawn.call_count == 3  # capped at max_attempts


async def test_probe_uses_real_prompt_not_bare_ok(tmp_path: Path) -> None:
    """The probe prompt must force a real completion: a bare ``ok`` can be
    short-circuited to a canned greeting with no API call → no refresh."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(
        creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-old",
    )
    runner = ClaudeCodeRunner(_settings(creds, claude_token_direct_refresh_enabled=False))

    def _land() -> int:
        _write_creds(creds, int((time.time() + 8 * 3600) * 1000))
        return 0

    proc = MagicMock()
    proc.returncode = 0
    proc.wait = AsyncMock(side_effect=_land)

    with patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
    ) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")

    # args: (binary, "--print", PROMPT, "--model", model)
    prompt = spawn.call_args.args[2]
    assert prompt != "ok"
    assert "ready" in prompt.lower()


# --------------------------------------------------------------------------- #
# Direct OAuth refresh (the ROBUST path: hit Anthropic's token endpoint        #
# directly, no `claude` subprocess).                                          #
# --------------------------------------------------------------------------- #


class _FakeHTTPResp:
    """Minimal context-manager stand-in for urllib.request.urlopen()."""

    def __init__(self, payload: dict) -> None:
        self._b = json.dumps(payload).encode()

    def read(self) -> bytes:
        return self._b

    def __enter__(self) -> _FakeHTTPResp:
        return self

    def __exit__(self, *_a: object) -> bool:
        return False


def _write_oauth_creds(
    path: Path, *, expires_at_ms: int, refresh_token: str = "rt-123",
    access_token: str = "at-old",
) -> None:
    path.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": access_token,
        "refreshToken": refresh_token,
        "expiresAt": expires_at_ms,
        "scopes": ["user:inference"],
        "subscriptionType": "max",
    }}))


async def test_direct_refresh_writes_new_token(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-old")
    runner = ClaudeCodeRunner(_settings(creds))
    resp = {"access_token": "at-new", "refresh_token": "rt-new", "expires_in": 28800}
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen", return_value=_FakeHTTPResp(resp)):
        ok = await runner._refresh_oauth_token_directly()
    assert ok is True
    block = json.loads(creds.read_text())["claudeAiOauth"]
    assert block["accessToken"] == "at-new"
    assert block["refreshToken"] == "rt-new"  # rotated refresh token persisted
    assert block["expiresAt"] > int(time.time() * 1000)
    assert block["subscriptionType"] == "max"  # untouched fields preserved
    assert oct(creds.stat().st_mode)[-3:] == "600"  # creds stay private


async def test_direct_refresh_sends_non_python_user_agent(tmp_path: Path) -> None:
    """Cloudflare blocks the default Python-urllib UA (Error 1010) — the
    request MUST carry an ordinary User-Agent."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=int((time.time() - 3600) * 1000))
    runner = ClaudeCodeRunner(_settings(creds))
    resp = {"access_token": "at-new", "expires_in": 100}
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen", return_value=_FakeHTTPResp(resp)) as up:
        await runner._refresh_oauth_token_directly()
    req = up.call_args.args[0]
    ua = req.get_header("User-agent")
    assert ua
    assert "python-urllib" not in ua.lower()


async def test_direct_refresh_http_error_returns_false_and_keeps_creds(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=111, refresh_token="rt-old", access_token="at-keep")
    runner = ClaudeCodeRunner(_settings(creds))
    err = urllib.error.HTTPError("u", 429, "rate", {}, io.BytesIO(b'{"error":"rate_limit"}'))  # type: ignore[arg-type]
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen", side_effect=err):
        ok = await runner._refresh_oauth_token_directly()
    assert ok is False
    assert json.loads(creds.read_text())["claudeAiOauth"]["accessToken"] == "at-keep"


async def test_direct_refresh_no_refresh_token_makes_no_http_call(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_creds(creds, int((time.time() - 3600) * 1000))  # no refreshToken in block
    runner = ClaudeCodeRunner(_settings(creds))
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen") as up:
        ok = await runner._refresh_oauth_token_directly()
    assert ok is False
    up.assert_not_called()


async def test_direct_refresh_disabled_makes_no_http_call(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=111)
    runner = ClaudeCodeRunner(_settings(creds, claude_token_direct_refresh_enabled=False))
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen") as up:
        ok = await runner._refresh_oauth_token_directly()
    assert ok is False
    up.assert_not_called()


async def test_ensure_uses_direct_refresh_and_skips_cli_probe(tmp_path: Path) -> None:
    """When the direct endpoint refreshes the token, no ``claude``
    subprocess is spawned at all."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-old")
    runner = ClaudeCodeRunner(_settings(creds))
    resp = {"access_token": "at-new", "refresh_token": "rt-new", "expires_in": 28800}
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen", return_value=_FakeHTTPResp(resp)), patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(),
    ) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    spawn.assert_not_called()
    assert runner._oauth_expires_at_ms() > int(time.time() * 1000)


async def test_ensure_falls_back_to_cli_probe_when_direct_refresh_fails(tmp_path: Path) -> None:
    """Refresh token present (recoverable) but the direct endpoint errors ⇒
    fall back to the ``claude --print`` probe loop."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(
        creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-old",
    )
    runner = ClaudeCodeRunner(_settings(creds, claude_token_refresh_wait_seconds=2))
    proc = MagicMock()
    proc.returncode = 0
    proc.wait = AsyncMock(return_value=0)
    err = urllib.error.HTTPError("u", 500, "boom", {}, io.BytesIO(b"{}"))  # type: ignore[arg-type]
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen", side_effect=err), patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
    ) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    spawn.assert_called()  # direct refresh failed → fell back to the CLI probe


async def test_ensure_no_refresh_token_signals_reauth_and_does_no_work(tmp_path: Path) -> None:
    """Expired token with NO refresh token is UNRECOVERABLE headless: neither
    the direct endpoint nor a ``claude --print`` probe can mint a token from
    nothing. The runner must NOT burn the refresh budget — it returns fast
    without an HTTP call or a subprocess (the error log is the operator signal)."""
    creds = tmp_path / ".credentials.json"
    _write_creds(creds, int((time.time() - 3600) * 1000))  # expired, no refreshToken
    runner = ClaudeCodeRunner(_settings(creds))
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen") as up, patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(),
    ) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    up.assert_not_called()  # no direct-endpoint HTTP call
    spawn.assert_not_called()  # no futile CLI probe


async def test_ensure_empty_refresh_token_is_unrecoverable(tmp_path: Path) -> None:
    """An EMPTY-string refresh token (left by a failed refresh) is treated the
    same as missing — unrecoverable, no futile probe."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(
        creds, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="",
    )
    runner = ClaudeCodeRunner(_settings(creds))
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen") as up, patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(),
    ) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    up.assert_not_called()
    spawn.assert_not_called()


# --------------------------------------------------------------------------- #
# IPv4 pinning for the direct refresh (replaces the old global                #
# ``socket.getaddrinfo`` monkeypatch that could break DNS for the whole       #
# bridge process when two refreshes overlapped).                              #
# --------------------------------------------------------------------------- #


def test_ipv4_create_connection_pins_af_inet() -> None:
    """The connection helper resolves A records only (``AF_INET``) and dials
    the resulting IPv4 socket — the connection-scoped replacement for the old
    process-global resolver patch."""
    captured: dict[str, object] = {}
    fake_sock = MagicMock()

    def _fake_getaddrinfo(
        host: str, port: int, family: int, socktype: int,
    ) -> list[tuple[int, int, int, str, tuple[str, int]]]:
        captured["family"] = family
        captured["socktype"] = socktype
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.2.3.4", port))]

    with patch("socket.getaddrinfo", side_effect=_fake_getaddrinfo), patch(
        "socket.socket", return_value=fake_sock,
    ):
        sock = claude_code_runner._ipv4_create_connection(
            ("platform.claude.com", 443), timeout=2.5,
        )

    assert captured["family"] == socket.AF_INET
    assert sock is fake_sock
    fake_sock.settimeout.assert_called_once_with(2.5)
    fake_sock.connect.assert_called_once_with(("1.2.3.4", 443))


async def test_direct_refresh_routes_through_ipv4_opener(tmp_path: Path) -> None:
    """The direct refresh goes through the IPv4-pinned opener, never the
    process-global ``urllib.request.urlopen`` (which would try the
    unreachable IPv6 route on a v4-only VM)."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=int((time.time() - 3600) * 1000))
    runner = ClaudeCodeRunner(_settings(creds))
    resp = {"access_token": "at-new", "expires_in": 100}
    with patch.object(
        claude_code_runner, "_ipv4_urlopen", return_value=_FakeHTTPResp(resp),
    ) as opener, patch("urllib.request.urlopen") as raw:
        ok = await runner._refresh_oauth_token_directly()
    assert ok is True
    opener.assert_called_once()
    raw.assert_not_called()


async def test_concurrent_direct_refresh_keeps_global_getaddrinfo_intact(
    tmp_path: Path,
) -> None:
    """Regression: the old impl saved/restored the process-global
    ``socket.getaddrinfo`` around each POST.  Two overlapping refreshes
    restored in the wrong order and leaked the IPv4 override permanently —
    pinning the whole bridge process to IPv4 and breaking DNS for every other
    in-process resolver until restart.  The connection-level fix must leave
    the global resolver untouched."""
    original_gai = socket.getaddrinfo
    creds_a = tmp_path / "a.json"
    creds_b = tmp_path / "b.json"
    _write_oauth_creds(
        creds_a, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-a",
    )
    _write_oauth_creds(
        creds_b, expires_at_ms=int((time.time() - 3600) * 1000), refresh_token="rt-b",
    )
    runner_a = ClaudeCodeRunner(_settings(creds_a))
    runner_b = ClaudeCodeRunner(_settings(creds_b))
    resp = {"access_token": "at-new", "expires_in": 100}
    calls = {"n": 0}

    def _slow_open(req: object, *, timeout: float) -> _FakeHTTPResp:  # noqa: ARG001
        calls["n"] += 1
        time.sleep(0.02)  # widen the overlap window between the two threads
        return _FakeHTTPResp(resp)

    with patch.object(claude_code_runner, "_ipv4_urlopen", side_effect=_slow_open):
        results = await asyncio.gather(
            runner_a._refresh_oauth_token_directly(),
            runner_b._refresh_oauth_token_directly(),
        )

    assert results == [True, True]
    assert calls["n"] == 2
    assert socket.getaddrinfo is original_gai  # global resolver never mutated


# --- a refresh the OAuth server REFUSED is a verdict, not a transient -------- #
# Prod 2026-09-18: the direct refresh got
#   400 {"error": "invalid_grant", "error_description": "Refresh token expired"}
# and the bridge still ran three `claude --print` probes (34 s of the person's
# turn). Measured the same day on claude 2.1.276: a CLI that is refused the same
# way CLEARS both tokens in the credentials file — so the probes could never help,
# and they are what turned an expired sign-in into a wiped one.

_REFUSED = b'{"error": "invalid_grant", "error_description": "Refresh token expired"}'


async def test_a_refused_refresh_token_spawns_no_probe_and_is_named(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(
        creds, expires_at_ms=int((time.time() - 600) * 1000),
        refresh_token="rt-dead", access_token="at-old",
    )
    runner = ClaudeCodeRunner(_settings(creds))
    err = urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(_REFUSED))  # type: ignore[arg-type]
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen", side_effect=err), patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(),
    ) as spawn:
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    spawn.assert_not_called()
    assert "Refresh token expired" in runner.signin_problem()
    # Nothing written: the file is the CLI's, and the bridge had no new token.
    assert json.loads(creds.read_text())["claudeAiOauth"]["refreshToken"] == "rt-dead"


async def test_a_refusal_is_forgotten_once_the_sign_in_works_again(tmp_path: Path) -> None:
    """The verdict belongs to the attempt that produced it. After an administrator
    signs in again the next turn finds a healthy token — and must stop blaming a
    refresh token that no longer exists."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=int((time.time() - 600) * 1000), refresh_token="rt-dead")
    runner = ClaudeCodeRunner(_settings(creds))
    err = urllib.error.HTTPError("u", 400, "Bad Request", {}, io.BytesIO(_REFUSED))  # type: ignore[arg-type]
    with patch("claude_bridge.claude_code_runner._ipv4_urlopen", side_effect=err):
        await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    assert runner.signin_problem()

    _write_oauth_creds(creds, expires_at_ms=int((time.time() + 8 * 3600) * 1000), refresh_token="rt-new")
    await runner._ensure_oauth_token_fresh("claude-sonnet-5")
    assert runner.signin_problem() == ""


async def test_a_signin_the_cli_cleared_is_named_by_the_runner(tmp_path: Path) -> None:
    """The steady state after the refusal: the CLI has emptied both tokens. The
    runner reads it from the file (``oauth_health``), not from memory — a bridge
    restarted since the refusal must still know."""
    creds = tmp_path / ".credentials.json"
    creds.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "", "refreshToken": "", "expiresAt": 0,
    }}))
    runner = ClaudeCodeRunner(_settings(creds))
    assert "no access token and no refresh token" in runner.signin_problem()
