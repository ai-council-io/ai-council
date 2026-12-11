"""The seam a test uses to stand in for ``create_stub``.

Before AF-152, a test that wanted a fake stub patched TWO names in the module
under test — ``create_channel`` and the stub class — because production code
opened the channel and built the stub in two separate steps. Those two steps are
exactly what let a stub be built with no deadline at all, so they became one
(``create_stub(stub_class, address, *, timeout=...) -> (stub, channel)``), and
the old pair of patches now names things the module no longer has.

This is the replacement: ONE patch, dispatching by the stub class's name, so the
test reads as "graph-service answers with this, vector-service with that"
instead of restating betterproto's constructor shape. The recorded calls also
make the deadline itself assertable — the property the whole change is about —
without reaching into a mock's call args.

    with patch(
        "rag_service.enforcement.create_stub",
        side_effect=fake_create_stub(
            GraphServiceStub=graph_stub, VectorServiceStub=vector_stub,
        ),
    ):
        ...
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock


@dataclass
class StubCall:
    """One ``create_stub(...)`` the code under test made."""

    stub_class_name: str
    address: str
    timeout: float | None


@dataclass
class _FakeCreateStub:
    """Callable stand-in; keeps what it was asked for so tests can assert on it."""

    stubs: dict[str, Any]
    channel: Any
    calls: list[StubCall] = field(default_factory=list)

    def __call__(
        self,
        stub_class: Any,  # noqa: ANN401 — mirrors create_stub's own signature
        address: str = "",
        *,
        timeout: float | None = None,
    ) -> tuple[Any, Any]:
        name = getattr(stub_class, "__name__", str(stub_class))
        if name not in self.stubs:
            msg = (
                f"the code under test opened a {name}, which this test did not "
                f"stage; staged: {sorted(self.stubs)}"
            )
            raise AssertionError(msg)
        self.calls.append(
            StubCall(stub_class_name=name, address=address, timeout=timeout),
        )
        return self.stubs[name], self.channel


def fake_create_stub(
    *,
    channel: Any = None,  # noqa: ANN401 — any object with a close(); the helper swallows it
    **stubs_by_class_name: Any,  # noqa: ANN401
) -> _FakeCreateStub:
    """Build a ``create_stub`` stand-in that hands back the staged fakes.

    Args:
        channel: What to return as the channel half. Defaults to a ``MagicMock``,
            which ``close_channel_safely`` closes without complaint.
        **stubs_by_class_name: ``GraphServiceStub=fake`` — keyed by the generated
            class's name, which is what the production call site passes.
    """
    return _FakeCreateStub(
        stubs=dict(stubs_by_class_name),
        channel=channel if channel is not None else MagicMock(),
    )
