"""A hook that hands the client too much hands the agent nothing.

The client does not shorten an oversized hook output — it EVICTS it: the whole thing goes to a
file and the agent receives a ~2 KB preview plus a path. Measured by sessions 0d and f2 across
all 223 transcripts of this project: the largest output ever delivered is 10 659 B, the
smallest ever evicted 10 412 B, and nothing above 10 659 B has ever reached a model. Of 2 602
evictions in one month, **one** was ever read back.

Those are BYTES, and the unit was later settled the other way: on 312 persisted deliveries split
by density the minimum CHARACTER size is the same for ASCII and for Cyrillic (10 011 against
10 016) while the minimum BYTE size differs by 2 800 — so the cliff is a character count near
10 000 (`knowledge/note/f722c0bae1304452bf1002dc2aa2b858`, the channel ceilings). The byte census above is
kept because it is a true record of what it measured; nothing in this file may compare a
character length against it. See `CLIFF` below.

Both hook surfaces were unbounded, and both were over:

* `context.sh` — measured here on 30 random source files: **64 % of deliveries over the cliff**,
  median 16 347 B, max 471 167 B. 99.3 % of that weight is knowledge bodies (423 KB against
  2.8 KB of conventions on one file).
* the project-rules hook — measured by 0d on one session: the same 148 209 B output **163 times
  in a row**, once per prompt, evicted every time. 53 rules, 48 of them MUST; the preview
  carried one.

Nothing in the stack could see it. The gateway records the delivery as it answers, before the
client decides to throw it away — so telemetry counts an impression the agent never had.

The fix is the one this codebase already uses for conventions in `check_conventions_before_editing`
and which `never-truncate-convention-text-when-delivering-it` explicitly permits: **whole items,
never clipped, and say plainly what was left out**. Nothing here shortens a RULE.

Knowledge is the one place that gained a middle tier (2026-09-08): an entry too big for the
budget was printed as a VERBATIM opening quote, cut on a line boundary, labelled as a quote
and carrying the `get_knowledge` call that fetches the rest. That was not a weakening of the
sentence above — it applies to conventions, whose bodies are instructions that a partial reading
inverts. Since KC-1.1 (2026-10-01) the tier prints the entry's title and that call instead, at the
quote's price, so nothing on the page is a part of a body any more. The tiers are pinned in
`test_a_wide_channel_does_not_entitle_knowledge_to_all_of_it.py`; this file pins that they still
fit the channel.
"""
from __future__ import annotations

import re
from pathlib import Path
from types import ModuleType

import pytest
from mcp_server.hook_delivery import project_rules

from tests.unit.test_hooks.file_context_route import Channel
from tests.unit.test_hooks.rules_route import deliver

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
#:
#: Two instruments were built on 2026-08-23 to answer "which rules are enforced?" and
#: BOTH produced false hits and false misses, in both directions, because a gate and
#: its rule were linked only by a human having read two pieces of English and noticed
#: they agreed. A real gate for `an-empty-result-is-a-fact` was missed by both; a gate
#: covering one instance was credited with a whole class. The true count is unknown.
#:
#: One line, written by the person who already knows why the test exists, removes that
#: dependency. Slugs are the convention FQN tail — the identity the graph uses.
ENFORCES = (
    "never-truncate-convention-text-when-delivering-it",
)


HOOKS = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions"

#: The smallest hook output ever observed to be evicted, in CHARACTERS — the unit the channel
#: turns out to count, and the unit every `len(...)` in this file produces.
#:
#: It was `10_412` until 2026-09-09: a BYTE figure from the 0d/f2 census, compared against
#: `len(str)`. Two things were wrong with that and only the second is about the number. The unit
#: was wrong, so on dense text the bound drifted by a third; and the value was 400 too high even
#: read as characters, so the gate admitted deliveries the client discards.
#:
#: The character column comes from the later census of 312 persisted deliveries split by density
#: (`knowledge/note/f722c0bae1304452bf1002dc2aa2b858`, the channel ceilings): min CHARS 10 011 over 285
#: ASCII-like files against 10 016 over 10 dense ones — the same to within five, where min BYTES
#: differ by 2 800. That agreement is what makes the character reading the settled one.
#:
#: The two censuses disagree on min BYTES (10 412 against 10 119): different populations, windows
#: and clients. This constant deliberately does not arbitrate that — it takes the column both
#: agree is meaningful, which is the only column any `len()` here speaks in.
CLIFF = 10_011


@pytest.fixture(scope="module")
def rules() -> ModuleType:
    """The rules channel's renderer: mcp-server's since HK-1.2, the hooks send it their window."""
    return project_rules


def _printed(book: object) -> str:
    """What the prompt hook prints for one turn: the server's render and the line's end."""
    text = deliver(book)
    return text + "\n" if text else ""


@pytest.fixture(scope="module")
def context() -> Channel:
    """The file render (mcp-server's since HK-1.2) on the narrow channel: the bodies 8 000, the whole
    delivery 9 000."""
    return Channel(8_000, total=9_000)


def _rulebook(n: int, body: int) -> list[dict]:
    return [
        {"severity": "must" if i % 2 else "should", "name": f"rule-{i}",
         "description": "x" * body, "fqn": f"p::convention/r{i}"}
        for i in range(n)
    ]


def test_the_two_hooks_agree_on_the_budget(rules: ModuleType, context: Channel) -> None:
    """Repeated rather than imported — hook scripts take no package imports by design.

    So the drift is caught here, by a test rather than by memory.
    """
    assert rules.HOOK_DELIVERY_BUDGET_CHARS == context.HOOK_DELIVERY_BUDGET_CHARS
    # Both caps sit under the cliff, pinned HERE and once. That is what lets every size
    # assertion below bind to the budget the code actually applies instead of restating the
    # cliff: budget-conformance then implies cliff-conformance by composition, and a change
    # that raises a budget past the cliff reddens one line rather than none.
    assert rules.HOOK_DELIVERY_BUDGET_CHARS < CLIFF
    assert context.HOOK_TOTAL_BUDGET_CHARS < CLIFF


def test_the_graph_warns_on_the_same_budget_the_renderer_charges(rules: ModuleType) -> None:
    """Three copies of one number: two hook scripts and the store's write-time warning.

    The store used to SORT on this threshold as well — `ORDER BY size(content) > 8000` sank a
    body it could not deliver whole to the end of the candidate list, so that body did not take
    a slot from one that fitted. The composition was right while the renderer had two tiers,
    whole or a bare name; it stopped being right on 2026-09-08, when the renderer gained a
    middle one. An oversized entry then arrived as a verbatim quote and a pointer for ~420
    characters, so sorting it down hid a relevant entry to avoid a cost nobody was charged.
    Since KC-1.1 (2026-10-01) that priced place prints the title and the pointer — the trade is
    reopened and weighed after the rollout, as `DELIVERY_ORDER` in graph-service records.
    The term is gone, and this asserts its ABSENCE rather than dropping the subject — a sort
    term that quietly came back would otherwise be nobody's failure.

    What survives is the WARNING: `_delivery_crossing_result` tells an author when an edit
    takes their entry past the size at which hooks can still send it whole. That is only true
    while its threshold is the one the renderer actually charges, which the first assertion
    holds down.
    """
    from graph_service.domain.knowledge.queries import DELIVERY_BODY_BUDGET, DELIVERY_ORDER

    assert DELIVERY_BODY_BUDGET == rules.HOOK_DELIVERY_BUDGET_CHARS
    assert "size(" not in DELIVERY_ORDER, (
        "the ordering sinks large bodies again — the renderer quotes them now"
    )


def test_a_rulebook_that_cannot_fit_still_arrives(
    rules: ModuleType,
) -> None:
    """79 rules and 205 KB of bodies is the real shape of this project's rulebook."""
    out = _printed(_rulebook(79, 2_600))
    assert len(out) <= rules.HOOK_DELIVERY_BUDGET_CHARS, (
        f"the rules hook rendered {len(out)} characters against its own cap of "
        f"{rules.HOOK_DELIVERY_BUDGET_CHARS}"
    )
    assert "were NOT delivered" in out


def test_a_named_rule_cannot_be_mistaken_for_a_delivered_one(
    rules: ModuleType,
) -> None:
    """The failure the owner reported on 2026-08-25, and it is not hypothetical.

    A named-but-undelivered rule used to render `    - [MUST] <name>` — the same shape as a
    delivered rule, `  [MUST] <body> (fqn)`, separated only by a header printed dozens of
    lines earlier. A session answered "my instruction is Conventional Commits" while stating
    it had never read that body: it had the NAME, wearing a severity marker, and treated it
    as the rule. `577b3e05…` records an earlier session doing the same, where the body said
    something different from its name.

    So the severity marker must not appear on a line that carries no body. Dropping it also
    shortens the line, and every rule is priced at this line first — the change buys budget
    for real bodies rather than spending it.
    """
    out = _printed(_rulebook(79, 2_600))

    # A rule reaches the agent as NAME AND BODY TOGETHER or not at all — owner's decision,
    # 2026-08-25. There is no line carrying one without the other, so there is nothing left
    # to mistake for a rule. The earlier fix made the name-only line LOOK different; this
    # removes it.
    delivered = [ln for ln in out.splitlines() if ln.startswith("  [")]
    assert delivered, "nothing was delivered at all, so this check judged nothing"
    for line in delivered:
        assert len(line) > 200, (
            f"a line wearing a severity marker carries no body — that is the shape the "
            f"whole defect had: {line[:120]!r}"
        )

    assert not [ln for ln in out.splitlines() if ln.startswith("    - ")], (
        "a bare-name line is back. Its cost was measured: names alone were 5 345 of an "
        "8 000-character channel, and four sessions each cited at least one rule from its "
        "name alone on the day this was removed"
    )

    notice = next(ln for ln in out.splitlines() if "were NOT delivered" in ln)
    assert "names are deliberately not listed" in notice
    assert "a name is not a rule" in notice
    assert "list_conventions()" in notice, (
        "the notice is the only route left to the undelivered rules; without the call "
        "it names, it reports a loss with no way to make it good"
    )


def test_dropping_the_roster_buys_bodies(
    rules: ModuleType,
) -> None:
    """The roster was not free, and this is what it cost.

    Every rule used to be priced at its name-line first, so the names were charged to the
    budget whether or not a body followed. Reserving one notice instead of N names puts
    those characters back into bodies — the only thing on this surface a reader may act on.
    """
    out = _printed(_rulebook(80, 2_600))

    bodies = sum(1 for ln in out.splitlines() if ln.startswith("  ["))
    assert bodies >= 2, (
        f"only {bodies} rule bodies fit — with 80 rules of 2 600 characters the roster "
        f"used to leave room for one"
    )
    assert len(out) <= rules.HOOK_DELIVERY_BUDGET_CHARS, (
        f"the rules hook rendered {len(out)} characters against its own cap of "
        f"{rules.HOOK_DELIVERY_BUDGET_CHARS}"
    )


def test_the_omission_list_is_inside_the_budget(
    rules: ModuleType,
) -> None:
    """The first version bounded only what it printed and shipped 13 297 B from 79 rules.

    Eight thousand of admitted bodies plus five thousand of "here is what I left out" — past
    the cliff, so the cap achieved nothing. That is a per-section budget ignoring its
    neighbour, one level down, in the code written to fix exactly that.
    """
    out = _printed(_rulebook(400, 900))
    assert len(out) <= rules.HOOK_DELIVERY_BUDGET_CHARS, (
        f"the rules hook rendered {len(out)} characters against its own cap of "
        f"{rules.HOOK_DELIVERY_BUDGET_CHARS}"
    )


def test_a_must_outranks_a_note_for_the_space(
    rules: ModuleType,
) -> None:
    """Which rules survive must be decided by their weight, not by dictionary order."""
    book = [
        {"severity": "note", "name": "trivia", "description": "n" * 5_000, "fqn": "p::c/n"},
        {"severity": "must", "name": "critical", "description": "m" * 5_000, "fqn": "p::c/m"},
    ]
    out = _printed(book)
    assert "m" * 5_000 in out, "the MUST lost its place to a NOTE"
    assert "n" * 5_000 not in out


def test_no_rule_is_ever_clipped(
    rules: ModuleType,
) -> None:
    """The MUST this whole shape exists to respect: a partial rule reads as a complete one.

    Every body that appears at all appears entire; the rest are named. There is no third state.
    """
    book = _rulebook(40, 3_000)
    out = _printed(book)
    for rule in book:
        body = rule["description"]
        assert body in out or body[:200] not in out, f"{rule['name']} was clipped"


def _lined(chars: int, tag: str) -> str:
    """`chars` of body in 100-character lines, so the middle tier's price — a quote of the
    opening — has a boundary to cut on."""
    line = f"{tag} " + "z" * (99 - len(tag))
    return "\n".join([line] * (chars // 100))


def test_knowledge_is_bounded_but_never_cut(context: Channel) -> None:
    """The same rule on the other hook, where 99.3 % of the weight actually is.

    Three tiers now, and the claim is per-tier: a WHOLE entry is whole, a QUOTED one is a
    verbatim prefix of its body ending on a line boundary, a NAMED one carries no body at all.
    Nothing anywhere is a clipped body wearing a whole one's shape — that is the state this
    file exists to forbid.

    Since KC-1.1 (2026-10-01) the middle tier prints the entry's title and address, and the quote
    is only its PRICE (`file_context._quote`). The claims about the quote below pin that price,
    which decides the whole tier exactly as it was measured on the currency stand; no reader sees
    the quote itself.

    The name tier is reached by EXHAUSTING the budget, not by the shape of a body. It used to
    be reached by shape — an entry with no line boundary inside `QUOTE_CHARS` could not be
    quoted and fell through — and that was a defect, not a design: 11 of 175 live over-budget
    entries opened with such a line and were delivered as bare addresses. Since 2026-09-09
    every non-empty body can be quoted, so the only thing that names an entry is that the
    quotes ahead of it already spent the budget. `e10` (one unbroken 4 000-character line) is
    kept as the control for that change: it must now be QUOTED, and marked.
    """
    entries = [
        {"type": "note", "title": f"e{i}", "content": _lined(600, f"e{i}"),
         "fqn": f"p::knowledge/n{i}"}
        for i in range(3)
    ] + [
        {"type": "note", "title": f"e{i}", "content": _lined(4_000, f"e{i}"),
         "fqn": f"p::knowledge/n{i}"}
        for i in range(3, 40)
    ] + [
        {"type": "note", "title": "e10", "content": "z" * 4_000, "fqn": "p::knowledge/n10"},
    ]

    whole, quoted, named = context._by_tier(entries, 0)

    assert len(whole) + len(quoted) + len(named) == len(entries), "an entry fell out of the split"
    assert whole and quoted and named, "the split did nothing — every tier must be reachable"
    assert whole != entries, "the budget did not bind"

    spent = sum(len(e["content"]) for e in whole) + sum(len(q) for _, q in quoted)
    assert spent <= context.HOOK_DELIVERY_BUDGET_CHARS

    for entry in whole:
        assert entry["content"] in [e["content"] for e in entries], "a whole entry was clipped"
    for entry, quote in quoted:
        text = quote.removesuffix(context.CLIP_MARK)
        assert entry["content"].startswith(text), "the quote is not verbatim"
        assert quote.endswith(context.CLIP_MARK), "a partial body went out unmarked"
    assert "e10" in [e["title"] for e, _ in quoted], (
        "an entry with no line boundary under QUOTE_CHARS must still be quoted, not named"
    )


def test_one_huge_entry_is_named_rather_than_forced_through(context: Channel) -> None:
    """The deliberate difference from `_ConventionBudget`, which always admits its first item.

    A MUST that does not render is gone — nothing tells the agent it existed. A knowledge entry
    that does not render is named, and `get_knowledge` fetches it. Forcing a 395 KB entry
    through (this project has one) would evict the whole delivery, conventions included.

    Both shapes are asserted because the SHAPE used to decide the tier and no longer does: an
    unbroken 395 KB line and a line-structured 395 KB body both cost a quote and nothing more.
    Whichever way a future change breaks that, one of these two goes red.
    """
    for label, body in (
        ("one unbroken line", "z" * 395_000),
        ("line-structured", _lined(395_000, "m")),
    ):
        whole, quoted, named = context._by_tier(
            [{"type": "note", "title": "monster", "content": body, "fqn": "p::knowledge/m"}],
            0,
        )

        assert whole == [], f"395 KB went through whole ({label})"
        assert len(quoted) == 1, f"the monster was not quoted ({label})"
        assert len(quoted[0][1]) <= context.QUOTE_CHARS, f"the quote overran its cap ({label})"
        assert named == [], f"the monster was named rather than quoted ({label})"

    # And the name tier is still reachable — by spending the budget, which is now the only
    # thing that reaches it. Without this the assertions above would pass on a `_by_tier`
    # that had lost the name tier entirely.
    whole, quoted, named = context._by_tier(
        [{"type": "note", "title": f"m{i}", "content": _lined(4_000, f"m{i}"),
          "fqn": f"p::knowledge/m{i}"} for i in range(60)],
        0,
    )

    assert named, "no budget, however small, reaches the name tier any more"


def test_what_the_sections_above_already_spent_comes_off_the_budget(
    context: Channel,
) -> None:
    """The cliff belongs to the output, not to a section."""
    entry = [{"type": "note", "title": "t", "content": "z" * 3_000, "fqn": "p::knowledge/t"}]

    assert context._by_tier(entry, 0)[0], "fits on its own"
    whole, quoted, named = context._by_tier(entry, 7_000)
    assert not whole, "admitted after the conventions had already spent the budget"
    # 1 000 chars left buys a quote (~560) but not a 3 000-character body, so what the
    # spending costs the reader is the REST of the entry, not the entry.
    assert len(quoted) == 1, "the leftover budget bought nothing"
    assert named == []

    # The same body with line structure lands in the same tier: the cliff is about what is
    # left of the budget, never about the shape of what is queued against it.
    lined = [{"type": "note", "title": "t", "content": _lined(3_000, "t"),
              "fqn": "p::knowledge/t"}]
    whole, quoted, named = context._by_tier(lined, 7_000)
    assert whole == []
    assert len(quoted) == 1, "the leftover budget bought nothing"
    assert named == []

    # Spend it ALL and the same entry is named — the tier below the quote is still there, and
    # it is what an exhausted budget produces.
    whole, quoted, named = context._by_tier(entry, context.HOOK_DELIVERY_BUDGET_CHARS)
    assert whole == [] and quoted == []
    assert len(named) == 1, "an exhausted budget dropped the entry instead of naming it"


# ---------------------------------------------------------------------------
# The brief lives on the wider channel (24 KB against 10.4), which is exactly why its
# unbounded knowledge section survived so long: a top-10 that happens to miss the heavy
# entries passes every test. Recorded as MEASURED-NOT-FIXED by three sessions 2026-08-22.
# ---------------------------------------------------------------------------


def test_the_brief_bounds_its_knowledge_by_size_not_only_by_count() -> None:
    """One 392 KB entry used to take the whole response down, conventions included.

    The client truncates the WHOLE response, so a section bounded to 24 000 chars was
    protecting nothing while its neighbour in the same payload was bounded only by a count of
    ten. This asserts the property that was missing, not the constant.
    """
    from mcp_server.tools.enforcement import _fmt_brief
    from mcp_server.tools.response_budget import KNOWLEDGE_RESPONSE_BUDGET_CHARS

    out = _fmt_brief({
        "target_fqn": "p::file/x.py", "target_type": "File",
        "knowledge": [
            {"type": "note", "title": f"e{i}", "content": "z" * 5_000,
             "fqn": f"p::knowledge/note/e{i}"}
            for i in range(10)
        ],
        "conventions": [{"severity": "must", "name": "r", "description": "keep me"}],
    })

    assert len(out) < KNOWLEDGE_RESPONSE_BUDGET_CHARS + 4_000
    assert "keep me" in out, "a heavy knowledge section still evicts the conventions"
    assert "knowledge_omitted" in out


def test_an_omitted_brief_entry_carries_its_address_and_how_to_read_it() -> None:
    """A name with no reason is a name the reader cannot act on."""
    from mcp_server.tools.enforcement import _fmt_brief

    out = _fmt_brief({
        "target_fqn": "p::file/x.py", "target_type": "File",
        "knowledge": [
            {"type": "note", "title": "small", "content": "s", "fqn": "p::knowledge/note/s"},
            {"type": "decision", "title": "huge", "content": "z" * 200_000,
             "fqn": "p::knowledge/decision/h", "matched_by": ["provisional_until"]},
        ],
    })

    assert 'matched_by="provisional_until"' in out
    assert 'read_with="get_knowledge"' in out
    assert 'size_kb="195"' in out


def test_nothing_in_a_brief_is_ever_clipped() -> None:
    """Whole entries or named ones — there is no third state, on either surface."""
    from mcp_server.tools.enforcement import _fmt_brief

    body = "y" * 4_000
    out = _fmt_brief({
        "target_fqn": "p::file/x.py", "target_type": "File",
        "knowledge": [{"type": "note", "title": "t", "content": body,
                       "fqn": "p::knowledge/note/t"}],
    })

    assert body in out


def _payload(n_knowledge: int, body: int, n_conventions: int, conv_body: int) -> dict:
    return {
        "conventions": [
            {"severity": "must", "name": f"c{i}", "description": "c" * conv_body,
             "fqn": f"p::convention/c{i}"}
            for i in range(n_conventions)
        ],
        "knowledge": [
            {"type": "note", "title": f"entry number {i}", "content": "z" * body,
             "fqn": f"p::knowledge/note/n{i}", "matched_by": [f"file{i}.py"]}
            for i in range(n_knowledge)
        ],
    }


def _render(context: Channel, capsys: pytest.CaptureFixture[str],  # noqa: ARG001
            tmp_path: Path, payload: dict) -> str:  # noqa: ARG001
    return context.text(payload)


def test_the_whole_delivery_stays_under_the_cliff_not_just_its_knowledge(
    context: Channel, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The budget bounded one section while the client cuts the sum.

    Measured on a live payload for `domain/knowledge.py` before this gate existed: 11 079
    characters rendered against a cliff near 10 000 — knowledge bodies 4 830 (budgeted),
    conventions 2 909 (charged), OMISSION NOTICES 2 589 and problems 751 (neither). Naming
    nine omissions cost 2 589 characters, that carried the delivery over the cliff, and the
    client discarded the whole thing including the names.
    """
    for knowledge_count, body, conv_count, conv_body in (
        (10, 6_000, 2, 2_800),   # the live shape that overflowed
        (40, 3_000, 1, 1_000),   # many entries: the notices alone would blow the budget
        (3, 200, 4, 1_500),      # convention-heavy, knowledge cheap
        (1, 50, 0, 0),           # trivially small
    ):
        out = _render(context, capsys, tmp_path,
                      _payload(knowledge_count, body, conv_count, conv_body))
        assert len(out) <= context.HOOK_TOTAL_BUDGET_CHARS + 1, (
            f"{knowledge_count}x{body} + {conv_count}x{conv_body} rendered {len(out)}"
        )


def test_names_that_do_not_fit_are_counted_rather_than_dropped(
    context: Channel, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Trimming the names silently would rebuild the defect the names exist to prevent.

    Eighty entries, not forty: since KC-1.1 the middle tier prints a title and an address rather
    than a quote, so a name line is cheaper and forty of them fit the channel — the payload has to
    overflow the NAMES, or there is nothing left unnamed to count.
    """
    out = _render(context, capsys, tmp_path, _payload(80, 3_000, 1, 1_000))

    named = out.count("not shown here (")
    assert named, "nothing was named at all"
    assert "are not named" in out, "unnamed entries vanished without a word"
    tail = re.search(r"\[Knowledge\] (\d+) further entr", out)
    assert tail is not None, "the count line is missing"
    unnamed = int(tail.group(1))
    assert named + unnamed + out.count("\n  [Knowledge/") - named == 80 or unnamed > 0


def test_the_omission_path_is_exercised_at_all(
    context: Channel, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """f2's positive control, and the reason a day of green tests said nothing.

    Every existing test asserts that what fits is rendered — and that assertion passes
    identically on a working budget and on a dead one, because an empty omission list passes
    it too. This one requires the split to have HAPPENED: a payload far larger than the
    budget must leave something named.

    The entry COUNT is what does that, not the entry size. Ten 6 KB entries used to overflow
    because a 6 KB body could only be carried whole or named; since the middle tier takes any
    body at a quote's price, ten of them cost ten quotes (~5.6 KB) and fit comfortably. Forty of them do not
    — which is the same control, expressed in the unit that now decides.
    """
    out = _render(context, capsys, tmp_path, _payload(40, 6_000, 0, 0))

    assert "not shown here (" in out, "nothing was omitted from a 60 KB payload"


def test_a_payload_that_fits_names_nothing(
    context: Channel, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The control for the control: a small payload must arrive whole and unannotated."""
    out = _render(context, capsys, tmp_path, _payload(2, 300, 1, 400))

    assert "not shown here (" not in out
    assert "are not named" not in out


def test_the_line_announcing_the_unnamed_is_itself_inside_the_budget(
    context: Channel, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The third turn of one defect, which has now climbed two levels in this file.

    Rule 3 of the delivery decision reads "the budget covers the whole output, INCLUDING the
    omission list". It was broken once inside the rules section, then once for the output as
    a whole. The next place to break it is the line that reports the omissions — it is
    appended last, so it is the easiest thing to forget to charge. Raised by a4, who asked
    for a test rather than a reading of the code, because this file has already lost that
    argument twice.

    The payload is swept so that at least one shape lands where the tail is the last straw.
    """
    for entries in range(18, 34):
        out = _render(context, capsys, tmp_path, _payload(entries, 700, 1, 900))
        assert len(out) <= context.HOOK_TOTAL_BUDGET_CHARS + 1, (
            # Characters on both sides. It used to subtract a character budget from
            # `len(out.encode())`, so the one number a reader sees at the moment of failure
            # overstated the overflow by the delivery's whole non-ASCII weight.
            f"{entries} entries overflowed by "
            f"{len(out) - context.HOOK_TOTAL_BUDGET_CHARS} characters"
        )
        if "are not named" in out:
            # And the tail is genuinely the last line: nothing was appended after it unbudgeted.
            assert out.rstrip().endswith("reaches them.")


def test_a_dense_cyrillic_delivery_is_measured_in_the_units_the_channel_counts(
    context: Channel, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Why the ceiling is characters and not bytes.

    This docstring used to argue the opposite — "under a character ceiling the dense end would
    have an effective cliff near 7 700" — reasoned from a fixed 2 048-byte preview arriving as
    1 512 to 2 277 characters. Density is real and that is what the control below pins; the
    inference from it was wrong. Measured on 312 deliveries this client persisted: min CHARS
    10 011 (285 ASCII-like files) against 10 016 (10 dense ones), where min BYTES differ by
    2 800. The dense end does NOT hit the ceiling sooner, so the ceiling does not count bytes.

    Under a byte budget the same constant means two different things per file — ~9 400
    characters of English and ~6 300 of Russian at 9 500 bytes — which is the defect a byte
    budget was introduced to fix, pointing the other way. So this fixture, the densest thing
    the delivery path renders, is the case that would show a regression back to bytes: it would
    arrive about a third shorter than the budget allows.
    """
    payload = {
        "conventions": [{"severity": "must", "name": "c", "fqn": "p::convention/c",
                         "description": "Правило целиком по-русски. " * 60}],
        "knowledge": [
            {"type": "note", "title": f"Запись номер {i}",
             "content": "Тело записи на русском языке. " * 120,
             "fqn": f"p::knowledge/note/n{i}", "matched_by": [f"файл{i}.py"]}
            for i in range(12)
        ],
    }

    out = _render(context, capsys, tmp_path, payload)

    assert len(out) <= context.HOOK_TOTAL_BUDGET_CHARS + 1
    # The control that makes the assertion mean something: the fixture really is dense, so a
    # regression to a byte budget would show up here as a delivery a third shorter than it
    # needs to be. 1.15 is the same line the real measurement used to call a delivery "dense",
    # and the
    # rendered output is a MIX — Cyrillic bodies with ASCII omission lines and FQNs — which is
    # exactly what a real delivery looks like.
    ratio = len(out.encode()) / len(out)
    assert ratio > 1.15, f"fixture is not dense enough to test the point (ratio {ratio:.2f})"
