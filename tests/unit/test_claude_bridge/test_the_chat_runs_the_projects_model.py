"""The whole chat turn runs the model the PROJECT chose (ADR-207).

The model is read from the project's settings blob before EVERY turn, and the value
the installation no longer offers refuses the turn before `claude` is spawned — never
a silent fallback to the default. The only mocked boundaries are the gateway read
(an external HTTP service) and the runner (the vendor CLI).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from ai_council_shared.auth import AuthInfo
from claude_bridge.chat_models import ChatModelOffer, ChatModelsSettingError
from claude_bridge.chat_settings_client import ChatSettingsUnreadableError
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer
from claude_bridge.project_resolver import ResolvedProject
from claude_bridge.session_manager import BridgeSession

from tests.unit.test_claude_bridge.test_chat_turn_e2e import (
    _FakeConversations,
    _FakeWs,
    _MayChat,
)

_SECRET = "test-secret-at-least-32-bytes-long-xxxxx"
_OFFER = ChatModelOffer.from_ids(["model-a", "model-b"], source="the host")


@pytest.fixture(autouse=True)
def _no_geo(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ok(**_kw: Any) -> Any:  # noqa: ANN401
        return SimpleNamespace(allowed=True, reason="")

    monkeypatch.setattr("claude_bridge.main.check_region", _ok)
    monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)


class _Choice:
    """The project's settings read, over the gateway. Mutable between turns."""

    def __init__(
        self,
        blob: dict[str, object] | None = None,
        *,
        refusal: ChatSettingsUnreadableError | None = None,
    ) -> None:
        self.blob = blob if blob is not None else {}
        self.refusal = refusal
        self.calls = 0

    async def read(self, project_id: str, user_token: str) -> dict[str, object]:
        del project_id, user_token
        self.calls += 1
        if self.refusal is not None:
            raise self.refusal
        return dict(self.blob)


class _RecordingRunner:
    """A chat runner that records every model it was asked to run."""

    interactive = True
    is_running = False

    def __init__(self) -> None:
        self.models: list[str | None] = []

    async def run_turn(self, **kwargs: Any) -> Any:  # noqa: ANN401
        self.models.append(cast("str | None", kwargs.get("model")))
        yield {"type": "text_delta", "text": "ok"}
        yield {"type": "turn_complete"}

    async def cancel(self) -> None:
        return None

    async def answer_question(self, question_id: str, answer: str) -> bool:
        del question_id, answer
        return False

    def resolve_pending_questions(self, answer: str = "") -> int:
        del answer
        return 0

    def detach_questions(self) -> int:
        return 0

    async def interject(self, content: str) -> bool:
        del content
        return False


def _session(runner: _RecordingRunner) -> BridgeSession:
    return BridgeSession(
        session_id="s1",
        auth=AuthInfo(user_id="u1", email="u@e.test", role="user", company_id="c1"),
        project=ResolvedProject(
            project_id="p1", project_name="proj", project_path="/tmp/proj",
        ),
        runner=cast("Any", runner),
    )


def _server(choice: _Choice, *, offer: ChatModelOffer = _OFFER) -> BridgeServer:
    server = BridgeServer(
        BridgeSettings(
            claude_token_autorefresh_enabled=False,
            jwt_secret=_SECRET,
            wal_path=":memory:",
        ),
    )
    server._permissions = _MayChat()  # type: ignore[assignment]  # noqa: SLF001
    server._conversations = _FakeConversations()  # type: ignore[assignment]  # noqa: SLF001
    server._chat_settings = choice  # type: ignore[assignment]  # noqa: SLF001
    server._chat_model_offer = lambda: offer  # type: ignore[method-assign]  # noqa: SLF001
    return server


async def _send(server: BridgeServer, runner: _RecordingRunner) -> list[dict[str, Any]]:
    ws = _FakeWs()
    await server._handle_user_message(  # noqa: SLF001
        cast("Any", ws),
        _session(runner),
        cast("Any", {"content": "hi", "conversation_id": "c1", "token": "tok"}),
    )
    return ws.frames()


class TestTheTurnRunsTheChoice:
    @pytest.mark.asyncio
    async def test_the_projects_choice_reaches_the_runner(self) -> None:
        runner = _RecordingRunner()
        await _send(
            _server(_Choice({"chat": {"model": "model-b"}})), runner,
        )
        assert runner.models == ["model-b"], (
            "the turn must run the project's model, not a configured default"
        )

    @pytest.mark.asyncio
    async def test_a_project_that_chose_nothing_runs_the_offers_default(self) -> None:
        runner = _RecordingRunner()
        await _send(_server(_Choice({})), runner)
        assert runner.models == ["model-a"]

    @pytest.mark.asyncio
    async def test_the_choice_is_read_again_before_the_next_turn(self) -> None:
        choice = _Choice({})
        server = _server(choice)
        runner = _RecordingRunner()
        await _send(server, runner)
        choice.blob = cast("dict[str, object]", {"chat": {"model": "model-b"}})
        await _send(server, runner)
        assert runner.models == ["model-a", "model-b"], (
            "a choice saved a second ago must apply to the very next turn"
        )
        assert choice.calls == 2


class TestTheRefusals:
    @pytest.mark.asyncio
    async def test_a_stale_choice_refuses_the_turn_before_claude_runs(self) -> None:
        runner = _RecordingRunner()
        frames = await _send(
            _server(_Choice({"chat": {"model": "gone"}})), runner,
        )
        assert runner.models == [], "the CLI must not be spawned on an unusable choice"
        errors = [f for f in frames if f.get("type") == "error"]
        assert errors, frames
        assert errors[-1]["code"] == "chat_model_unusable"
        assert "Settings > AI chat" in errors[-1]["message"]
        assert "gone" in errors[-1]["message"]

    @pytest.mark.asyncio
    async def test_settings_that_cannot_be_read_refuse_the_turn(self) -> None:
        runner = _RecordingRunner()
        frames = await _send(
            _server(_Choice(refusal=ChatSettingsUnreadableError("gateway is down"))),
            runner,
        )
        assert runner.models == []
        errors = [f for f in frames if f.get("type") == "error"]
        assert errors and errors[-1]["code"] == "chat_settings_unreadable"
        assert "gateway is down" in errors[-1]["message"]

    @pytest.mark.asyncio
    async def test_a_model_list_that_cannot_be_built_refuses_the_turn(self) -> None:
        def _broken() -> ChatModelOffer:
            raise ChatModelsSettingError("the file names the same model twice")

        server = _server(_Choice({}))
        server._chat_model_offer = _broken  # type: ignore[method-assign]  # noqa: SLF001
        runner = _RecordingRunner()
        frames = await _send(server, runner)
        assert runner.models == []
        errors = [f for f in frames if f.get("type") == "error"]
        assert errors and errors[-1]["code"] == "chat_settings_unreadable"
        assert "twice" in errors[-1]["message"]
