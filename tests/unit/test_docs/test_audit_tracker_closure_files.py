"""A closure names the files it touched, and every name must be one git can find.

The closure format used to ask for the commit that did the work
(`YYYY-MM-DD + commit <short-sha|none> + note`). Every line ever written under it
said `none`, and AF-52 asked whether to start filling the field or drop it. Both
answers were wrong, because the field could not be filled by the hand that wrote
it:

  * the agent that closes an item is forbidden to commit — the queue command says
    so five lines below the line that asks for the sha — so at the moment the line
    is written the commit does not exist for anyone;
  * the work precedes its commit by days, and commits here close whole tiers: one
    of them closed forty-two items at once. Across the repository's history
    exactly ONE commit message names an item;
  * so the field could take at most two distinct values across the tracker, where
    the date already standing beside it takes seven.

What the field wanted — get from a closed line to the work — is reachable, just
not through a sha. Measured over 31 commits: the date alone leaves several
candidates, the files alone leave the file's whole history (dozens of commits,
and growing), and the two TOGETHER resolve to exactly one commit in half the
cases and never to more than three. The date was already in the format. The files
are the half the writer actually knows at the moment of writing.

So the field is now `files`. A sha fails loudly — it resolves or it does not. A
path fails silently: `git log` answers for a wrong one too, the commits look
plausible, and nothing says they are somebody else's.

**This is a typo gate. It catches a path git never knew, and nothing else.** Read
a green run as "no closure names a file that never existed" — never as "the
closures name the right files". It cannot catch:

  * a path that is real but not the one the work touched (`knowledge.py` where
    the edit was to `knowledge_tool.py` — both exist, both resolve, and the
    derivation lands on the wrong commits);
  * `none` written where files were in fact touched;
  * one path named where four were touched;
  * a path that was right when the closure was written and has since been renamed
    or deleted. History keeps it valid forever, so this gate cannot tell "true
    when written" from "true now" — the same blindness the tracker itself has,
    and the reason the document's rule is to date what went stale rather than
    silently keep it.

None of those are reachable from the finished document, because every one of them
is a true-looking sentence about work the document did not witness. They are
reachable only where the work happens, by DERIVING the list from what the session
actually edited rather than asking the writer to recall it — which is this
project's standing rule that correctness must not rest on a hand-maintained
registry. This file is the spelling check that sits under that, and it is not a
substitute for it. Read a green run here as "no closure names a file that never
existed", never as "the closures name the right files".

`none` stays a legal value and stops being an empty one. On the old field it meant
"the writer could not know"; here it means "this closure touched nothing", which
is a fact worth reading — it separates an item closed by work from an item that
was already true when the audit asked for it, and those two have been
indistinguishable in this tracker before.

Lines written under the retired field are left as they stand. Their shas were
never knowable and cannot be recovered now, so rewriting them would invent
history; they are simply not this gate's business.


## What this file holds now (2026-11-17)

The tracker FILES this module used to read — the audit, the code-review tracker, the agentmemory tracker — moved
into the knowledge base one after another, and the last of them took the file-reading checks with it. They live in
`tests/integration/test_audit_tracker_closure_files.py`, `test_code_review_tracker_closure_files.py` and
`test_agentmemory_tracker_closure_files.py`, which read the stand and import the parsers below. What stays here is
the parsers (`_named_paths`, `_retired_closures`, `_closed_items`, `_marker_line`, `_closure_id`), the frozen list of
closures that carried no files when the gate was written, and the tests that pin the parsers on synthetic closures.
"""

from __future__ import annotations

import pathlib
import re
import subprocess

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

#: `2026-08-24 + files a/b.py, c/d.md + what was done`. The spec runs to the next ` +`
#: or to the end of the line, so a closure that ends after the field parses too. Anchored on the
#: date and the field ALONE, like `_NEW_FIELD`: whatever sits before the date — `: `, an em dash —
#: is punctuation its author chose. Demanding the colon kept every closure of
#: `progress-code-review.md` out of the path check (see
#: `test_a_closure_is_read_whatever_separates_its_date_from_its_title`).
_CLOSURE = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2})\s*\+\s*files\s+(?P<spec>.+?)(?:\s+\+|\s*$)",
    re.MULTILINE,
)

#: The two values that are not paths, and they mean opposite things. `none` is a FACT — this
#: closure touched nothing, which is what separates an item closed by work from one that was
#: already true when the audit asked for it. `unrecorded` is an ABSENCE — the line predates the
#: field. Writing `none` for the second would assert that no work happened.
_NOT_A_PATH = frozenset({"none", "unrecorded"})

#: Paths are separated by commas, and backticks are how the document writes code spans.
_SEPARATORS = re.compile(r"[,\s]+")
_DECORATION = "`*"


def _looks_like_a_path(token: str) -> bool:
    """A separator, and nothing else required. Deliberately loose, and the looseness is the point.

    This decides where the field ENDS, not whether what is in it is real. Anything carrying a `/`
    was MEANT as a path, so it must reach the check — `srvices/foo.py` (a typo) and `docs/runbooks`
    (a directory) both belong there, and both fail it. Demanding an extension here looked stricter
    and was the opposite: it made a named directory end the field instead, so the check never saw
    it and the mutation that had caught it went green.

    A word from the session note carries no separator and ends the field, which is all this needs
    to do.
    """
    return "/" in token


def _named_paths(text: str) -> list[tuple[str, int]]:
    """Every path named by a closure, with the 1-based line that names it.

    The field has no closing delimiter of its own: it runs to the next ` + ` or to the end of the
    line. Where an author wrote no trailing ` + ` the spec therefore swallowed the whole session
    note, and every word in it arrived here as a "path" — measured on two nested sub-items, which
    reported `Я`, `записал` and `план` as files. So the run stops at the first token that carries
    neither a separator nor an extension: the field ends where prose begins, and the document does
    not have to be punctuated a particular way for the parser to find it.
    """
    named: list[tuple[str, int]] = []
    for match in _CLOSURE.finditer(text):
        line = text.count("\n", 0, match.start()) + 1
        spec = match.group("spec").strip()
        for raw in _SEPARATORS.split(spec):
            candidate = raw.strip(_DECORATION).strip().rstrip(".,;:")
            if not candidate:
                continue
            if candidate.lower() in _NOT_A_PATH:
                break
            if not _looks_like_a_path(candidate):
                break
            named.append((candidate, line))
    return named


def _paths_git_has_ever_known() -> set[str]:
    """Every path in any commit, so a file the work DELETED still counts as real.

    Asking the filesystem alone would turn a truthful closure red the moment its work
    removed a file, and asking git alone would reject a file created in the session that
    is writing the line — the common case, since the queue command forbids committing.
    Neither source is enough by itself, so this gate accepts a path either of them knows.
    """
    known: set[str] = set()
    for argv in (
        ["git", "-C", str(REPO_ROOT), "ls-files", "-z"],
        ["git", "-C", str(REPO_ROOT), "log", "--all", "--pretty=format:", "--name-only", "-z"],
    ):
        try:
            out = subprocess.run(  # noqa: S603
                argv, capture_output=True, text=True, check=True, timeout=120
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return set()
        known.update(name for name in out.split("\0") if name)
    return known


#: Below this the walk found almost nothing, which means the format was abandoned or the parser
#: drifted — not that the closures are clean. A gate whose population can silently fall to zero
#: reports the same green either way, and this one already did: on its first run exactly ONE
#: closure carried the field and it passed over a single path.
_MIN_POPULATION = 20


def _is_a_real_file_now(candidate: str, ignored: set[pathlib.Path]) -> bool:
    """On disk, an actual file, and something the project counts as its own.

    `exists()` alone says yes to a DIRECTORY (`docs`, `infrastructure`) and to anything sitting
    in the tree that git is told to ignore — a virtualenv, a build artifact, a dump. Neither is
    a file the work touched, and both would sail through as a named path.
    """
    resolved = REPO_ROOT / candidate
    return resolved.is_file() and resolved not in ignored


def _ignored_paths() -> set[pathlib.Path]:
    try:
        out = subprocess.run(  # noqa: S603
            ["git", "-C", str(REPO_ROOT), "ls-files",  # noqa: S607
             "--others", "--ignored", "--exclude-standard", "-z"],
            capture_output=True, text=True, check=True, timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {REPO_ROOT / name for name in out.split("\0") if name}


def _retired_closures(text: str) -> list[int]:
    """The 1-based lines of closures still written with the retired `commit` field.

    Anchoring on the DATE is what separates a closure from the prose that must go on naming the
    old field to explain its retirement — the struck-through finding, the item that asked for it,
    the note dating its count. Those carry no date before the word, so they are not closures and
    this never touches them. What precedes the date is not part of the anchor: `_OLD_FIELD` reads
    a closure after `: ` and after an em dash alike, which a colon-anchored twin of it did not.
    """
    return [text.count("\n", 0, match.start()) + 1 for match in _OLD_FIELD.finditer(text)]


def test_a_closure_is_read_whatever_separates_its_date_from_its_title() -> None:
    """The path gate reads a closure by its date and its field, never by the punctuation before them.

    `_CLOSURE` used to demand `: ` before the date. The two trackers it was pointed at write exactly
    that, so it read every closure there — and read nothing in `progress-code-review.md`, which
    separates the title with an em dash: 1 113 named paths, six of them unknown to git, none ever
    checked (measured 2026-09-29). The discovery walk had been cured of the same spelling a month
    earlier (`_OLD_FIELD`, `_NEW_FIELD`); the parser that judges the paths had not.
    """
    for separator in (":", " —", " –", ""):
        document = f"- [x] **A-1** closed{separator} 2026-09-01 + files a/b.py, c/d.md + what was done\n"
        assert [path for path, _ in _named_paths(document)] == ["a/b.py", "c/d.md"], (
            f"a closure whose date follows {separator!r} was not read, so its paths go unchecked"
        )

    # The control. A format DECLARATION shows the field with example paths beside a placeholder
    # rather than a date, and must stay unread: a parser loosened past the date would start
    # judging the examples as files the work touched.
    declaration = "- `[x]` — completed (`YYYY-MM-DD + files services/x/y.py, docs/z.md` + заметка)\n"
    assert _named_paths(declaration) == [], "a declaration's example paths were read as a closure"


def test_a_retired_closure_is_found_whatever_separates_its_date() -> None:
    """The same spelling, on the check for the retired field — and the prose that must stay legal."""
    document = (
        "- [x] **A-1** closed: 2026-08-20 + commit none + note\n"
        "- [x] **A-2** closed — 2026-08-21 + commit none + note\n"
        "The retired `commit` field is named here only to explain why it was retired.\n"
        "- `[x]` — completed (`YYYY-MM-DD + commit <short-sha|none>` + note)\n"
    )

    assert _retired_closures(document) == [1, 2], (
        "a closure on the retired field was missed, or prose explaining the retirement was taken "
        "for one"
    )




#: Trackers are DISCOVERED BY CONTENT, not by name. A hand-kept list of "documents that use this
#: format" is the registry this repository keeps learning not to keep. Matching the FILENAME is the
#: same mistake one step quieter: the first version of this walk globbed `*progress*.md` and lost
#: three documents, one of them the audit tracker itself — a document is a tracker because it holds
#: closures, not because somebody named it one.

#: Below this the discovery is broken, not the documents clean. Measured 2026-08-24: seven tracker
#: documents carry closures, so a walk finding one or two has stopped seeing the tree.
_MIN_TRACKERS = 5

#: Anchored on the DATE and the field, with NOTHING required between them. The first version
#: demanded a colon there and lost the two largest trackers, which separate the two with an em
#: dash — 359 closures invisible to a walk that reported itself complete. What separates a date
#: from a field is punctuation an author chose; requiring one spelling of it makes the gate an
#: opinion about formatting rather than a reader of closures.
_OLD_FIELD = re.compile(r"\d{4}-\d{2}-\d{2}\s*\+\s*commit\b", re.MULTILINE)
_NEW_FIELD = re.compile(r"\d{4}-\d{2}-\d{2}\s*\+\s*files\b", re.MULTILINE)

#: The SECOND, independent derivation of "this document holds closures" — no dates, no separators,
#: only the field name beside a ticked box. It exists to be compared against the first: a count
#: floor distinguishes "nothing" from "something" and cannot distinguish "all of them" from "five
#: sevenths", which is exactly the state the floor sat green through.
#:
#: **It answers "does this document hold a closure at all", NEVER "how many".** The box and the
#: field must land on ONE line here, and a closure whose text wraps puts them on two — measured on
#: the audit tracker, 133 closures against 108 seen, so a fifth of them are invisible to it. That
#: is harmless for discovery (one unwrapped closure is enough to find a document, and every tracker
#: has many) and would be a silent 19 % undercount the moment anyone reuses this as a counter.
_ANY_FIELD = re.compile(r"\[[xX]\][^\n]*\+\s*(?:commit|files)\b")




#: A closure is an ITEM, not a line. Both sides of the coverage ratio count these, because a line
#: is the wrong unit: an item's field routinely sits on a continuation line, and a numerator that
#: reads the whole item against a denominator that reads only the marker line produced 154/151 —
#: a share of 101 %.
_ITEM_START = re.compile(r"^(?:\s*[-*+]|\s*\d+\.)\s\[(?P<box>[ xX~])\]", re.MULTILINE)

#: The denominator's whole vocabulary, and deliberately not a word of the numerator's. `_NEW_FIELD`,
#: `_OLD_FIELD` and `_ANY_FIELD` all look for `commit` or `files`, so a closure written in neither
#: form is invisible to ALL of them: two derivations sharing a blind spot report the same number and
#: prove nothing. A date knows nothing about either field, which is what makes the ratio mean
#: something rather than restate itself.
_A_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

#: Lines that END an item's body. Without them an item runs to the next marker, which for the last
#: item of a section means running through the heading below it and into the next section's prose —
#: and any date or field word found there is credited to this item.
#:
#: Measured 2026-08-25 across the seven trackers: **81 bodies of 835 do reach past a heading, and
#: not one of them changes a verdict.** The totals move — several sessions write these documents
#: at once, and the same walk read 179 items and then 180 within the hour. The load-bearing half
#: is the second number, and zero is not a quantity that drifts with the corpus.
#:
#: Every tracker happens to put its date and field on the
#: marker line or directly beneath it. The bound is here anyway, because without it the gate is
#: correct by a formatting habit it neither requires nor checks, and the first closure written below
#: a heading would be scored from the section that follows it. The corpus cannot exercise that, so
#: `test_an_item_body_stops_at_the_next_section` supplies the input that can.
_BODY_END = re.compile(r"^(?:#{1,6}\s|---\s*$|===\s*$)")

#: A fence line, tracked so `_BODY_END` cannot fire inside a code block. Shell comments open with
#: `#` in column 0 and these trackers quote shell constantly; a bound blind to fences would cut a
#: body at the first commented command and lose whatever the closure said after the block. Measured
#: the same day: 17 ticked bodies carry a fence — 22 fenced blocks between them, and the two
#: numbers are the same corpus counted by body and by block, which is worth writing down
#: because a peer re-measuring this arrived at 22 and spent a round refuting four hypotheses
#: about the data before the difference turned out to be the unit. All 22 are indented, so
#: zero boundary-looking lines sit inside one today — the same standing as the bound, and proved the same way, by
#: construction in `test_a_boundary_inside_a_code_fence_does_not_end_the_body`.
_FENCE = re.compile(r"^\s*(?:```|~~~)")


def _closed_items(text: str) -> list[str]:
    """Every ticked item as ONE string: its marker line, up to the next marker OR the next section.

    Two bounds, and the second exists because the first has no upper limit of its own: the last
    ticked item before a heading would otherwise absorb everything down to the following marker,
    which may be a whole section away or the end of the file.
    """
    starts = [(mark.start(), mark.group("box")) for mark in _ITEM_START.finditer(text)]
    bodies: list[str] = []
    for index, (pos, box) in enumerate(starts):
        if box.strip().lower() != "x":
            continue
        end = starts[index + 1][0] if index + 1 < len(starts) else len(text)
        lines = text[pos:end].split("\n")
        inside_fence = False
        stop = len(lines)
        for number, line in enumerate(lines):
            if _FENCE.match(line):
                inside_fence = not inside_fence
            elif number and not inside_fence and _BODY_END.match(line):
                stop = number
                break
        bodies.append("\n".join(lines[:stop]))
    return bodies


#: The share of a tracker's dated closures the field walk must actually read. Measured 2026-08-25,
#: by the item walk below: 79 % on the weakest tracker, 96 % on the strongest, 91 % overall.
#:
#: The figures said 79 / 98 / 93 until a peer re-ran them. Those came from the line-based formula
#: this block replaced — the one that produced 101 % — and they sat directly above the threshold,
#: where a reader takes them for a reading of the code they are standing in. A number kept from a
#: retired mechanism is worse than no number: it looks like evidence and answers about nothing.
#:
#: A document that drops below the floor is using a closure convention the walk cannot see, and the
#: right response is to notice it — not to average it away against six documents that are fine.
#:
#: **What 91 % is a share OF, because the denominator is not what it looks like.** The share inside
#: a document is now measured without the field words. The choice of DOCUMENTS is not: a file joins
#: the population by containing `commit` or `files`, so the figure means "91 % of the closures in
#: documents that use the field", never "91 % of the project's closures".
#:
#: Measured the same day: two more files under docs/ carry 187 dated closures between them and are
#: outside this population entirely (`dev-assist-roadmap.md`, `…-verification.md`, 0 and 1 field
#: words). Excluding them looks right — they are roadmap checklists whose evidence sits in prose,
#: a different genre rather than a tracker written wrongly — but that is a judgement about them,
#: and this walk cannot make it. It can only fail to see them.
#:
#: So the free half is coverage within a tracker; the shared vocabulary survives one level up, in
#: deciding what counts as one. Anyone quoting the percentage owes that sentence with it.
_MIN_COVERAGE_PERCENT = 75


def test_an_item_body_stops_at_the_next_section() -> None:
    """The bound on an item's body, on the only input that can show it working.

    The seven trackers cannot: 81 of their 835 ticked bodies do run past a heading and every one
    of them still scores the same, because each tracker writes its date and field on the marker
    line. So the corpus proves the bound harmless and proves nothing about the bound. This is the
    document it was written for — a closure carrying no evidence at all, followed by a section
    whose prose carries both a date and a field word.

    Unbounded, that item reads as closed with files named. It would be counted in the numerator,
    the tracker's coverage would rise, and the line a person actually has to fix would be the
    line reported as fine.
    """
    document = (
        "- [x] **A-1** closed, and the line says nothing about how\n"
        "\n"
        "## Совсем другой раздел\n"
        "\n"
        "Работа закрыта 2026-08-25 + files docs/graph-schema.md\n"
    )

    bodies = _closed_items(document)

    assert len(bodies) == 1, "one ticked item in the document"
    assert not _A_DATE.search(bodies[0]), (
        "the item swallowed the section below it and was credited with a date it does not carry, "
        "which puts an evidence-free closure into the DENOMINATOR of the coverage ratio"
    )
    assert not _NEW_FIELD.search(bodies[0]), (
        "the item swallowed a field word from somebody else's prose, which puts an evidence-free "
        "closure into the NUMERATOR — the gate then reports coverage it did not observe"
    )


def test_a_boundary_inside_a_code_fence_does_not_end_the_body() -> None:
    """The opposite input, and the reason the bound tracks fences instead of matching lines.

    A bound that fires on any `#` or `---` in column 0 is not a stricter version of the same
    check — it truncates real closures, and the damage is quieter than a wrong verdict. The item
    below carries its date and its field AFTER a quoted shell block. Cut at the `#`, the body is
    the marker line alone: no date, so the item leaves the DENOMINATOR entirely. The tracker's
    coverage does not fall — its population shrinks, silently, and a share measured over the
    closures that happened to avoid code blocks reads exactly like a share measured over all of
    them.

    Seventeen ticked bodies quote shell today and every one indents the fence, so no tracker can
    raise this. Which is the reason it is constructed here rather than trusted to stay true — the
    same standing the bound itself has, and the same standing this test would want stated if the
    trackers ever start un-indenting their blocks.
    """
    document = (
        "- [x] **A-1** closed, with the evidence written under the recipe\n"
        "\n"
        "```bash\n"
        "# rebuild before measuring\n"
        "---\n"
        "```\n"
        "\n"
        "      2026-08-25 + files docs/graph-schema.md\n"
        "\n"
        "## Следующий раздел\n"
    )

    bodies = _closed_items(document)

    assert len(bodies) == 1
    assert _A_DATE.search(bodies[0]), (
        "a `#` comment inside a fenced block ended the body, so a dated closure lost its date and "
        "dropped out of the population — coverage then reports a share of the closures it can "
        "still see, which is not the quantity anyone reads it as"
    )
    assert _NEW_FIELD.search(bodies[0]), "the field written below the block must survive the bound"
    assert "Следующий раздел" not in bodies[0], (
        "tracking fences must not cost the bound itself — the heading after the block still ends "
        "the body"
    )


# ---------------------------------------------------------------------------
# A closure written from now on names its files. The debt that predates this
# gate is frozen by name, so the rule can be enforced without deciding WHEN a
# closure was written — which is the question AF-341 could not answer.
# ---------------------------------------------------------------------------

#: The identifier a closure opens with, bolded or bare. Three schemes are live in these
#: documents — `**AF-123**`, `**N1**`, and an unbolded `AM-1.6.c` — and a pattern fitting only
#: the first would silently drop the other two INTO the exempt set, which is the direction that
#: costs: an id the extractor cannot read is an id the gate cannot demand a field from.
#:
#: **A third document has no identifiers at all, and widening this pattern cannot give it any.**
#: `progress-code-review.md` titles its items in prose, so 236 of its 245 closures open with a
#: word rather than a tag. Measured 2026-09-09 against a `\w`-based widening that admits a
#: leading digit: 218 more markers become "readable", 21 stay blank anyway, and the ids it
#: produces are `Стоимость`, `Названные`, `2026-08-31` — with **31 duplicates**, which is what
#: makes it the wrong fix rather than a loose one. An exemption list keyed on a first word would
#: exempt every closure sharing it. So the pattern stays narrow, that document is held by the
#: field alone (all 245 carry `+ files`), and the assertion below says which of the two things
#: is actually actionable.
_MARKER_ID = re.compile(
    r"^\s*[-*+]\s\[[xX]\]\s+\*{0,2}([A-Za-z][A-Za-z0-9]*(?:[-.][A-Za-z0-9]+)*)\*{0,2}"
)


def _marker_line(body: str) -> str:
    r"""The item's own line — the first NON-EMPTY one.

    Not `body.split("\n")[0]`: `\s*` in `_ITEM_START` matches a newline, so a match can begin on
    a blank line above the marker and 62 of this tracker's 260 bodies open with one. Reading the
    literal first line calls those closures field-less and overstates the debt by a third
    (109 against 77, measured 2026-08-27).
    """
    for line in body.split("\n"):
        if line.strip():
            return line
    return ""


def _closure_id(body: str) -> str:
    """The identifier this closure is known by, or `""` when the marker has none."""
    found = _MARKER_ID.match(_marker_line(body))
    return found.group(1) if found else ""


#: Closures that already lacked `+ files` when this gate was written (2026-08-27), by document.
#:
#: This is an EXEMPTION list, and the distinction from the registry this project forbids is the
#: direction it fails in: forgetting to extend it makes the gate STRICTER, never blinder, because
#: an id that is not here must carry the field. It may only shrink. An entry that stays after its
#: closure gains a field is stale and harmless — deliberately not asserted, so that filling a
#: legacy line never forces a second edit here.
#:
#: The files of these 82 cannot be recovered by any tool: `git log` resolves 5 timestamps for 256
#: closures and its earliest is LATER than the earliest closure, and deriving paths from the item
#: body names the artefact in 3 cases of 7. Only the author of each line knows them.
_CLOSURES_WITHOUT_FILES: dict[str, frozenset[str]] = {
    "audit-agentmemory-adoption.md": frozenset({
        "AF-110", "AF-113", "AF-120", "AF-133", "AF-138", "AF-139",
        "AF-142", "AF-149", "AF-155", "AF-16", "AF-173", "AF-18", "AF-191", "AF-198",
        "AF-20", "AF-21", "AF-211", "AF-212", "AF-213", "AF-214", "AF-258", "AF-26",
        "AF-272", "AF-274", "AF-28", "AF-29", "AF-290", "AF-291", "AF-292", "AF-293",
        "AF-300", "AF-301", "AF-303", "AF-310", "AF-311", "AF-320", "AF-321", "AF-322",
        "AF-323", "AF-324", "AF-325", "AF-326", "AF-327", "AF-342", "AF-343", "AF-351",
        "AF-360", "AF-361", "AF-362", "AF-363", "AF-371", "AF-42", "AF-43", "AF-45",
        "AF-46", "AF-47", "AF-48", "AF-49", "AF-51", "AF-52", "AF-53", "AF-54", "AF-55",
        "AF-57", "AF-58", "AF-59", "AF-60", "AF-69", "AF-73", "AF-80", "AF-88", "AF-92",
        "AF-96", "AF-98", "N1", "N2", "N3",
    }),
    "progress-agentmemory-adoption.md": frozenset({"AM-1.5", "AM-1.6.c", "AM-10.2"}),
}


def test_an_unlisted_closure_without_files_is_refused() -> None:
    """The predicate has teeth, on input the live corpus cannot supply.

    The corpus is green by construction the moment the list above is generated from it, so a
    green run there proves nothing about the check. These three cases do: an unlisted closure
    with no field must be caught, the same closure WITH the field must pass, and a listed one
    must stay exempt. Without the middle case the check would be indistinguishable from one that
    rejects every closure it does not recognise.
    """
    frozen = frozenset({"AF-1"})

    def unlisted_ids(text: str) -> list[str]:
        return [
            _closure_id(body)
            for body in _closed_items(text)
            if "+ files" not in _marker_line(body) and _closure_id(body) not in frozen
        ]

    assert unlisted_ids("- [x] **AF-2** something: 2026-08-27 + note\n") == ["AF-2"]
    assert unlisted_ids("- [x] **AF-2** something: 2026-08-27 + files a/b.py + note\n") == []
    assert unlisted_ids("- [x] **AF-1** something: 2026-08-27 + note\n") == []
