"""Every review-service module that dispatches to Temporal has a test at ten times the largest
measured volume (ADR-169).

Project rule: a path whose volume grows with the project is tested at ten times the largest volume
measured on a real installation (`tests/scale_profile.py`). A Temporal dispatch is such a path by
construction — what it carries grows with the change — and on 2026-09-25 the one road whose size
had been probed at all had been probed between the two walls. The population is DERIVED from the
source tree (`_temporal_dispatch.dispatching_modules`), so a module that starts dispatching
tomorrow fails here, by name, until its volume test is named below.

**What this does NOT do.** It holds that each named test exists, speaks of its module and reads
its size from the scale profile — not that the test is a good one. Whether it was seen red is in
each test's own docstring; this gate cannot read that.
"""

from __future__ import annotations

from pathlib import Path

from ._temporal_dispatch import dispatching_modules

_UNIT = Path(__file__).resolve().parents[1]

#: Each dispatching module and the tests that drive it at ten times the largest measured.
_VOLUME_TESTS: dict[str, tuple[str, ...]] = {
    "review_service.group_judge": (
        "test_review_service/test_a_review_dispatch_at_ten_times_big_crm_fits_every_wall.py",
    ),
    "review_service.second_pass_judge": (
        "test_review_service/test_the_second_pass_at_ten_times_big_crm_fits_every_wall.py",
    ),
    "review_service.change_measurer": (
        # The late read, through the measurer and the real doer.
        "test_review_service/test_a_late_read_at_ten_times_big_crm_carries_every_file.py",
        # The file list, at its doer: the measurer relays it.
        "test_orchestrator/test_a_change_too_large_to_measure_is_refused_by_count.py",
    ),
    # Bounded by the HOST's CLI configuration, not by the project: ten times the measured
    # five model keys still travels as one tiny message (see the test's own docstring).
    "review_service.host_models": (
        "test_review_service/test_the_catalog_at_ten_times_the_largest_model_list.py",
    ),
}


def test_every_dispatching_module_names_its_volume_tests() -> None:
    derived = dispatching_modules()
    assert derived, "no module dispatches to Temporal; the scan found nothing to hold"
    assert derived == set(_VOLUME_TESTS), (
        f"dispatching with no volume test named: {sorted(derived - set(_VOLUME_TESTS))}; "
        f"named for a module that no longer dispatches: {sorted(set(_VOLUME_TESTS) - derived)}"
    )


def test_every_named_volume_test_is_one() -> None:
    for module, tests in _VOLUME_TESTS.items():
        short = module.rsplit(".", 1)[1]
        for name in tests:
            path = _UNIT / name
            assert path.is_file(), f"{module}: {name} does not exist"
            text = path.read_text(encoding="utf-8")
            assert "HEADROOM" in text and "tests.scale_profile" in text, (
                f"{name} takes no size from the scale profile, so it is not a volume test"
            )
            assert short in text or "orchestrator_service.activities" in text, (
                f"{name} never mentions {short}; it cannot be the test of that module"
            )
