"""Only the knowledge review's roads that settle a hold take a held entry (HK-D25, HK-7.43 parts 4d-2a, 4d-2b).

A held entry is not knowledge until its line is established; the review is what establishes it — on the old base of
a base line, then on its author's lines (`claim_author_lines`), through the lease and the applier. Every other
review read keeps it out: a detection that gave it a position, or a pair that let it mark trusted knowledge
«replaced», would act on a claim nobody placed on a line.

The population is derived from the review modules' own query constants: every whole read that keeps machine drafts
out decides what counts as knowledge, and keeps held entries out too — unless it is one of the roads named here,
each with the reason it settles a hold.

WHAT TURNS THESE RED: a review read that admits held entries outside the named roads; a named road that stops
admitting them; `reviewable` admitting them by default; a hold settled on a line that is neither a base line nor one
of its author's lines, or by a task that is not a code task; an author's line saying «no line» while another is left.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, cast

import pytest
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR
from graph_service.domain import (
    claim_application,
    claim_author_lines,
    claim_carry,
    claim_carrying,
    claim_confirming,
    claim_delivery,
    claim_hold,
    claim_journal,
    claim_line_text,
    claim_measuring,
    claim_pairs,
    claim_review_calibration,
    claim_review_leasing,
    claim_review_queue,
    claim_reviews,
    claims,
)
from graph_service.domain.claim_reviews import reviewable
from graph_service.domain.held import HELD_REASON
from graph_service.domain.knowledge.project_scope import project_knowledge
from graph_service.domain.provisional import PROVISIONAL_UNTIL

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

_MODULES = (
    claim_application, claim_author_lines, claim_carry, claim_carrying, claim_confirming, claim_delivery, claim_journal,
    claim_line_text, claim_measuring, claim_pairs, claim_review_calibration, claim_review_leasing, claim_review_queue,
    claim_reviews, claims,
)

#: The roads that take a held entry, and why each settles a hold.
SETTLE_A_HOLD = {
    "claim_reviews.OLD_BASE_SCOPE_CYPHER": "the old base asks about a held entry on its base line",
    "claim_author_lines.HELD_AFTER_THE_BASE_CYPHER": "a held entry the base line did not release is asked on its "
    "author's lines",
    "claim_review_queue.LINE_DUE_CYPHER": "the lease hands the old base's request about it to a run",
    "claim_review_queue.DUE_CYPHER": "the due check must not close that request as «the entry is gone»",
    "claim_application.ENTRIES_CYPHER": "the applier reads the entry its verdict settles, and why it is held",
    "claim_line_text.ENTRIES_OF_A_DELTA_CYPHER": "the delta writes the position of the verdict that settles it",
    # The probes' copies of the lease (`claim_review_queue._for_probes`) share the text, not the subjects: a probe is
    # drawn by `reviewable` without held entries (`claim_review_calibration`), so it never names one.
    "claim_review_queue.PROBE_DUE_CYPHER": "the probes' copy of DUE_CYPHER; a probe never names a held entry",
    "claim_review_queue.PROBE_LINE_DUE_CYPHER": "the probes' copy of LINE_DUE_CYPHER; a probe never names a held entry",
    "claim_review_leasing._HEADS": "the lease closes gone work and retains the heads that settle holds",
    "claim_review_leasing._REQUESTED_HEADS": "explicit review can settle the hold on the requested entry",
    "claim_review_leasing._REQUESTED_PROBE_HEADS": "explicit calibration still draws without held entries",
    "claim_review_leasing._FAIR_HEADS": "a held request competes in its own class",
    "claim_review_leasing._OLDEST_HEADS": "the age-based place can settle a hold",
    "claim_review_leasing._LINE_MATERIAL": "the allocator reads the material of the selected held request",
    "claim_review_leasing._READY_AUTOMATIC": "a held request can consume an ordinary place",
    "claim_review_leasing._PROBE_HEADS": "the probe form of the heads, whose candidates were drawn without holds",
    "claim_review_leasing._READY_PROBES": "the probe form of readiness, whose candidates were drawn without holds",
}


def _reads() -> dict[str, str]:
    """Every whole read of the review modules that keeps machine drafts out of what it reads about ``k``."""
    found: dict[str, str] = {}
    for module in _MODULES:
        for name, value in vars(module).items():
            if (
                isinstance(value, str) and not name.startswith("__") and "MATCH " in value
                and value.lstrip().startswith(("//", "MATCH", "OPTIONAL MATCH", "CALL", "UNWIND", "WITH"))
                and f"k.{PROVISIONAL_UNTIL} IS NULL" in _without_project_scope(value)
            ):
                found[f"{module.__name__.rsplit('.', 1)[-1]}.{name}"] = value
    return found


def _without_project_scope(cypher: str) -> str:
    """Drop the project-scope predicate: it legitimately names held entries while deciding privilege."""
    return cypher.replace(project_knowledge(), "")


class TestTheReviewRoads:
    def test_a_probe_is_never_drawn_from_a_held_entry(self) -> None:
        """What makes the probes' copies harmless: the calibration draws by the strict rule."""
        assert reviewable("k") == claim_review_calibration._REVIEWABLE_K  # noqa: SLF001
        assert f"k.{HELD_REASON} IS NULL" in claim_review_calibration._REVIEWABLE_K  # noqa: SLF001

    def test_the_probe_still_matches_the_review_s_reads(self) -> None:
        reads = _reads()
        assert len(reads) >= 8, sorted(reads)
        assert set(SETTLE_A_HOLD) <= set(reads), sorted(set(SETTLE_A_HOLD) - set(reads))

    def test_no_other_review_read_takes_a_held_entry(self) -> None:
        admitting = sorted(
            name for name, cypher in _reads().items()
            if name not in SETTLE_A_HOLD and f"k.{HELD_REASON} IS NULL" not in _without_project_scope(cypher)
        )
        assert not admitting, f"these review reads can act on a held entry: {admitting}"

    @pytest.mark.parametrize("name", sorted(SETTLE_A_HOLD))
    def test_each_named_road_takes_a_held_entry(self, name: str) -> None:
        assert f"k.{HELD_REASON} IS NULL" not in _without_project_scope(_reads()[name]), SETTLE_A_HOLD[name]

    def test_the_one_rule_admits_held_entries_only_when_asked(self) -> None:
        assert f"k.{HELD_REASON} IS NULL" in reviewable("k")
        assert HELD_REASON not in reviewable("k", held=True)
        # Every other term stays: a held entry that is deleted or a draft is not reviewed either.
        assert "k.deleted_at IS NULL" in reviewable("k", held=True)
        assert "k.draft_owner_id" in reviewable("k", held=True)


class _Repo:
    def __init__(self, answer: list[dict[str, Any]]) -> None:
        self.answer = answer
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((cypher, params))
        return self.answer


_BASE = {"is_base": True}


def _as_repo(repo: _Repo) -> Neo4jRepository:
    """The double where the store goes: it answers ``query`` only, all `claim_hold` asks of the store."""
    return cast("Neo4jRepository", repo)


@pytest.mark.asyncio
class TestTheHoldIsSettledByTheVerdict:
    async def test_a_verdict_that_holds_releases_the_hold_only(self) -> None:
        repo = _Repo([{"fqn": "e"}])
        words = await claim_hold.resolve_hold(
            _as_repo(repo), entry_fqn="e", answer={"still_holds": "yes"}, checked_sha="c1", line=_BASE,
        )
        [(cypher, params)] = repo.calls
        assert cypher == claim_hold.RELEASE_BY_REVIEW_CYPHER
        assert "line_unmeasured" not in cypher
        assert params == {"fqn": "e"}
        assert "released" in words

    async def test_a_verdict_that_does_not_hold_keeps_it_with_the_review_s_reason(self) -> None:
        repo = _Repo([{"fqn": "e"}])
        words = await claim_hold.resolve_hold(
            _as_repo(repo), entry_fqn="e", answer={"still_holds": "no", "what": "it subtracts"}, checked_sha="c1",
            line=_BASE,
        )
        [(cypher, params)] = repo.calls
        assert cypher == claim_hold.KEEP_BY_REVIEW_CYPHER
        assert params["reason"] == claim_hold.kept_reason("c1", "it subtracts")
        assert "c1" in params["reason"] and "it subtracts" in params["reason"]
        assert "stays held" in words

    @pytest.mark.parametrize("still_holds", ["yes", "no"])
    async def test_a_hold_lifted_meanwhile_is_named_so(self, still_holds: str) -> None:
        words = await claim_hold.resolve_hold(
            _as_repo(_Repo([])), entry_fqn="e", answer={"still_holds": still_holds}, checked_sha="c1",
            line=_BASE,
        )
        assert "meanwhile" in words

    async def test_a_verdict_on_a_line_its_author_did_not_report_on_settles_nothing(self) -> None:
        repo = _ByStatement({claim_hold.AUTHOR_LINES_OF_CYPHER: [_held(["feat/a"])]})
        words = await claim_hold.resolve_hold(
            _as_repo(repo), entry_fqn="e", answer={"still_holds": "yes"}, checked_sha="c1",
            line={"is_base": False, "name": "feat/b"},
        )
        assert words == ""
        assert [cypher for cypher, _ in repo.calls] == [claim_hold.AUTHOR_LINES_OF_CYPHER], "it only read"

    async def test_an_author_s_line_that_does_not_hold_names_the_lines_still_to_check(self) -> None:
        repo = _ByStatement({
            claim_hold.AUTHOR_LINES_OF_CYPHER: [_held(["feat/a", "feat/c", "gone"])],
            claim_hold.KNOWN_LINES_CYPHER: [{"name": "feat/a"}, {"name": "feat/c"}],
            claim_hold.KEEP_BY_REVIEW_CYPHER: [{"fqn": "e"}],
        })
        words = await claim_hold.resolve_hold(
            _as_repo(repo), entry_fqn="e", answer={"still_holds": "no", "what": "it subtracts"}, checked_sha="c1",
            line={"is_base": False, "name": "feat/a"},
        )
        assert "stays held" in words
        [(_, params)] = [call for call in repo.calls if call[0] == claim_hold.KEEP_BY_REVIEW_CYPHER]
        assert params["reason"].endswith("still to be checked on feat/c"), "a branch the graph lacks is not awaited"
        assert "holds on no line" not in params["reason"]

    async def test_an_author_s_line_that_does_not_hold_when_none_is_left_says_no_line(self) -> None:
        repo = _ByStatement({
            claim_hold.AUTHOR_LINES_OF_CYPHER: [_held(["feat/a", "feat/c"], answered=["feat/c"])],
            claim_hold.KNOWN_LINES_CYPHER: [{"name": "feat/a"}, {"name": "feat/c"}],
            claim_hold.KEEP_BY_REVIEW_CYPHER: [{"fqn": "e"}],
        })
        await claim_hold.resolve_hold(
            _as_repo(repo), entry_fqn="e", answer={"still_holds": "no", "what": "it subtracts"}, checked_sha="c1",
            line={"is_base": False, "name": "feat/a"},
        )
        [(_, params)] = [call for call in repo.calls if call[0] == claim_hold.KEEP_BY_REVIEW_CYPHER]
        assert "holds on no line" in params["reason"]
        assert "feat/a, feat/c" in params["reason"]
        assert "it subtracts" in params["reason"]

    async def test_an_author_s_line_on_an_entry_released_meanwhile_says_so(self) -> None:
        repo = _ByStatement({claim_hold.AUTHOR_LINES_OF_CYPHER: [_held(["feat/a"], reason=None)]})
        words = await claim_hold.resolve_hold(
            _as_repo(repo), entry_fqn="e", answer={"still_holds": "yes"}, checked_sha="c1",
            line={"is_base": False, "name": "feat/a"},
        )
        assert "meanwhile" in words
        assert [cypher for cypher, _ in repo.calls] == [claim_hold.AUTHOR_LINES_OF_CYPHER], "nothing is moved"


def _held(lines: list[str], *, answered: list[str] | None = None, reason: str | None = "held") -> dict[str, Any]:
    """`AUTHOR_LINES_OF_CYPHER`'s row: author's lines as the hold stores them (a JSON list)."""
    return {"project_id": "p", "held_reason": reason, "author_lines": json.dumps(lines), "answered": answered or []}


class _ByStatement(_Repo):
    """A store that answers each statement its own rows — none for a statement it was not given."""

    def __init__(self, answers: dict[str, list[dict[str, Any]]]) -> None:
        super().__init__([])
        self.answers = answers

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.calls.append((cypher, params))
        return self.answers.get(cypher, [])


class TestWhichVerdictsSettleAHold:
    def test_only_a_code_task_about_a_held_entry_has_a_hold_to_settle(self) -> None:
        assert claim_hold.held_code_task(KNOWLEDGE_REVIEW_TASK_CODE, "held because")
        assert not claim_hold.held_code_task(KNOWLEDGE_REVIEW_TASK_PAIR, "held because")
        assert not claim_hold.held_code_task(KNOWLEDGE_REVIEW_TASK_CODE, "")
