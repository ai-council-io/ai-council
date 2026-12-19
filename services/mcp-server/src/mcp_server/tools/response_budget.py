"""Bound a tool response by whole items, never by cutting one.

Convention delivery has a hard constraint: the MUST convention
``never-truncate-convention-text-when-delivering-it`` forbids clipping a rule's
body — "a convention is delivered in full or not at all". It also says the way to
shrink an oversized surface is RELEVANCE, not truncation.

That leaves a real problem the tools did not solve. ``list_conventions`` and
``check_conventions_before_editing`` emit full texts, and this project's rulebook
has grown past what a tool result can carry: measured 2026-07-27, 30 MUST
conventions rendered to ~71 KB and one `check_conventions_before_editing` call to
~77 KB. Both overflowed the client's tool-result cap, and the overflow artifact is
a single line of JSON — so the fallback ("read the saved file in chunks") does not
work either: there are no line boundaries to chunk on. Both the workspace mentor
and the worker hit this in the same session and had to fall back to `jq`/`grep`
guesswork; the mentor reported it verbatim as a tool failure.

So the budget here is not a nicety, it is what makes the tools usable at all. It
picks how many WHOLE items fit and reports the rest as an explicit, actionable
continuation — omission by relevance-ordered pagination, which the convention
permits, instead of a clipped body, which it forbids.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import TypeVar

T = TypeVar("T")

#: Character budget for the convention-bearing part of a tool response.
#:
#: Deliberately well under the observed overflow point (~70 KB) rather than just
#: under it: the cap is counted in the client's TOKENS, and convention prose with
#: code fences and non-ASCII runs fewer characters per token than plain English,
#: so a char budget close to the observed limit would still overflow for some
#: projects. ~24 KB is roughly 6-8k tokens — large enough that a normal
#: `check_conventions_before_editing` on two or three files returns complete,
#: small enough that no realistic rulebook can blow past the cap in one page.
CONVENTION_RESPONSE_BUDGET_CHARS = 24_000

#: Character budget for the knowledge-bearing part of a brief.
#:
#: The section that made the other budgets meaningless. `brief_me_on` carries conventions
#: bounded to 24 000 chars with an honest `<omitted>` block, and knowledge bounded only by a
#: COUNT — ten entries, whatever they weigh. Measured on this project: median body 3 630 B,
#: p90 8 276 B, **max 392 029 B**. A typical top-10 is ~36 KB of knowledge alone, past the
#: ceiling the same file treats as safe for conventions; at p90 it is ~83 KB.
#:
#: The client truncates the WHOLE response, so one heavy entry did not merely lose itself — it
#: took down the conventions that had been carefully fitted into their budget, together with
#: the `<omitted>` bookkeeping that was supposed to say what was missing. A per-section budget
#: is worth nothing unless every section of the same response is bounded, because the limit
#: being respected belongs to the client.
#:
#: Recorded as MEASURED-NOT-FIXED on 2026-08-22 by three sessions; fixed 2026-08-23. Half the
#: conventions budget, because a brief carries both and knowledge is the section with a pull
#: path: an entry named here is one `get_knowledge` away, while an omitted MUST is only a name.
KNOWLEDGE_RESPONSE_BUDGET_CHARS = 12_000

#: Character budget for a search page (`search_code`, `grep_code`).
#:
#: Same mechanism, same client-side cap, different surface — and the surface most
#: likely to return a lot, since a broad pattern over a large repository has no
#: natural size. Search rows are short and homogeneous, unlike convention prose, so
#: this bounds by whole rows for entity search and by whole per-file blocks for grep:
#: a clipped `<result>` or a `<file>` without its `</file>` is malformed XML, which
#: is strictly worse for the caller than a shorter page it can parse.
#:
#: Kept equal to the convention budget because the constraint being respected is the
#: client's, not the content's.
SEARCH_RESPONSE_BUDGET_CHARS = 24_000

# The dependency graph's share, set to the same figure as search for the same
# reason: both answer "show me what is around this" and a caller reads them the
# same way. Audit AF-107 — this surface was the one of fourteen taking a size
# argument that nothing bounded, so the number is new rather than inherited, and
# it is a starting point measured against real output (package level, depth 2, a
# real project: 60 nodes and 83 edges ≈ 9 KB) rather than a figure chosen to look
# generous.
GRAPH_RESPONSE_BUDGET_CHARS = 24_000

#: The architecture overview's share. Its size is set by the PROJECT, not by any argument, which is
#: exactly why AF-107 — whose population was "tools taking an `int` size argument" — never looked
#: at it: measured 2026-09-23 on Keycloak, 355 698 characters (1 954 patterns, 998 subsystem
#: members) that no client could take. Same figure as the graph for the same reason: both answer
#: "how is this organised" and are read once, whole.
ARCHITECTURE_RESPONSE_BUDGET_CHARS = 24_000

#: Whole explore_entity XML response, including its envelope and omission notices (AF-386).
ENTITY_RESPONSE_BUDGET_CHARS = 24_000

#: The requirement coverage report's share (`get_requirement_coverage`). Its size, too, is set by the
#: project: at ten times the largest spec measured (450 requirements, 1 520 test marks —
#: `tests/scale_profile.py`) its lists came to well over 100 000 characters. Same figure as the
#: overview, for the same client.
REQUIREMENT_COVERAGE_RESPONSE_BUDGET_CHARS = 24_000

#: How much of one TICKET's answer the change history may take, in characters.
#:
#: A ticket has two parts with different lifetimes: what it IS (subject, status, description)
#: and what HAPPENED to it (journals). The first is bounded by how much somebody typed once;
#: the second grows for years — prod ticket #10542 rendered 66 957 characters, three times the
#: budget every other tool here holds itself to, and nothing said so.
#:
#: Characters rather than tokens, because this is a bound on ONE section inside an answer whose
#: whole is estimated in tokens by `estimate_tokens`. The number is deliberately well under
#: `RESPONSE_TOKEN_BUDGET`'s worth: the head, the attachments and the notice are charged to
#: nobody here, exactly as this project's own measurement warns about, so the history's share
#: leaves room for them rather than claiming the page.
TICKET_HISTORY_BUDGET_CHARS = 12_000

#: Token budget for a WHOLE tool response, not for one section of it.
#:
#: Every budget above counts CHARACTERS and bounds ONE section. The client counts TOKENS and caps
#: the whole result — measured on this project 2026-09-17: `check_conventions_before_editing`
#: rendered 107 000 characters, because only the rule bodies were ever budgeted and the per-path
#: problem blocks (~3 200 characters a path) were charged to nobody.
#:
#: 20 000 is 80 % of the client's default `MAX_MCP_OUTPUT_TOKENS` (25 000). The remaining fifth is
#: not slack: the estimator below is calibrated against a PROXY tokenizer, so the budget carries
#: the part of the safety that the estimator's own margin cannot.
RESPONSE_TOKEN_BUDGET = 20_000

#: Characters per token, by script. Both are FLOORS on density, not averages — see below.
#:
#: Calibrated once against `tests/unit/test_mcp_server/fixtures/token_counts.json`: 26 samples of
#: this project's own text with real counts from `tiktoken` cl100k_base
#: (`scripts/dev/record_token_counts.py`). Measured densities, characters per token:
#:
#:     English convention prose      4.08 - 4.73
#:     XML envelope                  3.35
#:     Russian knowledge prose       2.38 - 3.24
#:     FQN-dense render              2.26     <- the binding case
#:
#: **The obvious constants are wrong in the one direction that matters.** 4 characters per token
#: for Latin — the figure this project used for telemetry estimates and the one the plan for this
#: work named — under-counts the FQN-dense render by 44 %, and an under-count is what lets an
#: assembled response cross the cap and come back as a single unparseable line, taking the
#: bookkeeping about what was omitted with it.
#:
#: ## What this costs, stated rather than discovered later
#:
#: A per-character model cannot separate prose from identifiers, and the two differ twofold. Held
#: to "never below", the constants must fit the densest case, so English prose is estimated at
#: about **twice** its real cost and a response made of English rule bodies uses roughly half the
#: capacity it could. That is the deliberate trade: an over-estimate defers rules to a follow-up
#: call and says so; an under-estimate destroys the answer.
LATIN_CHARS_PER_TOKEN = 2.0
OTHER_CHARS_PER_TOKEN = 1.8


def estimate_tokens(text: str) -> int:
    """Upper-bound estimate of what ``text`` costs the client, in tokens.

    Never returns fewer tokens than the recorded corpus really costs — that property is the whole
    point and it is pinned by `test_the_token_estimate_is_never_below_the_real_count.py`, which
    runs against measured counts rather than against this arithmetic.

    ## What it does NOT do

    It cannot tell prose from identifiers, so it over-estimates English by about twofold (see the
    constants above). And it is calibrated against cl100k_base, which is NOT the tokenizer doing
    the capping — the client's is not public. The margin over the recorded counts, not the proxy,
    is what makes the bound safe.
    """
    if not text:
        return 0
    latin = sum(1 for ch in text if ord(ch) < 128)
    other = len(text) - latin
    return math.ceil(latin / LATIN_CHARS_PER_TOKEN + other / OTHER_CHARS_PER_TOKEN)


#: Severity order for relevance: a budget cut must never drop a MUST while
#: keeping a note. Unknown severities sort last.
_SEVERITY_RANK = {"must": 0, "should": 1, "note": 2}


def severity_rank(severity: str) -> int:
    """Sort key placing ``must`` first, then ``should``, then ``note``."""
    return _SEVERITY_RANK.get((severity or "").lower(), len(_SEVERITY_RANK))


def by_severity(items: Sequence[T], severity_of: Callable[[T], str]) -> list[T]:
    """Stable-sort ``items`` most-binding-first, so a budget cut sheds the least
    binding rules. Stable so the caller's own ordering survives within a tier."""
    return sorted(items, key=lambda item: severity_rank(severity_of(item)))


def share_budget(costs: Sequence[int], budget: int) -> list[int]:
    """Split ``budget`` between sections asking for ``costs``, max-min fair.

    Returns one allowance per section, in the order given, summing to at most
    ``budget``. A section that wants less than its equal share takes only what it
    wants and the surplus rolls to the sections still short — so on the ordinary
    report, where one axis is enormous and the rest are a few rows each, the big one
    ends up with nearly the whole page, which is how a single-axis budget behaved.
    What changes is the case that single-axis budgeting got wrong: when several
    sections are all oversized, none of them can take the page from the others.

    ## Why a share rather than a per-section constant

    Constants were tried and are what produced the defect, on the curation report (removed
    with the curator, KC-2.21): it bounded its clusters at 24 000 characters and every other
    axis by a ROW COUNT chosen for that axis alone. Measured with rows the length the live
    base produced, four of those "already bounded" axes came to 26 071 characters — more
    than the whole page — and nobody could see it, because each cap was reasonable on its
    own. Row caps cannot compose, because a row's cost is not a row's count.

    A share composes by construction: add a section and every existing one gives up a
    little, rather than the page growing by whatever the newcomer's cap allows.

    ## Why the shares are EQUAL, which is a decision and not a default (AF-109)

    Max-min gives every hungry section the same allowance. The project has no measured
    "value of a section to the reader", so the honest options are a weight nobody measured
    or equal shares with the reason written down. Inventing an order would replace an
    unmeasured number with a different unmeasured number — the same decision taken twice,
    which `ai_council_shared.retrieval_floors` warns about for its own thresholds.

    This becomes wrong the day the product measures what a section is worth to its reader.
    Then weight the shares by that and delete this section.
    """
    allowance = [0] * len(costs)
    remaining = max(0, budget)
    short = [i for i, cost in enumerate(costs) if cost > 0]
    while short and remaining > 0:
        share = remaining // len(short)
        if share == 0:
            break
        still_short = []
        for i in short:
            take = min(costs[i] - allowance[i], share)
            allowance[i] += take
            remaining -= take
            if allowance[i] < costs[i]:
                still_short.append(i)
        short = still_short
    return allowance


def take_within_budget(
    items: Sequence[T],
    size_of: Callable[[T], int],
    budget: int = CONVENTION_RESPONSE_BUDGET_CHARS,
) -> tuple[list[T], int]:
    """Take whole ``items`` while they fit in ``budget``.

    Returns ``(taken, omitted_count)``. An item is taken in full or not at all —
    nothing is ever clipped.

    The FIRST item is always taken even when it alone exceeds the budget: a single
    convention longer than the budget must still be delivered whole (truncating it
    is exactly what the convention forbids), and returning an empty page for it
    would silently hide a MUST rule. Overshooting by one oversized item is the
    lesser evil, and the caller reports what was omitted either way.
    """
    if not items:
        return [], 0
    taken: list[T] = []
    used = 0
    for item in items:
        cost = max(0, size_of(item))
        if taken and used + cost > budget:
            break
        taken.append(item)
        used += cost
    return taken, len(items) - len(taken)


def take_within_share(rows: Sequence[str], share: int) -> tuple[list[str], int]:
    """Take whole rendered ``rows`` while they fit in one section's ``share`` of a page.

    Returns ``(taken, omitted_count)``; each row costs its length plus the newline that joins
    it to the page.

    What it does NOT do, unlike `take_within_budget`: force an oversized first row through. That
    exception exists so a single convention is never hidden by its own size. A share is different —
    it is what `share_budget` promised the OTHER sections of the same page, so a row taken past it
    spends their allowance and the page overshoots by exactly the amount the division was there to
    prevent. A share of zero therefore keeps nothing, and the caller names what it left out.
    """
    if not rows or len(rows[0]) + 1 > share:
        # `take_within_budget` would force this first row in; here it simply does not fit.
        return [], len(rows)
    return take_within_budget(rows, size_of=lambda row: len(row) + 1, budget=share)
