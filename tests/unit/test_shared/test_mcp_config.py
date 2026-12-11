"""Unit tests for the shared ai-council MCP config renderer."""
from __future__ import annotations

from ai_council_shared.mcp_config import (
    SERVER_NAME,
    SESSION_ID_HEADER,
    SESSION_SOURCE_HEADER,
    SESSION_SOURCE_SPAWNER,
    render_user_mcp_config,
)


def test_render_shape_carries_bearer_header() -> None:
    doc = render_user_mcp_config("http://gw:8090/mcp", "tok-123", run_kind="job")
    server = doc["mcpServers"][SERVER_NAME]
    assert server["url"] == "http://gw:8090/mcp"
    assert server["headers"]["Authorization"] == "Bearer tok-123"


def test_render_is_always_the_http_form() -> None:
    """The document carries ``url`` and ``headers``, which only the HTTP form reads.

    The renderer used to take a transport, and the chat bridge filled it from the host's
    registration. When install-hooks began registering a stdio bridge (ADR-090), the chat
    was rendered ``type: stdio`` beside a URL and no command — a server the CLI never
    starts — and every AI Chat on production lost its Council tools (2026-09-13). The
    server this document points at speaks streamable HTTP; there is nothing to choose.
    """
    server = render_user_mcp_config("http://gw/mcp", "t", run_kind="job")["mcpServers"][SERVER_NAME]
    assert server["type"] == "http"
    assert "command" not in server


def test_render_single_server_only() -> None:
    doc = render_user_mcp_config("http://gw/mcp", "t", run_kind="job")
    assert list(doc["mcpServers"].keys()) == [SERVER_NAME]


def test_render_carries_the_session_id_when_given() -> None:
    # The whole point of the header: protocol 2026-07-28 dropped Mcp-Session-Id,
    # so the only party that can name the session is the one that spawns the
    # client — and it does know (the bridge keys its config file by ws_id).
    doc = render_user_mcp_config("http://gw/mcp", "t", session_id="ws-42", run_kind="job")
    assert doc["mcpServers"][SERVER_NAME]["headers"][SESSION_ID_HEADER] == "ws-42"


def test_render_omits_the_session_header_when_there_is_none() -> None:
    # Absent, not empty: an empty value would read as "this call belongs to
    # session ''", which is an answer. No header means unattributed, which is
    # the truth.
    doc = render_user_mcp_config("http://gw/mcp", "t", run_kind="job")
    assert SESSION_ID_HEADER not in doc["mcpServers"][SERVER_NAME]["headers"]


def test_a_named_session_says_its_spawner_named_it() -> None:
    """Every caller of this renderer names its own RUN — a dialog, a job, a task — and has no
    session bridge. Without saying so it read as a client that lacks one, and a refusal told the
    agent to run install-hooks.sh, which nothing in a chat or a job can do (ADR-098)."""
    headers = render_user_mcp_config("http://gw/mcp", "t", session_id="ws-42", run_kind="job")["mcpServers"][
        SERVER_NAME
    ]["headers"]
    assert headers[SESSION_SOURCE_HEADER] == SESSION_SOURCE_SPAWNER


def test_no_session_claims_no_source() -> None:
    headers = render_user_mcp_config("http://gw/mcp", "t", run_kind="job")["mcpServers"][SERVER_NAME]["headers"]
    assert SESSION_SOURCE_HEADER not in headers, "a source for a session nobody named is a claim about nothing"



def test_every_rendered_config_declares_the_kind_of_run_it_starts() -> None:
    """The spawner knows what it starts; nothing downstream can work it out (2026-10-21: 59 % of a
    month's calls were ticket distillation, read on MCP Live as if they were people's)."""
    from ai_council_shared.mcp_config import RUN_KIND_HEADER

    for kind in ("job", "chat", "task"):
        headers = render_user_mcp_config("http://gw/mcp", "t", run_kind=kind)["mcpServers"][
            SERVER_NAME
        ]["headers"]
        assert headers[RUN_KIND_HEADER] == kind


def test_the_kind_has_no_default() -> None:
    """A default would let the next spawner inherit somebody else's kind without saying so."""
    import inspect

    param = inspect.signature(render_user_mcp_config).parameters["run_kind"]
    assert param.default is inspect.Parameter.empty
    assert param.kind is inspect.Parameter.KEYWORD_ONLY


def test_the_closed_set_is_the_type() -> None:
    from typing import get_args

    from ai_council_shared.mcp_config import RUN_KINDS, RunKind

    assert get_args(RunKind) == RUN_KINDS
    assert set(RUN_KINDS) == {"interactive", "chat", "task", "job", "smoke"}


def test_a_declared_mark_is_stored_as_itself_when_the_vocabulary_knows_it() -> None:
    from ai_council_shared.mcp_config import RUN_KINDS, recorded_mark

    assert recorded_mark("job", RUN_KINDS) == "job"
    assert recorded_mark("  chat ", RUN_KINDS) == "chat"


def test_a_mark_outside_the_vocabulary_is_kept_as_unknown_not_dropped() -> None:
    """A misspelt kind must show up as one; read as "not declared" it would hide the spawner."""
    from ai_council_shared.mcp_config import RUN_KINDS, UNKNOWN_MARK, recorded_mark

    assert recorded_mark("nightly", RUN_KINDS) == UNKNOWN_MARK
    # Any local process can put anything in a header; the stored column is short.
    assert recorded_mark("x" * 10_000, RUN_KINDS) == UNKNOWN_MARK


def test_nothing_declared_is_recorded_as_nothing() -> None:
    from ai_council_shared.mcp_config import RUN_KINDS, recorded_mark

    assert recorded_mark("", RUN_KINDS) == ""
    assert recorded_mark("   ", RUN_KINDS) == ""


def test_a_stored_session_source_is_a_client_s_or_the_server_s_absent() -> None:
    from typing import get_args

    from ai_council_shared.mcp_config import (
        RECORDED_SESSION_SOURCES,
        SESSION_SOURCE_ABSENT,
        SESSION_SOURCE_SPAWNER,
        SESSION_SOURCES,
        SessionSource,
    )

    assert get_args(SessionSource) == SESSION_SOURCES
    assert SESSION_SOURCE_SPAWNER in SESSION_SOURCES
    # The server's own stamp is never something a client declares.
    assert SESSION_SOURCE_ABSENT not in SESSION_SOURCES
    assert set(RECORDED_SESSION_SOURCES) == {*SESSION_SOURCES, SESSION_SOURCE_ABSENT}


def test_a_spawned_session_s_source_is_one_the_store_records() -> None:
    """The renderer's own source value, read off what it renders, against the stored set."""
    from ai_council_shared.mcp_config import RECORDED_SESSION_SOURCES

    headers = render_user_mcp_config("http://h/mcp", "t", "ws-1", run_kind="job")["mcpServers"][
        SERVER_NAME
    ]["headers"]
    assert headers[SESSION_SOURCE_HEADER] in RECORDED_SESSION_SOURCES
