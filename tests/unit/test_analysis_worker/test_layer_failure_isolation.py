"""A crashing layer degrades its own layer — it never fakes a green run.

Two halves of the same 2026-07-24 incident, in which L7 died on a leidenalg
``BaseException`` and the run still reported success:

1. **Resume scope.** ``LayerMetadata`` survives across runs, and the retry
   path counted layers completed by a PREVIOUS job as done for THIS one. So
   attempt 1 crashed at L7, attempt 2 found "14 completed, 0 remaining" and
   stored nothing — L7–L10 never ran and the job went green.
2. **Blast radius.** One layer's crash aborted the entire activity instead of
   being reported as that layer's failure.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_plugins.context import AnalysisResult, Language
from ai_council_plugins.runner import PIPELINE_STEPS

ALL_STEP_KEYS = [step[0] for step in PIPELINE_STEPS]


class TestResumeScope:
    """A retry resumes what THIS job persisted, not what the project ever had."""

    @pytest.mark.asyncio
    async def test_retry_ignores_layers_completed_by_a_previous_job(self) -> None:
        """The incident, in one test: attempt 1 crashed at L7 having stored
        L0–L4 for this job; every layer carries metadata from an earlier run.
        Attempt 2 must re-run everything this job has not stored — above all
        the layer that crashed."""
        this_job = ["L0_stack", "L0_filesystem", "L1_structure",
                    "L2_dependencies", "L3_metrics"]

        async def completed(project_id: str, *, job_id: str = "") -> list[str]:
            return this_job if job_id else list(ALL_STEP_KEYS)

        with (
            patch("analysis_worker.core.get_completed_layers", side_effect=completed),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock, return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, _ = await _resolve_layers_to_run(
                project_id="p1",
                static_layers=None,
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
                is_retry=True,
                job_id="job-1",
            )

        assert layers_to_run is not None
        assert "L7_ddd" in layers_to_run
        assert not set(this_job) & set(layers_to_run)

    @pytest.mark.asyncio
    async def test_retry_that_stored_nothing_yet_runs_everything(self) -> None:
        """Attempt 2 of a job whose attempt 1 died before storing a single
        layer has nothing to resume from — it must start over, not inherit an
        older run's completion."""
        async def completed(project_id: str, *, job_id: str = "") -> list[str]:
            return [] if job_id else list(ALL_STEP_KEYS)

        with (
            patch("analysis_worker.core.get_completed_layers", side_effect=completed),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock, return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            layers_to_run, _ = await _resolve_layers_to_run(
                project_id="p1",
                static_layers=None,
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
                is_retry=True,
                job_id="job-1",
            )

        # None means "run all" to the runner.
        assert layers_to_run is None or set(layers_to_run) == set(ALL_STEP_KEYS)

    @pytest.mark.asyncio
    async def test_explicit_layers_still_read_project_wide_state(self) -> None:
        """Resume mode for an explicitly requested subset is about "has this
        layer ever been computed" — it must keep asking project-wide."""
        seen: list[str] = []

        async def completed(project_id: str, *, job_id: str = "") -> list[str]:
            seen.append(job_id)
            return ["L1_structure"]

        with (
            patch("analysis_worker.core.get_completed_layers", side_effect=completed),
            patch(
                "analysis_worker.core.load_layer_result",
                new_callable=AsyncMock, return_value=None,
            ),
        ):
            from analysis_worker.core import _resolve_layers_to_run

            await _resolve_layers_to_run(
                project_id="p1",
                static_layers=["L1_structure", "L2_dependencies"],
                explicit_layers=False,
                skipped_layers=set(),
                pipeline_steps=PIPELINE_STEPS,
                is_retry=True,
                job_id="job-1",
            )

        assert seen == [""]


class TestLayerMetadataCarriesTheJob:
    @pytest.mark.asyncio
    async def test_stored_layer_metadata_records_the_job_id(self) -> None:
        """Job-scoped resume can only work if the completion marker knows
        which job wrote it."""
        from analysis_worker import storage

        stored: list[Any] = []

        async def fake_store_graph(
            project_id: str, nodes: list[Any], edges: list[Any], **kwargs: Any,
        ) -> tuple[int, int]:
            stored.extend(nodes)
            return len(nodes), len(edges)

        result = AnalysisResult(layer="L7_ddd", language=Language.PYTHON)
        with patch.object(storage, "_store_graph", side_effect=fake_store_graph):
            await storage.store_layer_results("p1", "L7_ddd", result, job_id="job-1")

        meta = [n for n in stored if getattr(n, "label", "") == "LayerMetadata"]
        assert meta, "no LayerMetadata node stored"
        assert meta[0].properties["job_id"] == "job-1"


class _Boom(BaseException):
    """A C-extension style failure: NOT an ``Exception`` subclass."""


class TestLayerCrashIsolation:
    """One broken analyzer must not take the whole pipeline with it."""

    @staticmethod
    async def _run(hook_name: str, exc: BaseException) -> tuple[list[str], list[str]]:
        """Run the agnostic step with a hook that raises; return (errors, completed)."""
        from ai_council_plugins import runner

        errors: list[str] = []
        completed: list[str] = []

        async def on_error(layer_key: str, display: str, err: BaseException) -> None:
            errors.append(f"{layer_key}: {err}")

        async def on_complete(
            layer_key: str, display: str, result: object,
        ) -> AnalysisResult | None:
            completed.append(layer_key)
            return None

        state = runner._PipelineState(  # noqa: SLF001 — unit under test
            pm=None,  # type: ignore[arg-type]
            project_id="p1",
            project_path=None,  # type: ignore[arg-type]
            primary_lang=None,  # type: ignore[arg-type]
            active_languages=[],
            files_by_lang={},
            all_files=[],
            results={},
            lang_result_cache={},
            affected_scope=None,
            on_layer_start=None,
            on_layer_complete=on_complete,
            on_layer_error=on_error,
        )

        async def raise_it(*_args: Any, **_kwargs: Any) -> AnalysisResult | None:
            raise exc

        with patch.object(runner, "_run_single_agnostic_layer", side_effect=raise_it):
            nodes, edges = await runner._process_agnostic_step(  # noqa: SLF001
                state, "L7_ddd", "L7", hook_name, [],
            )

        assert (nodes, edges) == (0, 0)
        return errors, completed

    @pytest.mark.asyncio
    async def test_base_exception_is_reported_not_raised(self) -> None:
        """leidenalg raises a bare ``BaseException`` — the very type that slips
        through ``except Exception``."""
        errors, completed = await self._run("analyze_ddd", _Boom("weight vector"))

        assert errors and "L7_ddd" in errors[0] and "weight vector" in errors[0]
        assert completed == [], "a crashed layer must not be marked completed"

    @pytest.mark.asyncio
    async def test_ordinary_exception_is_reported_too(self) -> None:
        errors, completed = await self._run("analyze_ddd", RuntimeError("nope"))

        assert errors and "nope" in errors[0]
        assert completed == []

    @pytest.mark.asyncio
    async def test_cancellation_still_propagates(self) -> None:
        """Temporal cancels an activity with ``CancelledError`` — swallowing it
        would keep the pipeline grinding through a cancelled run."""
        with pytest.raises(asyncio.CancelledError):
            await self._run("analyze_ddd", asyncio.CancelledError())

    @pytest.mark.asyncio
    async def test_language_specific_layer_crash_is_isolated_too(self) -> None:
        from ai_council_plugins import runner

        errors: list[str] = []

        async def on_error(layer_key: str, display: str, err: BaseException) -> None:
            errors.append(layer_key)

        state = runner._PipelineState(  # noqa: SLF001
            pm=None,  # type: ignore[arg-type]
            project_id="p1",
            project_path=None,  # type: ignore[arg-type]
            primary_lang=None,  # type: ignore[arg-type]
            active_languages=[],
            files_by_lang={},
            all_files=[],
            results={},
            lang_result_cache={},
            affected_scope=None,
            on_layer_start=None,
            on_layer_complete=None,
            on_layer_error=on_error,
        )

        async def raise_it(*_args: Any, **_kwargs: Any) -> dict[Any, Any]:
            raise _Boom("segfault-ish")

        with patch.object(runner, "_run_layer_for_all_languages", side_effect=raise_it):
            nodes, edges = await runner._process_lang_specific_step(  # noqa: SLF001
                state, "L3_metrics", "L3", "analyze_metrics",
            )

        assert (nodes, edges) == (0, 0)
        assert errors == ["L3_metrics"]
