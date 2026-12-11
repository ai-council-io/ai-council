"""A correction appended past the indexed window, and every case that must NOT fire."""
from __future__ import annotations

from ai_council_shared.correction_placement import placement_of_new_correction

WINDOW = 400
HEAD = "The measured value is 15.3 %.\n" + "filler line\n" * 100  # well past WINDOW


def test_it_reports_a_correction_appended_beyond_the_window() -> None:
    new = HEAD + "\n## Correction\n\nThat cell was wrong — it does not reproduce.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW)

    assert placement is not None
    assert placement.at > WINDOW
    assert placement.indexed_through == WINDOW
    # The offset points at the first marker in the NEW body, so an author can find it.
    assert new[placement.at:].lower().startswith("correction")


def test_it_names_what_triggered_the_verdict_without_repeating_itself() -> None:
    new = HEAD + "\n## Retracted\n\nRetracted again.\n**Was wrong** about the cap.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW)

    assert placement is not None
    # Deduplicated and lowercased; the second `Retracted` adds nothing a reader did not get
    # from the first, and `**Was wrong**` counts because it opens its own line.
    assert placement.markers == ("retracted", "was wrong")


def test_a_marker_in_the_middle_of_a_sentence_is_not_a_correction() -> None:
    """The precision rule, and the measurement behind it.

    Of the 202 live entries whose first marker sits past the window, 140 (69 %) have it
    mid-sentence and only 16 (8 %) at a line start. Read in place, the mid-sentence ones are
    overwhelmingly ordinary prose — "mistaken for a bug", "superseded for single-operator
    use", "неверное — удалять, а не патчить". An author warned about those stops reading the
    warning, and being read is the whole value of this advisory.
    """
    new = HEAD + "\nThe empty result was mistaken for a bug, and the flag was superseded "
    new += "for single-operator use.\n"

    assert placement_of_new_correction(HEAD, new, indexed_through=WINDOW) is None


def test_a_decorated_announcement_counts_in_every_form_an_author_uses() -> None:
    """Controls for the opener: heading, bold, blockquote, bullet, numbered list."""
    for decorated in ("## Retracted", "**Retracted**", "> Retracted", "- Retracted",
                      "1. Retracted", "> **Retracted**"):
        new = f"{HEAD}\n{decorated} — the cell does not reproduce.\n"
        placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW)
        assert placement is not None, f"{decorated!r} should count"
        assert placement.markers == ("retracted",)


def test_a_bare_line_start_does_not_count_because_wrapping_makes_them_meaningless() -> None:
    """The live probe that refuted the first version of this rule.

    Bodies here are hard wrapped at about 95 characters, so any word can begin a line. The
    probe appended ordinary prose whose wrap happened to fall before "mistaken", and a rule
    keyed on a newline fired on it. Decoration survives re-wrapping; a newline does not.
    """
    wrapped = HEAD + ("\nA later note, deliberately phrased so that no marker opens a line: "
                      "the empty result here was\nmistaken for a bug once.\n")

    assert placement_of_new_correction(HEAD, wrapped, indexed_through=WINDOW) is None


def test_a_correction_written_in_russian_is_found_too() -> None:
    """The half a single-language word list would silently exempt."""
    new = HEAD + "\n## Поправка\n\nЯчейка снята — не воспроизводится.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW)

    assert placement is not None
    assert "поправка" in placement.markers


def test_a_correction_inside_the_window_is_not_reported() -> None:
    """Control: the mechanism is invisibility, not the presence of the word."""
    short = "Short body.\n"
    new = short + "\nRetracted — that was wrong.\n"

    assert placement_of_new_correction(short, new, indexed_through=WINDOW) is None


def test_a_rewrite_that_hoists_the_banner_to_the_top_is_not_reported() -> None:
    """The worst false positive available: punishing the author who did the right thing."""
    new = "## Retracted — the cell does not reproduce.\n\n" + HEAD

    assert placement_of_new_correction(HEAD, new, indexed_through=WINDOW) is None


def test_a_rewrite_that_puts_a_correction_at_the_bottom_is_reported() -> None:
    """The hole a4 walked through within the hour of the first version shipping.

    That version fired only on a pure append and said so: "a rewrite is exempt, an author
    replacing the body has the head in their hands already". a4 then rewrote a 33 KB entry
    twice with `content=`, adding correction text at the bottom each time, and got nothing —
    an identical body to an append, and silence.
    """
    new = HEAD + "\n## Correction\n\nThe cell does not reproduce.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW)

    assert placement is not None
    assert placement.at > WINDOW


def test_a_typo_fix_above_an_old_correction_is_not_reported() -> None:
    """The other half of the two-sided diff: an author is charged only for what THEY wrote.

    Without a common SUFFIX, fixing a character near the top makes everything below it look
    changed, and the author is warned about a correction somebody else placed months ago.
    """
    body = HEAD + "\n## Correction\n\nThe cell does not reproduce.\n"
    fixed = body.replace("The measured value is 15.3 %.", "The measured value is 15.4 %.", 1)
    assert fixed != body

    assert placement_of_new_correction(body, fixed, indexed_through=WINDOW) is None


def test_a_second_correction_below_an_existing_one_is_reported() -> None:
    """Why this is not a4's own proposal.

    Their rule compares the FIRST marker's offset before and after and warns only when it
    worsened. Under it, a second invisible correction appended below an existing one moves
    no first-marker and passes in silence — which is precisely the case this exists for.
    """
    body = HEAD + "\n## Correction\n\nThe first one.\n"
    more = body + "\n## Retraction\n\nAnd the cap figure too.\n"

    placement = placement_of_new_correction(body, more, indexed_through=WINDOW)

    assert placement is not None
    assert placement.markers == ("retraction",)
    assert placement.at > len(body)


def test_an_ordinary_append_is_not_reported() -> None:
    """Control: most appends are not corrections and must cost the author nothing."""
    new = HEAD + "\n## A further note\n\nAlso worth recording: the run took 8 minutes.\n"

    assert placement_of_new_correction(HEAD, new, indexed_through=WINDOW) is None


def test_a_marker_only_in_the_old_head_is_not_reported() -> None:
    """The verdict is about the DELTA — an entry that always discussed supersession is not
    correcting itself every time somebody adds a paragraph."""
    old = "This entry is about superseded entries.\n" + "filler\n" * 200
    new = old + "\nAn ordinary addition.\n"

    assert placement_of_new_correction(old, new, indexed_through=WINDOW) is None


def test_the_empty_and_unchanged_cases_are_silent() -> None:
    assert placement_of_new_correction("", "Retracted." * 200, indexed_through=WINDOW) is None
    assert placement_of_new_correction(HEAD, HEAD, indexed_through=WINDOW) is None
    assert placement_of_new_correction(None, None, indexed_through=WINDOW) is None


def test_a_scattered_repair_is_charged_only_for_what_it_added() -> None:
    """Session a4's case, and the reason a single prefix/suffix pair is not enough.

    They repaired a 33 KB entry in one edit: a banner into the head, flags beside claims at
    several offsets, and a new section at the end. Under one common-prefix/common-suffix the
    changed region runs from the first flag to the last — thirty kilobytes — and sweeps in
    six corrections the same author had written an hour earlier and already been told about.

    Multi-segment gives one region per repair. The flags carry markers but sit inside their
    own small spans; only the appended section is judged against the window.
    """
    body = "\n".join([f"Section {i}: a claim about the system.\n" + "filler line\n" * 40
                      for i in range(6)])
    # The repair: a banner at the top, a flag beside each claim, nothing appended.
    repaired = "> **Retracted** — see the flags below.\n\n" + body
    for i in range(6):
        repaired = repaired.replace(
            f"Section {i}: a claim about the system.",
            f"Section {i}: a claim about the system.\n**Corrected** below.", 1)

    # Every marker this edit added sits inside its own span, and the FIRST one is the banner
    # in the head — inside the window. Nothing to warn about.
    assert placement_of_new_correction(body, repaired, indexed_through=WINDOW) is None

    # Nor with a section appended on top of that repair: the head already announces the
    # change, so a flag further down is the other half of the same repair.
    with_tail = repaired + "\n## Retraction\n\nAnd the cap figure too.\n"
    assert placement_of_new_correction(body, with_tail, indexed_through=WINDOW) is None

    # WITHOUT anything in the head, the same flags warn. Flags 2..5 only, so every one of
    # them sits past the window — section 0's flag would land inside it, and then the head
    # DOES announce the change, which is the silent case above.
    flagged_only = body
    for i in range(2, 6):
        flagged_only = flagged_only.replace(
            f"Section {i}: a claim about the system.",
            f"Section {i}: a claim about the system.\n**Corrected** below.", 1)

    placement = placement_of_new_correction(body, flagged_only, indexed_through=WINDOW)
    assert placement is not None
    assert placement.at > WINDOW


def test_it_names_what_the_title_still_asserts() -> None:
    """The three cases of one night, all the same shape.

    A body is corrected by appending — one cheap call. A title is corrected by REPLACING it,
    which costs a fresh formulation of the subject, and an author withdrawing a claim knows
    the old title is wrong before knowing the new one. So the title keeps the withdrawn
    number, and the title is the only field `list_knowledge` filters on.
    """
    title = "326 words on which the empty page is false"
    new = HEAD + "\n## Correction\n\nThe figure of 326 does not survive a clean population; "
    new += "read 59 instead.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW, title=title)

    assert placement is not None
    assert placement.title_tokens_in_changed_region == ("326",)


def test_a_year_shared_by_title_and_correction_says_nothing() -> None:
    """Control: every entry here is dated, so a year in both places carries no signal."""
    title = "The delivery budget, measured 2026-08-24"
    new = HEAD + "\n## Correction\n\nRe-measured on 2026-08-24 and the shape holds.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW, title=title)

    assert placement is not None
    assert placement.title_tokens_in_changed_region == ()


def test_a_title_the_correction_does_not_touch_is_left_alone() -> None:
    """Control: the check fires on overlap, not on the mere presence of a number."""
    title = "The delivery budget is 8000 characters"
    new = HEAD + "\n## Correction\n\nThe cap figure of 512 was a guess.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW, title=title)

    assert placement is not None
    assert placement.title_tokens_in_changed_region == ()


def test_no_title_supplied_costs_nothing() -> None:
    """Control: the verdict itself must not depend on the caller passing a title."""
    new = HEAD + "\n## Correction\n\nRetracted.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW)

    assert placement is not None
    assert placement.title_tokens_in_changed_region == ()


def test_identifiers_shared_by_title_and_correction_are_not_flagged() -> None:
    """f2's case: in an entry ABOUT a mechanism, its identifiers are the SUBJECT.

    They belong in the title, in the body and in any correction, so "present in both" matches
    them always. f2 got three tokens named where one was meant — `list_knowledge`,
    `name_match`, `410` — and only the number had been withdrawn. A number in a title is an
    assertion; an identifier is what the entry is about.
    """
    title = "list_knowledge(name_match) was called 410 times across the transcripts"
    new = HEAD + "\n## Correction\n\nA later pass over the same list_knowledge and name_match "
    new += "calls counts 411, not 410.\n"

    placement = placement_of_new_correction(HEAD, new, indexed_through=WINDOW, title=title)

    assert placement is not None
    assert placement.title_tokens_in_changed_region == ("410",)


def test_a_number_this_edit_put_in_the_title_is_not_flagged() -> None:
    """f2's false positive, and it was the dangerous direction.

    They corrected a body's figures to 0.527/0.941, retracted 0.247/0.801 in an appended section
    that also names the new pair, and updated the title in the same write. The check found the
    title's numbers inside the changed region and advised `update_knowledge(title=...)` — which
    would have put the WITHDRAWN numbers back. A guard against title/body disagreement creating
    exactly that disagreement.
    """
    new = HEAD + "\n## Retraction\n\n0.247 and 0.801 are withdrawn; read 0.527 and 0.941.\n"

    placement = placement_of_new_correction(
        HEAD, new, indexed_through=WINDOW,
        title="Heading reachability is 0.527, and 0.941 with section words",
        old_title="Heading reachability is 0.247, and 0.801 with section words",
    )

    assert placement is not None
    assert placement.title_tokens_in_changed_region == ()


def test_a_number_that_survived_the_edit_is_still_flagged() -> None:
    """The control that keeps the guard alive: an author who corrects the body and leaves the
    title alone is exactly whom this exists for — all three real cases were that shape."""
    new = HEAD + "\n## Retraction\n\nThe figure of 326 does not survive a clean population.\n"

    placement = placement_of_new_correction(
        HEAD, new, indexed_through=WINDOW,
        title="326 words on which the empty page is false",
        old_title="326 words on which the empty page is false",
    )

    assert placement is not None
    assert placement.title_tokens_in_changed_region == ("326",)


def test_a_title_edited_for_another_reason_still_flags_what_it_kept() -> None:
    """Half-way case: the title changed, but the withdrawn number came through unchanged. The
    author has not handled it, so the warning stands."""
    new = HEAD + "\n## Retraction\n\nThe figure of 326 does not survive a clean population.\n"

    placement = placement_of_new_correction(
        HEAD, new, indexed_through=WINDOW,
        title="326 words on which the empty page is false, measured again",
        old_title="326 words on which the empty page is false",
    )

    assert placement is not None
    assert placement.title_tokens_in_changed_region == ("326",)


def test_a_head_that_already_carries_a_marker_silences_a_later_correction() -> None:
    """Session a4 hoisted a STATE banner into the first ~340 characters in one edit, appended a
    correction in the next, and was told their words "are not in what any query matches" —
    while the head they had just written said exactly that.

    The guard above it asks "did THIS edit put a marker in the window". A reader's question is
    "will whoever finds this entry meet a retraction", and a banner from an EARLIER edit answers
    it just as well. A false alarm costs more than a miss here: an author who stops believing
    the advisory stops writing the banner, and the author's attention is this mechanism's only
    output.
    """
    # Built from the MECHANISM, not from the idea of a banner: what silences the advisory is a
    # marker WORD carrying markdown decoration, so the fixture has to contain one. The first
    # version of this test said "STATE … REPAIRED", which reads to a person as a retraction
    # banner and to `_MARKER_RE` as ordinary prose — and it failed, correctly.
    head = "> **Correction:** the figure below was withdrawn, see the end.\n\n"
    old = head + "body\n" + "x" * 4_000
    new = old + "\n\n## Correction\n\nThe figure above was withdrawn.\n"

    assert placement_of_new_correction(old, new, indexed_through=340) is None


def test_a_correction_past_the_window_with_no_banner_still_warns() -> None:
    """Control: the silence above must come from the BANNER, not from the guard being inert."""
    old = "An ordinary opening with no marker in it.\n\n" + "x" * 4_000
    new = old + "\n\n## Correction\n\nThe figure above was withdrawn.\n"

    assert placement_of_new_correction(old, new, indexed_through=340) is not None


# ---------------------------------------------------------------------------
# A rewritten line is charged only for the markers it ADDS (2026-11-12)
# ---------------------------------------------------------------------------


def test_a_renamed_correction_heading_is_not_charged_as_a_new_correction() -> None:
    """The heading already said «Поправка»; renaming what follows the word adds no correction.

    Found by the tracker author's first real use of `update_knowledge(old_text, new_text)`: four
    replacements of ten renamed «## Поправка …» headings, and each was told its correction was
    invisible to search — advice to do exactly what the call had just done. The changed region is
    the whole rewritten line, so the marker it kept read as a marker it wrote.
    """
    body = HEAD + "\n## Поправка 2026-11-10: списки порядка\n\nтекст поправки\n"
    renamed = body.replace(
        "## Поправка 2026-11-10: списки порядка", "## Поправка 2026-11-10: что в ней осталось",
    )

    assert placement_of_new_correction(body, renamed, indexed_through=WINDOW) is None


def test_a_rewritten_line_that_gains_a_correction_is_still_reported() -> None:
    """Control: a replaced line is charged for what it ADDS — the silence above is not a blanket
    exemption for rewrites."""
    body = HEAD + "\n## Notes\n\ntext\n"
    rewritten = body.replace("## Notes", "## Correction: the notes above were wrong")

    placement = placement_of_new_correction(body, rewritten, indexed_through=WINDOW)

    assert placement is not None
    assert placement.markers == ("correction",)


def test_a_rewritten_block_that_adds_a_second_correction_is_reported_at_the_new_one() -> None:
    """The count is what is compared, not the word: one «Поправка» before, two after."""
    body = HEAD + "\n## Поправка A\n\nтекст\n"
    more = body.replace("## Поправка A\n", "## Поправка A (уточнено)\n## Поправка B\n")

    placement = placement_of_new_correction(body, more, indexed_through=WINDOW)

    assert placement is not None
    assert placement.at == more.index("Поправка B")
    assert placement.markers == ("поправка",)


def test_the_same_word_standing_elsewhere_does_not_excuse_a_new_correction() -> None:
    """What a rewritten line is compared with is the line it REPLACED, not the whole old body:
    an older «## Correction» further up says nothing about the one this edit appends."""
    body = HEAD + "\n## Correction\n\nThe first figure was wrong.\n\n" + "more text\n" * 5
    more = body + "\n## Correction\n\nThe second figure was wrong too.\n"

    placement = placement_of_new_correction(body, more, indexed_through=WINDOW)

    assert placement is not None
    assert placement.at == more.rindex("Correction")
