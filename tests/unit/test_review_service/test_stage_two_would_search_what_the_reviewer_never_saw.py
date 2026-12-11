"""Why anchoring stage 2 is not built, measured rather than deferred.

Stage 2 of block B4 searches the WHOLE FILE for a quoted fragment, after stages 1
and 3 (the diff hunks) fail. The design defers it and names the reason: cost. The
design also records that its old reason — "for half the sources there is no tree
at all" — stopped applying, because Council has the tree for four sources of five.

**That is true of COUNCIL and irrelevant to the reviewer, which is what decides
whether a stage-2 match means anything.** The three facts below are read off the
code that runs, and together they say the stage has nothing sound to do:

    what the reviewer is GIVEN     ReviewUnitInput(path, operation, hunks)
                                   — no file content, no tools, no MCP
    what the prompt DEMANDS        the quote copied VERBATIM from that material
    what stages 1+3 SEARCH         every hunk's new side (added AND context lines)
                                   and its removed side — the whole material, both
                                   directions, every file of the run

So a fragment stages 1 and 3 cannot find is a fragment that is not in the material
the reviewer read. Stage 2 would then search the rest of the file — text the model
was never shown — and **every match it could produce points at a line the reviewer
never looked at.** Exactness does not rescue that: an exact match proves the text
exists somewhere, not that the judgement was about that occurrence.

That converts `NOT_IN_DIFF` — which the design itself reads as "the finding is
probably wrong" — into a finding placed confidently on an unrelated line. It is
the failure the design already names for stage 4 ("looks anchored, points at an
unrelated line"), and the refusal stage 3 already makes for itself on two or more
matches ("swaps a wrong position for a different wrong position"), one layer out.

## What this file is for

The conclusion rests on a premise that a later change can quietly remove: give the
reviewer file content and stage 2 becomes sound the same day. Nothing would say
so — the deferral is prose in a design document, and prose does not notice.

So the premise is pinned here. When `ReviewUnitInput` grows a field carrying
content, this fails and names step 12 by number.
"""

from __future__ import annotations

import dataclasses

import pytest
from ai_council_shared.agent_job_contract import (
    REVIEW_LANGUAGES,
    ReviewGroupInput,
    ReviewUnitInput,
    review_instruction,
)
from review_service.domain.anchoring import Hunk, Unplaceable, anchor_fragment

#: What each field of the reviewer's unit carries, and whether it is CONTENT.
#:
#: Named rather than pattern-matched: a rule over field names would decide the
#: question by spelling, and the question is what the model can read. A new field
#: fails the completeness check below until somebody classifies it.
_UNIT_FIELDS: dict[str, bool] = {
    "path": False,      # an address, not text to quote from
    "operation": False, # added / modified / renamed
    "hunks": True,      # THE material — and the only content that TRAVELS
    "previous_path": False,  # the old end of a rename: an address, like `path`
}

#: Same, for the group. `rules` is content the model reads, but it is the RULEBOOK
#: — never a place a finding can be anchored to, so it does not widen stage 2.
#:
#: `checkout_segments` DOES widen it: it addresses the tree the reviewer stands in,
#: so the reviewer reads whole files and stage 2's soundness objection is retired.
#:
#: **This used to name `material_segments`, and that was wrong for three weeks.**
#: The file's subject changed on 2026-09-02 on the belief that `material_segments`
#: put the reviewer in a checkout. It put it in the review CLONE — `.git` and
#: nothing else, measured on 5 of 5 roots 2026-09-22 — so the reviewer read no
#: file at all and the old objection held the whole time. `material_segments` now
#: addresses only where the WORKER reads the diff; it widens nothing for the model.
#: `base_sha`/`head_sha` are ADDRESSES and widen nothing on their own. `model` names
#: who judges and `language` what it writes in (ADR-165) — neither is what it reads.
#: `rule_refs` (contract v10, ADR-169) NAMES rule bodies the worker reads into the
#: prompt from its staging area: the same rulebook as `rules`, reached by name, and
#: never a place a finding can be anchored to — so it widens nothing either.
_GROUP_FIELDS = {
    "anchor", "units", "rules", "rule_refs", "material_segments", "mcp_token",
    "contract_version", "base_sha", "head_sha", "checkout_segments", "model", "language",
}

#: The field whose presence ENDS the deferral's soundness ground.
_SIGHT_FIELD = "checkout_segments"


def test_the_reviewer_is_given_hunks_and_nothing_else() -> None:
    """What the reviewer can read, and therefore what stage 2 would be searching.

    **This file's subject INVERTED on 2026-09-02 and the name is kept deliberately.**
    It used to pin "the reviewer sees only hunks", which was the deferral's soundness
    ground. The reviewer now stands in a checkout (`checkout_segments` — see
    `_GROUP_FIELDS` for why this said `material_segments` until 2026-09-22, while the
    reviewer in fact stood in an empty directory), so that ground is gone: a stage-2
    match can point at a line the model really did read.

    Step 12 is therefore re-opened in the tracker rather than closed by deleting this
    file — deleting it would have removed the only thing that noticed, which is the
    exact failure the file was written against.

    What it guards NOW is the other direction: if `checkout_segments` is removed, the
    reviewer goes blind again, the old objection returns in full, and step 12 must be
    re-deferred rather than quietly left open.
    """
    fields = {f.name for f in dataclasses.fields(ReviewUnitInput)}

    unclassified = sorted(fields - set(_UNIT_FIELDS))
    assert not unclassified, (
        f"{unclassified} reached the reviewer's unit and nothing here says whether "
        "it carries CONTENT. Step 12 (B4 stage 2) is deferred on the measured "
        "ground that the reviewer sees only the diff; a new field may end that."
    )
    assert set(_UNIT_FIELDS) == fields, (
        f"{sorted(set(_UNIT_FIELDS) - fields)} is classified here and no longer "
        "exists — the classification is describing a contract that moved"
    )

    carriers = {name for name, is_content in _UNIT_FIELDS.items() if is_content}
    assert carriers == {"hunks"}, (
        f"the reviewer's UNIT now carries content in {sorted(carriers)} beyond "
        "`hunks`. That is a third shape — neither the old blind unit nor the checkout "
        "— and step 12 has to be decided against it rather than inheriting either."
    )

    group = {f.name for f in dataclasses.fields(ReviewGroupInput)}
    assert group == _GROUP_FIELDS, (
        f"the reviewer's group changed: {sorted(group ^ _GROUP_FIELDS)}. Whether "
        "stage 2 is sound depends on what the reviewer can READ, so classify the "
        "field here before step 12 inherits an answer nobody checked."
    )
    assert _SIGHT_FIELD in group, (
        "the reviewer lost its checkout, so it is back to quoting only from the "
        "diff — every stage-2 match would again point at a line it never saw. "
        "Step 12 must be RE-DEFERRED on that ground, not left open."
    )


def test_the_prompt_demands_the_quote_come_from_that_material() -> None:
    """The second premise, read off what the MODEL is told rather than a docstring.

    Without it the reviewer could legitimately quote from memory of the codebase,
    and a full-file match would be evidence rather than coincidence.
    """
    for posture in (False, True):
        for language in REVIEW_LANGUAGES:
            text = review_instruction(in_tree=posture, language=language)
            assert "VERBATIM" in text, (posture, language)
            assert "diff below" in text, (posture, language)


# --- the third premise: stages 1 and 3 already search all of it ---------------


_HUNK = Hunk(
    file_path="a.py",
    new_start=10,
    lines=(" def handler():", "+    return fetch(url)", " # tail"),
)


@pytest.mark.parametrize(
    ("fragment", "line"),
    [
        ("def handler():", 10),      # a CONTEXT line — the case that decides this
        ("return fetch(url)", 11),   # an added line
        ("# tail", 12),              # context after the change
    ],
)
def test_every_line_the_reviewer_can_read_is_already_placeable(
    fragment: str, line: int,
) -> None:
    """The control, and the assertion that closes the obvious objection.

    The objection: "a quote of a CONTEXT line is not an addition, so stage 1 misses
    it and stage 2 would rescue it." Measured here — `_new_side` takes every line
    that is not a removal, so context is searched exactly like an addition.

    Without this the deferral would be wrong: there would be a real population
    stage 2 rescues soundly, and step 12 would be a build rather than a decision.
    """
    anchor = anchor_fragment(fragment, hunks=[_HUNK], claimed_file="a.py")

    assert anchor.unplaceable is None
    assert anchor.place is not None
    assert anchor.place.line == line


def test_a_removed_line_is_named_rather_than_lost() -> None:
    """The other direction of the material, and it is not stage 2's to rescue.

    A quote of a deleted line has no place in the new file by construction. The
    finding is probably RIGHT and says so through its own cause — searching the
    file body for it would find nothing, since the line is gone.
    """
    hunk = Hunk(file_path="a.py", new_start=10, lines=("-    old_call()", "+    new_call()"))

    anchor = anchor_fragment("old_call()", hunks=[hunk], claimed_file="a.py")

    assert anchor.unplaceable is Unplaceable.ONLY_REMOVED


def test_only_text_outside_the_material_falls_to_not_in_diff() -> None:
    """The population stage 2 would act on — and what it is made of.

    Everything the reviewer read is placeable (above), so what lands here is text
    that is NOT in the material: a paraphrase, an invention, or a quote of code the
    model was never shown. A file-body match for any of those attaches the finding
    to a line the reviewer did not read.
    """
    anchor = anchor_fragment(
        "value = compute_total(order)", hunks=[_HUNK], claimed_file="a.py",
    )

    assert anchor.unplaceable is Unplaceable.NOT_IN_DIFF
