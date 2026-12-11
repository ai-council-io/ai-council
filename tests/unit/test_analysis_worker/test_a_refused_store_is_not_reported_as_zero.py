"""A layer whose data graph-service REFUSED must not report what an empty layer reports.

Measured on the live stand 2026-08-27 (AF-384). A layer whose write was refused printed:

    ERROR analysis_worker.storage: Failed to store graph data for layer L0_filesystem
    ERROR analysis_worker.storage: Failed to store metadata for layer L0_filesystem
    INFO  analysis_worker.storage: Layer L0_filesystem stored: nodes=0, edges=0, vectors=0

and the run ended `Analysis complete: nodes=0, edges=0, vectors=0` with the job row COMPLETED and
an EMPTY `error_message`. "Stored nothing" and "was not allowed to store" were one value, one log
line and one job outcome.

## The fourth instance of a habit this project already tracks

`knowledge/decision/da63292f`, rule 3: *"Never `except Exception: log.warning(...)` on a step the
user is waiting for. Either the step is optional and its failure is COLLECTED into the job's
errors, or it is not optional and the job fails. Silence is the one option that is always wrong."*
It lists three — `analyze_project.py`, `scan_service/clone.py`,
`orchestrator/activities/clone_repo.py`. `store_layer_results` is the fourth, and the remedy is the
one that series already prescribes and that vectorization already follows: collect into
`acc.errors`, which the workflow folds into the job's `error_message`.

## What this deliberately does NOT change — the tracker item asked for it, and it is wrong

AF-384's acceptance says "a job with unstored layers must not reach COMPLETED". Following that
would break the product. The job row is persisted as the literal `"completed"` WITH a non-empty
`error_message` **by contract**: `completed_with_errors` exists only on the NATS event and the
workflow output, never as a row status. The UI's single recognition key is
`hasWarnings(job) = job.status === 'COMPLETED' && Boolean(job.error_message)`
(`ui/src/features/analysis/lib/job-status.ts`), read by three surfaces. Changing the status
vocabulary would turn every existing warning green — the precise regression that contract exists
to prevent, and it is marked in the code as "do not fix this into a status match".

So the target is not the status. It is that `error_message` must stop being EMPTY when a layer's
data never reached the graph.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_plugins.context import AnalysisResult, Language, NodeData


def _result() -> AnalysisResult:
    """A layer result carrying one node, so a refusal has something to lose."""
    return AnalysisResult(
        layer="L0_filesystem",
        language=Language.PYTHON,
        nodes=[NodeData(fqn="p1::file/a.py", label="File", properties={})],
        edges=[],
        metadata={},
    )


def _empty_result() -> AnalysisResult:
    """A layer that honestly found nothing — the control's subject."""
    return AnalysisResult(
        layer="L0_filesystem", language=Language.PYTHON, nodes=[], edges=[], metadata={},
    )


def _is_metadata(call: Any) -> bool:
    nodes = call.args[1]
    return bool(nodes) and getattr(nodes[0], "label", "") == "LayerMetadata"


class TestARefusedWriteIsDistinguishableFromAnEmptyLayer:
    """The subject: two situations that produced one value must produce two."""

    @pytest.mark.asyncio
    async def test_a_refused_graph_write_carries_its_cause(self) -> None:
        from analysis_worker import storage

        refusal = "Writing in read access mode not allowed"
        with patch.object(
            storage, "_store_graph", new=AsyncMock(side_effect=RuntimeError(refusal)),
        ):
            stats = await storage.store_layer_results("p1", "L0_filesystem", _result())

        assert stats.store_error, (
            "a refused write reported nothing — indistinguishable from an empty layer"
        )
        assert refusal in stats.store_error, (
            "the cause must travel: a reader who cannot open the container log has only this"
        )

    @pytest.mark.asyncio
    async def test_a_layer_that_genuinely_stored_nothing_reports_no_error(self) -> None:
        """CONTROL, and it is what makes the test above mean anything.

        Layers legitimately produce nothing — a project with no Dockerfile, an incremental run
        whose slice is untouched. A fix that reported those as failures would put a warning
        banner on every clean run, and the signal would be worth nothing inside a day. The
        broken and fixed versions must DISAGREE above and AGREE here.
        """
        from analysis_worker import storage

        with patch.object(storage, "_store_graph", new=AsyncMock(return_value=(0, 0))):
            stats = await storage.store_layer_results("p1", "L0_filesystem", _empty_result())

        assert stats.store_error == ""
        assert stats.nodes_stored == 0

    @pytest.mark.asyncio
    async def test_the_log_line_does_not_claim_a_store_that_was_refused(self) -> None:
        """The line an operator reads said `stored: nodes=0` on a refusal.

        Asserted on the emitted record rather than on the return value, because the log is a
        SEPARATE reader of the same fact, and it is the one that misled first.
        """
        from analysis_worker import storage

        with (
            patch.object(
                storage, "_store_graph", new=AsyncMock(side_effect=RuntimeError("refused")),
            ),
            patch.object(storage.logger, "info") as info,
        ):
            await storage.store_layer_results("p1", "L0_filesystem", _result())

        said = " ".join(str(c.args) for c in info.call_args_list).lower()
        assert "stored:" not in said, (
            f"the INFO line still reports a store that was refused: {said}"
        )


class TestARefusedWriteDoesNotStampTheLayerDone:
    """`LayerMetadata` is what `get_completed_layers` reads to resume a retry.

    Writing it after a refused graph write tells the next attempt the layer is finished, so the
    data is never re-stored. The two writes sit in SEPARATE `try` blocks and are independent: on
    the live stand both failed together only because both met the same refusal.
    """

    @pytest.mark.asyncio
    async def test_a_refused_graph_write_is_not_followed_by_a_completion_stamp(self) -> None:
        from analysis_worker import storage

        async def refuse_data_accept_metadata(
            _pid: str, nodes: list[Any], _edges: list[Any], **_kw: Any,
        ) -> tuple[int, int]:
            if nodes and getattr(nodes[0], "label", "") == "LayerMetadata":
                return (1, 0)
            raise RuntimeError("refused")

        fake = AsyncMock(side_effect=refuse_data_accept_metadata)
        with patch.object(storage, "_store_graph", new=fake):
            await storage.store_layer_results("p1", "L0_filesystem", _result())

        assert not [c for c in fake.call_args_list if _is_metadata(c)], (
            "the layer was stamped complete after its data was refused — a retry will skip it"
        )

    @pytest.mark.asyncio
    async def test_a_layer_that_stored_nothing_is_still_stamped_complete(self) -> None:
        """CONTROL, in the direction that would otherwise cost an infinite loop.

        An empty layer must still be stamped, or every retry re-runs it forever. This is why the
        stamp is gated on "the write was refused" and never on "nodes_stored == 0" — those look
        identical at the call site and mean opposite things.
        """
        from analysis_worker import storage

        fake = AsyncMock(return_value=(0, 0))
        with patch.object(storage, "_store_graph", new=fake):
            await storage.store_layer_results("p1", "L0_filesystem", _empty_result())

        assert [c for c in fake.call_args_list if _is_metadata(c)], (
            "an honestly-empty layer was left unstamped — every retry would re-run it"
        )


class TestTheCauseReachesTheJobRecord:
    """The last hop: `acc.errors` is what the workflow folds into `job.error_message`.

    A cause that stops at the return value is the same defect one layer up — the reader of the
    analysis page still sees a clean green run.
    """

    @pytest.mark.asyncio
    async def test_a_refused_store_lands_in_the_accumulator_errors(self) -> None:
        from analysis_worker.core import _AnalysisAccumulator, _store_completed_layer
        from analysis_worker.storage import StorageStats

        acc = _AnalysisAccumulator()
        stats = StorageStats(store_error="graph data: Writing in read access mode not allowed")
        with (
            patch("analysis_worker.core.store_layer_results", new=AsyncMock(return_value=stats)),
            patch("analysis_worker.core.activity.heartbeat"),
        ):
            await _store_completed_layer("p1", "L0_filesystem", _result(), acc, None, {}, "job-1")

        assert acc.errors, "the cause never reached the job — error_message stays empty"
        assert "L0_filesystem" in acc.errors[0], "the reader must learn WHICH layer was lost"

    @pytest.mark.asyncio
    async def test_a_clean_store_adds_no_error(self) -> None:
        """CONTROL: a successful layer leaves `errors` untouched.

        Without it, a fix appending unconditionally would paint every run amber, and the warning
        would stop being read — the failure mode the amber banner exists to avoid.
        """
        from analysis_worker.core import _AnalysisAccumulator, _store_completed_layer
        from analysis_worker.storage import StorageStats

        acc = _AnalysisAccumulator()
        with (
            patch(
                "analysis_worker.core.store_layer_results",
                new=AsyncMock(return_value=StorageStats(nodes_stored=7)),
            ),
            patch("analysis_worker.core.activity.heartbeat"),
        ):
            await _store_completed_layer("p1", "L0_filesystem", _result(), acc, None, {}, "job-1")

        assert acc.errors == []
        assert acc.total_nodes == 7
