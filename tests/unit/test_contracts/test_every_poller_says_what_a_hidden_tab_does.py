"""Every `refetchInterval` site declares what a hidden tab does to it.

**What this does NOT check.** It reads TEXT, so it cannot say whether a decision
is CORRECT — only that one was made. A site that sets the flag where a pause
would have been right passes here, and so does a wrong reason written in the
comment. Correctness per site is a judgement, recorded in the review tracker in the
knowledge base (index `knowledge/note/087fdfbe49804b07ac45a2a1721c2350`); this gate
only stops the twenty-third site from arriving with no judgement at all.

## Why the property is "flag or a written decision", not "flag"

`refetchIntervalInBackground` defaults to FALSE, so a hidden tab pauses the poll
while any local elapsed clock keeps ticking. Measured 2026-09-09 on the review
button: one read, then 86.6 s of silence under a clock that reached 1:25.

For a panel nobody is waiting on, that pause is CORRECT — the flag would be
wrong there. So the property cannot be "every site sets the flag". It is that
every site has ANSWERED the question, because the library default and an
unconsidered omission are the same bytes.

## Why a gate rather than the classification alone

The classification (25 files read, 17 unread sites judged one by one) is a list,
and a list somebody must remember to extend is what
`correctness-must-not-depend-on-a-hand-maintained-registry` calls a trap. The
population here is derivable — it is "files under ui/src that poll" — so this
gate derives it and the list stops being remembered.
"""
from __future__ import annotations

import re
from pathlib import Path

UI_SRC = Path(__file__).resolve().parents[3] / "ui" / "src"

#: A real poll site: the option, with its colon, not inside a `//` comment. A
#: comment mentioning the name is not a site — three files do exactly that, and
#: counting them would demand a decision from code that makes none.
_SITE = re.compile(r"^(?!\s*(?://|\*))\s*refetchInterval\s*:", re.MULTILINE)

#: Either half of an answer: the option set, or a sentence naming it as
#: deliberately absent. Both mention the option by name, which is what makes the
#: decision greppable from the site rather than from a report.
_ANSWERED = re.compile(r"refetchIntervalInBackground")


def _polling_files() -> list[Path]:
    return sorted(
        p
        for p in UI_SRC.rglob("*.ts*")
        if ".test." not in p.name and _SITE.search(p.read_text(encoding="utf-8"))
    )


def test_the_sweep_finds_the_polling_files_at_all() -> None:
    """The floor. A sweep that finds nothing is green for the same reason a
    clean tree is, and this one walks a directory it does not own — a rename of
    `ui/src` would silently empty it."""
    found = _polling_files()

    assert len(found) >= 15, (
        f"only {len(found)} polling files found under {UI_SRC} — the sweep is "
        "reading the wrong tree, not the tree reading clean"
    )


def test_every_polling_file_answers_what_a_hidden_tab_does() -> None:
    silent = [
        p.relative_to(UI_SRC).as_posix()
        for p in _polling_files()
        if not _ANSWERED.search(p.read_text(encoding="utf-8"))
    ]

    assert not silent, (
        "these poll on a timer and never say what a hidden tab does to them — "
        "set `refetchIntervalInBackground` where a person is waiting on the "
        f"outcome, or write why the pause is right: {silent}"
    )


def test_a_site_that_only_mentions_the_option_in_prose_is_not_counted() -> None:
    """The instrument's own control, and it is not decoration: three files carry
    `refetchInterval` only inside a comment, and an instrument that demanded a
    decision from them would be satisfied by prose anywhere in the repository."""
    prose_only = [
        p
        for p in UI_SRC.rglob("*.ts*")
        if ".test." not in p.name
        and "refetchInterval" in p.read_text(encoding="utf-8")
        and not _SITE.search(p.read_text(encoding="utf-8"))
    ]

    assert prose_only, (
        "no prose-only mention found — either they were removed (then this "
        "control has lost its subject) or the site pattern now matches comments"
    )
