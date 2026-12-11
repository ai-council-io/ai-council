"""Unit tests for the Model B VM-host TCP relay.

Exercises the real asyncio relay against a loopback echo server — no docker, no
container — to prove bidirectional byte forwarding, plus the argv builder + CLI
arg validation.
"""
from __future__ import annotations

import asyncio

import pytest
from council_agent import tcp_relay


def test_relay_argv_uses_module_and_given_python() -> None:
    argv = tcp_relay.relay_argv(
        listen_host="0.0.0.0", listen_port=30001,
        target_host="172.20.0.5", target_port=5173,
        python="/venv/bin/python",
    )
    assert argv == [
        "/venv/bin/python", "-m", "council_agent.tcp_relay",
        "0.0.0.0", "30001", "172.20.0.5", "5173",
    ]


def test_relay_argv_defaults_to_sys_executable() -> None:
    argv = tcp_relay.relay_argv(
        listen_host="127.0.0.1", listen_port=1, target_host="h", target_port=2,
    )
    assert argv[0]  # sys.executable, non-empty
    assert argv[1:] == ["-m", "council_agent.tcp_relay", "127.0.0.1", "1", "h", "2"]


def test_main_rejects_wrong_arg_count() -> None:
    assert tcp_relay.main(["only", "three", "args"]) == 2


def test_main_rejects_non_integer_ports() -> None:
    assert tcp_relay.main(["0.0.0.0", "notaport", "h", "5173"]) == 2


@pytest.mark.asyncio
async def test_relay_forwards_bidirectionally() -> None:
    # Target: an echo server that upper-cases what it receives.
    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        data = await reader.read(1024)
        writer.write(data.upper())
        await writer.drain()
        writer.close()

    target = await asyncio.start_server(echo, host="127.0.0.1", port=0)
    target_port = target.sockets[0].getsockname()[1]

    # Relay listening on an ephemeral port, forwarding to the echo server.
    relay_server = await asyncio.start_server(
        lambda r, w: tcp_relay._handle_client(  # noqa: SLF001
            r, w, target_host="127.0.0.1", target_port=target_port,
        ),
        host="127.0.0.1", port=0,
    )
    relay_port = relay_server.sockets[0].getsockname()[1]

    async with target, relay_server:
        reader, writer = await asyncio.open_connection("127.0.0.1", relay_port)
        writer.write(b"hello relay")
        await writer.drain()
        got = await asyncio.wait_for(reader.read(1024), timeout=5)
        writer.close()

    assert got == b"HELLO RELAY"


@pytest.mark.asyncio
async def test_relay_drops_client_when_target_refuses() -> None:
    # Target port closed → relay should close the client cleanly, not hang.
    relay_server = await asyncio.start_server(
        lambda r, w: tcp_relay._handle_client(  # noqa: SLF001
            r, w, target_host="127.0.0.1", target_port=1,  # 1 = refused
        ),
        host="127.0.0.1", port=0,
    )
    relay_port = relay_server.sockets[0].getsockname()[1]
    async with relay_server:
        reader, writer = await asyncio.open_connection("127.0.0.1", relay_port)
        # The client connection is accepted then dropped; read returns EOF.
        got = await asyncio.wait_for(reader.read(1024), timeout=5)
        writer.close()
    assert got == b""
