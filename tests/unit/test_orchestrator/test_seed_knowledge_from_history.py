"""Seeding the base from merged-MR history at onboarding (AM-11.3).

Acceptance: on a live repository with history, the base stops being empty on day one.

## The sweep is bounded, and says THAT it left something out — never how much

A repository can have thousands of merged MRs. An unbounded seed would spend an onboarding
budget on ancient history and hand the reviewer a queue nobody opens, so the sweep takes a
window and a cap — and REPORTS that it truncated. This programme's own rule: a silent
truncation reads as "covered everything" when it did not.

**The report is a flag, and the fixtures here have to respect why.** `_list_merged_mrs` asks
the forge for `cap + 1`, so the activity never sees more than one row past its cap and the
SIZE of the remainder is not something it can compute. The tests below used to hand it 125
rows and assert `skipped_over_cap == 25` — a shape the real listing cannot produce, which is
exactly why nobody noticed the live field was bounded to {0, 1} while its name promised a
count (audit AF-71). `_forge_page` models the real listing; feed it through that, not by hand.

## Every MR is independent

One malformed MR, one forge hiccup on one note fetch, must not abandon the rest of the history.
Each unit is captured on its own and its failure is counted, not raised.

## Nothing here re-implements the gate or the idempotency

The extractor decides what is worth capturing (AM-11.1) and the work-reference slot makes a
re-run safe (AM-11.3). The sweep only enumerates and delegates, which is why it can be read in
one sitting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from orchestrator_service.activities.seed_knowledge_from_history import (
    HISTORY_READ,
    HISTORY_TRUNCATED,
    MAX_SEED_MRS,
    SeedInput,
    seed_knowledge_from_history,
)
from orchestrator_service.workflows.seed_project_knowledge import seed_history_coverage


@dataclass
class _Mr:
    provider_mr_id: str = "1"
    title: str = "Cap the convention payload by relevance"
    description: str = (
        "Every project convention was merged into every path result, so four paths cost "
        "140 KB. Filtering by relevance keeps each rule whole."
    )
    merge_commit_sha: str = "abc1234"
    web_url: str = "https://forge/mr/1"


@dataclass
class _Captured:
    """Records what the sweep asked the capture step to do.

    The capture step takes the two typed objects — the seed's coordinates and the merge
    request — because it needs the forge address to fetch the review notes as well as the
    merge request itself.
    """

    calls: list[tuple[SeedInput, Any]] = field(default_factory=list)
    fail_on: set[str] = field(default_factory=set)

    async def __call__(self, inp: SeedInput, mr: Any) -> dict[str, Any]:
        ref = _expected_work_ref(mr)
        self.calls.append((inp, mr))
        if ref in self.fail_on:
            raise RuntimeError(f"capture blew up on {ref}")
        return {"captured": True, "work_ref": ref}


def _expected_work_ref(mr: Any) -> str:
    """What the sweep uses as the draft's slot — the URL, else the provider id."""
    return str(getattr(mr, "web_url", "") or "") or f"mr:{getattr(mr, 'provider_mr_id', '')}"


def _inp() -> SeedInput:
    return SeedInput(
        project_id="p-1", user_id="u-1", provider="gitlab", provider_repo_id="42",
    )


def _mrs(n: int) -> list[_Mr]:
    return [
        _Mr(provider_mr_id=str(i), web_url=f"https://forge/mr/{i}", title=f"Change {i}")
        for i in range(1, n + 1)
    ]


@pytest.mark.asyncio
class TestTheBaseStopsBeingEmpty:
    async def test_every_merged_mr_is_offered_for_capture(self) -> None:
        capture = _Captured()
        report = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _mrs(3), capture=capture,
        )
        assert len(capture.calls) == 3
        assert report["captured"] == 3

    async def test_the_capture_step_receives_the_forge_coordinates(self) -> None:
        """Without them it cannot fetch the review notes, which is most of the rationale."""
        capture = _Captured()
        await seed_knowledge_from_history(_inp(), list_mrs=lambda _i: _mrs(1), capture=capture)
        seen_inp, seen_mr = capture.calls[0]
        assert seen_inp.provider == "gitlab"
        assert seen_inp.provider_repo_id == "42"
        assert seen_mr.provider_mr_id == "1"

    async def test_the_work_ref_is_the_mr_so_a_re_run_is_safe(self) -> None:
        capture = _Captured()
        await seed_knowledge_from_history(_inp(), list_mrs=lambda _i: _mrs(1), capture=capture)
        assert _expected_work_ref(capture.calls[0][1]) == "https://forge/mr/1"

    async def test_an_empty_history_is_reported_not_treated_as_failure(self) -> None:
        capture = _Captured()
        report = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: [], capture=capture,
        )
        assert report["captured"] == 0
        assert capture.calls == []
        assert report["reason"]


def _forge_page(history: int, cap: int = MAX_SEED_MRS) -> list[_Mr]:
    """What `_list_merged_mrs` can actually hand back for a history of `history` MRs.

    It asks the forge for ``cap + 1``, so a page is never longer than that however deep the
    history runs. Building a fixture by hand instead — 125 rows against a cap of 100 — is what
    let `skipped_over_cap` assert a quantity the activity could never compute (AF-71).
    """
    return _mrs(min(history, cap + 1))


@pytest.mark.asyncio
class TestTheSweepIsBoundedAndHonest:
    async def test_the_cap_applies(self) -> None:
        capture = _Captured()
        await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _forge_page(MAX_SEED_MRS + 25), capture=capture,
        )
        assert len(capture.calls) == MAX_SEED_MRS

    async def test_a_truncated_sweep_says_so(self) -> None:
        """A silent truncation reads as "covered everything" when it did not."""
        capture = _Captured()
        report = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _forge_page(MAX_SEED_MRS + 25), capture=capture,
        )
        assert report[HISTORY_TRUNCATED] is True

    async def test_a_history_that_exactly_fills_the_cap_is_not_truncated(self) -> None:
        """The discriminating input, and the reason the test is `>` rather than `>=`.

        A page of exactly `cap` rows means the forge had no more to give: nothing was left
        behind. Only the `cap + 1`-th row is evidence of truncation, and the two cases differ
        by one element — which is why a fixture built by hand at 125 rows could not see it.
        """
        capture = _Captured()
        report = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _forge_page(MAX_SEED_MRS), capture=capture,
        )
        assert report[HISTORY_TRUNCATED] is False
        assert len(capture.calls) == MAX_SEED_MRS

    async def test_a_run_that_never_reached_the_forge_says_nothing_about_coverage(
        self,
    ) -> None:
        """The third state, and it may not collapse into "nothing was left out".

        The field this replaced wrote `0` here — a claim of complete coverage made on the
        strength of a listing that never arrived. Absence of the key is the answer.
        """
        def _boom(_i: SeedInput) -> list[_Mr]:
            raise RuntimeError("GitLab OAuth application is not configured")

        report = await seed_knowledge_from_history(
            _inp(), list_mrs=_boom, capture=_Captured(),
        )
        assert report[HISTORY_READ] is False
        assert HISTORY_TRUNCATED not in report

    async def test_the_three_coverage_answers_are_actually_different(self) -> None:
        """The control, without which the three tests above prove nothing together.

        Each of them is satisfiable on its own by a classifier that answers the same thing
        every time. What has to hold is that the three inputs get three verdicts.
        """
        def _boom(_i: SeedInput) -> list[_Mr]:
            raise RuntimeError("forge unreachable")

        truncated = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _forge_page(MAX_SEED_MRS + 25), capture=_Captured(),
        )
        complete = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _forge_page(3), capture=_Captured(),
        )
        unknown = await seed_knowledge_from_history(
            _inp(), list_mrs=_boom, capture=_Captured(),
        )

        verdicts = [
            seed_history_coverage(truncated),
            seed_history_coverage(complete),
            seed_history_coverage(unknown),
        ]
        assert verdicts == [True, False, None]

    async def test_the_report_cannot_carry_a_size_because_the_listing_never_asks_for_one(
        self,
    ) -> None:
        """Derived from the producer of the page, not from what the activity does with it.

        `_list_merged_mrs` asks for `cap + 1`. That is the whole reason truncation is a flag:
        the deepest history on earth and a history of `cap + 1` MRs reach this activity as the
        same page, so no implementation of it could report how much was left behind. Pinned
        here so a future "let's make it a count again" fails at the source rather than
        shipping a number bounded to one.
        """
        import inspect

        from orchestrator_service.activities import seed_knowledge_from_history as mod

        source = inspect.getsource(mod._list_merged_mrs)
        assert "limit=_cap(inp) + 1" in source


@pytest.mark.asyncio
class TestTheCaptureStepAssemblesTheRationale:
    """The seed shipped fetching neither review notes nor tickets, and nearly did nothing.

    A year of this project's real history produced TWO drafts. The cause was not the gate
    being strict — it was the gate being handed a title and a stub description while the
    reasoning sat in the review comments, which the forward trigger had been reading all
    along. These tests drive the real `_capture_one` and assert the EFFECT: what text ends up
    in the draft that gets written.
    """

    @staticmethod
    def _patch(
        monkeypatch: pytest.MonkeyPatch, *, notes: list[str], tickets: list[str],
    ) -> list[dict[str, Any]]:
        import orchestrator_service.activities.seed_knowledge_from_history as mod
        from orchestrator_service.activities import capture_task_knowledge, ticket_lookup
        from orchestrator_service.activities.ticket_lookup import ResolvedTickets

        written: list[dict[str, Any]] = []

        async def _notes(_inp: Any, _mr_id: str) -> list[str]:
            return notes

        async def _tickets(_pid: str, _refs: Any) -> ResolvedTickets:
            # The producer's REAL return type, not a bare list. AF-160 changed it to keep the
            # resolved ids beside the prose; a stub still handing back a list would have gone
            # on passing while the seed silently stopped stamping ticket references.
            return ResolvedTickets(
                material=tuple(tickets),
                external_ids=tuple(str(i) for i in range(1, len(tickets) + 1)),
            )

        async def _write(**kwargs: Any) -> dict[str, Any]:
            written.append(kwargs)
            return {"fqn": "p::knowledge/changelog/x"}

        monkeypatch.setattr(mod, "_list_mr_notes", _notes)
        monkeypatch.setattr(ticket_lookup, "resolve_ticket_material", _tickets)
        monkeypatch.setattr(capture_task_knowledge, "_write_provisional_entry", _write)
        return written

    async def test_review_discussion_alone_produces_a_draft(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The case the seed was silently refusing: reasoning lives in the comments."""
        from orchestrator_service.activities.seed_knowledge_from_history import _capture_one

        written = self._patch(
            monkeypatch,
            notes=["We kept the retry in the caller because the server cannot see the budget."],
            tickets=[],
        )
        result = await _capture_one(_inp(), _Mr(description="Fix retries"))
        assert result["captured"] is True
        assert "the server cannot see the budget" in written[0]["content"]

    async def test_without_the_discussion_the_same_mr_yields_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control case. Without it the test above proves only that the gate is open."""
        from orchestrator_service.activities.seed_knowledge_from_history import _capture_one

        written = self._patch(monkeypatch, notes=[], tickets=[])
        result = await _capture_one(_inp(), _Mr(description="Fix retries"))
        assert result["captured"] is False
        assert written == []

    async def test_a_resolved_ticket_reaches_the_draft(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from orchestrator_service.activities.seed_knowledge_from_history import _capture_one

        written = self._patch(
            monkeypatch,
            notes=[],
            tickets=[
                "#17 Convention payload exceeds the budget — four paths returned 140 KB "
                "because every project convention was merged into every path result.",
            ],
        )
        result = await _capture_one(
            _inp(), _Mr(description="Closes #17", title="Cap the payload"),
        )
        assert result["captured"] is True
        assert "#17" in written[0]["content"]
        assert "exceeds the budget" in written[0]["content"]

    async def test_the_seed_stamps_its_own_provenance(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`seed`, not `mr` — this came from history, not from a merge we watched happen."""
        from orchestrator_service.activities.seed_knowledge_from_history import _capture_one

        written = self._patch(monkeypatch, notes=[], tickets=[])
        await _capture_one(_inp(), _Mr())
        assert written[0]["provenance_source"] == "seed"
        assert written[0]["provisional"] is True


@pytest.mark.asyncio
class TestTheCapIsPerRepositoryAndOverridable:
    async def test_an_explicit_cap_replaces_the_default(self) -> None:
        capture = _Captured()
        report = await seed_knowledge_from_history(
            SeedInput(
                project_id="p-1", user_id="u-1", provider="gitlab",
                provider_repo_id="42", max_mrs=3,
            ),
            list_mrs=lambda _i: _forge_page(10, cap=3),
            capture=capture,
        )
        assert len(capture.calls) == 3
        assert report[HISTORY_TRUNCATED] is True

    async def test_zero_means_take_the_default(self) -> None:
        """proto3 cannot tell unset from a literal 0, and 0 would seed nothing at all."""
        capture = _Captured()
        await seed_knowledge_from_history(
            SeedInput(
                project_id="p-1", user_id="u-1", provider="gitlab",
                provider_repo_id="42", max_mrs=0,
            ),
            list_mrs=lambda _i: _mrs(4),
            capture=capture,
        )
        assert len(capture.calls) == 4


@pytest.mark.asyncio
class TestOneBadMrDoesNotAbandonTheRest:
    async def test_a_failing_capture_is_counted_and_the_sweep_continues(self) -> None:
        capture = _Captured(fail_on={"https://forge/mr/2"})
        report = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _mrs(3), capture=capture,
        )
        assert len(capture.calls) == 3, "the sweep stopped at the first failure"
        assert report["captured"] == 2
        assert report["failed"] == 1

    async def test_a_history_fetch_failure_is_reported_not_raised(self) -> None:
        def boom(_i: SeedInput) -> list[_Mr]:
            raise RuntimeError("forge unreachable")

        report = await seed_knowledge_from_history(
            _inp(), list_mrs=boom, capture=_Captured(),
        )
        assert report["captured"] == 0
        assert "forge unreachable" in report["reason"]

    async def test_an_mr_with_no_url_still_gets_a_stable_work_ref(self) -> None:
        """Without one, two such MRs would share a slot and the second be skipped."""
        capture = _Captured()
        await seed_knowledge_from_history(
            _inp(),
            list_mrs=lambda _i: [_Mr(provider_mr_id="7", web_url="")],
            capture=capture,
        )
        ref = _expected_work_ref(capture.calls[0][1])
        assert ref
        assert "7" in ref


@pytest.mark.asyncio
class TestARerunReportsSkipsNotCaptures:
    """Found by re-running the seed against the real repository (AM-11.3).

    The slot guard worked — the graph still held exactly two seeded entries — but the report
    said `captured: 2` on a run that wrote nothing. A count that reads the same on a re-run as
    on the first run cannot be told apart from the feature working, which is the failure mode
    this programme keeps finding in its own metrics.
    """

    async def test_an_already_captured_unit_is_counted_separately(self) -> None:
        class _AlreadyThere:
            calls = 0

            async def __call__(self, inp: SeedInput, mr: Any) -> dict[str, Any]:
                type(self).calls += 1
                return {"captured": False, "already_captured": True}

        capture = _AlreadyThere()
        report = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _mrs(3), capture=capture,
        )
        assert report["captured"] == 0, "a skip was counted as a capture"
        assert report["already_captured"] == 3

    async def test_a_mixed_run_reports_both(self) -> None:
        class _Mixed:
            async def __call__(self, inp: SeedInput, mr: Any) -> dict[str, Any]:
                if _expected_work_ref(mr).endswith("/1"):
                    return {"captured": False, "already_captured": True}
                return {"captured": True}

        report = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _mrs(3), capture=_Mixed(),
        )
        assert report["captured"] == 2
        assert report["already_captured"] == 1

    async def test_a_first_run_reports_no_skips(self) -> None:
        report = await seed_knowledge_from_history(
            _inp(), list_mrs=lambda _i: _mrs(2), capture=_Captured(),
        )
        assert report["captured"] == 2
        assert report["already_captured"] == 0


@pytest.mark.asyncio
class TestTheTicketAndTheRevisionMeetOnOneEntry:
    """AF-145: the ticket -> revision -> code link, and where it is actually assembled.

    The item read as "this is unobtainable knowledge; build a Redmine `include=changesets`
    client or walk the clones". Measured, the two ingredients are ARGUMENTS OF ONE CALL:
    `_files_from_local_clone` gives the revision's files and `resolve_ticket_material` gives
    the tickets it named, and both land on the same `_write_provisional_entry`. So the
    remaining work was a join, not a source — an order of magnitude apart, and the wrong
    wording is why the item read as large and went untaken.

    **What these tests can and cannot settle.** They pin that the join REACHES the write, on
    a constructed input where the two halves are independently switchable. They say nothing
    about COVERAGE — what fraction of a project's tickets gain a link this way — because that
    needs an installation where the ticket source and the repository are the same system, and
    this stand has none (measured: the project with real code has 0 git repositories, the one
    with those tickets has 2 but somebody else's code, control 41 clones overall). That half
    of the item stays open, and it stays open on an EXTERNAL condition rather than on work.

    Why a built input is not the weaker check here: the live population cannot answer at all.
    A criterion satisfiable only on a stand that does not exist is a criterion no
    implementation can be judged against (`knowledge/note/b10bfd29`).
    """

    @staticmethod
    def _patch(
        monkeypatch: pytest.MonkeyPatch,
        *,
        files: list[str] | None,
        tickets: list[str],
    ) -> list[dict[str, Any]]:
        """Both halves switchable INDEPENDENTLY — that is what makes the pair discriminating.

        A fixture that always supplies both would be satisfied by an implementation that
        derives one from the other, or that drops either one.
        """
        import orchestrator_service.activities.seed_knowledge_from_history as mod
        from orchestrator_service.activities import capture_task_knowledge, ticket_lookup
        from orchestrator_service.activities.ticket_lookup import ResolvedTickets

        written: list[dict[str, Any]] = []

        async def _notes(_inp: Any, _mr_id: str) -> list[str]:
            return ["We moved the guard into the assembler because the caller cannot see it."]

        async def _clone(_pid: str, _repo: str, _sha: str) -> list[str] | None:
            # Three arguments, because a seed run covers ONE repository and the reader is
            # told which: without the name it walked the project's whole clone root and
            # answered from whichever sibling replied first.
            return files

        async def _tickets(_pid: str, _refs: Any) -> ResolvedTickets:
            # `material` is PROSE and `external_ids` are the resolved ids; AF-160 split them
            # precisely because an unnamed pair of string sequences survives being swapped.
            return ResolvedTickets(
                material=tuple(f"prose for {t}" for t in tickets),
                external_ids=tuple(tickets),
            )

        async def _write(**kwargs: Any) -> dict[str, Any]:
            written.append(kwargs)
            return {"fqn": "p::knowledge/changelog/x"}

        monkeypatch.setattr(mod, "_list_mr_notes", _notes)
        monkeypatch.setattr(mod, "_files_from_local_clone", _clone)
        monkeypatch.setattr(ticket_lookup, "resolve_ticket_material", _tickets)
        monkeypatch.setattr(capture_task_knowledge, "_write_provisional_entry", _write)
        return written

    async def test_one_write_carries_the_revisions_files_and_the_tickets_it_named(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The join itself: both halves on ONE entry, which is what makes them joinable.

        Two separate entries — one citing files, one naming tickets — would carry the same
        two facts and no link between them. The claim being pinned is the co-location.
        """
        from orchestrator_service.activities.seed_knowledge_from_history import _capture_one

        written = self._patch(
            monkeypatch, files=["services/api/routes.py"], tickets=["10025"],
        )
        assert (await _capture_one(_inp(), _Mr()))["captured"] is True

        assert len(written) == 1, "the link exists only if both halves reach the SAME write"
        assert written[0]["cited_files"] == ["services/api/routes.py"]
        assert written[0]["ticket_refs"] == ("10025",)

    async def test_the_reference_is_the_resolved_id_not_the_prose(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Both are string sequences off one object, so a swap is invisible to types.

        `material` is what the extractor reads for rationale; `external_ids` is what joins to
        a `:Ticket`. Sending the prose would produce references nothing can resolve — and the
        entry would still look correct from every side.
        """
        from orchestrator_service.activities.seed_knowledge_from_history import _capture_one

        written = self._patch(monkeypatch, files=["a/b.py"], tickets=["10025"])
        await _capture_one(_inp(), _Mr())

        assert written[0]["ticket_refs"] == ("10025",)
        assert "prose for 10025" not in written[0]["ticket_refs"]

    async def test_a_silent_clone_leaves_the_ticket_half_standing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control one: the halves are independent, so one missing must not take the other."""
        from orchestrator_service.activities.seed_knowledge_from_history import _capture_one

        written = self._patch(monkeypatch, files=None, tickets=["10025"])
        await _capture_one(_inp(), _Mr())

        assert written[0]["ticket_refs"] == ("10025",)
        assert written[0]["cited_files"] == []

    async def test_an_mr_naming_no_ticket_still_cites_the_revisions_files(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Control two, the other direction. Together with the pair above these three make
        the first test discriminating: an implementation that dropped either half, or that
        derived one from the other, fails one of the three."""
        from orchestrator_service.activities.seed_knowledge_from_history import _capture_one

        written = self._patch(monkeypatch, files=["services/api/routes.py"], tickets=[])
        await _capture_one(_inp(), _Mr())

        assert written[0]["ticket_refs"] == ()
        assert written[0]["cited_files"] == ["services/api/routes.py"]
