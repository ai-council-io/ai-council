"""Every orchestrator activity whose input or result carries a collection is held at its Temporal wall.

Project rule: a path whose volume grows with the project is tested at ten times the largest volume
measured on a real installation, at every wall it crosses (`tests/scale_profile.py`). A Temporal
activity's input and result are such a path when they carry a collection — a list of files, branches,
plans — and a payload past `limit.blobSize.error` (2 MiB) is refused: on 2026-11-30 … 12-03 the
overlay planner's result (`plan_overlay_recompute_v2`) carried every overlay's path lists and was
refused whenever they passed ~20 000 paths, so keycloak's overlays were not rebuilt
(`knowledge/note/c9a19a5b2e5d42d9b907fa3c8777bba4`). Only review-service's dispatches were gated
(`test_review_service/test_every_temporal_dispatch_has_a_volume_test.py`).

The population is DERIVED from the activities the worker registers (`OPEN_ACTIVITIES`) and their type
hints: an activity is in it when a parameter or the result is, or holds at any depth, a list, dict,
set or tuple. Each one is held one of four ways, and an activity that starts carrying a collection
tomorrow fails here, by name, until it is:

- `VOLUME_TESTS` — its test runs it at ten times the profile and reads the size from there;
- `BOUNDED_BY_CONSTRUCTION` — it cuts what it carries into pieces of a declared size, and the test
  named pins that;
- `MEASURED` — the largest payload it carried on the stand, input or result, and ten times that
  still fits under the wall;
- `NOT_YET_MEASURED` — it never ran in the histories measured. A debt that may only shrink: an entry
  leaves it for one of the three above, and none joins it.

**What this does NOT do.** `MEASURED` was taken 2026-12-03 from 582 histories — the 25 newest runs of
each of the 32 workflow types Temporal retained (72 h) on the dev stand, `temporal workflow show -o
json`, each payload base64-decoded — on the code as it stood after the plan fix, so it is a sample,
not the largest ever carried. A size measured once ages as projects grow; nothing here re-measures it.
The activities a build's extension adds (`OrchestratorExtension.activities()`) are held the same way by the
paid build's own tests.
"""

from __future__ import annotations

import dataclasses
import types
import typing
from pathlib import Path

from orchestrator_service.worker import OPEN_ACTIVITIES

from tests.scale_profile import HEADROOM

_UNIT = Path(__file__).resolve().parents[1]

#: Temporal's `limit.blobSize.error`: a payload above it is refused ("Complete result exceeds size limit").
WALL_BYTES = 2 * 1024 * 1024

VOLUME_TESTS: dict[str, tuple[str, ...]] = {
    # The planner writes the path lists to a file; the plan weighs the same for one path and ten
    # times the largest plan measured (`OVERLAY_PLAN_PATHS`).
    "plan_overlay_recompute_v2": ("test_orchestrator/test_sync_branches.py",),
    "plan_overlay_recompute": ("test_orchestrator/test_sync_branches.py",),
    "measure_review_change": ("test_orchestrator/test_a_change_too_large_to_measure_is_refused_by_count.py",),
}

BOUNDED_BY_CONSTRUCTION: dict[str, tuple[str, ...]] = {
    "measure_review_hunks": ("test_orchestrator/test_a_hunks_read_answers_in_pages.py",),
    # At most FIX_COMMITS_MAX commits of FIX_SUBJECT_MAX characters out, at most FIX_IDS_MAX ids in (DF-7.5).
    "find_defect_fix_commits": ("test_orchestrator/test_a_fix_commit_is_found_on_the_readers_line_only.py",),
}

#: Largest payload in bytes, input or result, over the histories measured (see the module docstring).
MEASURED: dict[str, int] = {
    "list_all_projects_for_analysis": 54_265,
    "list_forge_projects_for_poll": 37_051,
    "lease_knowledge_reviews": 15_392,
    "find_closed_sessions_without_outcome": 11_718,
    "sync_ticket_source": 10_531,
    "sweep_claim_reviews": 9_545,
    "prepare_project_root": 9_508,
    "record_knowledge_review": 9_018,
    "compute_smell_delta": 8_782,
    "resolve_analyze_input": 6_266,
    "resolve_repos_to_sync": 5_698,
    "sync_project_branches": 5_671,
    "update_job_progress": 5_463,
    "stage_knowledge_review_bodies": 2_523,
    "publish_event": 2_495,
    "record_described_commits": 2_171,
    "record_mr_sweep": 1_453,
    "list_open_mrs_for_repo": 1_096,
    "list_ticket_sources_for_poll": 1_035,
    "list_repositories_to_seed": 964,
    "check_files_touched_again": 757,
    "export_branch_tree": 713,
    "record_branch_sync_run": 676,
    "list_due_knowledge_reviews": 642,
    "version_project_edges": 580,
    "list_projects_for_mr_watch": 364,
    "resolve_review_identity": 314,
    "list_mr_review_watermarks": 273,
    "seed_knowledge_from_history_activity": 268,
    "resolve_review_bases": 263,
    "enqueue_analysis": 258,
    "record_ticket_distill_run": 255,
    "enqueue_and_await_analysis": 224,
    "update_rework_rate": 208,
    "sweep_orphan_analysis_queues": 174,
    "capture_knowledge_after_merge": 171,
    "store_session_outcome": 169,
    "stand_up_review_checkout": 162,
    "parse_project": 161,
    "reconcile_analysis_jobs": 151,
    "provision_task_deployment": 131,
    "sweep_orphan_task_lifecycle_workflows": 128,
    "detect_and_persist_languages": 115,
    "rebind_conventions": 79,
    "refresh_branch_refs_v2": 76,
    "rebind_knowledge": 71,
    "name_stalled_purges": 37,
    "list_open_review_requests": 30,
    "list_running_dev_servers": 2,
    "list_submitted_tasks_for_poll": 2,
    # Second sample, 2026-12-03: every retained run (898) of the workflows that call the activities
    # then in `NOT_YET_MEASURED`.
    "report_knowledge_review_impediments": 4_297,
    "stage_review_rules": 2_889,
    "stage_knowledge_review_evidence": 1_554,
    "remove_project_disk": 139,
    "stop_project_writers": 99,
}

NOT_YET_MEASURED: frozenset[str] = frozenset({
    # The backup's four-step chain: past the wall by construction (~55 M characters of knowledge on
    # ai_council, 2026-12-03, `knowledge/note/e059226cb21e4289ad48662d14b0ac97`). Since
    # `_ONE_ACTIVITY_PATCH` a fire is `export_project_bundle`, which carries no collection; these stay
    # registered only for a history recorded before the patch, and leave this table with them.
    "build_export_bundle",
    "export_convention_knowledge_subgraph",
    "fetch_task_changed_paths",
    "fetch_work_tree_snapshot",
    "find_knowledge_gaps",
    "lease_knowledge_review_probes",
    "list_named_ticket_sources",
    "persist_task_analysis",
    "poll_project_commits",
    "poll_task_mr_state",
    "record_knowledge_review_probes",
    "resolve_authors_to_emails",
    "start_dev_server",
    "store_knowledge_gaps_report",
})


def _carries_a_collection(tp: object, seen: set[object]) -> bool:
    origin = typing.get_origin(tp)
    if origin in (list, dict, set, tuple, frozenset) or tp in (list, dict, set, tuple, frozenset):
        return True
    if origin is typing.Union or origin is types.UnionType:
        return any(_carries_a_collection(arg, seen) for arg in typing.get_args(tp))
    if dataclasses.is_dataclass(tp) and isinstance(tp, type) and tp not in seen:
        seen.add(tp)
        return any(_carries_a_collection(hint, seen) for hint in typing.get_type_hints(tp).values())
    return False


def _population() -> set[str]:
    return {
        fn.__name__ for fn in OPEN_ACTIVITIES
        if any(_carries_a_collection(hint, set()) for hint in typing.get_type_hints(fn).values())
    }


def test_every_activity_that_carries_a_collection_is_held_one_way() -> None:
    derived = _population()
    assert len(derived) >= 50, f"only {len(derived)} found — the derivation is broken, not the code"
    ways = [set(VOLUME_TESTS), set(BOUNDED_BY_CONSTRUCTION), set(MEASURED), set(NOT_YET_MEASURED)]
    held = set().union(*ways)
    assert sum(len(way) for way in ways) == len(held), "an activity is held two ways at once"
    assert derived == held, (
        f"carrying a collection and held no way: {sorted(derived - held)}; "
        f"held but no longer carrying one (or gone): {sorted(held - derived)}"
    )


def test_ten_times_every_measured_payload_fits_under_the_wall() -> None:
    over = {name: size for name, size in MEASURED.items() if size * HEADROOM >= WALL_BYTES}
    assert not over, f"ten times the measured payload reaches {WALL_BYTES} bytes — name a volume test: {over}"


def test_every_named_test_exists_and_speaks_of_its_activity() -> None:
    for kind, table in (("volume", VOLUME_TESTS), ("construction", BOUNDED_BY_CONSTRUCTION)):
        for activity, tests in table.items():
            for name in tests:
                path = _UNIT / name
                assert path.is_file(), f"{activity}: {name} does not exist"
                text = path.read_text(encoding="utf-8")
                assert activity in text, f"{name} never mentions {activity}"
                if kind == "volume":
                    assert "HEADROOM" in text and "tests.scale_profile" in text, (
                        f"{name} takes no size from the scale profile, so it is not a volume test"
                    )
