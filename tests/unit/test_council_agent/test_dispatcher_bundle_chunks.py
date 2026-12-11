"""Dispatcher routing tests for ``fetch_local_bundle`` chunked transport (ADR-033)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    BundleChunk,
    CouncilMessage,
    FetchLocalBundleRequest,
    FetchLocalBundleResponse,
    RpcRequest,
)


class _Sender:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


@pytest.mark.asyncio
class TestBundleChunkRouting:
    async def test_chunks_routed_to_handler_queue(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """rpc_request opens a queue; subsequent bundle_chunk frames land in it."""
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.fetch_local_bundle import (
            FetchLocalBundleOutcome,
        )

        seen_chunks: list[BundleChunk] = []
        handler_done = asyncio.Event()

        async def _fake_handler(
            request: FetchLocalBundleRequest,
            *,
            work_dir: Path,  # noqa: ARG001
            chunk_queue: asyncio.Queue[BundleChunk],
        ) -> FetchLocalBundleOutcome:
            assert request.task_id == "t1"
            while True:
                chunk = await chunk_queue.get()
                seen_chunks.append(chunk)
                if chunk.eof or chunk.error:
                    break
            handler_done.set()
            return FetchLocalBundleOutcome(
                FetchLocalBundleResponse(stand_path="/p", head_sha="abc123"),
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.fetch_local_bundle_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()

        # Step 1 — kick off handler via rpc_request.  ``handle`` returns
        # immediately because fetch_local_bundle is dispatched as a
        # background task.
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-bundle",
                    fetch_local_bundle=FetchLocalBundleRequest(
                        task_id="t1", branch="main",
                    ),
                ),
            ),
            sender,
        )
        # No response yet — handler is awaiting chunks.
        assert sender.sent == []

        # Step 2 — push two data chunks plus an EOF.
        for payload in (b"AA", b"BB"):
            await disp.handle(
                CouncilMessage(
                    bundle_chunk=BundleChunk(
                        request_id="req-bundle", data=payload,
                    ),
                ),
                sender,
            )
        await disp.handle(
            CouncilMessage(
                bundle_chunk=BundleChunk(request_id="req-bundle", eof=True),
            ),
            sender,
        )

        # Step 3 — wait for the spawned handler to finish.
        await asyncio.wait_for(handler_done.wait(), timeout=2.0)
        # Give the loop one tick so the post-handler ``send`` is flushed.
        await asyncio.sleep(0)

        assert [c.data for c in seen_chunks if c.data] == [b"AA", b"BB"]
        assert any(c.eof for c in seen_chunks)
        assert len(sender.sent) == 1
        rpc_response = sender.sent[0].rpc_response
        assert rpc_response is not None
        assert rpc_response.request_id == "req-bundle"
        assert rpc_response.error == ""
        assert rpc_response.fetch_local_bundle is not None
        assert rpc_response.fetch_local_bundle.head_sha == "abc123"

    async def test_unknown_chunk_request_id_dropped(
        self, tmp_path: Path,
    ) -> None:
        """A chunk for a request the dispatcher knows nothing about is dropped silently."""
        from council_agent.dispatcher import RpcDispatcher

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                bundle_chunk=BundleChunk(request_id="ghost", data=b"x", eof=True),
            ),
            sender,
        )
        assert sender.sent == []

    async def test_bounded_queue_provides_backpressure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Routing the 9th chunk into a maxsize=8 queue must block until drain."""
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.fetch_local_bundle import (
            FetchLocalBundleOutcome,
        )

        # Pin the handler on a queue.get() forever so the dispatcher's
        # routing call has nothing draining the queue.  The test then
        # tries to push 9 chunks and asserts the 9th blocks.
        handler_started = asyncio.Event()
        release_handler = asyncio.Event()

        async def _stuck_handler(
            request: FetchLocalBundleRequest,  # noqa: ARG001
            *,
            work_dir: Path,  # noqa: ARG001
            chunk_queue: asyncio.Queue[BundleChunk],
        ) -> FetchLocalBundleOutcome:
            handler_started.set()
            # Wait until the test releases us — by then we've drained
            # nothing and the queue should be at capacity.
            await release_handler.wait()
            # Drain everything to let the dispatcher's pending put unblock.
            while not chunk_queue.empty():
                chunk_queue.get_nowait()
            return FetchLocalBundleOutcome(
                FetchLocalBundleResponse(stand_path="/p", head_sha="z"),
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.fetch_local_bundle_handler",
            _stuck_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-bp",
                    fetch_local_bundle=FetchLocalBundleRequest(
                        task_id="t1", branch="main",
                    ),
                ),
            ),
            sender,
        )
        # Wait for the spawned handler to start (queue exists).
        await asyncio.wait_for(handler_started.wait(), timeout=2.0)

        # Push 8 chunks — each should land instantly (queue capacity=8).
        for i in range(8):
            await asyncio.wait_for(
                disp.handle(
                    CouncilMessage(
                        bundle_chunk=BundleChunk(
                            request_id="req-bp", data=bytes([i]),
                        ),
                    ),
                    sender,
                ),
                timeout=1.0,
            )

        # 9th must block — a slow handler is now exerting backpressure.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(
                disp.handle(
                    CouncilMessage(
                        bundle_chunk=BundleChunk(
                            request_id="req-bp", data=b"9",
                        ),
                    ),
                    sender,
                ),
                timeout=0.3,
            )

        # Release the handler so the queue drains, and let the suspended
        # ``handle()`` complete cleanly.
        release_handler.set()
        # Allow the loop to finish the pending put + handler.
        for _ in range(50):
            await asyncio.sleep(0.01)
            if sender.sent:
                break
        # Handler must have produced its terminal RpcResponse — without
        # this assert the test would silently pass even if the handler
        # hung after release_handler.set().
        assert len(sender.sent) == 1
        rpc_response = sender.sent[0].rpc_response
        assert rpc_response is not None
        assert rpc_response.request_id == "req-bp"

    async def test_handler_error_surfaces_terminal_response(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent.dispatcher import RpcDispatcher
        from council_agent.handlers.fetch_local_bundle import (
            FetchLocalBundleOutcome,
        )

        async def _fake_handler(
            request: FetchLocalBundleRequest,  # noqa: ARG001
            *,
            work_dir: Path,  # noqa: ARG001
            chunk_queue: asyncio.Queue[BundleChunk],
        ) -> FetchLocalBundleOutcome:
            await chunk_queue.get()
            return FetchLocalBundleOutcome(
                FetchLocalBundleResponse(),
                error="bundle stream contained no data",
            )

        monkeypatch.setattr(
            "council_agent.dispatcher.fetch_local_bundle_handler",
            _fake_handler,
        )

        disp = RpcDispatcher(work_dir=tmp_path)
        sender = _Sender()
        await disp.handle(
            CouncilMessage(
                rpc_request=RpcRequest(
                    request_id="req-err",
                    fetch_local_bundle=FetchLocalBundleRequest(
                        task_id="t1", branch="main",
                    ),
                ),
            ),
            sender,
        )
        await disp.handle(
            CouncilMessage(
                bundle_chunk=BundleChunk(request_id="req-err", eof=True),
            ),
            sender,
        )

        # Wait for the spawned task; deadline tight because this case is
        # synchronous after the EOF lands.
        for _ in range(50):
            await asyncio.sleep(0.01)
            if sender.sent:
                break
        assert len(sender.sent) == 1
        out = sender.sent[0].rpc_response
        assert out is not None
        assert "no data" in out.error
        assert out.fetch_local_bundle is not None
