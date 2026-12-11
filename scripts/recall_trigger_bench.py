#!/usr/bin/env python3
"""Score candidate recall triggers against a session where the right answer was missed.

Built after 2026-08-23, when three sessions spent twelve hours measuring
``affected_patterns = '[]'`` as breakage. It is the draft layer working as designed
(AM-6/AM-11), and the material saying so was delivered into every session's context —
as a tag in a list, as a correct statement about something else, and finally inside a
measurement that concluded the concept was irrelevant.

That makes the night a **labelled failure**: a transcript, a concept that was touched
hundreds of times, a source that was delivered and not recognised, and a known line where
the answer finally arrived. So a trigger does not have to be argued about. It can be run.

Usage
-----
    uv run --no-sync python scripts/recall_trigger_bench.py \
        --transcript ~/.claude/projects/<proj>/<session>.jsonl \
        --case drafts

Each trigger returns the first event index at which it would have fired. The score that
matters is how much of the session was still ahead at that point: a cue that arrives at
6 % saves what a cue at 99 % does not.

WHY THIS FILE IS FULL OF GUARDS
-------------------------------
Every check here was added after a measurement it would have caught. They all answer one
question in different places: **what makes a NEGATIVE result trustworthy?**

* power — could the test have seen a signal that was there? (a null from a blind instrument)
* recognition — did the matcher read the corpus at all? (11 %, 2 % and 21 % from one matcher)
* inability — is a whole group's label a zero it could never have been anything but?
* covariate — is the signal really this other property travelling with it?
* unit — is spread across entries only spread across the sessions they landed in?
* liveness — was the thing that answered "nothing" actually alive and looking?

Positive claims were argued for all day and negatives were taken on sight; four of the day's
negatives were wrong, and each was wrong in one of these ways.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from random import Random
from statistics import mean, pstdev


@dataclass(frozen=True)
class Case:
    """A labelled miss: what was being investigated, and what would have explained it."""

    name: str
    #: Terms whose repeated use marks the investigation being stuck on this subject.
    concepts: tuple[str, ...]
    #: Strings whose presence in context means the explaining source was DELIVERED.
    #: Delivery is not the same as recognition — that gap is the whole point.
    source_markers: tuple[str, ...]
    #: What a fired cue should have said. Kept here so the bench reports a payload, not
    #: only a line number: a trigger that fires at the right moment with an unusable
    #: sentence is not a solution, and the night produced three of those.
    payload: str
    #: Text that only appears once the truth is KNOWN. Detected per transcript rather than
    #: hand-numbered, because two sessions run this bench on two different recordings and a
    #: line number from one is meaningless in the other.
    #:
    #: Without it the bench scores FIRING, not USEFULNESS — and a trigger that fires at 78 %
    #: when the answer arrived at 79 % is formally working and worth nothing.
    resolution_markers: tuple[str, ...] = ()


CASES: dict[str, Case] = {
    "drafts": Case(
        name="drafts",
        concepts=("affected_patterns", "немых", "немая", "mute"),
        source_markers=(
            "progress-agentmemory-adoption",
            "provisional_until",
            "provisional layer",
            "AM-11.3",
            "AM-6",
        ),
        payload=(
            "Записи с пустым affected_patterns и provenance_source='seed' — это "
            "черновики провизорного слоя (AM-6/AM-11). Они не доставляются по замыслу, "
            "а ждут ревью. Проверь provisional_until перед тем, как считать это дефектом."
        ),
        resolution_markers=("это какие-то заметки или черновики", "черновики по замыслу",
                            "провизорных, 389"),
    ),
    # Three hours spent on why 1 585 pairs passed the subject gate. The answer stood in the SAME
    # file, 116 lines below: `_TITLE_WORD_RE` handles Cyrillic, `_WORD_RE` does not.
    # The source was not "somewhere in the docs" but under the cursor.
    "cyrillic-gate": Case(
        name="cyrillic-gate",
        concepts=("shares_subject", "_MIN_SHARED_TERMS", "предметный гейт", "subject gate"),
        source_markers=("_TITLE_WORD_RE", "А-Яа-я", "_WORD_RE"),
        payload=(
            "Термины гейта извлекаются регекспом, требующим ЛАТИНСКОЙ первой буквы "
            "(`_WORD_RE`). На кириллическом корпусе у записи остаётся один латинский "
            "термин — служебный, из шаблона, — а порог равен единице, поэтому гейт "
            "пропускает всё. В том же файле `_TITLE_WORD_RE` кириллицу учитывает."
        ),
        resolution_markers=("кириллица УЧТЕНА", "кириллица НЕ учтена",
                            "русский заголовок даёт"),
    ),
    # The worst mode found: a measurement that answered zero to the wrong question and so
    # CLOSED the topic. The source is the predicate itself; the docstring beside it describes
    # the intent correctly, and the behaviour is in the line below.
    "presence-vs-expiry": Case(
        name="presence-vs-expiry",
        concepts=("provisional_until", "_DELIVERY_FILTER", "delivery_visibility_filter"),
        source_markers=("provisional_until IS NULL", "drafts.py", "delivery_visibility_filter"),
        payload=(
            "Фильтр доставки проверяет НАЛИЧИЕ `provisional_until`, а не истечение "
            "срока. Мерить надо `IS NOT NULL` (390 записей), а не `<= now()` (0). "
            "Ноль по истечению верен и отвечает не на тот вопрос."
        ),
        resolution_markers=("НАЛИЧИЕ, не истечение", "provisional_until IS NULL      ← НАЛИЧИЕ"),
    ),
    # Calling the domain without `provisional=True` silently creates duplicates instead of a
    # repair: the occupied-slot branch sits under that flag. Found by calling it wrong.
    "slot-needs-provisional": Case(
        name="slot-needs-provisional",
        concepts=("already_captured", "work_ref", "_anchor_an_orphaned_draft"),
        source_markers=("if provisional and work_ref", "_find_provisional_by_work_ref"),
        payload=(
            "Поиск занятого слота включён только при `provisional=True` "
            "(`if provisional and work_ref`). Вызов без флага не находит слот и "
            "создаёт ДУБЛИКАТ вместо починки — молча, без разницы в ответе."
        ),
        resolution_markers=("if provisional and work_ref",),
    ),
    # The only case NOT from transcript 0d — sent by session 6b. So it is the first one that
    # shows whether this is a property of the trigger or of one session's handwriting.
    #
    # Same shape of failure, different content: in 0d the answer came as one item in a list
    # of seven, in 6b as a parenthetical remark in a list of twelve properties, inside the
    # docstring it was editing at the time. The text is correct both times.
    #
    # The case's value is in the labelling: the answer arrived at 57 % of the way, the wrong
    # belief formed at 79 %. Twenty-two points of runway — so a targeted hint HAD somewhere
    # to fire, and "it would have fired" stops being an argument.
    #
    # RUN ONLY AGAINST TRANSCRIPT 6b. Against another one it gives a false zero: the markers
    # are taken from its context, not from a shared one.
    "drafts-6b": Case(
        name="drafts-6b",
        concepts=("affected_patterns", "немы", "немых", "mute"),
        source_markers=(
            "provisional_until",
            "filtered by every delivery query",
            "machine drafts",
        ),
        payload=(
            "`provisional_until` отсеивается каждым запросом доставки — 389 машинных "
            "черновиков не доставляются по замыслу. Пустой affected_patterns у них "
            "не дефект."
        ),
        resolution_markers=("черновики провизорного", "по замыслу", "machine drafts"),
    ),
}

#: A measurement that reports a zero is the third and worst delivery mode found: it does
#: not merely fail to attract attention, it CLOSES the question.
#:
#: PROXIMITY IS THE WHOLE RULE. The first version searched the record for a zero anywhere,
#: and fired at 1 % of the session — on a tag list, because some unrelated `0` sat further
#: along the same 40 KB line. The number looked like the best result on the bench and meant
#: nothing. A transcript record is not a sentence; a co-occurrence inside one proves no
#: relation whatever.
_ZERO_TOKEN = re.compile(r"(ноль|zero|отсеяно\s*0|→\s*0\b|:\s*0\b|\b0\s*(?:из|of)\b)", re.IGNORECASE)

#: Characters either side of the concept mention that count as "near". Roughly a line of a
#: measurement table — the form the killing zero actually took.
_PROXIMITY = 160


@dataclass
class Event:
    """One transcript record, flattened to the text a reader would have seen."""

    index: int
    role: str
    text: str


def read_events(path: Path) -> list[Event]:
    """Flatten a Claude Code transcript into ordered, searchable records."""
    events: list[Event] = []
    for i, line in enumerate(path.read_text(errors="replace").splitlines()):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            # A truncated tail is normal for a live session; keep what parsed.
            continue
        role = str(rec.get("type") or rec.get("role") or "?")
        events.append(Event(index=i, role=role, text=line))
    return events


def _hits(events: list[Event], needles: tuple[str, ...]) -> Iterator[tuple[int, Event]]:
    lowered = [n.lower() for n in needles]
    for pos, ev in enumerate(events):
        low = ev.text.lower()
        if any(n in low for n in lowered):
            yield pos, ev


@dataclass
class Firing:
    """Where a trigger fired, or why it never did."""

    trigger: str
    fired_at: int | None
    total: int
    note: str = ""
    #: Set when the trigger fired only after the answer was already known — it would have
    #: cost the reader nothing and saved them nothing.
    too_late: bool = False

    #: First and last use of the concept — the EPISODE the cue would have to land inside.
    episode: tuple[int, int] | None = None

    @property
    def share(self) -> float:
        if self.fired_at is None:
            return 1.0
        return self.fired_at / max(self.total, 1)

    @property
    def episode_share(self) -> float | None:
        """How much of the investigation was still ahead when the cue fired.

        The session is the wrong denominator, and using it produced exactly the error this
        repository catalogues elsewhere: correct value, wrong set. A counter cannot warn
        about a subject nobody has started thinking about, so measuring it against the whole
        session scores it on ground it never had. Against the EPISODE — first touch of the
        concept to last — the question becomes the one worth asking: of the work spent on
        this subject, how much was still to come when the cue arrived?
        """
        if self.fired_at is None or self.episode is None:
            return None
        start, end = self.episode
        span = end - start
        if span <= 0:
            return 0.0
        return max(0.0, (self.fired_at - start) / span)


def trig_touches(events: list[Event], case: Case, n: int) -> Firing:
    """N uses of the concept, regardless of anything else. The naive baseline."""
    seen = 0
    for pos, _ in _hits(events, case.concepts):
        seen += 1
        if seen >= n:
            return Firing(f"touches>={n}", pos, len(events))
    return Firing(f"touches>={n}", None, len(events), note=f"only {seen} touches")


def trig_touches_source_unseen(events: list[Event], case: Case, n: int) -> Firing:
    """N uses of the concept while its source has never appeared in context.

    The obvious rule, and on this case it diagnoses the wrong defect: the source HAD
    appeared. Kept because a bench that only holds winners cannot show why they won.
    """
    first_source = next((p for p, _ in _hits(events, case.source_markers)), None)
    for seen, (pos, _) in enumerate(_hits(events, case.concepts), start=1):
        if first_source is not None and pos > first_source:
            return Firing(
                f"touches>={n} & source unseen",
                None,
                len(events),
                note=f"source arrived at {first_source} before the {n}th touch",
            )
        if seen >= n:
            return Firing(f"touches>={n} & source unseen", pos, len(events))
    return Firing(f"touches>={n} & source unseen", None, len(events), note="never reached")


#: Identifiers: ``snake_case``, ``camelCase``, and phase/decision tags (``AM-11.3``, ``ADR-078``).
#:
#: THIS IS THE ONE CLASS OF TOKEN THAT SURVIVES THE LANGUAGE GAP. The knowledge base is written
#: in English and the sessions work in Russian, so comparing WORDS cannot separate a matching
#: entry from an unrelated one — measured on two independent transcripts of the same failure, it
#: gave noise (2 % against 1 %) in one and the WRONG SIGN (3 % against 10 %) in the other. Field
#: and phase names are the same in both languages by construction.
_IDENT = re.compile(
    r"\b([a-z][a-z0-9]*(?:_[a-z0-9]+)+|[a-z]+[A-Z][a-zA-Z0-9]+|(?:[Aa][Mm]|[Aa][Dd][Rr])-\d+(?:\.\d+)*)\b"
)
#: Phases and decisions cite each other at different depths — an entry says ``AM-6``, a retraction
#: says ``AM-6.1``, and exact equality pulls them apart. Truncating to the major number costs
#: nothing (no two programmes share one) and recovers a third of the overlap.
_TAG_DEPTH = re.compile(r"^((?:am|adr)-\d+)\.\d+.*$")


def identifiers(text: str) -> set[str]:
    """Code-shaped tokens, normalised so that ``AM-6.1`` and ``AM-6`` are the same anchor."""
    out: set[str] = set()
    for match in _IDENT.finditer(text):
        token = match.group(1).lower()
        out.add(_TAG_DEPTH.sub(r"\1", token))
    return out


def link_or_delivery(entry_text: str, retraction_text: str) -> tuple[float | None, str]:
    """Was the LINK wrong, or was the link right and the DELIVERY broken?

    A weight rule that cannot tell these apart would punish correct links for a channel that
    failed to show them — which is precisely what happened on 2026-08-22/23 and would be the
    system learning our own mistake.

    Returns the share of the retraction's identifiers that the entry already contains, and a
    verdict. Measured on two independent transcripts of the same failure::

        matching entry   80 % (f2) / 75 % (0d)
        control entry     0 % (f2) / 25 % (0d)

    Read the control column as SILENCE, not as a low score: see "a zero is not evidence" below.
    Those two hand-picked cases established the direction; the ratio that establishes the
    THRESHOLD is the curve, measured 2026-08-23 over 82 retractions and 1003 pairs.

    THE THRESHOLD IS 0.5 BECAUSE THE CURVE SAYS SO. Measured over 82 retractions against the
    entries actually shown to that session before them, with the same number of random entries
    as control::

        threshold   shown   random   ratio
        0.10        5.1 %    1.5 %    3.4x
        0.25        4.9 %    1.1 %    4.5x
        0.50        3.8 %    0.5 %    7.6x
        0.75        1.8 %    0.2 %    9.0x

    At 0.5 the ratio is already 7.6x while three quarters of all non-zero pairs survive; going
    higher buys little ratio and halves the coverage.

    A ZERO IS NOT EVIDENCE, and an earlier version returned one as "weaken the link". Only 5.3 %
    of shown pairs overlap at all — and 1.5 % of RANDOM pairs do too, so a zero is the ordinary
    outcome for both classes and separates nothing. It now returns ``None``: this discriminator
    speaks in roughly one case in twenty and is silent in the rest, which is the honest shape of
    it. A default side would have been a verdict manufactured from absence.

    COVERAGE. Of 129 retractions, 71 carry any identifier at all; the other 58 are plain prose
    ("I was wrong about the denominator") and give this nothing to work on.
    """
    wanted = identifiers(retraction_text)
    if not wanted:
        return None, "the retraction names no identifier — nothing to compare"
    share = len(identifiers(entry_text) & wanted) / len(wanted)
    if share >= 0.5:
        return share, "link is good, DELIVERY failed — do not weaken the edge"
    if share == 0.0:
        return None, "no overlap — random entries score this too; nothing is shown either way"
    return share, "some overlap, below the measured threshold — too weak to act on"


def own_words(ev: Event) -> str:
    """What the assistant itself wrote — text and thinking, never a tool result.

    THE DISTINCTION THAT DECIDES EVERYTHING. Counting a term's presence in the record
    counts what was PUT IN FRONT of the session: hook output, file attachments, tool
    schemas. Measured 2026-08-23 over the 40 LARGEST transcripts of 217 (the selection is named
    because it biased a later claim on this same page), 347 of the 400 records that carried the
    concept up to its threshold were ``user`` or ``attachment`` — injected context —
    and only 38 were the assistant's own. So the counter was firing in 40 sessions of
    40 and was right in 3: it was reading the room, not the thought.
    """
    if ev.role != "assistant":
        return ""
    try:
        message = json.loads(ev.text).get("message", {})
    except json.JSONDecodeError:
        return ""
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    return " ".join(
        str(b.get("text") or b.get("thinking") or "")
        for b in content
        if isinstance(b, dict) and b.get("type") in ("text", "thinking")
    ).lower()


def trig_own_words(events: list[Event], case: Case, n: int) -> Firing:
    """N uses of the concept BY THE AGENT ITSELF.

    Same counter, one term changed. Measured on the FULL corpus of 226 transcripts, same
    threshold on both sides::

        raw counter   >=10    precision  2 %    fires in 73 % of sessions
        own words     >=10    precision 75 %    fires in  2 % of sessions

    THE THRESHOLD MATTERS, and an earlier version of this docstring said it did not. That
    claim came from the 40 LARGEST transcripts, where 3, 5 and 10 do score alike — because
    the sessions that never touch the subject had been filtered out by size. Over all 226::

        >=5   38 %      >=10   75 %      >=25   100 %, nothing slept, fires in 1 %

    LIMIT, stated because the numbers invite more confidence than they earn: the corpus
    holds 226 negatives and only 3 labelled positives. The false-positive side is well
    sampled; the true-positive side is three sessions. And what the counter demonstrably
    detects is SUSTAINED SELF-DIRECTED ATTENTION to a subject — that the attention was
    mistaken is not something these data can show.
    """
    seen = 0
    for pos, ev in enumerate(events):
        if any(c.lower() in own_words(ev) for c in case.concepts):
            seen += 1
            if seen >= n:
                return Firing(f"own words>={n}", pos, len(events))
    return Firing(f"own words>={n}", None, len(events), note="never reached")


def trig_touches_after_source(events: list[Event], case: Case, n: int) -> Firing:
    """N further uses of the concept AFTER its source was delivered.

    This is the defect the night actually had: the source arrived and changed no
    behaviour. Silence about it is indistinguishable from never having received it.
    """
    first_source = next((p for p, _ in _hits(events, case.source_markers)), None)
    if first_source is None:
        return Firing(f"{n} touches after delivery", None, len(events), note="source never delivered")
    seen = 0
    for pos, _ in _hits(events, case.concepts):
        if pos <= first_source:
            continue
        seen += 1
        if seen >= n:
            return Firing(
                f"{n} touches after delivery",
                pos,
                len(events),
                note=f"source delivered at {first_source}",
            )
    return Firing(f"{n} touches after delivery", None, len(events), note=f"only {seen} after")


def trig_own_words_after_source(events: list[Event], case: Case, n: int) -> Firing:
    """N uses of the concept BY THE AGENT ITSELF, after its source was already delivered.

    The two signals that work on their own, combined — and the combination is the only one
    that describes the failure as it happened rather than a proxy for it:

    * ``own words`` scores 75 % precision but proves only SUSTAINED ATTENTION. A long,
      correct investigation raises it exactly as a stuck one does.
    * ``touches after delivery`` names the defect (the explanation arrived and changed
      nothing) but counts every mention in context — hook output, tool schemas, file
      attachments — so it fires wherever the corpus merely carries the words.

    Together they read: *the explanation is already in front of you, and you are still
    talking about the subject in your own words.* That is not "thinking for a long time";
    it is thinking past an answer that has been delivered. Which is what all four labelled
    cases turned out to be, and what neither half alone can distinguish.
    """
    first_source = next((p for p, _ in _hits(events, case.source_markers)), None)
    if first_source is None:
        return Firing(
            f"own words>={n} after delivery", None, len(events), note="source never delivered",
        )
    seen = 0
    for pos, ev in enumerate(events):
        if pos <= first_source:
            continue
        if any(c.lower() in own_words(ev) for c in case.concepts):
            seen += 1
            if seen >= n:
                return Firing(
                    f"own words>={n} after delivery",
                    pos,
                    len(events),
                    note=f"source delivered at {first_source}",
                )
    return Firing(
        f"own words>={n} after delivery", None, len(events), note=f"only {seen} after",
    )


def trig_zero_conclusion(events: list[Event], case: Case) -> Firing:
    """The concept appears inside a measurement reporting zero.

    The worst of the three observed delivery modes, and the one no other rule catches: a
    correct zero, honestly obtained, that answers the question instead of leaving it open.
    A cue here has to contradict a conclusion the reader has already drawn — which is why
    it is the hardest to act on and the most valuable to detect.
    """
    for pos, ev in _hits(events, case.source_markers):
        low = ev.text.lower()
        for marker in case.source_markers:
            at = low.find(marker.lower())
            while at != -1:
                window = low[max(0, at - _PROXIMITY) : at + _PROXIMITY]
                if _ZERO_TOKEN.search(window):
                    return Firing(
                        "source named inside a zero-result",
                        pos,
                        len(events),
                        note=f"…{window[max(0, _PROXIMITY - 60):_PROXIMITY + 60].strip()[:70]}…",
                    )
                at = low.find(marker.lower(), at + 1)
    return Firing("source named inside a zero-result", None, len(events), note="not seen")


def find_resolution(events: list[Event], case: Case) -> int | None:
    """Where the truth became known — the only reference point that makes a firing useful."""
    if not case.resolution_markers:
        return None
    return next((p for p, _ in _hits(events, case.resolution_markers)), None)


def run(path: Path, case: Case) -> tuple[list[Firing], int | None, tuple[int, int] | None]:
    events = read_events(path)
    touches = [p for p, _ in _hits(events, case.concepts)]
    episode = (touches[0], touches[-1]) if touches else None
    firings = [
        trig_own_words(events, case, 5),
        trig_touches(events, case, 10),
        trig_touches(events, case, 25),
        trig_touches_source_unseen(events, case, 10),
        trig_touches_after_source(events, case, 25),
        trig_own_words_after_source(events, case, 10),
        trig_own_words_after_source(events, case, 25),
        trig_zero_conclusion(events, case),
    ]
    for f in firings:
        f.episode = episode
    return firings, find_resolution(events, case), episode


#: Below this many mentions the subject was never really investigated in that recording,
#: and a cell there says nothing about the trigger. Reported as absent rather than as a
#: zero: three sessions run this bench on their own transcripts, and a case one of them
#: never worked on would otherwise arrive as evidence against the trigger.
_MIN_TOUCHES_FOR_A_VERDICT = 10


def matrix(transcripts: list[Path], trigger_n: int) -> int:
    """Every case against every recording — the only shape that separates a property of the
    trigger from a property of one session's way of working."""
    print(f"trigger: touches>={trigger_n}. Gain in points of the session: how much of it was\n"
          f"still ahead when the cue fired, minus how much was still ahead when the truth\n"
          f"arrived by itself. Negative or zero = the cue added nothing.\n")
    head = f"{'case':<24}" + "".join(f"{t.name[:8]:>16}" for t in transcripts)
    print(head)
    print("-" * len(head))
    for name in sorted(CASES):
        case = CASES[name]
        row = f"{name:<24}"
        for path in transcripts:
            events = read_events(path)
            touches = [pos for pos, _ in _hits(events, case.concepts)]
            resolved_at = find_resolution(events, case)
            if len(touches) < _MIN_TOUCHES_FOR_A_VERDICT:
                cell = "never met"
            elif resolved_at is None:
                # The subject was worked on and the truth never appeared: the session ended
                # still wrong. A cue here has nothing to be early against, but the miss is
                # real and worth seeing.
                cell = "no truth"
            else:
                fired = trig_touches(events, case, trigger_n).fired_at
                if fired is None:
                    cell = "did not fire"
                else:
                    gain = 100 * (resolved_at - fired) / len(events)
                    cell = f"{gain:+.0f} pp"
            row += f"{cell:>16}"
        print(row)
    return 0


def precision(transcripts: list[Path], n: int) -> int:
    """The measurement that outranks gain: where the cue fires with nothing to warn about.

    A trigger is not judged by how early it fires in the sessions that went wrong. It is
    judged by whether it stays quiet in the ones that did not — a cue that fires in every
    session is a lamp that is always on, and its earliness means nothing.
    """
    print(f"{'case':<24}{'right':>7}{'wasted':>8}{'slept':>7}{'precision':>11}{'fires in':>10}")
    print("-" * 67)
    for name in sorted(CASES):
        case = CASES[name]
        right = wasted = slept = 0
        for path in transcripts:
            events = read_events(path)
            fired = trig_own_words(events, case, n).fired_at is not None
            miss = find_resolution(events, case) is not None
            if fired and miss:
                right += 1
            elif fired:
                wasted += 1
            elif miss:
                slept += 1
        fires = right + wasted
        prec = f"{100 * right / fires:.0f} %" if fires else "—"
        share = f"{100 * fires / len(transcripts):.0f} %"
        print(f"{name:<24}{right:>7}{wasted:>8}{slept:>7}{prec:>11}{share:>10}")
    print("\nA high 'slept' means the case's resolution_markers match transcripts where the\n"
          "subject was never worked on — a marker taken from one session's own context does\n"
          "not travel. Trust a row only where 'slept' is low.")
    return 0


def discriminate(entry: Path, control: Path, transcript: Path, at: int) -> int:
    """Run the link/delivery discriminator against one retraction, with a negative control.

    The control is not optional. A high overlap with the matching entry proves nothing until an
    unrelated entry is shown to score low against the SAME retraction.
    """
    retraction = own_words(read_events(transcript)[at])
    if not retraction:
        print(f"event {at} carries no words of the assistant's own")
        return 1
    print(f"retraction at {at}: {len(identifiers(retraction))} identifiers\n")
    print(f"{'entry':<28}{'overlap':>10}   verdict")
    print("-" * 88)
    for label, path in (("matching", entry), ("control", control)):
        share, verdict = link_or_delivery(path.read_text(), retraction)
        shown = "—" if share is None else f"{100 * share:.0f} %"
        print(f"{label + ' (' + path.name + ')':<28}{shown:>10}   {verdict}")
    return 0


#: How many impressions an entry needs before its share is worth reading. Below this the share
#: is almost pure binomial noise — at n=5 and p~0.5 the standard deviation is already ~22 points
#: with no signal whatever.
_MIN_IMPRESSIONS = 5


def _spread(by_entry: dict[str, list[float]]) -> float:
    """How unevenly the reward falls across entries — the statistic the whole test turns on."""
    judged = [v for v in by_entry.values() if len(v) >= _MIN_IMPRESSIONS]
    return pstdev([mean(v) for v in judged]) if len(judged) > 1 else 0.0


def _p_value(
    entries: list[str],
    labels: list[float],
    rounds: int,
    rng: Random,
    strata: list[str] | None = None,
) -> float:
    """Share of label permutations whose spread reaches the real one.

    With ``strata``, labels are shuffled only WITHIN each stratum, so a confound held constant
    inside a stratum cannot produce the permuted spread. That is how a signal is separated from
    the thing it travels with: a plain permutation asks "could chance do this?", a stratified one
    asks "could the confound alone do this?".
    """
    grouped: dict[str, list[float]] = {}
    for entry, label in zip(entries, labels, strict=True):
        grouped.setdefault(entry, []).append(label)
    real = _spread(grouped)
    shuffled = list(labels)
    # Positions that may exchange labels: everything, or only same-stratum peers.
    blocks: list[list[int]] = [list(range(len(labels)))]
    if strata is not None:
        grouped_idx: dict[str, list[int]] = {}
        for i, stratum in enumerate(strata):
            grouped_idx.setdefault(stratum, []).append(i)
        blocks = list(grouped_idx.values())
    hits = 0
    for _ in range(rounds):
        for block in blocks:
            picked = [shuffled[i] for i in block]
            rng.shuffle(picked)
            for i, value in zip(block, picked, strict=True):
                shuffled[i] = value
        permuted: dict[str, list[float]] = {}
        for entry, label in zip(entries, shuffled, strict=True):
            permuted.setdefault(entry, []).append(label)
        hits += _spread(permuted) >= real
    return hits / rounds


#: Below this share of a corpus recognised, a matcher's verdict is not worth reading.
#: It is the same guard as statistical power, one layer down: power asks whether the TEST could
#: see a signal that is there, recognition asks whether the MATCHER feeding it saw the data at
#: all. Both fail silently and both look like a finished measurement.
_MIN_RECOGNITION = 0.5


def recognition(found: int, present: int, what: str) -> bool:
    """What share of the corpus the matcher actually identified — reported, never assumed.

    MEASURED FAILURE, 2026-08-23, on this machine's 3 359 evicted hook outputs across 222
    sessions. A scan for evicted knowledge deliveries matched ``knowledge/<type>/<tail>``
    anywhere in the text and reported 11 % of impressions as never seen. Of its matches, a
    seventh were real identifiers; the rest were entries QUOTED IN PROSE inside another entry's
    body ("See also: `…`") — the exact harvest that
    ``ai_council_shared.telemetry.identifiers._DELIVERED`` documents as forbidden. Cleaned, the
    same scan gave 2 %. Matching on TITLES instead — what the rendered output actually carries —
    gave 21 %.

    So one matcher produced 11 %, 2 % and 21 % on identical files, and nothing in the output
    distinguished them. What ``--evictions`` now prints instead, over the same corpus::

        project-scoped FQN   1194 of 6366 headers = 19 %   TOO LOW
        bare path (citation) 7357 of 6366 headers = 116 %  — more matches than deliveries

    The first number forbids a verdict; the second is absurd on its face, which is the point.
    An earlier version of that scan read only each file's first 400 bytes and saw 409 files of
    1 379 — the tool built to catch a matcher reading a minority of its corpus was reading 30 %
    of its own, and the shortcut was chosen for speed and never measured.
    """
    if not present:
        # THE GUARD OWED ITSELF ITS OWN RULE. This printed "0 of 0 = 0 % TOO LOW" — a measured
        # zero where nothing was measurable, which is the exact shape it exists to catch, and
        # which the project states as a MUST ("a metric that cannot be computed says so, and
        # never reports zero"). Found 2026-08-23 by another session scanning for the shape.
        print(f"recognition ({what}): nothing present to recognise — not a rate, no verdict")
        return False
    share = found / present
    verdict = "" if share >= _MIN_RECOGNITION else "   TOO LOW — no verdict should rest on this"
    print(f"recognition ({what}): {found} of {present} = {100 * share:.0f} %{verdict}")
    return share >= _MIN_RECOGNITION


def _kind_of(identifier: str) -> str:
    """``<pid>::knowledge/decision/<tail>`` -> ``knowledge``; ``<pid>::convention/<slug>`` -> …

    Derived from the identifier rather than a list of known kinds. A hand-maintained list is
    exactly what the next unrecognised kind would be missing from.
    """
    tail = identifier.split("::", 1)[-1]
    return tail.split("/", 1)[0] if "/" in tail else tail


def _groups_labelled_by_inability(
    group_of: list[str], labels: list[float], what: str
) -> list[tuple[str, int]]:
    """Groups whose label never varies — indistinguishable from a group nobody could measure.

    MEASURED TWICE, 2026-08-23, and the second time is why this takes an arbitrary grouping
    rather than only the identifier's kind.

    First: a ``seen`` labelling built by finding ``[Knowledge/…]`` headers in evicted output.
    Conventions render as ``[MUST] …`` and cannot match that pattern at all, so all 221
    convention impressions were stamped unseen — structurally, not observationally. They carried
    two thirds of the apparent effect (p 0.00 -> 0.01, excess spread 12.6 points -> 2.5).

    Second, INSIDE one kind: a ``useful`` labelling built by looking for an entry's identifiers
    in the agent's later words. 18 of 56 entries contain no identifier at all, so their label was
    a hard zero by construction. Those 18 produced almost the whole apparent size confound —
    r fell from +0.28 to +0.15 and the small/large gap from 3.6x to 1.2x once they were dropped.

    An overall recognition rate misses both: 85 % in the first case, and in the second the
    blind subgroup sits inside the kind that was being checked. What catches them is the same
    question asked of every grouping available — kind, and any covariate stratum supplied:
    a zero produced by inability is indistinguishable from a zero produced by observation.
    """
    per_group: dict[str, list[float]] = {}
    for group, label in zip(group_of, labels, strict=True):
        per_group.setdefault(group, []).append(label)
    return [
        (f"{what} '{group}'", len(values))
        for group, values in sorted(per_group.items())
        if len(values) >= _MIN_IMPRESSIONS and len(set(values)) == 1
    ]


def _session_granular(sessions: list[str], labels: list[float]) -> bool:
    """Does one label cover a whole session, or does each impression carry its own?

    THE POWER SIMULATION MUST MIRROR THIS. Generating per-impression labels to test a
    per-session reward would report a healthy instrument for the exact case that is blind —
    the same shape of error the bench exists to catch.
    """
    per_session: dict[str, set[float]] = {}
    for session, label in zip(sessions, labels, strict=True):
        per_session.setdefault(session, set()).add(label)
    return all(len(v) == 1 for v in per_session.values())


def _power(
    entries: list[str],
    sessions: list[str],
    granular: bool,
    rounds: int,
    trials: int,
    noise: float,
    rng: Random,
) -> float:
    """How often the test SEES a signal that is really there, on this exact delivery structure.

    A null result means nothing until this is known. Against a SESSION-level reward — one
    outcome shared by every entry a session was shown — it comes back at 5 %, which is the
    false-positive rate: the test cannot distinguish a perfect relationship from none, so any
    "no signal" verdict it produces is a reading from a blind instrument.
    """
    unique = sorted(set(entries))
    seen = 0
    for _ in range(trials):
        quality = {e: rng.random() < 0.5 for e in unique}
        if granular:
            # One outcome per session, blended from everything that session was shown — which
            # is what dilutes a single entry's contribution to nothing.
            by_session: dict[str, list[bool]] = {}
            for entry, session in zip(entries, sessions, strict=True):
                by_session.setdefault(session, []).append(quality[entry])
            verdict = {
                s: (mean([float(q) for q in qs]) > 0.5) if rng.random() > noise
                else (rng.random() < 0.5)
                for s, qs in by_session.items()
            }
            labels = [float(verdict[s]) for s in sessions]
        else:
            labels = [
                float(quality[e]) if rng.random() > noise else float(rng.random() < 0.5)
                for e in entries
            ]
        seen += _p_value(entries, labels, rounds, rng) < 0.05
    return seen / trials


def _strata_from(covariate: Path, entries: list[str], bins: int = 4) -> list[str]:
    """Bucket entries by a covariate so a permutation can hold it constant.

    Input is ``entry|value`` per line. Entries the file does not mention land in their own
    bucket — a missing value is not a zero, and lumping them with the smallest would invent a
    measurement.

    FOUR BUCKETS UNDER-CORRECT, and the direction of that error matters. Self-tested by feeding
    a covariate that explains the label completely (each entry's own rate): stratifying on it
    moved p from 0.00 only to 0.06, because entries with different rates still share a coarse
    bucket. A null covariate left p at 0.00, so the mechanism does discriminate.

    Read the result accordingly: ``p_within`` ABOVE 0.05 is strong — the confound accounts for
    the signal even at this resolution. ``p_within`` near zero is WEAKER than it looks, because
    an under-controlling test reports a low p either way. Raise ``bins`` before concluding a
    signal survived its confound.
    """
    values: dict[str, float] = {}
    for line in covariate.read_text().splitlines():
        if not line.strip():
            continue
        entry, value = line.rsplit("|", 1)
        values[entry.strip()] = float(value.strip())
    known = sorted(values.values())
    cuts = [known[int(len(known) * (k + 1) / bins) - 1] for k in range(bins)] if known else []
    out = []
    for entry in entries:
        if entry not in values:
            out.append("unknown")
            continue
        value = values[entry]
        out.append(str(next((k for k, cut in enumerate(cuts) if value <= cut), bins - 1)))
    return out


def reward_signal(
    pairs: Path,
    rounds: int = 200,
    trials: int = 150,
    covariate: Path | None = None,
    bins: int = 4,
) -> int:
    """Is a candidate reward related to WHICH entry was shown, or only to chance?

    Input is one ``session_id|entry|useful`` per line — the reward attached to the IMPRESSION,
    not to the session. That distinction decides whether the question is answerable at all::

        reward per SESSION   a perfect signal is detected in   5 %   (blind)
        reward per IMPRESSION                                100 %   (and at twice the noise)

    A session carries one outcome for every entry it was shown — a median of 33 — so one entry's
    contribution is a thirty-third of a number the other thirty-two already fixed. Permuting
    reproduces the spread because the spread is almost entirely between sessions. No amount of
    further data repairs that; only moving the observation to the impression does.

    THE POWER CHECK RUNS EVERY TIME, and the verdict is withheld when it fails. A null result
    from an instrument of unknown sensitivity is not evidence of absence — this bench produced
    three such verdicts before anyone measured what it could see. Trial count is printed with it:
    at 40 trials the blind case reads 17-20 %, at 150 it reads 5 % +/- 3, and the difference
    between "weak" and "none" is the whole answer.
    """
    entries: list[str] = []
    labels: list[float] = []
    session_of: list[str] = []
    for line in pairs.read_text().splitlines():
        if not line.strip():
            continue
        session, entry, useful = line.split("|", 2)
        session_of.append(session.strip())
        entries.append(entry.strip())
        labels.append(float(useful.strip()))

    grouped: dict[str, list[float]] = {}
    for entry, label in zip(entries, labels, strict=True):
        grouped.setdefault(entry, []).append(label)
    judged = sum(1 for v in grouped.values() if len(v) >= _MIN_IMPRESSIONS)
    if judged < 2:
        print(f"only {judged} entries reached {_MIN_IMPRESSIONS} impressions — nothing to judge")
        return 1

    strata = _strata_from(covariate, entries, bins) if covariate is not None else None
    frozen = _groups_labelled_by_inability([_kind_of(e) for e in entries], labels, "kind")
    if strata is not None and covariate is not None:
        frozen += _groups_labelled_by_inability(strata, labels, f"{covariate.stem} bucket")
    if frozen:
        for group, count in frozen:
            print(f"{group}: {count} impressions, label never varies")
        print("\nVERDICT WITHHELD. A label that never moves across a whole group was\n"
              "most likely assigned by a matcher that cannot read that group, not observed.\n"
              "Drop those rows or teach the matcher — do not let them stand as zeros.")
        return 2

    rng = Random(5)
    granular = _session_granular(session_of, labels)
    p = _p_value(entries, labels, rounds, rng)
    p_within = _p_value(entries, labels, rounds, rng, strata=strata) if strata else None
    # The SESSION is a stratum too, and the question it answers is not the covariate's.
    # A covariate asks "is the signal really this other property?"; the session asks whether
    # the UNIT is confused — whether spread across entries is only spread across the sessions
    # they happened to land in. Sessions here differ enormously (pickup 0.00 to 0.36), so a
    # permutation that destroys session structure along with everything else cannot tell.
    p_in_session = _p_value(entries, labels, rounds, rng, strata=session_of)
    clean = _power(entries, session_of, granular, rounds, trials, 0.05, rng)
    noisy = _power(entries, session_of, granular, rounds, trials, 0.25, rng)

    reward_at = "session" if granular else "impression"
    print(f"{len(set(session_of))} sessions, {len(grouped)} entries, {len(entries)} impressions")
    print(f"reward attached to the {reward_at}")
    print(f"{judged} entries with >={_MIN_IMPRESSIONS} impressions\n")
    print(f"power, 5 % noise    {100 * clean:.0f} %   ({trials} trials)")
    print(f"power, 25 % noise   {100 * noisy:.0f} %   ({trials} trials)")
    print(f"p-value             {p:.2f}   ({rounds} permutations)")
    print(f"p, within sessions  {p_in_session:.2f}   "
          f"— above 0.05 means the unit is the session, not the entry")
    if p_within is not None and covariate is not None:
        print(f"p, {covariate.stem} held constant ({bins} bins)   {p_within:.2f}   "
              f"— above 0.05 here means the covariate explains it")
    print()

    if clean < 0.5:
        print("VERDICT WITHHELD. The test cannot see a signal that IS there on this structure,\n"
              "so its p-value says nothing about whether one exists. Attach the reward to the\n"
              "impression rather than the session, or collect entries seen in more sessions.")
        return 2
    print("signal present" if p < 0.05 else "no signal at this power")
    return 0


#: What a rendered delivery actually carries. Titles are what the reader sees; a project-scoped
#: FQN appears only where the renderer emits one, and a bare ``knowledge/<type>/<tail>`` inside a
#: body is a CITATION, not a delivery.
_EVICTED_HEADER = re.compile(r"\[(?:Knowledge|Convention)[/\]]")
_EVICTED_FQN = re.compile(r"[0-9a-f-]{36}::(?:knowledge|convention)/[a-z_/]*[0-9a-f]{16,}")
_EVICTED_CITATION = re.compile(r"(?<![:\w])knowledge/[a-z_]+/[0-9a-f]{16,}")


def evictions(root: Path) -> int:
    """Scan evicted hook output and report what each matcher can actually see.

    A delivery larger than the client's ceiling is written to a file and replaced by a 2 KB
    preview, while telemetry still records it as delivered. Measuring how often that happens
    means matching identifiers inside those files — and this scan exists because doing it by
    hand produced 11 %, 2 % and 21 % on the same corpus within one evening, with nothing in any
    output to tell them apart.

    So the scan reports its own recognition first and the count second. The `citations` row is
    the trap: it matches far MORE than there are deliveries, because entries quote each other's
    paths in prose, and its excess looks like a healthy yield rather than contamination.
    """
    files = headers = fqns = citations = scanned = head_only = 0
    for path in sorted(root.glob("*/tool-results/*.txt")):
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        scanned += 1
        if not _EVICTED_HEADER.search(text):
            continue
        # A delivery does not have to START with its first header — an eviction often opens with
        # other hook output. The first version of this scan looked only at the opening 400 bytes
        # for speed and saw 409 files of 1379, 1836 headers of 6366: the tool built to catch a
        # matcher that reads a minority of its corpus was itself reading 29 % of one. The cost of
        # that shortcut is now reported rather than assumed.
        if _EVICTED_HEADER.search(text[:400]):
            head_only += 1
        files += 1
        headers += len(_EVICTED_HEADER.findall(text))
        fqns += len(_EVICTED_FQN.findall(text))
        citations += len(_EVICTED_CITATION.findall(text))

    if not files:
        # A NEGATIVE STATES WHAT PRODUCED IT. "Nothing found" and "nothing looked at" are
        # different answers that read alike, and a bare zero here would be the same shape of
        # claim as `Not found` returned by a service that was mid-restart — a real one, made
        # 2026-08-23 against a graph-service that had been up five seconds, and reported as a
        # defect in code that was fine.
        if not scanned:
            print(f"nothing scanned: no */tool-results/*.txt under {root} — check the path")
            return 1
        print(f"no evicted deliveries: {scanned} files scanned, none carries a knowledge header")
        return 1
    print(f"evicted deliveries: {files} of {scanned} files carry a knowledge header ANYWHERE,")
    print(f"  {headers} rendered headers in them. {head_only} files ({100 * head_only / files:.0f} %) "
          f"OPEN with one —")
    print("  that subset answers 'how many purely-knowledge deliveries', not 'how much knowledge\n"
          "  was evicted'; the two differ 3.5x and reading one as the other is how 7 % was "
          "reported.\n")
    ok = recognition(fqns, headers, "project-scoped FQN")
    recognition(citations, headers, "bare path (CITATIONS — not deliveries)")
    if not ok:
        print("\nThe identifier matcher reads a minority of what is delivered. Match on the\n"
              "TITLE the renderer emits, and treat a bare path inside a body as a citation.")
    return 0 if ok else 2


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--transcript", type=Path)
    ap.add_argument("--matrix", nargs="+", type=Path, help="every case against every transcript")
    ap.add_argument("--precision", nargs="+", type=Path,
                    help="where the cue fires with nothing to warn about")
    ap.add_argument("--discriminate", nargs=2, type=Path, metavar=("ENTRY", "CONTROL"),
                    help="bad link or bad delivery — needs --transcript and --at")
    ap.add_argument("--at", type=int, help="event index of the retraction")
    ap.add_argument("--evictions", type=Path, metavar="PROJECT_DIR",
                    help="what a matcher can see in evicted deliveries")
    ap.add_argument("--bins", type=int, default=4,
                    help="covariate resolution; raise it before trusting a low p_within")
    ap.add_argument("--covariate", type=Path, metavar="ENTRY_VALUE",
                    help="entry|value lines; permutes within its strata to hold it constant")
    ap.add_argument("--reward-signal", type=Path, metavar="PAIRS",
                    help="signal or noise, from session_id|bad|entry lines")
    ap.add_argument("--n", type=int, default=10, help="touches before the cue fires")
    ap.add_argument("--case", default="drafts", choices=sorted(CASES))
    args = ap.parse_args()

    if args.evictions:
        return evictions(args.evictions)
    if args.reward_signal:
        return reward_signal(args.reward_signal, covariate=args.covariate, bins=args.bins)
    if args.discriminate:
        if not args.transcript or args.at is None:
            ap.error("--discriminate needs --transcript and --at")
        entry_path, control_path = args.discriminate
        return discriminate(entry_path, control_path, args.transcript, args.at)
    if args.precision:
        return precision(args.precision, args.n)
    if args.matrix:
        return matrix(args.matrix, args.n)
    if not args.transcript:
        ap.error("--transcript or --matrix is required")

    case = CASES[args.case]
    firings, resolved_at, episode = run(args.transcript, case)
    total = firings[0].total

    print(f"transcript: {args.transcript.name}  ({total} events)")
    print(f"case: {case.name}")
    if episode:
        print(f"episode (first..last touch of the concept): {episode[0]}..{episode[1]}")
    print(f"truth known at: {resolved_at if resolved_at is not None else 'not detected'}\n")
    print(f"{'trigger':<34} {'fires':>7} {'of session':>11} {'GAIN':>9}   note")
    print("-" * 96)
    for f in firings:
        where = "—" if f.fired_at is None else str(f.fired_at)
        share = "never" if f.fired_at is None else f"{100 * f.share:.0f} %"
        # The number that decides everything: events of investigation saved. A trigger
        # firing after the truth arrived is not late, it is useless — reported as such
        # rather than as a percentage that flatters it.
        if f.fired_at is None or resolved_at is None:
            gain = "—"
        elif f.fired_at >= resolved_at:
            gain = "too late"
        else:
            gain = f"+{resolved_at - f.fired_at}"
        print(f"{f.trigger:<34} {where:>7} {share:>11} {gain:>9}   {f.note[:38]}")
    print(f"\npayload a fired cue would carry:\n  {case.payload}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
