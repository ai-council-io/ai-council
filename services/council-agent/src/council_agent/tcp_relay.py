"""A minimal asyncio TCP relay (Model B human-preview transport).

Model B runs each workspace task's app inside an unprivileged sysbox container.
The container's IP (e.g. ``172.x``) is reachable from the VM host but NOT from
Council's co-located Caddy, which can only dial the VM's externally-reachable
address (``vm_host:port``) — the same hop host-mode dev-server previews use.

So to make the worker's running app human-previewable we run THIS relay on the
VM host: it binds ``0.0.0.0:<pooled_port>`` (reachable from Council as
``vm_host:<pooled_port>``) and forwards every connection to
``<container_ip>:<inner_port>``. Caddy's route + the state-service ``dev_server``
row + the reconciliation sweep then work UNCHANGED — the relay is just a
long-running subprocess the agent manages exactly like a host-mode dev server
(SIGTERM/SIGKILL on Stop, ``returncode`` polling for status).

Run as a module so the agent can spawn it with a real PID:

    python -m council_agent.tcp_relay <listen_host> <listen_port> \\
        <target_host> <target_port>

Pure stdlib, no third-party deps — it must run from the council-agent venv on
the VM with nothing extra installed.
"""
from __future__ import annotations

import asyncio
import contextlib
import sys

# Per-direction copy buffer. 64 KiB matches the dev-server log-pump chunk and is
# comfortably above a TCP segment, so throughput isn't syscall-bound.
_CHUNK = 64 * 1024


def relay_argv(
    *,
    listen_host: str,
    listen_port: int,
    target_host: str,
    target_port: int,
    python: str | None = None,
) -> list[str]:
    """Build the argv that spawns this relay as a subprocess.

    ``python`` defaults to the current interpreter (``sys.executable``) so the
    relay runs from the same venv as the agent.
    """
    return [
        python or sys.executable,
        "-m",
        "council_agent.tcp_relay",
        listen_host,
        str(listen_port),
        target_host,
        str(target_port),
    ]


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy one direction until EOF, then half-close the destination."""
    try:
        while True:
            data = await reader.read(_CHUNK)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionResetError, BrokenPipeError, OSError):
        pass
    finally:
        with contextlib.suppress(OSError):
            if writer.can_write_eof():
                writer.write_eof()


async def _handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    *,
    target_host: str,
    target_port: int,
) -> None:
    """Bridge one accepted client connection to the target, bidirectionally."""
    try:
        upstream_reader, upstream_writer = await asyncio.open_connection(
            target_host, target_port,
        )
    except OSError:
        # Target not up yet / refused — drop the client; the browser retries.
        with contextlib.suppress(OSError):
            client_writer.close()
        return
    try:
        await asyncio.gather(
            _pump(client_reader, upstream_writer),
            _pump(upstream_reader, client_writer),
        )
    finally:
        for w in (upstream_writer, client_writer):
            with contextlib.suppress(OSError):
                w.close()


async def serve(
    listen_host: str, listen_port: int, target_host: str, target_port: int,
) -> None:
    """Run the relay forever (until the process is signalled)."""
    server = await asyncio.start_server(
        lambda r, w: _handle_client(
            r, w, target_host=target_host, target_port=target_port,
        ),
        host=listen_host,
        port=listen_port,
    )
    async with server:
        await server.serve_forever()


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 4:
        sys.stderr.write(
            "usage: python -m council_agent.tcp_relay "
            "<listen_host> <listen_port> <target_host> <target_port>\n",
        )
        return 2
    listen_host, listen_port_s, target_host, target_port_s = args
    try:
        listen_port = int(listen_port_s)
        target_port = int(target_port_s)
    except ValueError:
        sys.stderr.write("ports must be integers\n")
        return 2
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve(listen_host, listen_port, target_host, target_port))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
