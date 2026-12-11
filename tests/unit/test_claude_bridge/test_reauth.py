"""Tests for the chat-link re-auth flow (interactive OAuth login surfaced in chat).

When the Claude OAuth token is UNRECOVERABLE headlessly (expired AND no refresh
token), ``ClaudeCodeRunner`` drives ``claude auth login``, relays its sign-in URL
to the UI as a ``question_raised`` card (``kind="reauth"``), awaits the code the
user pastes back, feeds it to the CLI's stdin, and lets the CLI mint fresh creds.
On success the failing turn continues (auto-resume); on failure a warning is
surfaced. See ``drive_chat_reauth`` / ``needs_reauth``.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from claude_bridge import claude_code_runner
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.question_router import QuestionRouter

_AUTH_URL = "https://claude.com/cai/oauth/authorize?code=true&state=x"
_URL_LINE = f"If the browser didn't open, visit: {_AUTH_URL}\n".encode()


@pytest.fixture(autouse=True)
def _no_ambient_claude_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    """The machine running the tests may itself point claude at a key or a gateway."""
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX"):
        monkeypatch.delenv(key, raising=False)


def _settings(creds: Path, **over: object) -> BridgeSettings:
    over.setdefault("claude_reauth_wait_seconds", 2)
    return BridgeSettings(claude_credentials_path=str(creds), **over)  # type: ignore[arg-type]


def _expired_ms() -> int:
    return int((time.time() - 3600) * 1000)


def _future_ms() -> int:
    return int((time.time() + 8 * 3600) * 1000)


def _write_oauth_creds(path: Path, *, expires_at_ms: int, refresh_token: str) -> None:
    path.write_text(json.dumps({"claudeAiOauth": {
        "accessToken": "at", "refreshToken": refresh_token,
        "expiresAt": expires_at_ms, "subscriptionType": "max",
    }}))


class _SpawnQueue:
    """Hands out one fake login process per ``claude auth login`` spawn.

    A rejected paste must NOT cost a new login process — the CLI is still parked
    on stdin — so "how many times did we spawn" is the assertion that separates
    a cheap correction from a fresh 60-second failure.
    """

    def __init__(self, *procs: object) -> None:
        self._procs = list(procs)
        self.spawned = 0

    async def __call__(self, *_a: object, **_k: object) -> object:
        self.spawned += 1
        return self._procs.pop(0)


class _FakeLoginProc:
    """Stand-in for the ``claude auth login`` subprocess.

    ``readline`` yields the supplied stdout lines; ``wait`` simulates the CLI
    exchanging the pasted code by invoking ``on_code`` (which writes fresh creds).
    """

    def __init__(self, *, lines: list[bytes], on_code: object) -> None:
        self.returncode: int | None = None
        self.stdout = MagicMock()
        self.stdout.readline = AsyncMock(side_effect=lines)
        self.stdin = MagicMock()
        self.stdin.drain = AsyncMock()
        self._on_code = on_code

    async def wait(self) -> int:
        if callable(self._on_code):
            self._on_code()
        self.returncode = 0
        return 0

    def terminate(self) -> None:
        if self.returncode is None:
            self.returncode = 0

    def kill(self) -> None:
        if self.returncode is None:
            self.returncode = -9


async def _wait_pending(
    router: QuestionRouter, tries: int = 400, *, other_than: str = "",
) -> str:
    for _ in range(tries):
        fresh = [q for q in router.pending if q != other_than]
        if fresh:
            return fresh[0]
        await asyncio.sleep(0.005)
    msg = "no pending question appeared"
    raise AssertionError(msg)


def _cards(msgs: list[dict]) -> list[dict]:
    """The reauth cards among the emitted messages, payloads decoded."""
    return [json.loads(m["question"]) for m in msgs if m["type"] == "question_raised"]


def _verdicts(msgs: list[dict]) -> list[tuple[str, str]]:
    return [
        (m["status"], m["message"])
        for m in msgs if m["type"] == "question_outcome"
    ]


# --------------------------------------------------------------------------- #
# Pure helpers                                                                 #
# --------------------------------------------------------------------------- #


def test_extract_authorize_url_pulls_oauth_url() -> None:
    assert claude_code_runner._extract_authorize_url(_URL_LINE.decode()) == _AUTH_URL


def test_extract_authorize_url_ignores_non_oauth_https() -> None:
    assert claude_code_runner._extract_authorize_url("see https://example.com/docs") == ""
    assert claude_code_runner._extract_authorize_url("no url here") == ""


def test_parse_reauth_code_json_and_bare() -> None:
    assert claude_code_runner._parse_reauth_code('{"code": "abc-123"}') == "abc-123"
    assert claude_code_runner._parse_reauth_code("  raw-code  ") == "raw-code"
    assert claude_code_runner._parse_reauth_code('{"nope": 1}') == ""


# --------------------------------------------------------------------------- #
# What is a sign-in code, and what is merely in the clipboard                  #
# --------------------------------------------------------------------------- #


def _validate(raw: str, url: str = _AUTH_URL) -> str:
    return claude_code_runner._validate_reauth_code(raw, authorize_url=url)


def test_a_plain_code_passes_through() -> None:
    assert _validate("abc123#x") == "abc123#x"
    assert _validate('  "abc123#x" ') == "abc123#x", "quotes come with pastes"


def test_the_authorize_link_is_refused_not_attempted() -> None:
    """The card hands out this link, so this link is what ends up pasted. Its
    ``code=true`` is a flag; feeding it to the CLI burnt a minute on an exchange
    that could not work (2026-08-18, task 0b5ef2ec)."""
    with pytest.raises(claude_code_runner.ReauthCodeRejected) as caught:
        _validate(_AUTH_URL)
    assert caught.value.code == "reauth_looks_like_link"
    assert "not the code" in caught.value.message


def test_a_callback_url_really_does_carry_the_code() -> None:
    """Generous where generosity is safe — pasting the page you landed on is a
    reasonable thing to do when that page's address holds the answer."""
    landed = "https://claude.com/oauth/callback?code=REAL-CODE&state=x"
    assert _validate(landed) == "REAL-CODE#x"


def test_a_code_from_a_different_attempt_is_refused() -> None:
    with pytest.raises(claude_code_runner.ReauthCodeRejected) as caught:
        _validate("abc123#stale-state")
    assert caught.value.code == "reauth_wrong_state"


def test_prose_is_not_a_code() -> None:
    with pytest.raises(claude_code_runner.ReauthCodeRejected) as caught:
        _validate("here is the code abc123")
    assert caught.value.code == "reauth_malformed_code"


def test_nothing_pasted_is_its_own_refusal() -> None:
    with pytest.raises(claude_code_runner.ReauthCodeRejected) as caught:
        _validate("   ")
    assert caught.value.code == "reauth_no_code"


# --------------------------------------------------------------------------- #
# needs_reauth matrix                                                   #
# --------------------------------------------------------------------------- #


def test_needs_reauth_true_when_expired_and_no_refresh(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is True


def test_needs_reauth_false_when_refresh_present(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="rt")
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is False


def test_needs_reauth_false_when_healthy(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_future_ms(), refresh_token="")
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is False


def test_needs_reauth_true_when_creds_missing(tmp_path: Path) -> None:
    # No creds file at all = not logged in → must show the sign-in card. (Was a
    # silent gap: missing/unreadable creds previously produced NO card.)
    creds = tmp_path / ".does-not-exist.json"
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is True


def test_needs_reauth_true_when_creds_have_no_oauth(tmp_path: Path) -> None:
    # File present but no OAuth token block, and no ANTHROPIC_API_KEY → not logged
    # in → card.
    creds = tmp_path / ".credentials.json"
    creds.write_text(json.dumps({"someUnrelatedState": True}))
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is True


def test_needs_reauth_false_in_api_key_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # API-key mode is signalled by ANTHROPIC_API_KEY — no OAuth login needed even
    # with no creds file.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    creds = tmp_path / ".does-not-exist.json"
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is False


def test_needs_reauth_false_with_a_model_gateway_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A corporate model server is configured with ANTHROPIC_AUTH_TOKEN — what the installation
    # mirrors into the local agent's env. The CLI signs with it, never with a Claude
    # sign-in, so a claude.com card cannot help, and on a closed network cannot even be
    # completed. Seen live 2026-10-29: every turn of the offline local agent stopped at it.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:18080")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "gateway-token")
    creds = tmp_path / ".does-not-exist.json"
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is False


def test_needs_reauth_false_with_a_gateway_in_the_user_settings(tmp_path: Path) -> None:
    # On a VM the gateway lives only in the env block of ~/.claude/settings.json — the
    # file beside the credentials the runner already reads.
    creds = tmp_path / ".credentials.json"
    (tmp_path / "settings.json").write_text(json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "http://gw:4000", "ANTHROPIC_AUTH_TOKEN": "gateway-token",
    }}))
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is False


def test_a_base_url_alone_still_needs_a_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Control: a redirected endpoint with no credential of its own is still an OAuth CLI.
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:18080")
    (tmp_path / "settings.json").write_text(json.dumps({"env": {"ANTHROPIC_MODEL": "m"}}))
    creds = tmp_path / ".credentials.json"
    assert ClaudeCodeRunner(_settings(creds)).needs_reauth() is True


def test_needs_reauth_false_when_disabled(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    runner = ClaudeCodeRunner(_settings(creds, claude_reauth_enabled=False))
    assert runner.needs_reauth() is False


# --------------------------------------------------------------------------- #
# drive_chat_reauth flow                                                      #
# --------------------------------------------------------------------------- #


async def test_reauth_success_emits_card_and_resumes(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")  # dead
    router = QuestionRouter()
    runner = ClaudeCodeRunner(_settings(creds), question_router=router)

    def _land() -> None:  # the CLI exchanges the code → writes fresh creds
        _write_oauth_creds(creds, expires_at_ms=_future_ms(), refresh_token="rt-new")

    proc = _FakeLoginProc(lines=[_URL_LINE, b""], on_code=_land)

    async def collect() -> list[dict]:
        out: list[dict] = []
        with patch.object(
            asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
        ):
            async for m in runner.drive_chat_reauth():
                out.append(dict(m))
        return out

    task = asyncio.create_task(collect())
    qid = await _wait_pending(router)
    assert router.answer(question_id=qid, answer=json.dumps({"code": "the-code"}))
    msgs = await asyncio.wait_for(task, timeout=5)

    # One card, and a verdict on it: "checking" while the CLI works, then
    # "accepted". Without the verdict the UI can only report that the answer was
    # DELIVERED, which is what let a failed sign-in render as a green tick.
    assert [m["type"] for m in msgs] == [
        "question_raised", "question_outcome", "question_outcome",
    ]
    payload = json.loads(msgs[0]["question"])
    assert payload["kind"] == "reauth"
    assert payload["authorize_url"] == _AUTH_URL
    assert payload["hint"], "the card says what to copy, before they go looking"
    assert [status for status, _ in _verdicts(msgs)] == ["checking", "accepted"]
    assert all(m["question_id"] == msgs[0]["question_id"] for m in msgs[1:])
    proc.stdin.write.assert_called_once()  # the code was fed to stdin
    assert runner._reauth_succeeded()  # creds are fresh now


async def test_reauth_no_url_warns(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    runner = ClaudeCodeRunner(_settings(creds), question_router=QuestionRouter())
    proc = _FakeLoginProc(lines=[b"noise, no url\n", b""], on_code=None)
    with patch.object(
        asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
    ):
        msgs = [dict(m) async for m in runner.drive_chat_reauth()]
    assert any(m["type"] == "warning" and m["code"] == "reauth_no_url" for m in msgs)


async def test_reauth_no_code_warns(tmp_path: Path) -> None:
    """With a single attempt allowed, an empty answer ends the window at once."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    router = QuestionRouter()
    runner = ClaudeCodeRunner(
        _settings(creds, claude_reauth_max_attempts=1), question_router=router,
    )
    proc = _FakeLoginProc(lines=[_URL_LINE, b""], on_code=None)

    async def collect() -> list[dict]:
        out: list[dict] = []
        with patch.object(
            asyncio, "create_subprocess_exec", new=AsyncMock(return_value=proc),
        ):
            async for m in runner.drive_chat_reauth():
                out.append(dict(m))
        return out

    task = asyncio.create_task(collect())
    qid = await _wait_pending(router)
    router.answer(question_id=qid, answer="")  # user dismissed / empty
    msgs = await asyncio.wait_for(task, timeout=5)
    assert any(m["type"] == "warning" and m["code"] == "reauth_no_code" for m in msgs)


async def test_reauth_skipped_when_already_fresh(tmp_path: Path) -> None:
    """Lock re-check: if creds were refreshed while waiting, do nothing (no spawn)."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_future_ms(), refresh_token="rt")
    runner = ClaudeCodeRunner(_settings(creds), question_router=QuestionRouter())
    with patch.object(asyncio, "create_subprocess_exec", new=AsyncMock()) as spawn:
        msgs = [dict(m) async for m in runner.drive_chat_reauth()]
    assert msgs == []
    spawn.assert_not_called()


async def test_the_busy_notice_does_not_tell_the_user_to_resend(
    tmp_path: Path,
) -> None:
    """Since the turn is DEFERRED rather than finished, Council keeps the prompt
    and re-offers it. "Resend your message" would invite a duplicate of work
    that is already queued — and it is what the old text said."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    runner = ClaudeCodeRunner(_settings(creds), question_router=QuestionRouter())
    lock = claude_code_runner._reauth_lock_for(str(creds))
    await lock.acquire()
    try:
        msgs = [dict(m) async for m in runner.drive_chat_reauth()]
    finally:
        lock.release()

    notice = next(m for m in msgs if m["code"] == "reauth_in_progress")
    text = str(notice["message"]).lower()
    assert "resend" not in text
    assert "waiting" in text


async def test_reauth_in_progress_warns_when_lock_held(tmp_path: Path) -> None:
    """If a sign-in card is already open in another turn (lock held for the human
    round-trip), a new turn must NOT block silently or spawn a second login — it
    warns and returns. Regression for the 'new task hangs, no card, no error' bug."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")  # dead
    runner = ClaudeCodeRunner(_settings(creds), question_router=QuestionRouter())
    lock = claude_code_runner._reauth_lock_for(str(creds))
    await lock.acquire()
    try:
        with patch.object(asyncio, "create_subprocess_exec", new=AsyncMock()) as spawn:
            msgs = [dict(m) async for m in runner.drive_chat_reauth()]
        assert any(
            m["type"] == "warning" and m["code"] == "reauth_in_progress" for m in msgs
        )
        spawn.assert_not_called()  # no second `claude auth login` spawned
    finally:
        lock.release()


async def test_reauth_noop_without_question_router(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    runner = ClaudeCodeRunner(_settings(creds))  # no human channel
    with patch.object(asyncio, "create_subprocess_exec", new=AsyncMock()) as spawn:
        msgs = [dict(m) async for m in runner.drive_chat_reauth()]
    assert msgs == []
    spawn.assert_not_called()


async def test_a_code_for_a_card_nobody_holds_is_reported_unheard(
    tmp_path: Path,
) -> None:
    """The runner is the only party that knows whether a question is still
    awaited. Saying "delivered" for a card whose future is gone leaves the UI
    waiting on a verdict that will never come."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    router = QuestionRouter()
    runner = ClaudeCodeRunner(_settings(creds), question_router=router)

    heard = await runner.answer_question("reauth_gone", "abc#def")

    assert heard is False


# --------------------------------------------------------------------------- #
# The sign-in window survives a mistake                                        #
#                                                                             #
# It used to be one paste, one shot: whatever arrived went to the CLI, and     #
# when it failed the login process was killed and the turn terminalized. A     #
# person who pasted the link instead of the code — the link the card itself    #
# handed them — had no way back in (2026-08-18, task 0b5ef2ec).                #
# --------------------------------------------------------------------------- #


async def test_a_refused_paste_asks_again_on_the_same_login(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    router = QuestionRouter()
    runner = ClaudeCodeRunner(
        _settings(creds, claude_reauth_wait_seconds=5), question_router=router,
    )

    def _land() -> None:
        _write_oauth_creds(creds, expires_at_ms=_future_ms(), refresh_token="rt-new")

    proc = _FakeLoginProc(lines=[_URL_LINE, b""], on_code=_land)
    spawns = _SpawnQueue(proc)

    async def collect() -> list[dict]:
        out: list[dict] = []
        with patch.object(asyncio, "create_subprocess_exec", new=spawns):
            async for m in runner.drive_chat_reauth():
                out.append(dict(m))
        return out

    task = asyncio.create_task(collect())
    first = await _wait_pending(router)
    router.answer(question_id=first, answer=json.dumps({"code": _AUTH_URL}))
    second = await _wait_pending(router, other_than=first)
    router.answer(question_id=second, answer=json.dumps({"code": "good#x"}))
    msgs = await asyncio.wait_for(task, timeout=5)

    cards = _cards(msgs)
    assert len(cards) == 2, "the refusal reopens the flow instead of ending it"
    assert "not the code" in cards[1]["error"], (
        "the second card says why the first was refused"
    )
    assert spawns.spawned == 1, (
        "a refusal never reached the CLI, so its login is still usable"
    )
    proc.stdin.write.assert_called_once()  # only the good code was submitted
    assert ("accepted", "Signed in.") in _verdicts(msgs)
    assert runner._reauth_succeeded()


async def test_a_refused_exchange_starts_one_fresh_login(tmp_path: Path) -> None:
    """A code the CLI actually tried and rejected spends that login process, so
    the retry needs a new one — and a new URL to go with it."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    router = QuestionRouter()
    runner = ClaudeCodeRunner(
        _settings(
            creds, claude_reauth_wait_seconds=5, claude_reauth_max_attempts=2,
            claude_reauth_verify_seconds=0,
        ),
        question_router=router,
    )
    spawns = _SpawnQueue(
        _FakeLoginProc(lines=[_URL_LINE, b""], on_code=None),  # never lands
        _FakeLoginProc(lines=[_URL_LINE, b""], on_code=None),
    )

    async def collect() -> list[dict]:
        out: list[dict] = []
        with patch.object(asyncio, "create_subprocess_exec", new=spawns):
            async for m in runner.drive_chat_reauth():
                out.append(dict(m))
        return out

    task = asyncio.create_task(collect())
    first = await _wait_pending(router)
    router.answer(question_id=first, answer=json.dumps({"code": "wrong#x"}))
    second = await _wait_pending(router, other_than=first)
    router.answer(question_id=second, answer=json.dumps({"code": "wrong-again#x"}))
    msgs = await asyncio.wait_for(task, timeout=5)

    assert spawns.spawned == 2, "one respawn per genuinely-tried code"
    assert len(_cards(msgs)) == 2
    statuses = [status for status, _ in _verdicts(msgs)]
    assert statuses == ["checking", "rejected", "checking", "rejected"]
    # Attempts spent: the window closes, and it closes OUT LOUD.
    final = [m for m in msgs if m["type"] == "warning"]
    assert len(final) == 1
    assert final[0]["code"] == "reauth_failed"
    assert "send your message again" in final[0]["message"]


async def test_attempts_are_bounded(tmp_path: Path) -> None:
    """Not endless: one allowed attempt means one card, then an honest stop."""
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    router = QuestionRouter()
    runner = ClaudeCodeRunner(
        _settings(
            creds, claude_reauth_wait_seconds=5, claude_reauth_max_attempts=1,
        ),
        question_router=router,
    )
    proc = _FakeLoginProc(lines=[_URL_LINE, b""], on_code=None)
    spawns = _SpawnQueue(proc)

    async def collect() -> list[dict]:
        out: list[dict] = []
        with patch.object(asyncio, "create_subprocess_exec", new=spawns):
            async for m in runner.drive_chat_reauth():
                out.append(dict(m))
        return out

    task = asyncio.create_task(collect())
    qid = await _wait_pending(router)
    router.answer(question_id=qid, answer=json.dumps({"code": _AUTH_URL}))
    msgs = await asyncio.wait_for(task, timeout=5)

    assert len(_cards(msgs)) == 1
    assert [status for status, _ in _verdicts(msgs)] == ["rejected"]
    assert [m["code"] for m in msgs if m["type"] == "warning"] == [
        "reauth_looks_like_link",
    ]
    proc.stdin.write.assert_not_called()


async def test_a_window_that_times_out_says_so_on_the_card(tmp_path: Path) -> None:
    creds = tmp_path / ".credentials.json"
    _write_oauth_creds(creds, expires_at_ms=_expired_ms(), refresh_token="")
    router = QuestionRouter()
    runner = ClaudeCodeRunner(
        _settings(creds, claude_reauth_wait_seconds=1), question_router=router,
    )
    proc = _FakeLoginProc(lines=[_URL_LINE, b""], on_code=None)
    with patch.object(asyncio, "create_subprocess_exec", new=_SpawnQueue(proc)):
        msgs = [dict(m) async for m in runner.drive_chat_reauth()]

    assert [status for status, _ in _verdicts(msgs)] == ["expired"]
    assert [m["code"] for m in msgs if m["type"] == "warning"] == ["reauth_timeout"]
