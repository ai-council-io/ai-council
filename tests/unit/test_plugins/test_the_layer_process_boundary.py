"""The layer process boundary: what crosses it, in what order, and what a caller sees when it breaks.

Every test here starts a REAL child process through ``run_in_layer_process`` and talks to it over
the real pipes; only the pipeline the child runs is a stand-in (``tests/layer_process_doubles.py``),
so the subject is the boundary itself. The real pipeline over real plugins is
``test_a_layer_never_holds_the_callers_event_loop.py``.
"""

from __future__ import annotations

import asyncio
import os
import struct
from pathlib import Path

import pytest
from ai_council_plugins import layer_process
from ai_council_plugins.context import AnalysisResult
from ai_council_plugins.layer_process import (
    LayerCallbacks,
    LayerCrashError,
    LayerProcessError,
    PipelineRequest,
    run_in_layer_process,
)

from tests import layer_process_doubles as doubles

_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def child_sees_the_tests(monkeypatch: pytest.MonkeyPatch) -> None:
    """The child imports ``tests.layer_process_doubles`` by name, so it needs the repository root."""
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, [str(_ROOT), os.environ.get("PYTHONPATH")])))


def _request(**fields: object) -> PipelineRequest:
    return PipelineRequest(project_path=Path("/nonexistent"), project_id="p1", **fields)  # type: ignore[arg-type]


def _pipeline(name: str) -> str:
    return f"tests.layer_process_doubles:{name}"


def _children() -> dict[int, str]:
    """Live layer processes whose parent is this test process (read from /proc, not from our records).

    Only layer processes: a pytest-xdist worker runs other tests' children too, and counting those
    made this instrument report a leak the boundary never had (seen 2026-10-23 in a parallel run).
    """
    mine = os.getpid()
    found: dict[int, str] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        fields = stat[stat.rindex(")") + 2:].split()
        if int(fields[1]) == mine and fields[0] != "Z" and "child_main" in cmdline:
            found[int(entry.name)] = cmdline
    return found


class _Recorder:
    """The caller's side of a run: every callback recorded in arrival order."""

    def __init__(self, replacement: AnalysisResult | None = None) -> None:
        self.events: list[tuple[str, ...]] = []
        self.results: dict[str, AnalysisResult] = {}
        self.errors: list[tuple[str, str, BaseException]] = []
        self._replacement = replacement

    async def start(self, display: str, index: int, total: int) -> None:
        self.events.append(("start", display, str(index), str(total)))

    async def complete(self, key: str, display: str, result: AnalysisResult) -> AnalysisResult | None:
        self.events.append(("complete", key))
        self.results[key] = result
        return self._replacement if key == "L1_structure" else None

    async def error(self, key: str, display: str, exc: BaseException) -> None:
        self.events.append(("error", key))
        self.errors.append((key, display, exc))

    def callbacks(self) -> LayerCallbacks:
        return LayerCallbacks(self.start, self.complete, self.error)


@pytest.mark.asyncio
async def test_a_replacement_the_caller_returns_is_what_the_next_layer_reads() -> None:
    """``on_layer_complete`` may return a replacement (incremental L5/L8 read back whole, ADR-027):
    it must travel back INTO the child, or the layers after it count the delta again."""
    recorder = _Recorder(replacement=doubles.layer("L1_structure", nodes=7, marker="from the graph"))

    await run_in_layer_process(_request(), recorder.callbacks(), pipeline=_pipeline("echo_the_replacement"))

    assert [e[1] for e in recorder.events] == ["L1_structure", "L2_dependencies"]
    assert len(recorder.results["L1_structure"].nodes) == 3
    assert recorder.results["L2_dependencies"].metadata["saw"] == ("from the graph", 7)


@pytest.mark.asyncio
async def test_no_replacement_reaches_the_next_layer_as_none() -> None:
    recorder = _Recorder(replacement=None)

    await run_in_layer_process(_request(), recorder.callbacks(), pipeline=_pipeline("echo_the_replacement"))

    assert recorder.results["L2_dependencies"].metadata["saw"] is None


@pytest.mark.asyncio
async def test_a_crashed_layer_reaches_the_caller_with_its_own_words_and_the_run_goes_on() -> None:
    """The original exception cannot cross (a C extension's need not pickle — the double's refuses
    to); the caller gets one whose text is the original's, so ``f"Layer L7 failed: {exc}"`` on the
    job reads exactly as it did when layers ran in-process."""
    recorder = _Recorder()

    await run_in_layer_process(_request(), recorder.callbacks(), pipeline=_pipeline("crash_one_layer"))

    (key, display, exc), = recorder.errors
    assert (key, display) == ("L7_ddd", "L7")
    assert isinstance(exc, LayerCrashError)
    assert str(exc) == "weight vector not the same size"
    assert exc.type_name == "Boom"
    assert recorder.events[-1] == ("complete", "L8_smells"), "the run must go on past a crashed layer"


@pytest.mark.asyncio
async def test_a_killed_layer_process_fails_the_run_naming_the_layer_and_the_signal() -> None:
    recorder = _Recorder()

    with pytest.raises(LayerProcessError) as caught:
        await run_in_layer_process(_request(), recorder.callbacks(), pipeline=_pipeline("die_inside_a_layer"))

    text = str(caught.value)
    assert "L3" in text and "SIGKILL" in text and "p1" in text, text
    assert "OOM" in text, "SIGKILL is what the OOM killer sends; the reader must be told"
    assert recorder.events == [("start", "L3", "3", "12")]
    assert not _children()


@pytest.mark.asyncio
async def test_a_pipeline_failing_outside_a_layer_fails_the_run_with_its_cause() -> None:
    with pytest.raises(LayerProcessError) as caught:
        await run_in_layer_process(_request(), _Recorder().callbacks(), pipeline=_pipeline("fail_outside_a_layer"))

    assert "ValueError: unknown layer 'L99'" in str(caught.value)
    assert not _children()


@pytest.mark.asyncio
async def test_what_a_layer_prints_does_not_land_inside_a_frame() -> None:
    recorder = _Recorder()

    await run_in_layer_process(_request(), recorder.callbacks(), pipeline=_pipeline("write_to_stdout"))

    result = recorder.results["L1_structure"]
    assert (len(result.nodes), len(result.edges)) == (5, 4)


@pytest.mark.asyncio
async def test_a_cancelled_run_leaves_no_layer_process_behind() -> None:
    """Temporal cancels an activity by cancelling its task; the child computing for it must go too."""
    recorder = _Recorder()
    run = asyncio.create_task(
        run_in_layer_process(_request(), recorder.callbacks(), pipeline=_pipeline("hold_a_layer")),
    )
    while not recorder.events:
        await asyncio.sleep(0.05)
    assert _children(), "the instrument must see the child while it runs"

    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run

    assert not _children()


@pytest.mark.asyncio
async def test_a_callback_that_fails_fails_the_run_with_its_own_exception_and_stops_the_child() -> None:
    """A store that fails ends the run as it did in-process: its exception, not a wrapper."""

    async def store_fails(key: str, display: str, result: AnalysisResult) -> AnalysisResult | None:
        raise RuntimeError("batch_upsert refused")

    with pytest.raises(RuntimeError, match="batch_upsert refused"):
        await run_in_layer_process(
            _request(), LayerCallbacks(on_layer_complete=store_fails), pipeline=_pipeline("write_to_stdout"),
        )
    assert not _children()


@pytest.mark.asyncio
async def test_preloaded_results_arrive_whole() -> None:
    """Preloaded layers (resume, incremental) cross in chunks like any result; the child must see
    every row and every attribute, and ``None`` must stay ``None`` rather than become ``{}``."""
    big = doubles.layer("L3_metrics", nodes=4_321, edges=9_876, file_fqns={"a.py": "m.a"})
    big.errors.append("one file did not parse")
    recorder = _Recorder()

    await run_in_layer_process(
        _request(preloaded_results={"L3_metrics": big, "L1_structure": doubles.layer("L1_structure")}),
        recorder.callbacks(), pipeline=_pipeline("echo_the_preloaded"),
    )
    assert recorder.results["L9_quality"].metadata["arrived"] == {
        "L3_metrics": (4_321, 9_876, {"file_fqns": {"a.py": "m.a"}}, ["one file did not parse"]),
        "L1_structure": (0, 0, {}, []),
    }

    await run_in_layer_process(_request(), recorder.callbacks(), pipeline=_pipeline("echo_the_preloaded"))
    assert recorder.results["L9_quality"].metadata["arrived"] is None


def _link_reading(data: bytes, *, eof: bool) -> layer_process._ParentLink:  # noqa: SLF001
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    if eof:
        reader.feed_eof()
    return layer_process._ParentLink(reader, writer=None)  # type: ignore[arg-type]  # noqa: SLF001


@pytest.mark.asyncio
async def test_bytes_that_are_not_frames_fail_the_run_instead_of_waiting_for_them() -> None:
    """Seen 2026-10-23 with fd 1 left to the child's own stdout: a ``print`` became the length of a
    7-exabyte frame, the parent waited for it, the child waited for the parent's answer — forever."""
    link = _link_reading(b"a plugin printing to stdout\n", eof=False)

    with pytest.raises(LayerProcessError, match="not frames"):
        await asyncio.wait_for(link.receive(), 5)  # without the guard it waits for 7 exabytes


@pytest.mark.asyncio
async def test_a_frame_whose_body_never_comes_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(layer_process, "_FRAME_BODY_SECONDS", 0.2)
    link = _link_reading(struct.pack(">Q", 100) + b"only ten b", eof=False)

    with pytest.raises(LayerProcessError, match="did not arrive"):
        await asyncio.wait_for(link.receive(), 5)  # without the guard it waits for the other 90 bytes


@pytest.mark.asyncio
async def test_a_frame_that_does_not_decode_fails_the_run_naming_why() -> None:
    link = _link_reading(struct.pack(">Q", 9) + b"not a pkl", eof=True)

    with pytest.raises(LayerProcessError, match="does not decode"):
        await link.receive()
