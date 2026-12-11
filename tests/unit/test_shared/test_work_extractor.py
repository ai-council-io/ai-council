"""One extractor from a unit of work to a knowledge DRAFT (AM-11.1).

Acceptance: one extractor serves both the merge trigger (AM-11.2) and the historical seeding
(AM-11.3), and its output is a draft rather than a final entry.

## The extractor must not become L11 again

L11 was an LLM pipeline that auto-summarised code, and it was DELETED because the summaries
were worthless — the code is already parsed into the graph, so restating it adds nothing. An
extractor that summarises a diff would rebuild exactly that mistake with a new name.

What a diff cannot tell you is WHY. The rationale lives in the description, the review
discussion and the linked tickets. So a unit of work with no rationale material yields NO
draft, however large its diff — and a small change with a good explanation yields one.

## Why the gate matters more than the writing

The draft layer only helps if what lands in it is worth reviewing. A dependency bump, a
formatting pass or a lockfile refresh produce nothing a human should be asked to promote, and
a queue full of those is a queue nobody opens.
"""

from __future__ import annotations

from ai_council_shared.work_extractor import (
    WorkUnit,
    assess_work_unit,
    build_draft_proposal,
    extract_ticket_refs,
    is_followable_ref,
    mr_work_ref,
)

#: A ticket entry that carries real material, as the resolver now builds them.
TICKET_WITH_MATERIAL = (
    "#17 Convention payload exceeds the context budget — four paths returned 140 KB "
    "because every project convention was merged into every path result."
)


def _unit(**over: object) -> WorkUnit:
    base: dict[str, object] = {
        "source": "mr",
        "identifier": "mr-42",
        "title": "Cap the convention payload by relevance",
        "description": (
            "check_conventions_before_editing returned 140 KB for four paths because every "
            "project convention was merged into every path result. We filter by relevance "
            "instead of truncating, because a convention must be delivered whole or not at "
            "all."
        ),
        "discussion": [],
        "changed_files": ["services/rag-service/src/rag_service/enforcement.py"],
        "commit_sha": "abc1234",
        "tickets": [],
    }
    base.update(over)
    return WorkUnit(**base)  # type: ignore[arg-type]


class TestTheGate:
    def test_a_change_with_a_rationale_is_worth_a_draft(self) -> None:
        verdict = assess_work_unit(_unit())
        assert verdict.worth is True

    def test_a_diff_with_no_rationale_yields_nothing(self) -> None:
        """The L11 lesson: restating a diff is not knowledge.

        A large diff with no description, no discussion and no ticket has no WHY to capture,
        and the code itself is already in the graph.
        """
        verdict = assess_work_unit(_unit(
            description="",
            discussion=[],
            tickets=[],
            changed_files=[f"svc/module{i}.py" for i in range(40)],
        ))
        assert verdict.worth is False
        assert "rationale" in verdict.reason.lower() or "why" in verdict.reason.lower()

    def test_a_review_discussion_alone_is_enough_rationale(self) -> None:
        verdict = assess_work_unit(_unit(
            description="",
            discussion=["Why not truncate? Because a partial convention is worse than none."],
        ))
        assert verdict.worth is True

    def test_a_linked_ticket_alone_is_enough_rationale(self) -> None:
        verdict = assess_work_unit(_unit(description="", tickets=[TICKET_WITH_MATERIAL]))
        assert verdict.worth is True

    def test_a_bare_ticket_reference_is_not_rationale(self) -> None:
        """The control case for the one above, and the reason it is not the same test.

        `tickets` used to be a list of REFERENCES, and a bare `AC-17` passed the gate while
        saying nothing about WHY — the L11 failure in miniature, one field over. Now the
        entry must carry the ticket's own words; a reference with nothing attached is
        exactly as empty as an MR titled with its ticket id.
        """
        for bare in ("AC-17", "#17", "refs #17", "#17 —", "AC-17: WIP"):
            verdict = assess_work_unit(_unit(description="", tickets=[bare]))
            assert verdict.worth is False, f"{bare!r} was accepted as a rationale"

    def test_a_short_review_comment_is_not_rationale(self) -> None:
        """The seed now fetches MR notes, which makes this bar load-bearing.

        Before the seed asked for them, `discussion` arrived only from the merge trigger and
        any non-empty line counted. Fetching every note means the common ones arrive too, and
        a draft whose whole rationale is "LGTM" is precisely the entry that makes a review
        queue one nobody opens.
        """
        for noise in ("LGTM", "+1", "Approved", "ok", "done", "ship it"):
            verdict = assess_work_unit(_unit(description="", discussion=[noise]))
            assert verdict.worth is False, f"{noise!r} was accepted as a rationale"

    def test_a_substantive_comment_beside_short_ones_still_counts(self) -> None:
        """Filtering the noise must not throw away the reasoning standing next to it."""
        verdict = assess_work_unit(_unit(
            description="",
            discussion=[
                "LGTM",
                "Why not truncate? Because a partial convention is worse than none.",
                "+1",
            ],
        ))
        assert verdict.worth is True

    def test_a_boilerplate_description_does_not_count_as_rationale(self) -> None:
        """"Bump deps", "fix typo", a bare ticket ID — none of these explain anything."""
        for noise in ("Bump deps", "fix typo", "WIP", "AC-17", "update", "."):
            verdict = assess_work_unit(_unit(description=noise))
            assert verdict.worth is False, f"{noise!r} was accepted as a rationale"

    def test_a_lockfile_only_change_yields_nothing(self) -> None:
        verdict = assess_work_unit(_unit(
            changed_files=["uv.lock", "pnpm-lock.yaml", "package-lock.json"],
        ))
        assert verdict.worth is False
        assert verdict.reason

    def test_a_change_with_no_files_at_all_yields_nothing(self) -> None:
        verdict = assess_work_unit(_unit(changed_files=[]))
        assert verdict.worth is False

    def test_the_refusal_always_carries_a_reason(self) -> None:
        """A silent "no draft" is indistinguishable from the extractor not running."""
        for unit in (
            _unit(description="", discussion=[], tickets=[]),
            _unit(changed_files=["uv.lock"]),
            _unit(changed_files=[]),
        ):
            assert assess_work_unit(unit).reason


class TestOneExtractorServesBothCallers:
    """The acceptance names this explicitly."""

    def test_a_merge_trigger_unit_produces_a_draft(self) -> None:
        proposal = build_draft_proposal(_unit(source="mr"))
        assert proposal is not None
        assert proposal["provenance_source"] == "mr"

    def test_a_seeding_unit_produces_a_draft_through_the_same_call(self) -> None:
        proposal = build_draft_proposal(_unit(source="seed", identifier="mr-7"))
        assert proposal is not None
        assert proposal["provenance_source"] == "seed"

    def test_an_unknown_caller_kind_is_still_extracted(self) -> None:
        """A new caller must not silently produce nothing."""
        proposal = build_draft_proposal(_unit(source="whatever"))
        assert proposal is not None

    def test_a_unit_the_gate_refused_produces_no_proposal(self) -> None:
        assert build_draft_proposal(_unit(description="", discussion=[], tickets=[])) is None


class TestTheOutputIsADraft:
    def test_the_proposal_is_marked_provisional(self) -> None:
        """Never a final entry — the invariant the whole AM-6 layer exists for."""
        proposal = build_draft_proposal(_unit())
        assert proposal is not None
        assert proposal["provisional"] is True

    def test_the_cited_files_come_from_the_diff(self) -> None:
        proposal = build_draft_proposal(_unit(
            changed_files=["a.py", "uv.lock", "b.py"],
        ))
        assert proposal is not None
        assert "a.py" in proposal["cited_files"]
        assert "b.py" in proposal["cited_files"]

    def test_lockfiles_are_not_cited_as_evidence(self) -> None:
        """They are churn, not the subject of a claim."""
        proposal = build_draft_proposal(_unit(changed_files=["a.py", "uv.lock"]))
        assert proposal is not None
        assert "uv.lock" not in proposal["cited_files"]

    def test_the_commit_travels_with_the_proposal(self) -> None:
        """AM-10.1's precondition: the origin is known exactly at extraction time."""
        proposal = build_draft_proposal(_unit(commit_sha="deadbee"))
        assert proposal is not None
        assert proposal["commit_sha"] == "deadbee"

    def test_the_rationale_material_is_carried_not_invented(self) -> None:
        """The extractor assembles what a writer will be given; it does not write the body.

        Inventing prose here would be L11 with extra steps. The material is the description,
        the discussion and the tickets, verbatim.
        """
        proposal = build_draft_proposal(_unit(
            description="Because a partial convention is worse than none at all here.",
            discussion=["Agreed — filter by relevance rather than by length, then."],
            tickets=[TICKET_WITH_MATERIAL],
        ))
        assert proposal is not None
        material = proposal["rationale"]
        assert "partial convention is worse" in material
        assert "filter by relevance" in material
        assert "#17" in material
        assert "exceeds the context budget" in material

    def test_the_identifier_is_recorded_so_the_draft_points_back(self) -> None:
        proposal = build_draft_proposal(_unit(identifier="mr-42"))
        assert proposal is not None
        assert proposal["work_ref"] == "mr-42"

    def test_the_title_is_derived_from_the_work_not_from_the_diff(self) -> None:
        proposal = build_draft_proposal(_unit(title="Cap the convention payload"))
        assert proposal is not None
        assert "Cap the convention payload" in proposal["title"]

    def test_a_filled_in_template_with_no_prose_is_refused(self) -> None:
        """The real-world boilerplate: long enough to pass a naive length bar, says nothing.

        Found by printing the two conditions rather than by a failing test — the first version
        measured the RAW description, so this template cleared the bar on its scaffolding
        alone while the boilerplate regex sat unreachable behind it.
        """
        template = (
            "## Summary\n\n"
            "Update.\n\n"
            "## Checklist\n"
            "- [x] tests pass\n"
            "- [x] lint clean\n"
            "---\n"
            "<!-- generated by the MR template -->"
        )
        assert len(template) > 40, "the fixture must be long enough to matter"
        verdict = assess_work_unit(_unit(description=template, discussion=[], tickets=[]))
        assert verdict.worth is False

    def test_a_template_that_was_actually_filled_in_is_accepted(self) -> None:
        """Scaffolding removal must not throw away a real explanation next to it."""
        filled = (
            "## Summary\n\n"
            "Every project convention was merged into every path result, so four paths cost "
            "140 KB. Filtering by relevance keeps each rule whole.\n\n"
            "## Checklist\n- [x] tests pass"
        )
        assert assess_work_unit(_unit(description=filled)).worth is True

    def test_the_draft_carries_the_original_text_not_the_stripped_prose(self) -> None:
        """Scaffolding came off to JUDGE substance; the reader should see what was written."""
        filled = (
            "## Summary\n\n"
            "Every project convention was merged into every path result, so four paths cost "
            "140 KB. Filtering by relevance keeps each rule whole."
        )
        proposal = build_draft_proposal(_unit(description=filled))
        assert proposal is not None
        assert "## Summary" in proposal["rationale"]


class TestTicketRefsAreExtracted:
    """`WorkUnit.tickets` was declared, gated on, and filled by nobody (audit AF-4).

    The roadmap names "related tickets" as an input to the extractor, and there was no
    MR↔ticket link anywhere in the system. This is the half of AF-4 that is a real gap —
    seeding the ticket HISTORY is already done by ADR-056 distillation, and a second pass
    would write a second entry per ticket.

    Extraction is deliberately generous and resolution is deliberately strict: a reference
    that no ticket answers to simply resolves to nothing, so a false positive here costs an
    unanswered lookup rather than a wrong claim.
    """

    def test_a_hash_reference_is_found(self) -> None:
        assert extract_ticket_refs("Fixes #123 in the retry path") == ["123"]

    def test_the_common_closing_verbs_are_found(self) -> None:
        for text in ("refs #7", "closes #7", "Closes: #7", "fix #7", "resolves #7"):
            assert extract_ticket_refs(text) == ["7"], text

    def test_a_tracker_key_is_found(self) -> None:
        assert extract_ticket_refs("AC-17 made this necessary") == ["AC-17"]

    def test_references_are_deduplicated_and_keep_their_order(self) -> None:
        assert extract_ticket_refs("#9 then #4 then #9 again") == ["9", "4"]

    def test_a_markdown_heading_is_not_a_reference(self) -> None:
        """`## Summary` starts with the same character and means nothing of the kind."""
        assert extract_ticket_refs("## Summary\n### 2 approaches") == []

    def test_a_url_fragment_is_not_a_reference(self) -> None:
        """`.../pipelines#12` points inside a page, not at a ticket."""
        assert extract_ticket_refs("see https://gl.example.com/x/-/pipelines#12") == []

    def test_a_colour_literal_is_not_a_reference(self) -> None:
        assert extract_ticket_refs("border: 1px solid #1234ab") == []

    def test_empty_text_yields_nothing(self) -> None:
        assert extract_ticket_refs("") == []
        assert extract_ticket_refs("   \n  ") == []


class TestWhenFileInformationIsUnavailable:
    """A check that cannot be evaluated must not silently reject (AM-11.3).

    Found by printing the gate's verdict on a real seeded unit, not by a test: the history
    seed passes NO file list — `ListMergedMRs` carries no diff, and the working stand for a
    months-old MR is long gone — so every seeded unit was refused and the whole feature was a
    permanent no-op. The first version of the calling code even carried a comment explaining
    why that was "the honest outcome". It was not: a feature that can never fire is broken.

    The two refusals have different scopes:

    * **No rationale** is the L11 lesson and applies to every source. A diff alone is not
      knowledge, and neither is an MR title.
    * **No substantive files** exists to skip lockfile-only and empty changes. It presumes a
      file list was OBTAINABLE.

    So `files_known=False` says "nobody could tell me" — the same distinction AM-10.1 draws
    between "cited nothing" and "did not say".
    """

    def test_a_seeded_unit_with_no_file_information_is_still_worth_a_draft(self) -> None:
        verdict = assess_work_unit(_unit(source="seed", changed_files=[], files_known=False))
        assert verdict.worth is True, verdict.reason

    def test_it_still_needs_a_rationale(self) -> None:
        """The L11 rule does not relax just because the diff is unavailable."""
        verdict = assess_work_unit(_unit(
            source="seed", changed_files=[], files_known=False,
            description="", discussion=[], tickets=[],
        ))
        assert verdict.worth is False
        assert "rationale" in verdict.reason.lower()

    def test_the_proposal_cites_nothing_rather_than_inventing_files(self) -> None:
        proposal = build_draft_proposal(_unit(
            source="seed", changed_files=[], files_known=False,
        ))
        assert proposal is not None
        assert proposal["cited_files"] == []

    def test_an_empty_list_that_is_known_is_still_refused(self) -> None:
        """The merge trigger DOES get a diff, so an empty one there means "touched nothing"."""
        verdict = assess_work_unit(_unit(changed_files=[], files_known=True))
        assert verdict.worth is False
        assert "substantive files" in verdict.reason

    def test_lockfile_only_is_refused_even_when_files_are_unknown_elsewhere(self) -> None:
        """Churn that WAS reported stays churn; the flag is about absence, not about excuse."""
        verdict = assess_work_unit(_unit(changed_files=["uv.lock"], files_known=True))
        assert verdict.worth is False

    def test_the_default_keeps_every_existing_caller_strict(self) -> None:
        assert assess_work_unit(_unit(changed_files=[])).worth is False


class TestOneShapeForAMergeRequestReference:
    """Two producers, one form (AF-122).

    The merge trigger and the history seed both stamp `provenance_work_ref`, and
    they disagreed on the fallback: one wrote `mr:42`, the other a bare `42`.
    The value is an identity (the seed's slot) AND a link a human follows, so two
    shapes meant a slot that could miss and a link that could not be followed.
    """

    def test_the_web_url_wins_when_the_forge_gave_one(self) -> None:
        assert mr_work_ref(
            "https://forge/x/-/merge_requests/11", "11",
        ) == "https://forge/x/-/merge_requests/11"

    def test_the_fallback_is_prefixed_so_it_is_recognisable(self) -> None:
        """A bare `42` is indistinguishable from anything else, and rendered as
        an href it becomes a relative link into Council's own origin."""
        assert mr_work_ref("", 42) == "mr:42"

    def test_nothing_to_name_yields_nothing(self) -> None:
        """Not `mr:` — an empty slot shared by every URL-less merge request is
        how the second one gets skipped as 'already captured'."""
        assert mr_work_ref("", "") == ""

    def test_only_an_absolute_url_is_followable(self) -> None:
        assert is_followable_ref("https://forge/x/-/merge_requests/11")
        assert is_followable_ref("http://forge/x/1")
        assert not is_followable_ref("mr:42")
        assert not is_followable_ref("")
