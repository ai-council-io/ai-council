"""A code task over an entry nobody checked whole is asked whole — no diff (KC-2.35, R-KR-08).

KC-2.34 measured it: given a diff, the reviewer answers «did this change break the entry», not «does
the entry hold» — with the diff 0 of 11 entries wrong from birth were found in every wording tried, and
without it 7 of 11 offline and 11 of 11 live. A diff task over a position no review has checked whole
therefore certified entries it never read: on the stand 441 first checks answered «holds» that way.

Here the pure halves: which form a lease gives a task (`asks_whole`), what a position says about its
check (`checked_whole`), and that adding the field moved no stored hash — undo compares the hash of a
delta's ``after`` with the node's, and every delta written before this field has no such key.

WHAT TURNS THESE RED: a change task over a verdictless, legacy or change-checked position asked with
its diff; a re-check of a whole-checked position asked whole; a probe whose form follows the live
position; the field hashed when unset (every earlier delta un-undoable); the flag read by truthiness.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from graph_service.domain.claim_review_queue import asks_whole
from graph_service.domain.claim_reviews import REASON_CODE_CHANGED, REASON_OLD_BASE, REASON_WORK_NOT_LANDED
from graph_service.domain.claims import checked_whole, state_hash, stored_claim

pytestmark = pytest.mark.requirement("R-KR-08")

LINE = "p::branch/r/main"


def _position(**props: Any) -> dict[str, Any]:  # noqa: ANN401
    return {"fqn": "p::claim/1", "entry_fqn": "p::knowledge/note/e", **props}


class TestAPositionSaysWhetherItWasCheckedWhole:
    @pytest.mark.parametrize(("props", "expected"), [
        ({}, None),
        ({"kind": "code_description"}, None),
        ({"kind": "code_description", "checked_whole": "true"}, True),
        ({"kind": "code_description", "checked_whole": "True"}, True),
        ({"kind": "code_description", "checked_whole": "false"}, False),
        ({"kind": "code_description", "checked_whole": True}, True),
    ])
    def test_the_flag_is_decoded_by_comparison_and_absence_stays_unknown(
        self, props: dict[str, Any], expected: bool | None,  # noqa: FBT001
    ) -> None:
        assert stored_claim(_position(**props), LINE).checked_whole is expected

    @pytest.mark.parametrize(("props", "whole"), [
        ({}, False),
        ({"checked_whole": "true"}, False),  # no verdict about the code — nothing was checked
        ({"kind": "code_description"}, False),  # written before the form was recorded
        ({"kind": "code_description", "checked_whole": "false"}, False),
        ({"kind": "decision", "checked_whole": "true"}, True),
    ])
    def test_only_a_code_verdict_given_whole_counts(self, props: dict[str, Any], whole: bool) -> None:  # noqa: FBT001
        assert checked_whole(stored_claim(_position(**props), LINE)) is whole

    def test_no_position_is_not_checked(self) -> None:
        assert checked_whole(None) is False


class TestTheFormIsChosenAtTheLease:
    WHOLE = stored_claim(_position(kind="code_description", checked_whole="true"), LINE)
    LEGACY = stored_claim(_position(kind="code_description"), LINE)
    CHANGE_ONLY = stored_claim(_position(kind="code_description", checked_whole="false"), LINE)
    VERDICTLESS = stored_claim(_position(verified_commit="c-written"), LINE)

    @pytest.mark.parametrize("position", ["none", "verdictless", "legacy", "change_only"])
    @pytest.mark.parametrize("reason", [REASON_CODE_CHANGED, REASON_WORK_NOT_LANDED])
    def test_a_task_over_an_entry_nobody_checked_whole_is_asked_whole(self, position: str, reason: str) -> None:
        held = {"none": None, "verdictless": self.VERDICTLESS, "legacy": self.LEGACY,
                "change_only": self.CHANGE_ONLY}[position]
        assert asks_whole(KNOWLEDGE_REVIEW_TASK_CODE, (reason,), "", held, probe=False) is True

    def test_a_task_over_an_entry_checked_whole_is_asked_with_its_diff(self) -> None:
        assert asks_whole(KNOWLEDGE_REVIEW_TASK_CODE, (REASON_CODE_CHANGED,), "", self.WHOLE, probe=False) is False

    def test_the_old_base_is_always_whole(self) -> None:
        assert asks_whole(KNOWLEDGE_REVIEW_TASK_CODE, (REASON_OLD_BASE,), "", self.WHOLE, probe=False) is True

    def test_a_pair_task_has_no_code_form(self) -> None:
        assert asks_whole(KNOWLEDGE_REVIEW_TASK_PAIR, (REASON_CODE_CHANGED,), "", None, probe=False) is False

    @pytest.mark.parametrize("held", [None, LEGACY, WHOLE])
    def test_a_probe_keeps_the_form_its_set_gave_it(self, held: Any) -> None:  # noqa: ANN401
        """A probe measures one form; the live position must not change which (R-KR-08's twin)."""
        assert asks_whole(KNOWLEDGE_REVIEW_TASK_CODE, (REASON_CODE_CHANGED,), "c-over", held, probe=True) is False
        assert asks_whole(KNOWLEDGE_REVIEW_TASK_CODE, (REASON_OLD_BASE,), "", held, probe=True) is True
        assert asks_whole(KNOWLEDGE_REVIEW_TASK_CODE, (REASON_CODE_CHANGED,), "", held, probe=True) is False


class TestTheFieldMovedNoStoredHash:
    STATE = {"entry_fqn": "p::knowledge/note/e", "entry_hash": "h1", "kind": "code_description",
             "verified_commit": "c1", "outdated": "false"}

    def test_a_state_written_before_the_field_hashes_as_it_did(self) -> None:
        """Undo compares the hash of a delta's ``after`` with the node's: every delta written before
        the field existed must still match, or none of them could be undone."""
        assert state_hash(self.STATE) == state_hash({**self.STATE, "checked_whole": ""})
        # The hash as every node written before the field holds it: the old field list, spelled out.
        before = (
            "entry_fqn", "entry_hash", "kind", "outdated", "measured_at", "diverges_since", "divergence",
            "code_committed_at", "written_at", "verified_commit", "verified_fingerprints",
            "unresolved_names", "review_run", "model", "passes", "archived_at", "archive_reason",
        )
        canonical = json.dumps({key: str(self.STATE.get(key) or "") for key in before}, sort_keys=True)
        assert state_hash(self.STATE) == hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def test_a_state_that_says_how_it_was_checked_hashes_that_too(self) -> None:
        whole = state_hash({**self.STATE, "checked_whole": "true"})
        assert whole != state_hash(self.STATE)
        assert whole != state_hash({**self.STATE, "checked_whole": "false"})
