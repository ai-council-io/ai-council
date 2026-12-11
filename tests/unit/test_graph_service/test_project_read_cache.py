"""A project's summary answers are kept until a write names the project (`project_read_cache`).

Every control here is one the broken version answers differently: a cache that never drops
answers a stale number after a write; one that drops everything on every write answers right but
recomputes the other project; one that keeps an answer read across a write keeps the pre-write
number for good. The volume test feeds ten times the largest answer measured.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from graph_service.domain.project_read_cache import ProjectReadCache, write_scopes

from tests.scale_profile import HEADROOM, LARGEST_SUMMARY_PAYLOAD_BYTES

A = "a1000000-0000-4000-8000-000000000001"
B = "12e860e7-5b33-4bdf-969b-978719d3c8af"


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Compute:
    """An answer that counts how often it was computed, and says which count it is."""

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        return json.dumps({"project": self.project_id, "computed": self.calls})


async def _read(cache: ProjectReadCache, compute: _Compute, rpc: str = "stats", key: str = "") -> int:
    return json.loads(await cache.read(rpc, compute.project_id, key, compute))["computed"]


class TestAnAnswerIsKeptUntilItsProjectIsWritten:
    async def test_a_second_read_is_served_without_computing(self) -> None:
        cache, a = ProjectReadCache(), _Compute(A)
        assert await _read(cache, a) == 1
        assert await _read(cache, a) == 1
        assert a.calls == 1

    async def test_a_write_naming_the_project_drops_its_answer(self) -> None:
        cache, a = ProjectReadCache(), _Compute(A)
        await _read(cache, a)
        cache.note_write(frozenset({A}))
        assert await _read(cache, a) == 2

    async def test_a_write_naming_another_project_keeps_this_one(self) -> None:
        cache, a, b = ProjectReadCache(), _Compute(A), _Compute(B)
        await _read(cache, a)
        await _read(cache, b)
        cache.note_write(frozenset({B}))
        assert await _read(cache, a) == 1, "a write to B recomputed A"
        assert await _read(cache, b) == 2

    async def test_a_write_naming_no_project_drops_every_answer(self) -> None:
        cache, a, b = ProjectReadCache(), _Compute(A), _Compute(B)
        await _read(cache, a)
        await _read(cache, b)
        cache.note_write(None)
        assert await _read(cache, a) == 2
        assert await _read(cache, b) == 2

    async def test_each_rpc_and_request_is_its_own_answer(self) -> None:
        cache, a = ProjectReadCache(), _Compute(A)
        await _read(cache, a, rpc="stats")
        await _read(cache, a, rpc="health_score")
        await _read(cache, a, rpc="findings", key="branch=main")
        await _read(cache, a, rpc="findings", key="")
        assert a.calls == 4


class TestAReadAcrossAWriteIsNotKept:
    async def test_an_answer_computed_while_its_project_was_written_is_returned_and_dropped(self) -> None:
        cache = ProjectReadCache()
        reading = asyncio.Event()
        written = asyncio.Event()
        calls = 0

        async def slow() -> str:
            nonlocal calls
            calls += 1
            reading.set()
            await written.wait()
            return json.dumps({"computed": calls})

        pending = asyncio.create_task(cache.read("stats", A, "", slow))
        await reading.wait()
        cache.note_write(frozenset({A}))
        written.set()
        assert json.loads(await pending)["computed"] == 1
        assert cache.size_bytes() == 0, "an answer read across a write was kept"
        # The first answer may predate the write: it must not be what the next reader gets.
        assert json.loads(await cache.read("stats", A, "", slow))["computed"] == 2


class TestTheBackstopAndTheBound:
    async def test_an_answer_older_than_the_ttl_is_computed_again(self) -> None:
        clock = _Clock()
        cache, a = ProjectReadCache(ttl_seconds=60.0, clock=clock), _Compute(A)
        await _read(cache, a)
        clock.now += 59.0
        assert await _read(cache, a) == 1
        clock.now += 2.0
        assert await _read(cache, a) == 2

    async def test_an_id_no_write_can_name_is_never_kept(self) -> None:
        cache, odd = ProjectReadCache(), _Compute("p-not-a-uuid")
        await _read(cache, odd)
        await _read(cache, odd)
        assert odd.calls == 2

    async def test_ten_times_the_largest_answer_never_holds_more_than_the_bound(self) -> None:
        payload = "x" * (LARGEST_SUMMARY_PAYLOAD_BYTES * HEADROOM)
        bound = len(payload) * 3
        cache = ProjectReadCache(max_bytes=bound)

        async def big() -> str:
            return payload

        for i in range(10):
            await cache.read("findings", f"{i:08d}-0000-0000-0000-000000000000", "", big)
            assert cache.size_bytes() <= bound
        assert cache.size_bytes() > 0

    async def test_an_answer_larger_than_the_bound_is_served_and_not_kept(self) -> None:
        cache = ProjectReadCache(max_bytes=10)
        a = _Compute(A)
        await _read(cache, a)
        await _read(cache, a)
        assert a.calls == 2
        assert cache.size_bytes() == 0


class TestWhoAWriteNames:
    def test_a_project_id_parameter_names_its_project(self) -> None:
        assert write_scopes({"pid": A}) == frozenset({A})

    def test_an_overlay_and_an_fqn_name_their_base_project(self) -> None:
        assert write_scopes({"scope": f"{A}::overlay/branch/r/main", "fqn": f"{B}::file/x.py"}) == frozenset({A, B})

    def test_rows_of_a_batch_name_every_project_they_carry(self) -> None:
        rows = [
            {"fqn": f"{A}::python_function/x", "properties": {"project_id": A, "loc": 3}},
            {"source_fqn": f"{B}::file/y.py", "target_fqn": f"{B}::python_function/y"},
        ]
        assert write_scopes({"nodes": rows}) == frozenset({A, B})

    def test_a_list_of_projects_names_them_all(self) -> None:
        assert write_scopes({"pids": [A, B]}) == frozenset({A, B})

    def test_a_write_naming_no_project_is_unattributed(self) -> None:
        assert write_scopes({}) is None
        assert write_scopes({"name": "stable", "limit": 5, "blind_reading": False}) is None

    @pytest.mark.parametrize("value", [f"{A}x", f"x{A}", A.upper()[:30], "::" + A])
    def test_a_string_that_only_resembles_a_project_is_not_one(self, value: str) -> None:
        assert write_scopes({"pid": value}) is None
