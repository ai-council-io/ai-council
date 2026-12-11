"""The bridge's log says what happened in words, not as a format string and its arguments.

The bridge logs stdlib-style (``logger.error("... conversation=%s kind=%s ...", cid, kind)``) as
well as with keywords, and its structlog chain had no step that interpolates the former: the log
printed ``outbox dropped row terminally (conversation=%s kind=%s turn_seq=%d): %s
positional_args=(...)`` — the one ERROR line an operator reads when chat history is being lost.
Seen live 2026-09-21. The renderer's ``pad_event`` argument was also deprecated, one warning per
start.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Iterator

import pytest
import structlog
from claude_bridge.main import _configure_structlog


@pytest.fixture(autouse=True)
def _restore_structlog() -> Iterator[None]:
    yield
    structlog.reset_defaults()


def test_a_positional_message_is_written_out(caplog: pytest.LogCaptureFixture) -> None:
    _configure_structlog()
    with caplog.at_level(logging.INFO):
        structlog.get_logger("claude_bridge.test").info(
            "outbox dropped row terminally (conversation=%s kind=%s turn_seq=%d): %s",
            "c1", "user_message", 0, "gateway 404",
        )
    assert "conversation=c1 kind=user_message turn_seq=0): gateway 404" in caplog.text
    assert "positional_args" not in caplog.text


def test_keyword_fields_still_render(caplog: pytest.LogCaptureFixture) -> None:
    """Control: the keyword style the rest of the bridge uses is unchanged."""
    _configure_structlog()
    with caplog.at_level(logging.INFO):
        structlog.get_logger("claude_bridge.test").info("Log file", path="/tmp/x.log")
    assert "path=/tmp/x.log" in caplog.text


def test_configuring_the_log_raises_no_deprecation() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        _configure_structlog()
