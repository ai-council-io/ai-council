"""How often does a knowledge title name what the entry is ABOUT — and does the measure work?

## The question, and why it needed an instrument

Session 0d found that `instability` and `abstractness` occur in ZERO of 1046 knowledge titles,
after four sessions spent a day on the metrics those two words name. Titles state the CONCLUSION
("Absence is collapsed at the last hop") and not the SUBJECT, and the lexical index reads titles,
so an agent searching for the subject finds nothing. That is a defect of writing, and no retrieval
work touches it: restoring entry bodies to the index (see
`knowledge/decision/8bc7672c38a042d5ac5c270644c54998`) moved the top-5 hit rate not at all.

Sessions 0d and f2 measured it by hand on 60 entries and got 8.3% strict, 18.3% loose.

## The measure, which avoids defining "subject"

A word is scored by how DISTINCTIVE it is to this entry: its document frequency across all bodies.
The rare end of that scale is where subjects live (`instability`, `supersession`, `backoff`), the
common end is where scaffolding lives (`project`, `code`, `service`). So:

    a title NAMES its subject  <=>  it carries one of its body's K rarest tokens

No word list, no threshold on the word itself, and it survives a second language — Russian subject
terms are rare in an English-dominated corpus for the same reason.

## What this file ASSERTS, and what it merely reports

It does NOT assert a share. The measured share is around 14% and a bar above it would be red
forever; a check with only one possible reading reports nothing. What it asserts is that **the
instrument still discriminates**: the same measure over SHUFFLED pairs — every title matched to a
stranger's body — must collapse.

That control is not decoration. It is what settled an argument between three sessions who each
believed they were discussing one instrument and were in fact discussing three, differing in what
counts as a TOKEN:

    composition            rule                       real  shuffled  separation
    every word             most frequent in corpus    42.7%    41.5%        1.2
    every word             one of 5 corpus-rarest     11.1%     0.8%       10.2
    identifiers only       most frequent in body      10.4%     0.0%       10.4
    identifiers only       one of 5 corpus-rarest      6.6%     0.1%        6.5
    identifiers + Pascal   most frequent in body      15.4%     0.2%       15.2

"Identifiers only" is f2's matcher — snake_case, camelCase and decision tags, no bare words, so
`project` cannot enter it at all. Row one is what you get by applying their RULE to a different
COMPOSITION, and it measures almost nothing: shuffled pairs score the same.

## The third axis: how a term is MATCHED to a title, and why it must fit the composition

An earlier version of this docstring drew the lesson "the composition decides". It does not — a
third choice sits under composition and rule, and it was never named: how a selected term is
matched against the title. Held fixed, one composition wins; changed, the ranking moves.

Measured on one corpus, term vocabulary held fixed, only the matcher varied:

    composition          rule       substring   word boundary   stem (single-token terms)
    every word           frequent      1.2          -0.2                -0.1
    every word           rarest       10.2           9.3                13.8
    identifiers+Pascal   frequent     15.2          14.9                 4.5  <- INVALID
    identifiers+Pascal   rarest        7.7           7.5                10.1  <- INVALID

The two marked cells are not a result. :func:`_names_subject` splits the TITLE into tokens and
compares them to the term unsplit, which is correct for this file (its terms come from
`tokenize_identifier`, so both sides are single tokens) and silently wrong for a COMPOUND term:
`avg_lcom` is compared against `{avg, lcom}` and can never match, even in a title containing it
verbatim. Feeding compound identifiers to this matcher does not measure a stricter rule; it
measures a matcher that cannot see the terms. Splitting both sides restores the cell to 31.4 and
lifts the shuffled control to 3.9, i.e. loosens it in the other direction.

So the axis is real, and the rule about it is not "stricter is better" but **the matcher must be
symmetric with the composition**. Substring, word boundary and stemming rank differently, and
strictness alone costs little: for compound identifiers, tightening substring to a word boundary
moves the separation from 15.2 to 14.9 — 0.3 points — because a compound term rarely occurs as an
accidental substring. The looseness that actually inflates is elsewhere: the every-word/frequent
cell gains its entire 1.2 from substring matching and sits at -0.2 without it.

The published four-cell table that settled an argument between three sessions was assembled from
cells measured with DIFFERENT matchers and read as though one instrument produced all four. Its
`identifiers / most frequent` cell was published as 15.3%, which no run reproduces: the regex that
produced it lacked the `\b` anchors it was later transcribed with, so it silently admitted
PascalCase in truncated form (`PascalCase` -> `ascalCase`). Truncation does not change a substring
match, which is why the number looked stable while the instrument was not the one described.

Under one symmetric matcher (word boundary) the comparison is finally apples to apples:

    every word         frequent   -0.2        identifiers+Pascal  frequent   14.9
    every word         rarest      9.3        identifiers+Pascal  rarest      7.5

A comparison of two such measures must therefore state FOUR things with a shuffled control for
each: the composition of candidate terms, the selection rule, the matcher, and its strictness.
Whichever is left unnamed was fixed by whoever wrote the first script, is inherited in silence,
and can reverse the verdict on its own.

The share itself is printed, so anyone with a stand can re-derive it. That is the point: the
previous measurement of this question lived in a session scratchpad, and its number could be
re-derived by nobody — the same defect `test_knowledge_retrieval_sweep.py` was written to close.
"""

from __future__ import annotations

import base64
import json
import os
import random
import urllib.error
import urllib.request
from collections import Counter

import pytest
from ai_council_shared.identifier_tokens import tokenize_identifier

NEO4J = os.environ.get("AI_COUNCIL_SWEEP_NEO4J", "http://localhost:7474")
NEO4J_AUTH = os.environ.get("AI_COUNCIL_SWEEP_NEO4J_AUTH", "neo4j:password")

#: How many of the body's rarest tokens count as "the subject". Reported across a range below;
#: five is the working figure because the control is still at 0.1% there.
K = 5

#: Stem length shared with the lexical index, so `supersession` in a body can meet `supersede`
#: in a title. Same rule as `token_query_fields`.
STEM = 7

#: The instrument must separate real pairs from shuffled ones by at least this many points.
#: Not tuned: the composition that measures nothing scores 1.0 and every composition that
#: measures the pairing scores 7 or more, so anything in between tells the two apart.
MIN_SEPARATION_POINTS = 5.0

#: Fewer entries than this and the share is noise rather than a measurement.
MIN_CORPUS = 200


def _cypher(statement: str) -> list[list]:
    token = base64.b64encode(NEO4J_AUTH.encode()).decode()
    req = urllib.request.Request(
        f"{NEO4J}/db/neo4j/tx/commit",
        data=json.dumps({"statements": [{"statement": statement}]}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Basic {token}"},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:  # noqa: S310
        return [row["row"] for row in json.load(resp)["results"][0]["data"]]


def _forms(token: str) -> set[str]:
    return {token} | ({token[:STEM]} if len(token) > STEM else set())


def _title_forms(title: str) -> set[str]:
    return {f for word in tokenize_identifier(title) for f in _forms(word)}


def _names_subject(title: str, body_tokens: set[str], df: Counter, k: int) -> bool:
    if not body_tokens:
        return False
    rarest = sorted(body_tokens, key=lambda w: (df[w], w))[:k]
    carried = _title_forms(title)
    return any(_forms(w) & carried for w in rarest)


def test_the_subject_measure_separates_real_pairs_from_shuffled_ones() -> None:
    """The instrument's own check, with the share reported rather than asserted."""
    try:
        urllib.request.urlopen(f"{NEO4J}/", timeout=5)  # noqa: S310
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(
            f"no live graph ({exc}) — this measures a real corpus and has no fixture form: "
            f"document frequency over twenty invented entries is not a vocabulary. "
            f"Set AI_COUNCIL_SWEEP_NEO4J to point at a stand.",
        )

    rows = _cypher(
        "MATCH (k:KnowledgeEntry) WHERE k.deleted_at IS NULL "
        "AND size(coalesce(k.content, '')) > 500 "
        "RETURN k.title, k.content",
    )
    if len(rows) < MIN_CORPUS:
        pytest.skip(f"only {len(rows)} entries with a body — too few to measure a share")

    titles = [str(t or "") for t, _c in rows]
    body_tokens = [set(tokenize_identifier(str(c or ""))) for _t, c in rows]
    df: Counter = Counter()
    for tokens in body_tokens:
        df.update(tokens)

    shuffled = list(titles)
    random.Random(20260823).shuffle(shuffled)

    n = len(rows)
    lines = []
    real_at_k = control_at_k = 0.0
    for k in (1, 3, K, 10, 20):
        real = 100 * sum(
            _names_subject(t, b, df, k) for t, b in zip(titles, body_tokens, strict=True)
        ) / n
        control = 100 * sum(
            _names_subject(t, b, df, k) for t, b in zip(shuffled, body_tokens, strict=True)
        ) / n
        lines.append(f"  K={k:<3} real {real:5.1f}%   shuffled {control:5.1f}%")
        if k == K:
            real_at_k, control_at_k = real, control

    print(f"\ntitles naming their subject, {n} entries:\n" + "\n".join(lines))  # noqa: T201

    separation = real_at_k - control_at_k
    assert separation >= MIN_SEPARATION_POINTS, (
        f"at K={K} the measure scores {real_at_k:.1f}% on real title/body pairs and "
        f"{control_at_k:.1f}% when every title is matched to a STRANGER'S body — a separation "
        f"of {separation:.1f} points. Below {MIN_SEPARATION_POINTS} it is measuring the corpus "
        f"vocabulary rather than the pairing — the state the every-word/most-frequent "
        f"combination is in: 42.7% real against 41.5% shuffled, a separation of 1.2. (An "
        f"earlier run of that cell printed 32.4/31.4; the shares move with the corpus and the "
        f"matcher, the separation of ~1 does not, and the separation is the claim.)"
    )
