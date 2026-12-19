"""AF-160 — the MR-to-ticket link must survive every hop from resolution to the graph.

`resolve_ticket_material` knew which tickets a merge request answered and returned only their
prose, so the join was computed and destroyed at the one moment it was true. Measured on the
live base 2026-08-26: 388 entries carry a merge-request work reference and 0 reach a `:Ticket`
by any edge, while the control — 115 issue-derived entries — is 115 of 115 connected.

Two hops, and a field dies silently at either:

    resolve -> GatheredWork      the ids travel beside the material
    write   -> CreateKnowledge   the ids become `ticket_ref=` tags on the request

The second is this repository's own "a field the producer returns must be declared at every
hop" figure, and it is the one no test above it can see: the recorder-based tests assert what
the ACTIVITY handed the writer, and the writer is where the request is built.
"""
from __future__ import annotations

import importlib
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from orchestrator_service.activities import capture_task_knowledge as mod
from orchestrator_service.activities.capture_task_knowledge import (
    CaptureInput,
    GatheredWork,
    capture_task_knowledge,
)


@dataclass
class _Gathered(GatheredWork):
    """Derived from the producer, so a new field arrives with its own default."""

    title: str = "Cap the convention payload by relevance"
    description: str = (
        "Every project convention was merged into every path result, so four paths cost "
        "140 KB. Filtering by relevance keeps each rule whole."
    )
    changed_files: tuple[str, ...] = ("services/rag-service/src/rag_service/enforcement.py",)
    commit_sha: str = "abc1234"
    mr_ref: str = "mr-42"


class _Recorder:
    def __init__(self) -> None:
        self.written: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> dict[str, Any]:
        self.written.append(kwargs)
        return {"fqn": "p::knowledge/changelog/x"}


class TestTheIdsReachTheWriter:
    @pytest.mark.asyncio
    async def test_the_tickets_the_work_named_travel_to_the_write(self) -> None:
        """Hop one. Dies on: `GatheredWork` carrying the prose and dropping the ids."""

        async def gather(_inp: CaptureInput) -> _Gathered:
            return _Gathered(tickets=("#10 Corefy",), ticket_refs=("10",))

        write = _Recorder()
        await capture_task_knowledge(
            CaptureInput(task_id="t-1", project_id="p-1"), gather=gather, write=write,
        )
        assert write.written[0]["ticket_refs"] == ("10",)

    @pytest.mark.asyncio
    async def test_a_merge_request_that_named_no_ticket_sends_none(self) -> None:
        """The opposed control. Without it, a writer that stamped a constant would pass the
        test above and put the same reference on every draft in the base."""

        async def gather(_inp: CaptureInput) -> _Gathered:
            return _Gathered()

        write = _Recorder()
        await capture_task_knowledge(
            CaptureInput(task_id="t-1", project_id="p-1"), gather=gather, write=write,
        )
        assert write.written[0]["ticket_refs"] == ()


class TestTheIdsReachTheRequest:
    """Hop two, at the seam where the request is actually built."""

    @staticmethod
    def _capture_request(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
        sent: list[Any] = []

        class _Stub:
            async def create_knowledge(self, request: Any) -> Any:
                sent.append(request)

                class _Resp:
                    json_payload = "{}"

                return _Resp()

        # Match the writer's local import even if the package attribute points at an old module.
        grpc_client = importlib.import_module("ai_council_shared.grpc_client")

        monkeypatch.setattr(
            grpc_client, "create_stub", lambda *_a, **_k: (_Stub(), object()),
        )

        async def _close(_channel: object) -> None:
            return None

        monkeypatch.setattr(grpc_client, "close_channel_safely", _close)
        return sent

    @pytest.mark.asyncio
    async def test_the_request_carries_the_reference_tags_with_a_stale_package_attribute(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        package = importlib.import_module("ai_council_shared")
        grpc_client = importlib.import_module("ai_council_shared.grpc_client")

        def unexpected_stub(*_args: Any, **_kwargs: Any) -> None:
            pytest.fail("The writer reached create_stub without the request recorder")

        monkeypatch.setattr(grpc_client, "create_stub", unexpected_stub)
        # Restoring sys.modules after a reimport can leave the package pointing elsewhere.
        monkeypatch.setattr(
            package, "grpc_client", SimpleNamespace(create_stub=None, close_channel_safely=None),
            raising=False,
        )

        sent = self._capture_request(monkeypatch)
        await mod._write_provisional_entry(
            project_id="p-1", title="t", content="c",
            provisional=True, provenance_source="mr", cited_files=["a.py"],
            work_ref="https://forge/x/-/merge_requests/9", ticket_refs=("10", "11"),
        )
        assert sent[0].tags == '["ticket_ref=10", "ticket_ref=11"]'

    @pytest.mark.asyncio
    async def test_no_reference_sends_no_tag_field_rather_than_an_empty_list(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`"[]"` would claim the entry declares an empty tag set; `""` says it declares
        none. The same distinction the work reference draws one field up, where a blank
        value would have put every draft into one shared slot."""
        sent = self._capture_request(monkeypatch)
        await mod._write_provisional_entry(
            project_id="p-1", title="t", content="c",
            provisional=True, provenance_source="mr", cited_files=["a.py"],
            work_ref="https://forge/x/-/merge_requests/9",
        )
        assert sent[0].tags == ""
