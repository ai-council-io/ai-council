"""Carry TCP connections from local ports to targets — a smoke leg's road from its own network to the stand.

    tcp_forward.py LISTEN_HOST:PORT=TARGET_HOST:PORT [...]

Prints `ready` once every listener is bound, then serves until killed. A leg runs it in a gate
container that sits both on the leg's network and on the stand's (`0.0.0.0:50100=agent-gateway:50100`
…), so a machine on the leg's network reaches the stand at the one Council origin the installer
expects. A target that refuses closes the client's connection; nothing is retried.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except (ConnectionError, OSError):
        writer.close()


def _carrier(host: str, port: int):  # noqa: ANN202 — asyncio's client_connected_cb shape
    async def carry(client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter) -> None:
        try:
            target_reader, target_writer = await asyncio.open_connection(host, port)
        except OSError:
            client_writer.close()
            return
        await asyncio.gather(_pipe(client_reader, target_writer), _pipe(target_reader, client_writer))
        for writer in (client_writer, target_writer):
            writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await writer.wait_closed()

    return carry


def _address(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    return host, int(port)


async def main(specs: list[str]) -> None:
    servers = []
    for spec in specs:
        listen, _, target = spec.partition("=")
        listen_host, listen_port = _address(listen)
        servers.append(await asyncio.start_server(_carrier(*_address(target)), listen_host, listen_port))
    print("ready", flush=True)
    await asyncio.gather(*(server.serve_forever() for server in servers))


if __name__ == "__main__":
    if len(sys.argv) < 2:  # noqa: PLR2004
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1:]))
