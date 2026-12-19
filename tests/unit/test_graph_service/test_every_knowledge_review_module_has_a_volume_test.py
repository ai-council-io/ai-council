"""Every graph-service module of knowledge review names its test at ten times the largest measured
volume (R-KR-42, KC-2.10).

Project rule: a path whose volume grows with the project is tested at ten times the largest volume
measured on a real installation (`tests/scale_profile.py`). Every path of knowledge review grows with
the project — entries, the lines a reader draws from, the positions and verdicts they collect — and
each module below was written with its own volume test. Nothing held the NEXT one to it: R-KR-42
recorded that only the convention did. The population is DERIVED from the source: a module of
`graph_service.domain` whose Cypher names a node of knowledge review is in it, so a module that starts
reading positions tomorrow fails here, by name, until its volume test is named below.

**What this does NOT do.** It holds that each named test exists, speaks of its module and reads its
size from the scale profile — not that the test is a good one. Whether it was seen red is in each
test's own docstring; this gate cannot read that. Modules outside `graph_service.domain` (the
orchestrator's workflows, the host worker) are outside its population: their volume is the queue's
and the applier's, held here through the domain functions they call.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_DOMAIN = _REPO / "services/graph-service/src/graph_service/domain"
_TESTS = _REPO / "tests"

#: The labels knowledge review owns (graph schema `knowledge/note/1149a495468347efa78da9a106d06e8a`,
#: KC-2.2 … KC-2.7), and the state it keeps
#: on an entry written over uncommitted work (R-KR-55). A module whose Cypher matches, merges or creates
#: one of them, or reads that state, is a module of knowledge review.
_REVIEW_LABEL = re.compile(
    r":(KnowledgeClaim|ClaimDelta|ClaimReviewRequest|ClaimReviewProbe|KnowledgeReviewState"
    r"|KnowledgeReviewCalibration|KnowledgeReviewFixture|ClaimReviewComparison)\b|\buncommitted_state\b",
)

_HELD_ON_AUTHOR_LINES = "integration/test_held_entries_on_their_author_s_lines_at_ten_times_the_largest_base_neo4j.py"

#: Each module of knowledge review and the tests that drive it at ten times the largest measured.
_VOLUME_TESTS: dict[str, tuple[str, ...]] = {
    "claims": ("integration/test_claims_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_reviews": (
        "integration/test_the_review_sweep_at_ten_times_the_largest_volume_neo4j.py",
        "integration/test_new_entries_at_ten_times_the_largest_base_neo4j.py",
        "integration/test_the_old_base_at_ten_times_the_largest_base_neo4j.py",
    ),
    "claim_review_queue": (
        "integration/test_the_review_queue_at_ten_times_the_largest_volume_neo4j.py",
        "integration/test_the_review_health_costs_the_same_whatever_its_history_neo4j.py",
    ),
    "claim_review_leasing": ("integration/test_the_review_queue_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_review_fair_storage": ("integration/test_the_review_queue_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_review_diagnostic_queries": ("integration/test_the_claim_review_diagnostics_reconcile_the_queue_neo4j.py",),
    "claim_carry": (
        "integration/test_the_review_sweep_at_ten_times_the_largest_volume_neo4j.py",
        "integration/test_the_review_health_costs_the_same_whatever_its_history_neo4j.py",
    ),
    "claim_carrying": ("integration/test_the_review_sweep_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_confirming": ("integration/test_the_review_sweep_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_measuring": ("integration/test_the_review_sweep_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_application": ("integration/test_the_applier_at_ten_times_the_largest_base_neo4j.py",),
    "claim_author_lines": (_HELD_ON_AUTHOR_LINES,),
    "claim_hold": (_HELD_ON_AUTHOR_LINES,),
    "claim_line_text": ("integration/test_the_review_queue_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_pairs": ("integration/test_new_entries_at_ten_times_the_largest_base_neo4j.py",),
    "claim_pair_admission": ("integration/test_a_pair_is_only_leased_once_at_its_texts_neo4j.py",),
    "claim_revision_conflicts": ("integration/test_revision_conflicts_at_ten_times_the_largest_base_neo4j.py",),
    "claim_delivery": ("integration/test_delivery_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_journal": ("integration/test_the_journal_at_ten_times_the_largest_volume_neo4j.py",),
    "claim_review_calibration": ("integration/test_a_calibration_at_ten_times_the_largest_base_neo4j.py",),
    "claim_review_fixtures": ("integration/test_a_fixture_draw_at_ten_times_the_largest_base_neo4j.py",),
    "uncommitted": ("integration/test_landing_work_at_ten_times_the_largest_base_neo4j.py",),
    "anchor_points": ("integration/test_anchor_points_at_ten_times_the_largest_base_neo4j.py",),
    "supersession_wording": ("integration/test_a_supersession_carries_the_reviewer_s_words_neo4j.py",),
}


#: A module-level constant spelling a label (`FIXTURE_LABEL = "KnowledgeReviewFixture"`).
_LABEL_CONSTANT = re.compile(r'^([A-Z_]+_LABEL)\s*(?::[^=\n]+)?=\s*"(\w+)"', re.MULTILINE)


def _dotted(path: Path) -> str:
    """`claims` for `domain/claims.py`, `knowledge` for `domain/knowledge/__init__.py`, "" for `domain`."""
    parts = path.relative_to(_DOMAIN).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _review_label_constants() -> set[str]:
    """The constants that spell a label of knowledge review, wherever they are defined: an f-string
    query names the constant (`MATCH (x:{FIXTURE_LABEL} …)`), never the label, and a module whose only
    trace of the label were a docstring would leave the population by an edit to its prose."""
    return {
        name
        for path in _DOMAIN.rglob("*.py")
        for name, label in _LABEL_CONSTANT.findall(path.read_text(encoding="utf-8"))
        if _REVIEW_LABEL.search(f":{label}")
    }


def review_modules() -> set[str]:
    """The modules of `graph_service.domain` whose Cypher names a node of knowledge review."""
    constants = _review_label_constants()
    # Recursive (RF-2.6): a module of a subpackage is named by its dotted path under `domain`.
    return {
        _dotted(path)
        for path in _DOMAIN.rglob("*.py")
        if _dotted(path)
        and (
            _REVIEW_LABEL.search(text := path.read_text(encoding="utf-8"))
            or any(f":{{{name}}}" in text for name in constants)
        )
    }


def test_the_population_is_derived_and_not_empty() -> None:
    derived = review_modules()
    # A scan that found nothing holds nothing; one that found fewer than the modules known to read
    # positions has lost its pattern — `claims` writes them and `claim_delivery` reads them.
    assert {"claims", "claim_delivery"} <= derived, f"the label scan lost its population: {sorted(derived)}"


def test_every_review_module_names_its_volume_tests() -> None:
    derived = review_modules()
    assert derived == set(_VOLUME_TESTS), (
        f"knowledge review with no volume test named: {sorted(derived - set(_VOLUME_TESTS))}; "
        f"named for a module that no longer reads review nodes: {sorted(set(_VOLUME_TESTS) - derived)}"
    )


def test_every_named_volume_test_is_one() -> None:
    for module, tests in _VOLUME_TESTS.items():
        for name in tests:
            path = _TESTS / name
            assert path.is_file(), f"{module}: {name} does not exist"
            text = path.read_text(encoding="utf-8")
            assert "HEADROOM" in text and "tests.scale_profile" in text, (
                f"{name} takes no size from the scale profile, so it is not a volume test"
            )
            assert f"graph_service.domain.{module}" in text, (
                f"{name} never imports graph_service.domain.{module}; it cannot be the test of that module"
            )
