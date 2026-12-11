"""Debouncer workflow for the APOC on-mutation export (P0.3.e / ADR-023).

Signal source lives in ``graph-service`` (T0.3.f): every successful
convention/knowledge mutation emits a ``mutation`` signal against
``apoc-export-debouncer-<project_id>``, which ``signal_with_start`` auto-
starts on first arrival. The workflow then waits 30 s of quiet before
running the export activity chain, so a burst of mutations collapses to
one bundle instead of flooding object storage.

One activity per fire
---------------------

``export_project_bundle`` reads the subgraph, resolves its authors, builds
the canonical bundle and writes it to object storage, and returns only a
receipt (``ExportedBundle``). The bundle never crosses an activity boundary:
Temporal refuses a payload past 2 MiB, and one project's knowledge is tens of
megabytes. Until ``_ONE_ACTIVITY_PATCH`` a fire was four activities passing
the subgraph and the bundle's bytes between them, which no project of real
size could finish (``knowledge/note/e059226cb21e4289ad48662d14b0ac97``);
that chain stays only for a history recorded before the patch. The workflow catches and logs per-fire
failures so a transient outage does not poison the long-running workflow.

History bounding
----------------

One workflow runs for the lifetime of the project. To keep Temporal
event history tractable, ``continue_as_new`` is called after
``_MAX_FIRES_BEFORE_CAN``. ``--max-history-length`` on the Temporal side
additionally forces a rotation, but the explicit counter is the
primary strategy.
"""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.export import collect_author_ids

    # Named from the modules that DEFINE them, not from the package that re-exports them.
    # Temporal resolves these dataclasses' field annotations with `get_type_hints` inside
    # the workflow sandbox, and passthrough puts only the module an import NAMES into the
    # sandbox's `sys.modules` — `from ai_council_shared.export import RawKnowledgeEntry`
    # therefore carries the package and not `.envelope`, where the class actually lives.
    # `RawKnowledgeEntry.branches` is a `list[BranchAnchor]`, so decoding an export with a
    # single knowledge entry raised `NameError: name 'BranchAnchor' is not defined` — a
    # workflow TASK failure no `try/except` can catch, retried about once a minute forever.
    # Reproduced with the real converter, not feared. `.queries` is named for the same
    # reason one level up — and since AF-251 that naming is the ONLY thing holding it: the
    # module used to omit `from __future__ import annotations`, so its annotations were
    # eager and resolved without help. It no longer does, which means removing either import
    # below breaks the decode rather than merely removing a belt from its braces.
    from ai_council_shared.export.envelope import RawConvention, RawKnowledgeEntry
    from ai_council_shared.export.queries import SubgraphExportResult
    from ai_council_shared.workflows import ApocExportDebouncerInput

    from orchestrator_service.activities.build_export_bundle import (
        build_export_bundle,
    )
    from orchestrator_service.activities.export_bundle import (
        EXPORT_BUNDLE_BUDGET_S,
        ExportedBundle,
        export_project_bundle,
    )
    from orchestrator_service.activities.export_subgraph import (
        EXPORT_SUBGRAPH_BUDGET_S,
        export_convention_knowledge_subgraph,
    )
    from orchestrator_service.activities.resolve_authors import (
        resolve_authors_to_emails,
    )
    from orchestrator_service.activities.upload_export import (
        UploadResult,
        upload_export_bundle,
    )


#: A fire is one activity from here on; a history recorded before it replays the four-step chain.
_ONE_ACTIVITY_PATCH = "apoc-export-in-one-activity"
# How long mutations have to go quiet before we fire the export.
_DEBOUNCE_SECONDS = 30.0
# Upper bound on fires per workflow execution before continue_as_new rotates
# the history. Chosen so a busy project (a mutation burst every few minutes
# for 8 working hours) rotates at most once per day.
_MAX_FIRES_BEFORE_CAN = 100
# Per-activity retry policy — tuned to the respective failure shapes in each
# activity's own module.
_SUBGRAPH_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)
_AUTHOR_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_attempts=3,
)
_BUNDLE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    maximum_interval=timedelta(seconds=10),
    backoff_coefficient=2.0,
    maximum_attempts=3,
)
_UPLOAD_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(minutes=1),
    backoff_coefficient=2.0,
    maximum_attempts=5,
)


@workflow.defn(name="ApocExportDebouncerWorkflow")
class ApocExportDebouncerWorkflow:
    """Per-project debouncer for APOC on-mutation backups."""

    def __init__(self) -> None:
        # ``_pending`` flips ``True`` on every mutation signal; flipped back
        # to ``False`` once the workflow actually fires the activity chain.
        self._pending = False
        # Counter is compared against a snapshot across the quiet window to
        # detect whether more signals arrived during the wait. Integer
        # counter is safer than a timestamp: ``workflow.now()`` is
        # deterministic, but storing a raw float across sleeps is noisier
        # than a monotonic counter.
        self._signal_count = 0

    @workflow.signal
    def mutation(self) -> None:
        """Called by graph-service on every successful convention/knowledge mutation.

        Signals are no-arg: the trigger (T0.3.f) only knows that the project
        changed. The workflow rereads the subgraph when it fires.
        """
        self._pending = True
        self._signal_count += 1

    @workflow.run
    async def run(self, inp: ApocExportDebouncerInput) -> None:
        fires = 0
        while fires < _MAX_FIRES_BEFORE_CAN:
            # Block until at least one signal has arrived.
            await workflow.wait_condition(lambda: self._pending)

            # Proper reset semantics: wait up to ``_DEBOUNCE_SECONDS`` for a
            # NEW signal. If no new signal arrives in that window, the last
            # signal is effectively 30 s old and we fire. If a new signal
            # arrives, the full 30 s window restarts from *that* signal.
            #
            # Using ``wait_condition(..., timeout=...)`` is what gives true
            # reset-on-signal semantics. A naive ``asyncio.sleep(30)`` in a
            # loop (the earlier implementation) waited the full window even
            # when the new signal had already landed mid-sleep — up to 2×
            # the configured debounce under bursty traffic.
            while True:
                count_at_start = self._signal_count
                try:
                    # ``count_at_start`` is captured as a default argument so
                    # the lambda binds this iteration's value rather than
                    # whatever the last iteration left behind — silences
                    # Ruff B023 and, more importantly, guarantees correct
                    # behaviour if ``wait_condition`` were ever to outlive
                    # the loop body.
                    await workflow.wait_condition(
                        lambda cas=count_at_start: self._signal_count != cas,
                        timeout=timedelta(seconds=_DEBOUNCE_SECONDS),
                    )
                except TimeoutError:
                    # 30 s passed with no new signal — quiet window achieved.
                    # ``wait_condition`` raises ``asyncio.TimeoutError`` which
                    # aliases the built-in ``TimeoutError`` on 3.11+.
                    break
                # New signal arrived; loop extends the window from now.

            # Capture-then-clear: a signal landing after this line but
            # before the export completes will just re-arm the next cycle.
            self._pending = False

            try:
                await self._fire_export(inp)
            except Exception as exc:  # noqa: BLE001 — workflow-level catch so
                # one corrupt fire does not kill the long-lived workflow.
                workflow.logger.error(
                    "APOC export debouncer: fire failed for project=%s: %s",
                    inp.project_id,
                    exc,
                )
            fires += 1

        # Rotate workflow history — preserve the input so the new run
        # picks up from the same project/version. Signals received after
        # fire #100 but before continue_as_new arrives at Temporal are
        # buffered and redelivered to the new run, so debounce semantics
        # survive the rotation — the new run just starts with
        # ``_signal_count = 0`` and immediately re-arms as signals land.
        workflow.continue_as_new(inp)

    async def _fire_export(self, inp: ApocExportDebouncerInput) -> None:
        if not workflow.patched(_ONE_ACTIVITY_PATCH):
            await self._fire_export_in_four_steps(inp)
            return
        exported: ExportedBundle = await workflow.execute_activity(
            export_project_bundle,
            args=[inp.project_id, workflow.now(), inp.exporter_version],
            # The SAME object the activity derives its graph stub's deadline from.
            start_to_close_timeout=timedelta(seconds=EXPORT_BUNDLE_BUDGET_S),
            retry_policy=_SUBGRAPH_RETRY,
        )
        if exported.upload is None:
            workflow.logger.info("APOC export skipped: project=%s has empty subgraph", inp.project_id)
            return
        workflow.logger.info(
            "APOC export uploaded: project=%s key=%s size=%d conventions=%d knowledge=%d",
            inp.project_id, exported.upload.object_key, exported.upload.size_bytes,
            exported.conventions, exported.knowledge_entries,
        )

    async def _fire_export_in_four_steps(self, inp: ApocExportDebouncerInput) -> None:
        """The fire as recorded before `_ONE_ACTIVITY_PATCH`: kept only so such a history replays."""
        subgraph: SubgraphExportResult = await workflow.execute_activity(
            export_convention_knowledge_subgraph,
            inp.project_id,
            # The SAME object the activity derives its transport deadline from —
            # two literals that happen to agree are two caps that will drift.
            start_to_close_timeout=timedelta(seconds=EXPORT_SUBGRAPH_BUDGET_S),
            retry_policy=_SUBGRAPH_RETRY,
        )
        if not subgraph.conventions and not subgraph.knowledge_entries:
            workflow.logger.info(
                "APOC export skipped: project=%s has empty subgraph",
                inp.project_id,
            )
            return

        await self._bundle_in_three_steps(inp, subgraph.conventions, subgraph.knowledge_entries)

    async def _bundle_in_three_steps(
        self,
        inp: ApocExportDebouncerInput,
        conventions: list[RawConvention],
        knowledge_entries: list[RawKnowledgeEntry],
    ) -> None:
        """Steps 2–4 of the fire before `_ONE_ACTIVITY_PATCH`, in the order its histories recorded them."""
        author_ids = collect_author_ids(conventions, knowledge_entries)
        authors_map: dict[str, str] = await workflow.execute_activity(
            resolve_authors_to_emails,
            author_ids,
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_AUTHOR_RETRY,
        )

        exported_at = workflow.now()
        bundle: bytes = await workflow.execute_activity(
            build_export_bundle,
            args=[
                inp.project_id,
                exported_at,
                conventions,
                knowledge_entries,
                authors_map,
                inp.exporter_version,
            ],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=_BUNDLE_RETRY,
        )

        await self._upload_in_one_step(inp, bundle, exported_at.strftime("%Y-%m-%dT%H:%M:%SZ"))

    async def _upload_in_one_step(self, inp: ApocExportDebouncerInput, bundle: bytes, exported_at_iso: str) -> None:
        """Step 4 of the fire before `_ONE_ACTIVITY_PATCH`."""
        upload: UploadResult = await workflow.execute_activity(
            upload_export_bundle,
            args=[inp.project_id, bundle, exported_at_iso],
            start_to_close_timeout=timedelta(minutes=2),
            retry_policy=_UPLOAD_RETRY,
        )
        workflow.logger.info(
            "APOC export uploaded: project=%s key=%s size=%d",
            inp.project_id,
            upload.object_key,
            upload.size_bytes,
        )
