"""The sighted reviewer computes its own diff, in the checkout Council staged.

Block 5.M.2.g. Before this, the branch road dispatched a group whose every unit
carried an EMPTY ``hunks`` — measured, not argued: `review_service.servicer` builds
its `Material` from `measured_files` with no hunks at all, because on that road the
lines are fetched AFTERWARDS and only for the groups that raised something. The
prompt therefore ended::

    Diff:
    (the listed files carry no hunks)

while the instruction above it demanded a fragment "copied VERBATIM from the diff
below". The reviewer holds Read/Grep and no Bash, so it could not produce the diff
itself and was never told which two commits to compare. The likely answer is
``{"findings": []}`` — which is CHECKED, stored, and offered to every later run as
a clean review of material nobody was shown.

## The one-material invariant is what makes this delicate

`review_service.domain.run._diff_text` carries the argument this file must not
break: the prompt's text and the structure the placement matches against have to
be the SAME hunks, or a model quotes from material the placer never saw and every
finding comes back unplaceable with no way to say why.

They still are, and by construction rather than by care. `measure_review_hunks`
(orchestrator) and this worker both call `ai_council_shared.git_branches.changes.diff_hunks`
over the same `StagingArea(clones_dir, REVIEW_MATERIAL_AREA)` path — one directory
under two names across a bind mount — at the same two commits, and both render it
through the one shared `render_material`. `test_the_two_readers_of_one_checkout_agree`
pins that: it runs BOTH sides against one real repository and compares bytes.

## What is deliberately NOT recomputed

A group whose units already CARRY hunks is judged on them untouched. Two roads send
those — `ReviewSuppliedDiff` (no tree at all) and `RunReview` (a caller's diff over
a real branch, which is sighted). Recomputing there would silently replace the diff
the caller asked about with the whole of ``base..head``.

## Everything here runs the ACTIVITY, not a helper

The prompt is captured by standing in for the model runner. Driving a composition
helper instead would leave the ORDER untested, and the order is half the property:
the material is read before a model is spent, and a group whose material cannot be
read never reaches one.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from pathlib import Path

import pytest
from agent_job_worker.activities import review
from ai_council_shared.agent_job_contract import (
    REVIEW_INSTRUCTION,
    ReviewGroupInput,
    ReviewUnitInput,
    render_material,
    review_instruction,
)
from ai_council_shared.git_branches.changes import diff_hunks
from ai_council_shared.git_branches.diff_text import ChangedFile
from ai_council_shared.review_checkout import CHECKOUT_DEPTH, stand_up_checkout
from ai_council_shared.self_correct import CorrectedResult
from ai_council_shared.staging import (
    REVIEW_CHECKOUT_AREA,
    REVIEW_MATERIAL_AREA,
    StagingArea,
)

PROJECT = "proj-1"
REPO = "repo-1"
#: The run whose tree the reviewer stands in — the orchestrator names it after the
#: workflow execution; any single segment will do here.
RUN = "run-1"
MODEL = "claude-opus-5"


def _run(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True,
    ).stdout.strip()


def _two_commits(root: Path) -> tuple[str, str]:
    """One edited file and one renamed-and-edited file, in one directory."""
    (root / "api").mkdir()
    (root / "api" / "gateway.py").write_text("def handle():\n    return 1\n")
    (root / "api" / "moved.py").write_text("A\nB\nC\nD\nE\nF\nG\nH\n")
    _run(root, "add", "-A")
    _run(root, "commit", "-q", "-m", "base")
    base = _run(root, "rev-parse", "HEAD")

    (root / "api" / "gateway.py").write_text("def handle():\n    return compute()\n")
    _run(root, "mv", "api/moved.py", "api/renamed.py")
    (root / "api" / "renamed.py").write_text("A\nB\nC\nD\nE\nF\nG\nZ\n")
    _run(root, "add", "-A")
    _run(root, "commit", "-q", "-m", "head")
    return base, _run(root, "rev-parse", "HEAD")


def _group(**overrides: object) -> ReviewGroupInput:
    values: dict = {
        "anchor": "api",
        "units": [ReviewUnitInput(path="api/gateway.py", operation="modified")],
        "rules": ["The gateway is a thin proxy."],
        "material_segments": [PROJECT, REPO],
        "checkout_segments": [PROJECT, REPO, RUN],
        "model": MODEL,
        "language": "en",
    }
    values.update(overrides)
    return ReviewGroupInput(**values)  # type: ignore[arg-type]


class _Stand:
    """A staged checkout plus the prompt the reviewer was actually sent."""

    def __init__(self, root: Path, tree: Path, base: str, head: str) -> None:
        self.root = root
        self.tree = tree
        self.base = base
        self.head = head
        self.prompt = ""
        #: Everything the model runner was called with, for the posture assertions.
        self.call: dict[str, object] = {}

    async def review(self, job: ReviewGroupInput) -> str:
        await review.run_review_group(job)
        return self.prompt


@pytest.fixture
def stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Stand:
    """A real repository where the worker composes its material root."""
    clones = tmp_path / "clones"
    root = StagingArea(clones, REVIEW_MATERIAL_AREA).path(PROJECT, REPO)
    root.mkdir(parents=True)
    _run(root, "init", "-q", ".")
    _run(root, "config", "user.email", "t@example.com")
    _run(root, "config", "user.name", "T")
    base, head = _two_commits(root)
    monkeypatch.setattr(review.settings, "clones_dir", str(clones))
    # The tree the reviewer stands in, written by the SAME code the orchestrator
    # runs — so this file also pins that the worker finds what the writer wrote.
    checkouts = StagingArea(clones, REVIEW_CHECKOUT_AREA)
    reason = asyncio.run(stand_up_checkout(
        StagingArea(clones, REVIEW_MATERIAL_AREA), checkouts, PROJECT, REPO,
        sha=head, name=RUN, hold_seconds=3600,
    ))
    assert reason == "", reason

    stand = _Stand(root, checkouts.path(PROJECT, REPO, RUN), base, head)

    async def _capture(**kwargs: object) -> CorrectedResult:
        stand.prompt = str(kwargs["prompt"])
        stand.call = dict(kwargs)
        return CorrectedResult(value='{"findings": []}', attempts=1)

    monkeypatch.setattr(review.agent_runner, "run_agent", _capture)
    return stand


class TestTheDiffIsReadFromTheCheckout:
    """The gap 5.M.2.g closes: a sighted group arrives with nothing to quote."""

    @pytest.mark.asyncio
    async def test_a_group_with_no_hunks_is_given_the_diff_of_its_own_range(
        self, stand: _Stand,
    ) -> None:
        """The discriminating input is every unit the branch road produces: empty
        hunks. The old worker rendered the placeholder and spent a model on it."""
        prompt = await stand.review(
            _group(base_sha=stand.base, head_sha=stand.head))

        assert "(the listed files carry no hunks)" not in prompt
        assert "+    return compute()" in prompt
        assert "-    return 1" in prompt

    @pytest.mark.asyncio
    async def test_a_rename_is_read_as_one_moved_file_not_as_new_work(
        self, stand: _Stand,
    ) -> None:
        """Without the old end in the pathspec ``-M`` cannot match the rename and
        the file comes back as an ADDITION — every line prefixed ``+``, each of
        which anchors, so the reviewer raises findings on lines nobody touched."""
        prompt = await stand.review(_group(
            units=[ReviewUnitInput(
                path="api/renamed.py", operation="modified",
                previous_path="api/moved.py",
            )],
            base_sha=stand.base, head_sha=stand.head,
        ))

        assert "-H" in prompt
        assert "+Z" in prompt
        assert "\n+A" not in prompt, "the whole file arrived as new work"

    @pytest.mark.asyncio
    async def test_the_two_readers_of_one_checkout_agree(
        self, stand: _Stand,
    ) -> None:
        """The one-material invariant, pinned rather than commented.

        The placement reads its hunks through `measure_review_hunks`, which calls
        `diff_hunks` with these exact parameters. A worker passing a different
        context width, dropping ``files``, or rendering the lines its own way would
        hand the model text the placer never sees — and every finding quoted from
        it would come back unplaceable with no way to tell why.
        """
        prompt = await stand.review(
            _group(base_sha=stand.base, head_sha=stand.head))

        placement = await diff_hunks(
            stand.root, base=stand.base, head=stand.head,
            files=[ChangedFile(operation="modified", path="api/gateway.py")],
        )
        assert not placement.unreadable_reason
        assert render_material(placement.hunks) in prompt


class TestWhatIsNotRecomputed:
    """A caller's own diff is judged as given, on either posture."""

    @pytest.mark.asyncio
    async def test_supplied_hunks_survive_a_sighted_posture_untouched(
        self, stand: _Stand,
    ) -> None:
        """Source I5 (`RunReview`): the caller hands over a diff AND names a real
        branch, so the reviewer gets a tree to investigate in and the material it
        was asked about. Recomputing would review ``base..head`` instead."""
        prompt = await stand.review(_group(
            units=[ReviewUnitInput(
                path="api/gateway.py", operation="modified",
                hunks="@@ -9 +9 @@\n-what_the_caller_asked_about\n+something_else",
            )],
            base_sha=stand.base, head_sha=stand.head,
        ))

        assert "-what_the_caller_asked_about" in prompt
        assert "+    return compute()" not in prompt

    @pytest.mark.asyncio
    async def test_a_blind_group_is_judged_on_what_arrived(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Source I4: no tree exists, so there is nothing to read and nothing to
        refuse — the hunks that arrived ARE the material."""
        seen: dict[str, object] = {}

        async def _capture(**kwargs: object) -> CorrectedResult:
            seen.update(kwargs)
            return CorrectedResult(value='{"findings": []}', attempts=1)

        monkeypatch.setattr(review.agent_runner, "run_agent", _capture)

        await review.run_review_group(_group(
            material_segments=[],
            units=[ReviewUnitInput(
                path="x.py", operation="added", hunks="@@ -0 +1 @@\n+new",
            )],
        ))

        assert "+new" in str(seen["prompt"])


class TestARefusalRatherThanABlindReview:
    """Every way the material can be unobtainable ends in a NAMED failure.

    Not a second waiver. `review_service.domain.run` decides which units DESERVE
    no review and records them WAIVED; this decides that a group it was told to
    review cannot be read, which is a failure with a cause — the two are different
    answers to different questions and land in different columns.
    """

    @pytest.mark.asyncio
    async def test_a_range_git_cannot_read_fails_with_the_range_in_the_message(
        self, stand: _Stand,
    ) -> None:
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(
                _group(base_sha="0" * 40, head_sha=stand.head))

        assert "0" * 40 in str(raised.value)
        assert "Nothing was reviewed" in str(raised.value)
        assert stand.prompt == "", "a model was spent on unreadable material"

    @pytest.mark.asyncio
    async def test_a_sighted_group_with_no_ends_refuses_rather_than_guessing(
        self, stand: _Stand,
    ) -> None:
        """A tree and no range is a Council defect, and the reviewer must not
        paper over it by judging the working copy — nothing on disk says what
        changed."""
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group(base_sha="", head_sha=""))

        assert "no base or no head" in str(raised.value)

    @pytest.mark.asyncio
    async def test_a_range_that_moved_no_lines_is_not_a_silent_clean_bill(
        self, stand: _Stand,
    ) -> None:
        """git ANSWERED and there is nothing to show — a binary blob and a bare
        ``chmod +x`` are the measured cases. Upstream waives such a unit, so a
        group arriving here with one is a defect in the plan rather than a review
        to perform, and it must not buy a verdict about an empty prompt."""
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(
                _group(base_sha=stand.head, head_sha=stand.head))

        assert "no readable lines" in str(raised.value)
        assert stand.prompt == ""


class TestTheReviewerStandsInATreeItCanRead:
    """The cwd is the checkout of the reviewed commit — never the review clone.

    Measured 2026-09-22 on every material root of the live stand (5 of 5): the clone
    holds `.git` and nothing else. It is where the worker reads the DIFF, and until
    that day it was also the reviewer's cwd, so every sighted pass stood in an empty
    directory under a prompt promising the whole module beside it.
    """

    @pytest.mark.asyncio
    async def test_the_reviewer_stands_in_the_checkout_and_its_files_are_there(
        self, stand: _Stand,
    ) -> None:
        await stand.review(_group(base_sha=stand.base, head_sha=stand.head))

        cwd = Path(str(stand.call["cwd"]))
        assert cwd == stand.tree, f"the reviewer stood in {cwd}, not in its checkout"
        assert cwd != stand.root, "the reviewer stood in the review clone again"
        assert (cwd / "api" / "gateway.py").read_text() == (
            "def handle():\n    return compute()\n"
        ), "the tree is not the head the range ends at"
        assert stand.call["allowed_tools"], "a sighted reviewer was given no tools"

    @pytest.mark.asyncio
    async def test_a_group_with_a_clone_and_no_tree_is_refused_before_a_model(
        self, stand: _Stand,
    ) -> None:
        """What a job from an orchestrator older than the checkout looks like. Falling
        back to the clone would be the empty directory this field exists to end."""
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group(
                base_sha=stand.base, head_sha=stand.head, checkout_segments=[],
            ))

        assert "names no tree to stand in" in str(raised.value)
        assert stand.prompt == "", "a model was spent with no tree to read"

    @pytest.mark.asyncio
    async def test_a_tree_that_is_gone_is_refused_by_name(self, stand: _Stand) -> None:
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group(
                base_sha=stand.base, head_sha=stand.head,
                checkout_segments=[PROJECT, REPO, "a-run-long-reclaimed"],
            ))

        assert "reclaimed" in str(raised.value)
        assert stand.prompt == ""

    @pytest.mark.asyncio
    async def test_segments_that_climb_out_of_the_area_are_refused(
        self, stand: _Stand,
    ) -> None:
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group(
                base_sha=stand.base, head_sha=stand.head,
                checkout_segments=["..", "..", "review-material"],
            ))

        assert "resolve outside" in str(raised.value)
        assert stand.prompt == ""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("segments", [
        pytest.param([PROJECT, REPO], id="the-repository-directory"),
        pytest.param([PROJECT, REPO, RUN, "api"], id="a-directory-inside-the-tree"),
    ])
    async def test_an_address_that_is_not_one_runs_tree_is_refused_by_its_depth(
        self, stand: _Stand, segments: list[str],
    ) -> None:
        """Both addresses stay inside the area and both are directories that exist, so
        the containment check says nothing about them. The shallow one holds EVERY run's
        tree of the repository; the deep one is part of a tree. Found live (measurement
        10): the two refusals shared one sentence about containment, which sends the
        reader to the bind mount when the segment count is what refused the run."""
        assert (StagingArea(Path(review.settings.clones_dir), REVIEW_CHECKOUT_AREA)
                .path(*segments).is_dir()), "the stand does not hold this directory"

        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group(
                base_sha=stand.base, head_sha=stand.head, checkout_segments=segments,
            ))

        message = str(raised.value)
        assert f"{len(segments)} segment" in message, message
        assert f"exactly {CHECKOUT_DEPTH}" in message, message
        assert "outside" not in message, "the depth refusal is not a containment failure"
        assert stand.prompt == ""

    @pytest.mark.asyncio
    async def test_the_prompt_says_the_change_is_already_in_a_range_tree(
        self, stand: _Stand,
    ) -> None:
        prompt = await stand.review(_group(base_sha=stand.base, head_sha=stand.head))

        assert f"at commit {stand.head[:12]}" in prompt
        assert "ALREADY applied" in prompt
        assert "NOT applied" not in prompt

    @pytest.mark.asyncio
    async def test_the_prompt_says_a_callers_diff_is_not_in_the_tree(
        self, stand: _Stand,
    ) -> None:
        """Source I5: the tree is the commit the caller's diff APPLIES TO. A reviewer
        told otherwise reads an added line, does not find it on disk, and calls the
        change broken."""
        prompt = await stand.review(_group(
            base_sha=stand.head, head_sha=stand.head,
            units=[ReviewUnitInput(
                path="api/gateway.py", operation="modified",
                hunks="@@ -1,2 +1,2 @@\n def handle():\n-    return compute()\n+    return 2\n",
            )],
        ))

        assert "NOT applied" in prompt
        assert "ALREADY applied" not in prompt

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("base", "head"), [("", ""), ("tip", ""), ("", "tip")],
        ids=["no-ends", "no-head", "no-base"],
    )
    async def test_a_tree_whose_commit_is_not_named_is_refused(
        self, stand: _Stand, base: str, head: str,
    ) -> None:
        """The live shape of 2026-09-23: a caller's diff (hunks travel, so the material
        read asks git nothing) in a checkout, with the group's ends taken from an
        empty watermark instead of the address. The prompt read "at commit , the head
        of the reviewed range; the change is ALREADY applied" while the reviewer stood
        in the tree BEFORE it, and three findings called the change's own code missing.

        Without both ends the sentence cannot be true either way — no commit to name,
        and no way to say whether the change is on disk — so nothing is spent on it."""
        ends = {"tip": stand.head}
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group(
                base_sha=ends.get(base, ""), head_sha=ends.get(head, ""),
                units=[ReviewUnitInput(
                    path="api/gateway.py", operation="modified",
                    hunks="@@ -1,2 +1,2 @@\n def handle():\n-    return compute()\n+    return 2\n",
                )],
            ))

        assert "names no commit" in str(raised.value)
        assert stand.prompt == "", "a model was spent on a prompt that misplaces its tree"


class TestTheModelIsTheOneThatSigns:
    """The worker runs the model its verdicts are signed with, and nothing else."""

    @pytest.mark.asyncio
    async def test_the_group_runs_under_its_own_model(self, stand: _Stand) -> None:
        """Until 2026-09-22 the worker passed its own `claude_model` here — measured on
        a live reviewer's command line, ``--model claude-sonnet-5``, while review-service
        signed every verdict ``claude-opus-5``."""
        await stand.review(_group(
            base_sha=stand.base, head_sha=stand.head, model="claude-fable-5",
        ))

        assert stand.call["model"] == "claude-fable-5"
        assert stand.call["model"] != review.settings.claude_model

    @pytest.mark.asyncio
    async def test_a_group_naming_no_model_is_refused_before_anything_is_read(
        self, stand: _Stand,
    ) -> None:
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group(
                base_sha=stand.base, head_sha=stand.head, model="  ",
            ))

        assert "names no model" in str(raised.value)
        assert stand.prompt == ""


class TestTheReviewIsWrittenInTheProjectsLanguage:
    """The worker sends the instruction review-service signs, language included (ADR-165)."""

    @pytest.mark.asyncio
    async def test_the_prompt_asks_for_the_groups_language(self, stand: _Stand) -> None:
        prompt = await stand.review(_group(
            base_sha=stand.base, head_sha=stand.head, language="ru",
        ))

        assert review_instruction(in_tree=True, language="ru") in prompt
        assert "Write in Russian." in prompt

    @pytest.mark.asyncio
    async def test_english_adds_no_sentence(self, stand: _Stand) -> None:
        prompt = await stand.review(_group(
            base_sha=stand.base, head_sha=stand.head, language="en",
        ))

        assert REVIEW_INSTRUCTION in prompt
        assert "Write in " not in prompt

    @pytest.mark.asyncio
    @pytest.mark.parametrize("language", ["", "xx"])
    async def test_a_group_without_an_offered_language_is_refused_before_a_model(
        self, stand: _Stand, language: str,
    ) -> None:
        """Empty is not English: a payload without a language can only come from a
        review-service that signs something this worker would not send."""
        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(_group(
                base_sha=stand.base, head_sha=stand.head, language=language,
            ))

        assert "language" in str(raised.value)
        assert stand.prompt == "", "a model was spent on a group whose language is unknown"


class TestTheContractCarriesWhatTheReadNeeds:
    """A v3 worker decodes this payload fine and ignores both new fields, which
    is why `AGENT_JOB_CONTRACT_VERSION` moves with them."""

    def test_the_group_carries_the_two_ends_it_is_judged_between(self) -> None:
        job = ReviewGroupInput()
        assert job.base_sha == ""
        assert job.head_sha == ""

    def test_a_unit_carries_the_other_end_of_a_rename(self) -> None:
        assert ReviewUnitInput().previous_path == ""


REJECTED_REPLY = (
    "I reviewed the diff and found two issues, but I will describe them in prose "
    "rather than the requested object."
)


def _stream_reply(text: str) -> str:
    """One assistant message, in the stream-json envelope the validator parses.

    Built in the shape the CLI emits rather than handed to the validator as bare
    text: `collect_assistant_text` is not idempotent, so already-collected text
    would validate as empty and the test would pass for the wrong reason.
    """
    import json
    return json.dumps(
        {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}},
    )


def _stream_object(value: object) -> str:
    """A run that answered ONLY through the structured output: no assistant text,
    one final ``result`` event carrying the object — the shape `--json-schema` gives."""
    import json
    return json.dumps({
        "type": "result", "subtype": "success", "is_error": False, "result": "",
        "structured_output": value,
    })


class TestAnUnusableReplyNamesWhatWeSent:
    """A reply the reader cannot parse must say how much text produced it.

    Measured live on 2026-09-10: every review run of this project failed with
    `the reply carries no JSON object with a "findings" array`, twice in a row
    including the self-correcting retry. That sentence is a statement about the
    MODEL, and an operator holding it has nothing to act on — while the one input
    the product controls had just grown to 208 850 characters across 76 enabled
    conventions, because the reviewer's delivery set became a superset of the
    author's the same day.

    The size therefore travels into the RECORD, not only into the log: the run's
    `coverage.reasons` is what a person reads, and a log line in a host process
    outside compose is not something they can open.
    """

    @pytest.mark.asyncio
    async def test_the_refusal_names_the_prompt_size_and_the_rule_count(
        self, stand: _Stand, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The discriminating input is a reply the validator REJECTS.

        A run whose reply parses never reaches this branch, so a test over the
        happy path could not tell a message carrying the size from one that does
        not — which is why this drives the failing outcome specifically.
        """
        async def _unusable(**kwargs: object) -> CorrectedResult:
            stand.prompt = str(kwargs["prompt"])
            # The runner CALLS the validator — that is what lets the activity's
            # wrapper see the text. A fake that only returned a problem would
            # exercise the message and not the capture, and the capture is the
            # half that had no witness.
            validate = kwargs["validate"]
            validate(_stream_reply(REJECTED_REPLY))  # type: ignore[operator]
            return CorrectedResult(
                value=None,
                attempts=2,
                problem='the reply carries no JSON object with a "findings" array',
            )

        monkeypatch.setattr(review.agent_runner, "run_agent", _unusable)

        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(
                _group(base_sha=stand.base, head_sha=stand.head, rules=["a", "b"]),
            )

        message = str(raised.value)
        # The model's own sentence survives — replacing it would trade one
        # unusable message for another.
        assert 'no JSON object' in message
        # And the size the operator can act on. Derived from the prompt the stand
        # actually captured, never a literal: a number typed here would be the
        # author's belief about the prompt rather than the prompt.
        assert str(len(stand.prompt)) in message
        assert "2 rules" in message
        # And WHAT came back, bounded. Without it "the model wrote prose",
        # "it wrote JSON under other keys" and "the answer was truncated" are one
        # outcome to every reader — which is the state this measured live.
        assert "I reviewed the diff" in message

    @pytest.mark.asyncio
    async def test_a_retry_that_rescued_the_run_still_says_what_the_first_reply_was(
        self, stand: _Stand, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The PAIRED sample, and it was being thrown away.

        Raised by the peer session `ai-council-2d`. A run where attempt one is
        rejected and the retry succeeds holds the most informative observation
        this instrument can make: a bad reply and a good one, from one model on
        one input, one attempt apart. The failure branch cannot print it — there
        is no failure — so before this test the wrapper remembered the text and
        nothing ever asked for it.

        Waiting for a run where BOTH attempts fail is a bet, not a plan: measured
        live on 2026-09-10/11 the refusal repeated twice in two runs out of three
        and was rescued by the retry in the third.
        """
        async def _rescued(**kwargs: object) -> CorrectedResult:
            validate = kwargs["validate"]
            validate(_stream_reply(REJECTED_REPLY))  # type: ignore[operator]
            # `problem` is OMITTED, not set to "": `self_correct.py:182` builds
            # the success case that way, and `corrected` is `attempts > 1 and
            # problem is None`. A fixture carrying "" would make the retry look
            # uncorrected — a shape the producer never emits.
            return CorrectedResult(value='{"findings": []}', attempts=2)

        monkeypatch.setattr(review.agent_runner, "run_agent", _rescued)

        with caplog.at_level(logging.INFO, logger=review.logger.name):
            await review.run_review_group(
                _group(base_sha=stand.base, head_sha=stand.head),
            )

        assert "the retry earned its cost" in caplog.text
        assert "I reviewed the diff" in caplog.text

    @pytest.mark.asyncio
    async def test_a_run_that_never_needed_a_retry_prints_no_excerpt(
        self, stand: _Stand, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The control. Without it the assertion above passes on a line that
        prints an excerpt unconditionally — and an excerpt printed for a run
        nobody rejected is a rejection that never happened."""
        async def _clean(**kwargs: object) -> CorrectedResult:
            validate = kwargs["validate"]
            validate(_stream_reply('{"findings": []}'))  # type: ignore[operator]
            return CorrectedResult(value='{"findings": []}', attempts=1)

        monkeypatch.setattr(review.agent_runner, "run_agent", _clean)

        with caplog.at_level(logging.INFO, logger=review.logger.name):
            await review.run_review_group(
                _group(base_sha=stand.base, head_sha=stand.head),
            )

        assert "the retry earned its cost" not in caplog.text
        assert "I reviewed the diff" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_reply_that_was_empty_says_so_rather_than_going_quiet(
        self, stand: _Stand, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An empty reply is a FACT the validator names, not a missing record.

        The discriminating input, because the excerpt is built from a string:
        rendering `""` as silence would make "nothing came back" look like "we
        did not record it", and those send a person to different places.
        """
        async def _empty(**kwargs: object) -> CorrectedResult:
            validate = kwargs["validate"]
            validate(_stream_reply(""))  # type: ignore[operator]
            return CorrectedResult(
                value=None, attempts=2, problem="the model returned no text",
            )

        monkeypatch.setattr(review.agent_runner, "run_agent", _empty)

        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(
                _group(base_sha=stand.base, head_sha=stand.head),
            )
        assert "the reply was empty" in str(raised.value)

    @pytest.mark.asyncio
    async def test_a_refused_object_is_quoted_rather_than_called_empty(
        self, stand: _Stand, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Under the schema the answer is the OBJECT, and the model often writes no
        prose at all (measured: the answer arrives through the CLI's StructuredOutput
        tool with no JSON, and sometimes no text, in the stream). A group whose object
        had the wrong shape was recorded as "the reply was empty" — false, and it
        sends the operator to the model's silence instead of to the object it sent.
        Found by the live reviewer on 2026-09-23 (measurement 9)."""
        async def _wrong_shape(**kwargs: object) -> CorrectedResult:
            validate = kwargs["validate"]
            validate(_stream_object({"verdicts": []}))  # type: ignore[operator]
            return CorrectedResult(
                value=None, attempts=2,
                problem='the structured object carries no "findings" array',
            )

        monkeypatch.setattr(review.agent_runner, "run_agent", _wrong_shape)

        with pytest.raises(review.ReviewGroupError) as raised:
            await review.run_review_group(
                _group(base_sha=stand.base, head_sha=stand.head),
            )
        message = str(raised.value)
        assert "the reply was empty" not in message
        assert '"verdicts"' in message, "the record does not show the object it refused"
