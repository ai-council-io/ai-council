"""`one_shot_call` holds what fifteen copies used to hold separately (AF-290).

## What was measured

Fifteen classes named `_OneShot*Stub` across three services carried the same four lines:
create the stub with the deadline on the CONSTRUCTOR, call, close in `finally`. They exist
for a real reason — callers are typed against a Protocol and need an injectable object — but
the invariant inside them did not need repeating.

The cost is on record rather than assumed. One defect (a per-call `timeout=None`, which
betterproto reads as "inherit the stub's default") was fixed in twelve of them one at a time,
and a thirteenth copy written afterwards would have carried it straight back.

Structurally they had already drifted: hashing each class body with docstrings stripped gave
**ten distinct shapes for fifteen classes**, and one of them — `_OneShotGraphStub` in
task-workspace-service — had privately arrived at exactly this helper, for one file.

## Why this file exists beside the caller's own test

`test_one_shot_graph_stub.py` pins the caller that fans out under `asyncio.gather`, because
that is where the 2026-05-27 race actually happened. This one pins the PROPERTY at its new
home, so it holds for the other fourteen too — none of which has a concurrency test of its
own, and none of which needs one now.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.grpc_client import one_shot_call


class _FakeChannel:
    _next = 0

    def __init__(self) -> None:
        _FakeChannel._next += 1
        self.id = _FakeChannel._next
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _FakeStub:
    def __init__(self, channel: _FakeChannel, timeout: float | None) -> None:
        self.channel = channel
        self.timeout = timeout

    async def rpc(self, request: object) -> str:
        await asyncio.sleep(0.01)
        if self.channel.closed:
            raise RuntimeError(f"channel {self.channel.id} closed mid-RPC")
        return f"ok-{self.channel.id}-{request}"


def _fake_create_stub(
    _cls: object, _addr: str, *, timeout: float | None = None,
) -> tuple[_FakeStub, _FakeChannel]:
    channel = _FakeChannel()
    return _FakeStub(channel, timeout), channel


class TestTheChannelBelongsToItsOwnCall:
    @pytest.mark.asyncio
    async def test_concurrent_calls_never_close_another_call_s_channel(self) -> None:
        """The invariant the fifteen copies each held: channel and stub are LOCALS.

        `one_shot_call` keeps both in its own frame, so a coroutine cannot reach another's.
        Held here once instead of in fifteen places that could each lose it separately.
        """
        with patch(
            "ai_council_shared.grpc_client.create_stub", side_effect=_fake_create_stub,
        ):
            results = await asyncio.gather(
                *(
                    one_shot_call(_FakeStub, "addr", lambda s, i=i: s.rpc(i), timeout=None)
                    for i in range(10)
                ),
                return_exceptions=True,
            )

        assert all(not isinstance(r, BaseException) for r in results), results
        assert len({str(r) for r in results}) == 10, f"calls shared a channel: {results}"

    @pytest.mark.asyncio
    async def test_the_channel_is_closed_exactly_once_even_when_the_call_raises(
        self,
    ) -> None:
        """`finally`, not a happy-path close: a failing RPC must not leak its channel."""
        opened: list[_FakeChannel] = []

        def _capture(*a: Any, **kw: Any) -> tuple[_FakeStub, _FakeChannel]:
            stub, channel = _fake_create_stub(*a, **kw)
            opened.append(channel)
            return stub, channel

        async def _boom(_stub: _FakeStub) -> str:
            raise ValueError("downstream said no")

        with (
            patch("ai_council_shared.grpc_client.create_stub", side_effect=_capture),
            pytest.raises(ValueError, match="downstream said no"),
        ):
            await one_shot_call(_FakeStub, "addr", _boom, timeout=None)

        assert [c.closed for c in opened] == [1], (
            f"the channel must be closed exactly once on the failure path; got {opened}"
        )


class TestTheDeadlineGoesOnTheStub:
    @pytest.mark.asyncio
    async def test_the_timeout_reaches_the_constructor_not_the_call(self) -> None:
        """`None` means "no deadline" only at construction; per call it means "inherit".

        That is the defect fixed twelve times over (post-mortem 836b87d2 / b3e3e78c), and
        the reason this helper takes `timeout` rather than letting each caller decide where
        to put it.
        """
        built: list[float | None] = []

        def _record(_cls: object, _addr: str, *, timeout: float | None = None) -> Any:
            built.append(timeout)
            return _fake_create_stub(_cls, _addr, timeout=timeout)

        with patch("ai_council_shared.grpc_client.create_stub", side_effect=_record):
            await one_shot_call(_FakeStub, "addr", lambda s: s.rpc(1), timeout=42.0)

        assert built == [42.0], f"the deadline never reached the stub factory; got {built}"


class TestNoSixteenthCopy:
    """A one-shot stub may not re-invent the invariant locally.

    The audit's evidence for consolidating was that one defect had to be fixed twelve times.
    Nothing stops a fifteenth author from writing the four lines again — except this, which
    DISCOVERS the population rather than listing it, so a class added tomorrow is covered
    without anyone remembering to add its name.
    """

    @staticmethod
    def _one_shot_classes() -> list[tuple[str, str, str]]:
        import ast
        import pathlib

        root = pathlib.Path(__file__).resolve().parents[3]
        out: list[tuple[str, str, str]] = []
        for base in ("services", "packages"):
            for path in (root / base).rglob("*.py"):
                if "/src/" not in str(path) or any(
                    p in path.parts for p in (".venv", "node_modules", "__pycache__", "dist")
                ):
                    continue
                try:
                    tree = ast.parse(path.read_text(encoding="utf-8"))
                except SyntaxError:  # pragma: no cover
                    continue
                for node in ast.walk(tree):
                    if isinstance(node, ast.ClassDef) and node.name.startswith("_OneShot"):
                        out.append((str(path.relative_to(root)), node.name, ast.unparse(node)))
        return out

    def test_the_sweep_finds_the_population(self) -> None:
        """Without this, a walk that matched nothing would pass the check below."""
        classes = self._one_shot_classes()
        assert len(classes) >= 10, (
            f"the walk found {len(classes)} one-shot stubs, which means the discovery is "
            f"broken rather than the code being clean"
        )

    def test_none_of_them_opens_a_channel_itself(self) -> None:
        offenders = [
            f"{path}::{name}"
            for path, name, body in self._one_shot_classes()
            if "create_stub(" in body or "close_channel_safely(" in body
        ]
        assert not offenders, (
            f"{offenders} build their own channel instead of calling `one_shot_call`. That is "
            f"the shape that made one defect cost twelve separate fixes — a per-call "
            f"`timeout=None` betterproto reads as 'inherit', on a stub whose default was also "
            f"None (post-mortem 836b87d2 / b3e3e78c)."
        )
