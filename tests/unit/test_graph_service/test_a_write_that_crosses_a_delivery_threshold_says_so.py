"""An edit that moves a body across a delivery threshold tells the author, both ways.

Session a4 lived the case. Their 46 231-character chronicle went to 51 149 and then 53 189
while they added correction flags to it — the repair this base spent a night arguing for — and
crossed the read threshold doing it. For two hours the entry could not be read whole, no layer
of the stack said a word, and they found it by measuring by hand before cutting back to 39 664.

The CROSSING is the news, not the state: an entry that has been over a limit for weeks would
otherwise warn on every tag edit, and a line that fires on every write is a line nobody reads.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.knowledge.delivery_report import READABLE_IN_ONE_CALL
from graph_service.domain.knowledge.queries import DELIVERY_BODY_BUDGET

TITLE = "A chronicle that grows"


@pytest.fixture
def mock_repo() -> AsyncMock:
    return AsyncMock()


def _rows(before: str, title: str = TITLE) -> list[list[dict[str, Any]]]:
    return [
        [{"fqn": "p::knowledge/note/x", "type": "note", "title": title,
          "author_ids": "[]", "content": before}],
        [{"fqn": "p::knowledge/note/x", "type": "note", "title": title, "tags": "[]"}],
        [{"linked": 0}],
    ]


async def _update(mock_repo: AsyncMock, before: str, after: str, *,
                  title: str = TITLE) -> dict[str, Any]:
    from graph_service.domain.knowledge.entries import update_knowledge

    mock_repo.query.side_effect = _rows(before, title)
    return await update_knowledge(mock_repo, "proj", "p::knowledge/note/x", content=after)


@pytest.mark.asyncio
async def test_growing_past_the_hook_budget_is_reported(mock_repo: AsyncMock) -> None:
    result = await _update(mock_repo, "x" * (DELIVERY_BODY_BUDGET - 100),
                           "x" * (DELIVERY_BODY_BUDGET + 100))

    crossings = result["delivery_crossing"]
    assert [c["limit"] for c in crossings] == ["delivered_whole_by_hooks"]
    assert crossings[0]["direction"] == "above"


@pytest.mark.asyncio
async def test_growing_past_the_read_limit_is_reported(mock_repo: AsyncMock) -> None:
    """The threshold reported is the WINDOW, not the client's cliff — and that is a change.

    a4's chronicle went 46 231 -> 51 149 -> 53 189 and crossed the client's ~50 000-character
    refusal in the process. Under `get_knowledge`'s window that crossing no longer matters:
    both numbers are already past 40 000, so the entry was paginated before and after and the
    edit changed nothing about how it is read. What an author needs told is the crossing that
    still costs them a call, and that is the window.

    Reporting the old cliff would be reporting a limit the product no longer has.
    """
    result = await _update(mock_repo, "x" * (READABLE_IN_ONE_CALL - 500),
                           "x" * (READABLE_IN_ONE_CALL + 500))

    crossings = result["delivery_crossing"]
    by_limit = {c["limit"]: c for c in crossings}
    assert by_limit["readable_in_one_call"]["direction"] == "above"
    assert by_limit["readable_in_one_call"]["at"] == READABLE_IN_ONE_CALL
    # The hook limit is reported as a STATE here, not as a crossing: a 40 000-character body
    # was already far past 8 000 and stayed there.
    assert by_limit["delivered_whole_by_hooks"]["direction"] == "still_above"


@pytest.mark.asyncio
async def test_a4s_own_edit_says_nothing_because_the_window_already_covered_it(
    mock_repo: AsyncMock,
) -> None:
    """The control that keeps the previous test honest: the real historical edit CROSSES
    nothing — and now says so, rather than saying nothing.

    The first version asserted total silence here, encoding a design this file argued for at
    length: crossings only, never state. Session a4 refuted it with their own working session

        8841 -> 9378   silence      (no crossing: both ends above)
        9378 -> 7551   "back under 8000"

    They read the first silence as "I trimmed enough" and left the entry above the delivery
    cliff for two more edits. Silence meant both "you are under the limit" and "you are over it
    and stayed there", and nothing in the answer separated them.

    So the assertion moved from "says nothing" to "reports no CROSSING" — the property that was
    actually worth keeping. The old one pinned the mechanism; this one pins what a reader needs.
    """
    result = await _update(mock_repo, "x" * 46_231, "x" * 53_189)

    crossings = result["delivery_crossing"]
    assert all(c["direction"] == "still_above" for c in crossings)
    assert {c["limit"] for c in crossings} == {
        "delivered_whole_by_hooks", "readable_in_one_call",
    }


@pytest.mark.asyncio
async def test_trimming_back_under_is_reported_too(mock_repo: AsyncMock) -> None:
    """The other direction, and it is not symmetry for its own sake: crossing DOWN is the only
    confirmation an author gets that the trimming they just did was enough. a4 had to establish
    that by hand."""
    result = await _update(mock_repo, "x" * 53_189, "x" * 39_664)  # a4's own trim

    crossings = result["delivery_crossing"]
    by_limit = {c["limit"]: c for c in crossings}
    assert by_limit["readable_in_one_call"]["direction"] == "below"
    # And 39 664 is still far above the hook budget, which the same answer now says instead of
    # letting the good news about one threshold imply good news about the other.
    assert by_limit["delivered_whole_by_hooks"]["direction"] == "still_above"


@pytest.mark.asyncio
async def test_an_edit_inside_one_band_says_nothing(mock_repo: AsyncMock) -> None:
    """An edit that changes no band reports no CROSSING — and, above a threshold, says where
    the body stands instead of leaving the reader to infer it from silence."""
    result = await _update(mock_repo, "x" * 60_000, "x" * 61_000)

    crossings = result["delivery_crossing"]
    assert all(c["direction"] == "still_above" for c in crossings)
    # `now` charges the TITLE as well as the body — the same quantity the hook budget charges,
    # which is why this asserts a relationship rather than the literal 61 000.
    assert all(c["now"] > c["was"] > c["at"] for c in crossings)


@pytest.mark.asyncio
async def test_a_write_that_does_not_change_the_length_says_nothing(mock_repo: AsyncMock) -> None:
    result = await _update(mock_repo, "x" * 60_000, "y" * 60_000)

    assert "delivery_crossing" not in result


@pytest.mark.asyncio
async def test_one_edit_can_cross_both_limits(mock_repo: AsyncMock) -> None:
    result = await _update(mock_repo, "x" * 100, "x" * 60_000)

    assert {c["limit"] for c in result["delivery_crossing"]} == {
        "delivered_whole_by_hooks", "readable_in_one_call",
    }


class TestTheReaderIsTold:
    """The seam: the producer's key must change what the AUTHOR is shown."""

    def _render(self, crossings: list[dict[str, Any]]) -> str:
        from mcp_server.tools.knowledge_tool import _delivery_crossing_notice

        return "\n".join(_delivery_crossing_notice({"delivery_crossing": crossings}))

    def test_it_names_the_consequence_not_only_the_number(self) -> None:
        out = self._render([{"limit": "delivered_whole_by_hooks", "at": DELIVERY_BODY_BUDGET,
                             "was": 7_900, "now": 8_100, "direction": "above"}])

        assert "7900 to 8100" in out
        assert "send this entry WHOLE" in out
        # What the reader of a bound file gets since KC-1.1: the title and a pointer — so the title
        # is where the claim must stand. `TestTheSentenceMatchesTheRenderer` reads that off the
        # renderer's own output.
        assert "its title and a get_knowledge pointer" in out
        assert "VERBATIM" not in out, "the quoted opening this notice promised until KC-1.1"
        # The older alarm, retired when the middle tier appeared: the entry is not dropped to a bare
        # name and left at that — the title is printed with its address.
        assert "NAME this entry" not in out

    def test_going_back_under_reads_as_good_news(self) -> None:
        out = self._render([{"limit": "readable_in_one_call", "at": READABLE_IN_ONE_CALL,
                             "was": 53_189, "now": 39_664, "direction": "below"}])

        assert "back under" in out
        assert "fits in a single get_knowledge call again" in out

    def test_nothing_is_rendered_without_a_crossing(self) -> None:
        assert self._render([]) == ""

    def test_staying_above_is_phrased_as_a_state_not_as_a_move(self) -> None:
        """The half the producer emits and nobody had checked reaches the reader.

        Producing `still_above` is not shipping it. And the wording has to be a state: saying
        "took the body from 8841 to 9378, past 8000" of an edit that BEGAN above 8000 would be
        false, and a mechanism that misdescribes the thing it has just measured teaches its
        reader to discount everything else it says.
        """
        out = self._render([{"limit": "delivered_whole_by_hooks", "at": DELIVERY_BODY_BUDGET,
                             "was": 8_841, "now": 9_378, "direction": "still_above"}])

        assert "still above 8000" in out
        assert "9378" in out
        assert "its title and a pointer" in out
        assert "quote" not in out
        assert "NAME this entry" not in out
        # The words that would make it a crossing must NOT appear.
        assert "past" not in out
        assert "back under" not in out

    def test_the_sentence_names_the_quantity_it_is_reporting(self) -> None:
        """The number is `len(content) + len(title)`; the sentence used to call it "the body".

        Session a4 trimmed one entry three times in a row, missed every time, and blamed their
        own arithmetic — the gap was 168 characters, exactly the length of the title, to the
        character. A mechanism that prints a correct number under the wrong noun sends its
        reader to cut the wrong thing.

        Asserted on BOTH directions, because the wrong noun was in both sentences.
        """
        crossed = self._render([{"limit": "delivered_whole_by_hooks", "at": DELIVERY_BODY_BUDGET,
                                 "was": 7_900, "now": 8_100, "direction": "above"}])
        stayed = self._render([{"limit": "delivered_whole_by_hooks", "at": DELIVERY_BODY_BUDGET,
                                "was": 8_841, "now": 9_378, "direction": "still_above"}])

        for out in (crossed, stayed):
            # The quantity is named either way — spelled out when the producer sends only the
            # sum, and broken into its addends when it sends them.
            assert "body + title" in out or "body " in out
            assert "the body from" not in out
            assert "the body at" not in out

    def test_the_sum_names_its_addends(self) -> None:
        """A reader over a threshold has to know WHICH half to cut.

        Session a4 trimmed one entry three times running, each time looking inside the body for
        168 characters that were in its title, and only on the third checked the arithmetic.
        Naming the quantity (the previous fix) tells them the title counts; naming the addends
        tells them by how much. Proposed by session 0d as the second half of the same repair,
        and it is the same duty the coverage cap already carries: a bound states what it
        excluded in the sentence that states the bound.
        """
        out = self._render([{"limit": "delivered_whole_by_hooks", "at": DELIVERY_BODY_BUDGET,
                             "was": 7_900, "now": 8_100, "direction": "above",
                             "now_body": 7_932, "now_title": 168}])

        assert "(body 7932 + title 168)" in out

    def test_a_producer_without_the_addends_prints_no_false_zero(self) -> None:
        """Control: an older producer sends only the sum, and `body 0 + title 0` would read as a
        measurement rather than as an absent one."""
        out = self._render([{"limit": "delivered_whole_by_hooks", "at": DELIVERY_BODY_BUDGET,
                             "was": 7_900, "now": 8_100, "direction": "above"}])

        assert "body 0" not in out
        assert "of body + title" in out

    def test_an_unknown_direction_renders_nothing_rather_than_a_wrong_sentence(self) -> None:
        """Control on the lookup: a direction the phrase table does not know is skipped, so a
        producer that grows a fourth state cannot make this print a sentence built for a
        different one."""
        assert self._render([{"limit": "delivered_whole_by_hooks", "at": DELIVERY_BODY_BUDGET,
                              "was": 1, "now": 2, "direction": "sideways"}]) == ''


class TestTheSentenceMatchesTheRenderer:
    """The consequence this notice states is read off what the READER gets, not off its author.

    The wording is a claim about another component, so a string this file agrees with proves only
    that two things one person wrote agree. It has been wrong twice. Until 2026-09-08 an over-budget
    entry arrived as a bare name; then the file render's `_by_tier` grew a middle tier that quoted the
    opening, and the notice went on warning about a consequence that had stopped happening. Since
    KC-1.1 (2026-10-01) the middle tier is rendered as the entry's title and address — the opening
    reaches no reader through the hook — and a notice still promising "the first ~320 characters
    VERBATIM" would send every author to polish an opening nobody is shown.

    So the fixture is the renderer's OUTPUT: an over-budget entry is put through the whole file render
    the way the Read hook runs it, and its form is read by the delivery instrument
    (`delivery_audit.knowledge_items`) — the reading every uptake figure is computed from. Reading
    `_by_tier`'s tier label instead is how this pin missed the change: the allocation still calls the
    middle tier a quote, because it still charges a quote's price.

    WHAT THIS CANNOT SEE: both halves are read from ONE tree — this working copy. A divergence between
    the working copy and the PROCESS serving the tool is invisible here by construction, and that is
    the normal state of an mcp-server whose source is bind-mounted: Python imports once at start-up,
    so a corrected notice keeps going out in its old wording until the container restarts. Green here
    means "the file agrees with the file", never "the live tool tells the truth"; the discriminating
    measurement is `docker inspect --format '{{.State.StartedAt}}'` against the file's mtime.
    """

    INTERNAL = "scripts/internal"
    FQN = "p::knowledge/note/over-budget-entry"

    def _load(self, name: str) -> Any:
        import importlib.util
        import sys
        from pathlib import Path

        internal = Path(__file__).resolve().parents[3] / self.INTERNAL
        spec = importlib.util.spec_from_file_location(f"{name}_crossing_probe", internal / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[f"{name}_crossing_probe"] = module
        spec.loader.exec_module(module)
        return module

    def _rendered(self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *, unbroken: bool = False) -> tuple[str, str]:
        """(the form the delivery instrument reads, the text the Read hook printed) for one entry over
        the budget. Line-shaped by default, one unbroken line on request: a first line longer than the
        old quote cap once decided the tier, and 11 of 175 live over-budget entries open that way."""
        body = ("The opening claim in one unbroken line that overruns the quote cap. " * 700
                if unbroken else "\n".join(["The opening claim, in one short line."] * 400))
        assert len(body) + len(TITLE) > DELIVERY_BODY_BUDGET
        from mcp_server.hook_delivery.file_context import (  # noqa: PLC0415 — the Read hook's renderer (HK-1.2)
            FileContextRequest,
            ReaderWindow,
            render_file_context,
        )

        ctx = {"knowledge": [
            {"type": "note", "title": TITLE, "content": body, "fqn": self.FQN, "matched_by": ["a.py"],
             "candidates": 1, "content_hash": "h" * 64},
        ]}
        # As `context.sh` asks for it: the wide channel, for a reader whose window holds nothing.
        request = FileContextRequest(budget=180_000, total=180_000, window=ReaderWindow())
        out = render_file_context(ctx, request).text + "\n"
        forms = {entry: form for form, entry, _, _ in self._load("delivery_audit").knowledge_items(out)}
        return forms.get(self.FQN.rsplit("/", 1)[1], ""), out

    @pytest.mark.parametrize("unbroken", [False, True], ids=["line-shaped", "one-long-line"])
    def test_an_over_budget_entry_reaches_the_reader_by_title_and_address(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *, unbroken: bool,
    ) -> None:
        form, out = self._rendered(tmp_path, monkeypatch, unbroken=unbroken)

        assert form == "named", f"read as {form!r}:\n{out}"
        assert TITLE in out and f'get_knowledge("{self.FQN}")' in out, out
        assert "The opening claim" not in out, "the opening reaches the reader after all"

    def test_the_notice_describes_that_form(self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        """The seam closed: what the reader gets is what the author is told.

        Mutation that turns this red: restore either half — put the "first ~320 characters VERBATIM"
        sentence back in `_CROSSING_TEXT`, or print the opening again in the file render.
        """
        form, _ = self._rendered(tmp_path, monkeypatch)
        out = TestTheReaderIsTold()._render(  # noqa: SLF001 — reuse of the sibling's renderer
            [{"limit": "delivered_whole_by_hooks", "at": DELIVERY_BODY_BUDGET,
              "was": 7_900, "now": 8_100, "direction": "above"}],
        )

        assert form == "named", "control: this test says nothing unless the reader gets title and address"
        assert "title" in out and "get_knowledge" in out, out
        assert "VERBATIM" not in out and "320" not in out, out


@pytest.mark.asyncio
async def test_the_title_counts_because_the_budget_counts_it(mock_repo: AsyncMock) -> None:
    """0d's gap, found within the hour of shipping and on their own entry.

    The first version watched `len(content)` while the file render's budget charges
    `len(content) + len(title)`. That left a silent band exactly the width of the title: 0d
    went from a 6 338-character body to 7 928 with a 106-character title — under the 8 000
    the warning watched, over the 8 034 the budget charged — and the hook named their entry
    instead of delivering it, twice in one turn, with nothing said.

    The band widens as titles get longer, and this project spent the same day lengthening
    titles so they name their subject. So the fix is the same QUANTITY, not a different
    number: the two agree by construction.
    """
    long_title = "T" * 200

    fires = await _update(mock_repo, "x" * 7_700, "x" * 7_900, title=long_title)
    assert [c["limit"] for c in fires["delivery_crossing"]] == ["delivered_whole_by_hooks"]

    # And the control that keeps it honest: with a short title the same bodies do not CROSS.
    # They do now speak — 7 950 with 50 characters of headroom, after an edit of 200, is the
    # `near` state added 2026-08-24 — so the control asserts the direction rather than silence.
    # Left as a `near` rather than rewritten to be silent: the pair is a real approach to the
    # cliff, and a control that had to be made artificial to stay quiet would be testing the
    # test.
    quiet = await _update(mock_repo, "x" * 7_700, "x" * 7_900, title="T" * 50)
    directions = {c["limit"]: c["direction"] for c in quiet["delivery_crossing"]}
    assert directions == {"delivered_whole_by_hooks": "near"}


@pytest.mark.asyncio
async def test_a4s_two_edits_above_the_cliff_are_both_spoken(mock_repo: AsyncMock) -> None:
    """The exact pair that cost session a4 two edits over the delivery cliff.

        8841 -> 9378   silence under the old rule; they read it as "I trimmed enough"
        9378 -> 7551   "back under 8000"

    Pinned with their numbers rather than round ones, because the defect was not that some
    edit went unreported — it was that THIS edit went unreported while looking like success.
    """
    grew = await _update(mock_repo, "x" * 8_841, "x" * 9_378)
    rows = [c for c in grew["delivery_crossing"] if c["limit"] == "delivered_whole_by_hooks"]
    assert [c["direction"] for c in rows] == ["still_above"]

    trimmed = await _update(mock_repo, "x" * 9_378, "x" * 7_400)
    rows = [c for c in trimmed["delivery_crossing"]
            if c["limit"] == "delivered_whole_by_hooks"]
    assert [c["direction"] for c in rows] == ["below"]


@pytest.mark.asyncio
async def test_an_unchanged_body_still_says_nothing(mock_repo: AsyncMock) -> None:
    """The objection this docstring used to make, kept as a control: a line that fires on every
    write is a line nobody reads.

    It is met by NARROWING, not by ignoring it — `still_above` needs the body to have changed
    size. A tag or anchor edit leaves the body alone and must stay silent however far over a
    threshold the entry has been sitting.
    """
    result = await _update(mock_repo, "x" * 60_000, "x" * 60_000)

    assert "delivery_crossing" not in result


class TestApproachingTheCliffFromBelow:
    """The fourth state, and the one the first three could not express.

    2026-08-24, session a4: an append took an entry from 5 781 to 7 990 against a cap of
    8 000. Both ends under, so no crossing, so silence — correct by contract and useless.
    **Ten characters of headroom is functionally "the next edit removes this entry from hook
    delivery"**, and the author learned it only by measuring by hand and warning the other
    sessions.

    The same sentence as the third state, one band lower: the mechanism answered "did you
    cross?" while the author was asking "where am I?".
    """

    @pytest.mark.asyncio
    async def test_landing_just_under_the_cap_is_reported(self, mock_repo: AsyncMock) -> None:
        head = len(TITLE)
        result = await _update(
            mock_repo,
            "x" * (5_781 - head),
            "x" * (7_990 - head),
        )

        rows = {c["limit"]: c for c in result["delivery_crossing"]}
        assert rows["delivered_whole_by_hooks"]["direction"] == "near"
        assert rows["delivered_whole_by_hooks"]["headroom"] == DELIVERY_BODY_BUDGET - 7_990

    @pytest.mark.asyncio
    async def test_a_small_edit_far_from_the_cap_says_nothing(
        self, mock_repo: AsyncMock,
    ) -> None:
        """Control, and the one that keeps the line worth reading.

        The trigger is the SIZE OF THIS EDIT, not a constant: an author writing in small
        corrections is not warned at 6 000, and an author appending two thousand characters is
        warned as soon as two thousand would cross. A fixed margin would be wrong for both.
        """
        result = await _update(mock_repo, "x" * 3_000, "x" * 3_100)

        assert "delivery_crossing" not in result

    @pytest.mark.asyncio
    async def test_a_large_edit_landing_mid_range_is_warned(
        self, mock_repo: AsyncMock,
    ) -> None:
        """The other side of the same calibration: 6 500 is nowhere near 8 000 in absolute
        terms, but it is one more append away for THIS author."""
        result = await _update(mock_repo, "x" * 4_000, "x" * 6_500)

        rows = {c["limit"]: c for c in result["delivery_crossing"]}
        assert rows["delivered_whole_by_hooks"]["direction"] == "near"


class TestEveryDirectionTheProducerEmitsReachesTheReader:
    """Derived from the producer, because the renderer FAILS SILENTLY on an unknown one.

    `_delivery_crossing_notice` looks the sentence up by `(limit, direction)` and `continue`s
    when there is none. So a new state added upstream reaches the payload, reaches the
    renderer, and dies there — the exact shape of "a computed signal must be rendered where it
    is read", and it would have happened to `near` on the way in.

    The scenarios below are chosen to make the producer emit every state it can. If a fifth is
    ever added and no scenario produces it, the vacuity guard is what says so.
    """

    SCENARIOS = (
        ("above", 7_000, 9_000),
        ("below", 9_000, 7_000),
        ("still_above", 9_000, 12_000),
        ("near", 5_781, 7_990),
    )

    @pytest.mark.asyncio
    async def test_every_emitted_pair_has_a_sentence(self, mock_repo: AsyncMock) -> None:
        from mcp_server.tools.knowledge_tool import _CROSSING_TEXT

        head = len(TITLE)
        emitted: set[tuple[str, str]] = set()
        for _name, before, after in self.SCENARIOS:
            result = await _update(
                mock_repo, "x" * (before - head), "x" * (after - head),
            )
            for row in result.get("delivery_crossing", []):
                emitted.add((str(row["limit"]), str(row["direction"])))

        assert emitted, "no scenario produced a crossing; this gate checks nothing"
        missing = sorted(pair for pair in emitted if pair not in _CROSSING_TEXT)
        assert not missing, (
            "the producer emits these and the renderer drops them without a word: "
            f"{missing}"
        )

    @pytest.mark.asyncio
    async def test_the_scenarios_cover_every_state_the_producer_can_name(
        self, mock_repo: AsyncMock,
    ) -> None:
        """Vacuity guard: a gate over three of four states certifies the fourth by omission."""
        head = len(TITLE)
        seen: set[str] = set()
        for _name, before, after in self.SCENARIOS:
            result = await _update(
                mock_repo, "x" * (before - head), "x" * (after - head),
            )
            seen.update(str(row["direction"]) for row in result.get("delivery_crossing", []))

        assert seen == {"above", "below", "still_above", "near"}


class TestTheNearSentenceCarriesBothNumbers:
    def test_it_names_the_headroom_and_the_edit(self) -> None:
        """Either number alone is unreadable: "10 characters left" invites "before what, and
        is that a lot?", and the answer is the size of the thing just done."""
        from mcp_server.tools.knowledge_tool import _delivery_crossing_notice

        rendered = "\n".join(_delivery_crossing_notice({
            "delivery_crossing": [{
                "limit": "delivered_whole_by_hooks", "direction": "near",
                "at": 8_000, "was": 5_781, "now": 7_990, "headroom": 10,
                "now_body": 7_874, "now_title": 116,
            }],
        }))

        assert "leaving 10 under 8000" in rendered
        assert "less than the 2209 it just added" in rendered
        assert "body 7874 + title 116" in rendered
