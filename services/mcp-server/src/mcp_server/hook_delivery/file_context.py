"""What a hook delivers about one file before a Read or an edit: its rules, the knowledge about it,
its problems and the files that change with it — one text, within its channel.

What it does NOT do: fetch, record or place anything. The route (`route.answer_file_context`) hands
it the gateway's `context-for-path` answer, the person's limits (ADR-149, `under_limits`) and what
only the hook knows — the channel's ceilings, what the reader's window already holds. The hook records what this
render returns — the rules it delivered, the entries it showed, the person's receipt, the render
report — only once the text has reached the reader (ADR-205): this code cannot know whether the
text is printed beside the call, queued for the next one, or lost. The hooks have it rendered here
since HK-1.2 (`knowledge/decision/fa754e2de88f4a64bdbbf62319d6b518`); why each ceiling and tier is
what it is: `knowledge/note/f722c0bae1304452bf1002dc2aa2b858`.

A rule arrives whole or not at all, and a rule held back leaves nothing behind
(`a-convention-arrives-whole-or-is-not-made-to-look-like-one`). An entry not shown whole is named
with its address — or counted, when even its name does not fit.
"""

from __future__ import annotations

import dataclasses
import hashlib
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ai_council_shared.hook_events import HookEvent
from ai_council_shared.knowledge_redelivery import delivery_key

from mcp_server.hook_delivery.person_limits import DeliveryFacts, DeliveryLimits
from mcp_server.tools.formatters import HISTORY_MARK, inherited_sentence, review_marks, uncommitted_sentence
from mcp_server.tools.line_marks import unmeasured_sentence
from mcp_server.tools.response_budget import KNOWLEDGE_RESPONSE_BUDGET_CHARS
from mcp_server.tools.revision_marks import conflict_sentence

_UUID_PREFIX_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}::")

#: The channel's ceiling when the caller names none: `additionalContext` evicts a hook's output
#: whole near 10 000 characters. The hook renders for its wide queue channel and says so.
HOOK_DELIVERY_BUDGET_CHARS = 8_000

#: The whole render's ceiling on that narrow channel: a margin under the cliff for what is charged
#: beside the knowledge bodies. A caller that names its channel's ceiling makes it this one too.
HOOK_TOTAL_BUDGET_CHARS = 9_000

#: The middle tier's PRICE: what a quote of the opening would cost. Nothing prints the quote since
#: KC-1.1 — the tier is named by title and address — but the allocation still charges it, so the
#: entries that arrive whole are the ones the stand measured.
QUOTE_CHARS = 320
QUOTE_OVERHEAD = 96

#: What naming one entry costs — anchor, size and the `get_knowledge` address.
NAME_LINE_CHARS = 140

#: What marks a quote that is not the whole body.
CLIP_MARK = "…"

#: The name tier's marker, which the delivery instrument reads (`delivery_audit.NAMED_MARK`).
NAMED_MARK = "— not shown here ("

#: How long a rule this reader already holds waits before it is repeated (the owner's decision of
#: 2026-09-17: a rule given to THIS reader repeats at most once per window).
CONVENTION_REDELIVERY_MINUTES = 20

#: The smallest knowledge section worth sending under a person's limit: below it the header and
#: the tail line alone would not fit beside a single name, so the section is left out whole.
KNOWLEDGE_SECTION_FLOOR = 600

#: Set aside from a limited knowledge section for its header line before bodies are priced.
KNOWLEDGE_HEADER_RESERVE = 500

#: How many entries the person's receipt names before it counts the rest.
RECEIPT_TITLES = 5

#: The event the render report files (the hook program's `knowledge-render-report` posts it at Stop).
RENDER_REPORT_EVENT_TYPE = HookEvent.KNOWLEDGE_RENDERED.value

_SEVERITY_RANK = {"must": 0, "should": 1, "note": 2}


#: The query parameter that carries the person's redelivery window to `context-for-path` (ADR-157).
REDELIVERY_WINDOW_PARAM = "redelivery_window_minutes"


@dataclass(frozen=True)
class PersonLimits:
    """A person's caps from Profile → Context delivery (ADR-149), as `under_limits` computes them
    for this session. ``None`` is no cap."""

    conventions: int | None = None
    knowledge: int | None = None
    #: What is LEFT of the session's total; ``0`` means it is spent.
    total_left: int | None = None


@dataclass(frozen=True)
class ReaderWindow:
    """What the reader's window already holds, as its hook recorded it."""

    #: Rule key (`convention_key`) → seconds since it was last delivered to this reader.
    conventions: Mapping[str, int] = field(default_factory=dict)
    #: Full fqns this reader was shown, in any form, since its context was last compacted (ADR-157).
    knowledge: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ReportAddress:
    """Whose render this is, for the render report: a report naming no session is an orphan row."""

    session_id: str
    project_id: str


@dataclass(frozen=True)
class FileContextRequest:
    """What the caller knows and the server does not: its channel and its reader."""

    budget: int = HOOK_DELIVERY_BUDGET_CHARS
    total: int = HOOK_TOTAL_BUDGET_CHARS
    #: Knowledge's own share — the pull path's, because knowledge has a pull path and rules do not.
    knowledge_budget: int = KNOWLEDGE_RESPONSE_BUDGET_CHARS
    #: The channel beside the call (``None``: render for one channel only). Names fill what is
    #: left of it rather than pushing a delivery that fits it into the queue (ADR-157).
    inline: int | None = None
    limits: PersonLimits = field(default_factory=PersonLimits)
    #: ``None``: the reader could not be named — every rule is delivered and none is recorded.
    window: ReaderWindow | None = None
    convention_window_minutes: int = CONVENTION_REDELIVERY_MINUTES
    #: The place as the person sees it, for their receipt.
    place: str = ""
    reader: ReportAddress | None = None


@dataclass(frozen=True)
class FileContextRender:
    """``text`` empty means nothing to say, and then nothing else is to be recorded either."""

    text: str
    #: The rules delivering ``text`` records for this reader (`convention_key`).
    convention_keys: list[str]
    #: Every entry ``text`` shows, in any form, with the key of the version shown WHOLE (or None).
    shown: list[tuple[str, str | None]]
    #: The person's line about it; "" when nothing new was sent.
    receipt: str
    #: The render report's whole POST body, or None when there is nothing to report.
    report: dict[str, Any] | None

    def to_wire(self) -> dict[str, object]:
        """The route's JSON answer."""
        return {
            "text": self.text,
            "convention_keys": self.convention_keys,
            "knowledge_shown": [list(row) for row in self.shown],
            "receipt": self.receipt,
            "report": self.report,
        }


SILENT = FileContextRender(text="", convention_keys=[], shown=[], receipt="", report=None)


def request_from_wire(body: object) -> tuple[str, FileContextRequest]:
    """The project and the request a hook's JSON body names; a malformed body raises, naming the field.

    A body naming its channel (``budget_chars``) makes that the whole render's ceiling too; one
    naming none is rendered for the narrow channel. The person's limits are not the body's to name:
    the route reads them (`under_limits`).
    """
    if not isinstance(body, dict):
        raise TypeError("the body must be a JSON object")
    project = str(body.get("project") or "").strip()
    if not project:
        raise ValueError("missing required field: project")
    budget = body.get("budget_chars")
    if budget is not None and (not _is_count(budget) or budget == 0):
        raise ValueError("budget_chars must be a positive integer")
    inline = body.get("inline_chars")
    if inline is not None and not _is_count(inline):
        raise ValueError("inline_chars must be a non-negative integer or null")
    place = body.get("place", "")
    if not isinstance(place, str):
        raise ValueError("place must be a string")
    channel = {} if budget is None else {"budget": budget, "total": budget}
    return project, FileContextRequest(
        **channel, inline=inline, window=_window(body.get("window")), place=place,
    )


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _window(value: object) -> ReaderWindow | None:
    if value is None:
        return None
    held = value if isinstance(value, dict) else {}
    rules, shown = held.get("conventions", {}), held.get("knowledge", [])
    if not isinstance(value, dict) or not isinstance(rules, dict) or not isinstance(shown, list):
        raise ValueError("window must carry conventions (key → seconds) and knowledge (a list of fqns)")
    if not all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in rules.items()):
        raise ValueError("window.conventions must map rule keys to whole seconds")
    if not all(isinstance(f, str) for f in shown):
        raise ValueError("window.knowledge must list fqns")
    return ReaderWindow(conventions=rules, knowledge=frozenset(f for f in shown if f))


@dataclass(frozen=True)
class LimitedFileContext:
    """A request under the person's limits, and what the hook is told about them beside the render."""

    request: FileContextRequest
    facts: DeliveryFacts
    #: The person's redelivery window (ADR-157); ``None``: the installation's.
    window_minutes: int | None

    def context_query(self, hook_query: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """The hook's `context-for-path` query as written, with the person's window instead of any
        the query named: the window is the person's setting, and only the server reads it now."""
        query = [(k, v) for k, v in hook_query if k != REDELIVERY_WINDOW_PARAM]
        if self.window_minutes is not None:
            query.append((REDELIVERY_WINDOW_PARAM, str(self.window_minutes)))
        return query

    def answer(self, ctx: Mapping[str, Any], reader: ReportAddress) -> dict[str, object]:
        """The route's JSON answer: the render for ``reader``, then the facts. A spent session renders
        nothing whatever ``ctx`` holds (`render_file_context` reads ``total_left``), so the route
        does not even ask the gateway for it."""
        rendered = render_file_context(ctx, dataclasses.replace(self.request, reader=reader))
        return {**rendered.to_wire(), **self.facts.to_wire()}


def under_limits(request: FileContextRequest, limits: DeliveryLimits, spent: int) -> LimitedFileContext:
    """``request`` as the person's ``limits`` leave it, after the session was handed ``spent`` characters."""
    person = PersonLimits(
        conventions=limits.cap("file_conventions", spent), knowledge=limits.cap("file_knowledge", spent),
        total_left=limits.left(spent),
    )
    return LimitedFileContext(request=dataclasses.replace(request, limits=person), facts=limits.facts(spent),
                              window_minutes=limits.redelivery_window_minutes)


# ---------------------------------------------------------------------------------------------
# The render


def render_file_context(ctx: Mapping[str, Any], request: FileContextRequest) -> FileContextRender:
    """Render the gateway's answer about one file for the channel and reader ``request`` describes."""
    if request.limits.total_left == 0:
        # The session has spent what the person allowed; the hook says so, once, not on every file.
        return SILENT
    rules = _rules_for(ctx, request)
    if not rules.conventions and not rules.notice and not _anything_else(ctx):
        return SILENT
    head = _head_line(ctx)
    parts = [head] if head else []
    parts.extend(_convention_line(c) for c in rules.conventions)
    if rules.notice:
        parts.append(rules.notice)
    section = _knowledge_section(ctx, request, parts)
    trailing = _trailing_lines(ctx.get("smells", []), ctx.get("findings", []), ctx.get("co_change", []))
    parts.extend(trailing)
    _place_the_names(section, parts, request)
    if not parts or not _within_the_total(parts, [*trailing, head], request.limits.total_left):
        return SILENT
    return _accounted(section, "\n".join(parts), rules.keys, str(ctx.get("delivery_id") or ""), request)


@dataclass(frozen=True)
class _Rules:
    conventions: list[Any]
    keys: list[str]
    notice: str


def _rules_for(ctx: Mapping[str, Any], request: FileContextRequest) -> _Rules:
    """The file's rules this reader gets now, the keys delivering them records, and the limit's line."""
    conventions, keys = _conventions_to_deliver(_one_per_name(ctx.get("conventions", [])), request)
    total_left = request.limits.total_left
    head = _head_line(ctx)
    head_cost = _weight(head) if head else 0
    cap = _smaller(request.limits.conventions, None if total_left is None else max(0, total_left - head_cost))
    notice = ""
    if cap is not None:
        conventions, _dropped, notice = _conventions_within(conventions, cap)
        # Only what is SHOWN may be recorded: a rule the limit left out, filed as read, would be
        # held back from this reader for the whole window.
        if keys:
            keys = [convention_key(c) for c in conventions]
    return _Rules(conventions=conventions, keys=keys, notice=notice)


def _one_per_name(conventions: list[Any]) -> list[Any]:
    """One full text per convention per response: a duplicate name is dropped."""
    seen: set[str] = set()
    kept = []
    for c in conventions:
        name = c.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        kept.append(c)
    return kept


def _anything_else(ctx: Mapping[str, Any]) -> bool:
    """Whether the answer carries anything but rules. An architecture group alone is not a delivery."""
    return bool(
        ctx.get("summary") or ctx.get("smells", []) or ctx.get("findings", [])
        or list(ctx.get("knowledge", [])) or ctx.get("co_change", []) or _withheld(ctx)[1],
    )


def _withheld(ctx: Mapping[str, Any]) -> tuple[list[Any], int]:
    """The entries graph-service held back because this reader holds them, and how many: the larger
    of the envelope's count and its rows, since an older server sends only the count."""
    rows = [r for r in (ctx.get("withheld") or []) if isinstance(r, dict)]
    return rows, max(len(rows), max(0, int(ctx.get("withheld_knowledge") or 0)))


def _head_line(ctx: Mapping[str, Any]) -> str:
    group = ctx.get("architecture_group")
    return ctx.get("summary") or (f"Architecture: {group}" if group else "")


def _within_the_total(parts: list[str], yielding: list[str], total_left: int | None) -> bool:
    """Bound the whole render by what is left of the session's total: the short trailing lines
    yield first, then the head. False when it still does not fit."""
    if total_left is None:
        return True
    for line in yielding:
        if len("\n".join(parts)) <= total_left:
            break
        if line and line in parts:
            parts.remove(line)
    return bool(parts) and len("\n".join(parts)) <= total_left


def _weight(line: str) -> int:
    """What one rendered line costs the channel: its CHARACTERS plus the newline joining it."""
    return len(line) + 1


def _smaller(*caps: int | None) -> int | None:
    present = [c for c in caps if c is not None]
    return min(present) if present else None


def _short_fqn(fqn: str) -> str:
    """Strip project UUID prefix: 'uuid::convention/slug' -> 'convention/slug'."""
    return _UUID_PREFIX_RE.sub("", fqn) if fqn else ""


# ---------------------------------------------------------------------------------------------
# Rules


def convention_key(convention: Mapping[str, Any]) -> str:
    """Identity of an OBLIGATION: its address and its text together, so a rewritten rule is new."""
    fqn = str(convention.get("fqn") or convention.get("name") or "")
    body = str(convention.get("description") or "")
    return hashlib.sha256(f"{fqn}\n{body}".encode()).hexdigest()[:32]


def _conventions_to_deliver(conventions: list[Any], request: FileContextRequest) -> tuple[list[Any], list[str]]:
    """What this reader gets now — every rule it was not given inside the window — and the keys
    that delivery would record. A reader nobody could name gets every rule and records none."""
    if request.window is None:
        return conventions, []
    window = request.convention_window_minutes * 60
    deliver: list[Any] = []
    keys: list[str] = []
    for convention in conventions:
        key = convention_key(convention)
        age = request.window.conventions.get(key)
        if age is not None and age < window:
            continue
        deliver.append(convention)
        keys.append(key)
    return deliver, keys


def _conventions_within(conventions: list[Any], cap: int) -> tuple[list[Any], list[Any], str]:
    """Whole rules, strongest first, until the person's cap — and one line for the rest. The line
    carries no rule's name or severity and points at the tool that returns the rest."""
    ranked = sorted(
        conventions, key=lambda c: _SEVERITY_RANK.get(str(c.get("severity", "should")).lower(), 9),
    )
    if cap <= 0:
        return [], ranked, ""
    reserve = _weight(_rules_notice(ranked, cap))
    if reserve > cap:
        return [], ranked, ""
    spent = reserve
    admitted: list[Any] = []
    dropped: list[Any] = []
    for convention in ranked:
        cost = _weight(_convention_line(convention))
        if spent + cost <= cap:
            spent += cost
            admitted.append(convention)
        else:
            dropped.append(convention)
    return admitted, dropped, _rules_notice(dropped, cap) if dropped else ""


def _rules_notice(dropped: list[Any], cap: int) -> str:
    musts = sum(1 for c in dropped if str(c.get("severity", "")).lower() == "must")
    return (
        f"  !! {len(dropped)} more rules for this file ({musts} MUST) were not delivered: "
        f"your Context delivery limit ({cap} chars, Profile) holds fewer. Names are not "
        f"listed. check_conventions_before_editing(paths=[...]) returns them."
    )


def _convention_line(convention: Mapping[str, Any]) -> str:
    sev = convention.get("severity", "should").upper()
    desc = convention.get("description", "") or convention.get("name", "")
    fqn = _short_fqn(convention.get("fqn", ""))
    fqn_tag = f" ({fqn})" if fqn else ""
    return f"  [{sev}] {desc}{fqn_tag}"


# ---------------------------------------------------------------------------------------------
# Knowledge: the tiers


def _clipped_opening(body: str) -> str:
    """The opening cut INSIDE its first line, for a body the line rule cannot cut: the last word
    boundary in the final quarter of the room, or the hard cut when there is none."""
    opening = body.lstrip("\n")
    first = opening.split("\n", 1)[0]
    room = QUOTE_CHARS - len(CLIP_MARK)
    cut = first[:room]
    space = cut.rfind(" ")
    if space >= room - room // 4:
        cut = cut[:space]
    return cut.rstrip() + CLIP_MARK


def _quote(body: str) -> str:
    """The opening of ``body``, verbatim, at most `QUOTE_CHARS`, cut on a line boundary if one fits.

    Since KC-1.1 its length prices the middle tier and its text reaches no reader. It does not
    check whether the body revokes the opening it quotes, does not promise the cut lands between
    sentences, does not balance what it cuts through, and does not rank.
    """
    if not body:
        return ""
    room = QUOTE_CHARS - len(CLIP_MARK)
    kept: list[str] = []
    used = 0
    for line in body.splitlines():
        cost = len(line) + (1 if kept else 0)
        if used + cost > room:
            break
        kept.append(line)
        used += cost
    quote = "\n".join(kept)
    # Judge the TEXT, not the number of lines: a leading blank line is kept at no cost.
    if not quote.strip():
        return _clipped_opening(body)
    complete = body.startswith(quote) and not body[len(quote):].strip()
    return quote if complete else quote.rstrip() + CLIP_MARK


@dataclass
class _Allocation:
    budget: int
    tier: list[str]
    cost: list[int]
    running: int = 0

    def raise_to(self, tier: str, candidates: list[int], price: Callable[[int], int]) -> None:
        """Offer what is left to each candidate in rank order; one too big is passed over."""
        for i in candidates:
            upgraded = price(i)
            if self.running - self.cost[i] + upgraded <= self.budget:
                self.running += upgraded - self.cost[i]
                self.cost[i], self.tier[i] = upgraded, tier


def _by_tier(entries: list[Any], budget: int) -> tuple[list[Any], list[Any], list[Any]]:
    """Split knowledge into (whole, middle, named), in the order it arrived.

    Every candidate starts named; as many as fit are raised to the middle tier, then as many of
    those as still fit to the whole body. Rank buys first refusal, not a body. A name is charged to
    the delivery (`_omissions_that_fit`), not to this budget: charging it here as well would leave
    a hot file sixty names and no content. An entry with no readable body is never raised: a
    heading over nothing would read as an entry delivered whole.
    """
    quotes = [_quote(str(e.get("content") or "")) for e in entries]
    upgradable = [i for i, entry in enumerate(entries) if str(entry.get("content") or "").strip()]
    plan = _Allocation(budget=budget, tier=["name"] * len(entries), cost=[0] * len(entries))
    plan.raise_to("quote", upgradable, lambda i: _name_cost(entries[i]) + len(quotes[i]) + QUOTE_OVERHEAD)
    plan.raise_to("whole", upgradable, lambda i: _body_cost(entries[i]))
    whole = [e for i, e in enumerate(entries) if plan.tier[i] == "whole"]
    quoted = [(e, quotes[i]) for i, e in enumerate(entries) if plan.tier[i] == "quote"]
    named = [e for i, e in enumerate(entries) if plan.tier[i] == "name"]
    return whole, quoted, named


def _name_cost(entry: Mapping[str, Any]) -> int:
    return len(str(entry.get("title") or "")) + NAME_LINE_CHARS


def _body_cost(entry: Mapping[str, Any]) -> int:
    return len(str(entry.get("content") or "")) + len(str(entry.get("title") or ""))


def _is_history(entry: Mapping[str, Any]) -> bool:
    """Whether a ticket's distillation wrote this entry: graph-service puts `history` beside it (R-KR-47)."""
    return isinstance(entry.get("history"), dict)


def _set_histories_aside(knowledge: list[Any], tiers: tuple[list[Any], list[Any], list[Any]]) -> tuple[
    list[Any], list[Any], list[Any], list[Any],
]:
    """CD-1: the tiers, every ticket history taken out of them AFTER the allocation (the room it was
    priced at is not given to another body), and the histories, counted on one line."""
    whole, middle, omitted = tiers
    return (
        [k for k in whole if not _is_history(k)],
        [(k, quote) for k, quote in middle if not _is_history(k)],
        [k for k in omitted if not _is_history(k)],
        [k for k in knowledge if _is_history(k)],
    )


# ---------------------------------------------------------------------------------------------
# Knowledge: the section


@dataclass
class _Section:
    """The knowledge section as decided: its tiers, its header's arithmetic and its name lines."""

    cap: int | None = None
    whole: list[Any] = field(default_factory=list)
    #: The middle tier, named by title and address (KC-1.1).
    titled: list[Any] = field(default_factory=list)
    omitted: list[Any] = field(default_factory=list)
    #: Stand-ins the reader was already shown in this window (KC-0.1): counted, not repeated.
    repeated: list[Any] = field(default_factory=list)
    histories: list[Any] = field(default_factory=list)
    #: Everything a person's limit left out of the section entirely.
    dropped: list[Any] = field(default_factory=list)
    #: Withheld rows whose address this reader has NOT been shown in this conversation (ADR-157).
    fresh_rows: list[Any] = field(default_factory=list)
    held_known: int = 0
    total: int = 0
    withheld: int = 0
    rest: str = ""
    #: Where the header goes; None: there is no knowledge section and no header to pay for.
    header_at: int | None = None
    body_cost: int = 0
    #: How many of the name lines the channel could not afford (`_place_the_names`).
    unnamed: int = 0
    omission_lines: list[str] = field(default_factory=list)
    #: Held addresses, priced after the omissions and yielding first.
    held_lines: list[str] = field(default_factory=list)

    def header(self, unnamed: int) -> str:
        """The split, which is not knowable until the names below have been priced."""
        dropped = f" {unnamed} could not be named for space." if unnamed else ""
        kept = len(self.omission_lines) + len(self.held_lines) - unnamed
        named_omitted = min(kept, len(self.omission_lines))
        again = (
            f" {len(self.repeated)} more were shown to you earlier in this conversation only in part"
            " and are not repeated here."
            if self.repeated else ""
        )
        return (
            f"  Knowledge: {self.total} entries apply here"
            f" — {len(self.whole)} in full,"
            f" {len(self.titled) + named_omitted} named below."
            + dropped + self._held_clause(kept - named_omitted) + again
            + _histories_told(self.histories) + self.rest
        )

    def _held_clause(self, named_held: int) -> str:
        if not self.withheld:
            return ""
        held = f" {self.withheld} of them were delivered to this session earlier"
        if not named_held:
            return held + " and are not repeated here."
        if self.held_known:
            return held + "; the ones not already shown to you in this conversation are addressed below."
        return held + " and are addressed below."


def _knowledge_section(ctx: Mapping[str, Any], request: FileContextRequest, parts: list[str]) -> _Section:
    """Decide the knowledge section and append its header's place and its bodies to ``parts``.

    The section — header, bodies, names and addresses together — stays within knowledge's own
    budget (ADR-157), narrowed by a person's limit and by what is left of the session's total.
    """
    knowledge = list(ctx.get("knowledge", []))
    withheld_rows, withheld = _withheld(ctx)
    section = _Section(cap=_section_cap(request, parts))
    if section.cap is not None and section.cap < KNOWLEDGE_SECTION_FLOOR:
        # Too little left to carry even the account of what applies: left out whole.
        section.dropped = [*knowledge]
        return section
    if not (knowledge or withheld):
        return section
    shown = request.window.knowledge if request.window is not None else frozenset()
    _tier_the_section(section, knowledge, request, sum(len(p) + 1 for p in parts), shown)
    _count_the_section(section, ctx, len(knowledge), withheld)
    section.header_at = len(parts)
    replaced = [r for r in (ctx.get("replaced_approach") or []) if isinstance(r, dict)]
    parts.extend(_section_body(section, replaced))
    section.body_cost = sum(_weight(p) for p in parts[section.header_at:])
    section.omission_lines = [_omission_line(k) for k in section.omitted]
    _address_the_held(section, withheld_rows, shown)
    return section


def _section_cap(request: FileContextRequest, parts: list[str]) -> int | None:
    """Knowledge's own budget, narrowed by the person's limit and by what is left of the session's
    total after the lines above."""
    total_left = request.limits.total_left
    return _smaller(
        request.limits.knowledge,
        None if total_left is None else max(0, total_left - sum(_weight(p) for p in parts)),
        request.knowledge_budget,
    )


def _address_the_held(section: _Section, withheld_rows: list[Any], shown: frozenset[str]) -> None:
    """The addresses of what this session already holds — only for what this reader has NOT been
    shown since its context was last compacted (ADR-157): the address is the road back after a
    compaction. A row whose entry is missing from `shown` means the two ledgers disagree, and the
    address is then the honest answer."""
    section.fresh_rows = [w for w in withheld_rows if str(w.get("fqn") or "") not in shown]
    section.held_known = len(withheld_rows) - len(section.fresh_rows)
    section.held_lines = [_held_line(w) for w in section.fresh_rows]


def _tier_the_section(
    section: _Section, knowledge: list[Any], request: FileContextRequest, spent: int, shown: frozenset[str],
) -> None:
    """The tiers, priced against what the sections above already spent; a stand-in the reader was
    already shown in this window is not repeated (KC-0.1) — it still comes WHOLE when it fits."""
    budget = min(request.knowledge_budget, request.budget - spent)
    if section.cap is not None:
        budget = min(budget, max(0, section.cap - KNOWLEDGE_HEADER_RESERVE))
    whole, middle, omitted, histories = _set_histories_aside(knowledge, _by_tier(knowledge, budget))
    section.whole, section.histories = whole, histories
    section.repeated = [k for k, _ in middle if str(k.get("fqn") or "") in shown]
    section.repeated += [k for k in omitted if str(k.get("fqn") or "") in shown]
    section.titled = [k for k, _ in middle if str(k.get("fqn") or "") not in shown]
    section.omitted = [k for k in omitted if str(k.get("fqn") or "") not in shown]


def _count_the_section(section: _Section, ctx: Mapping[str, Any], arrived: int, withheld: int) -> None:
    """How many entries apply, and the clause for the ones that matched and never reached this hook.

    The count is the largest of the envelope's, the rows' and what arrived plus what was withheld:
    an older server sends only the rows, and the floor understates rather than invents.
    """
    on_rows = max((int(k.get("candidates") or 0) for k in ctx.get("knowledge", [])), default=0)
    total = max(int(ctx.get("knowledge_candidates") or 0), on_rows, arrived + withheld)
    unsent = total - arrived - withheld
    section.total, section.withheld = total, withheld
    section.rest = (
        f" {unsent} more matched and were not sent to this hook —"
        f" list_knowledge(name_match=...) or brief_me_on(...) reaches them."
        if unsent else ""
    )


def _section_body(section: _Section, replaced: list[Any]) -> list[str]:
    """The section's lines below its header: the superseded approach, the bodies, the titled
    entries, the count of ticket histories."""
    lines: list[str] = []
    if replaced:
        # R-KR-32: review found every entry about this code superseded, in whole or in part.
        lines.append(
            "  ⚠ Every entry about this code was superseded, in whole or in part, by "
            + ", ".join(
                f"{r.get('title') or ''} (get_knowledge(\"{_short_fqn(str(r.get('fqn') or ''))}\"))"
                for r in replaced
            )
            + " — read what superseded them before extending this code.",
        )
    for k in section.whole:
        lines.extend(_whole_lines(k))
    for k in section.titled:
        lines.extend(_titled_lines(k))
    if section.histories:
        lines.append(_history_count_line(section.histories))
    return lines


def _why(entry: Mapping[str, Any]) -> str:
    """WHY this arrived, on the line that gets scanned: the anchor that matched, or that work here
    touched the file — the weaker signal, which must not read as authorial intent."""
    anchors = [a for a in (entry.get("matched_by") or []) if a]
    if entry.get("touched_only"):
        return " — work here touched this file (not anchored by its author)"
    return f" — on {', '.join(anchors)}" if anchors else ""


def _whole_lines(entry: Mapping[str, Any]) -> list[str]:
    """An entry delivered whole: its line, what review marked and what contradicts it, then EVERY
    body line indented — a flush body line could pass for a delivered rule."""
    fqn = _short_fqn(entry.get("fqn", ""))
    fqn_tag = f" ({fqn})" if fqn else ""
    # AF-232: an entry the curator built out of several others says so.
    assembled = int(entry.get("assembled_from_count") or 0)
    badge = f" [ASSEMBLED x{assembled}]" if assembled > 0 else ""
    lines = [
        f"  [Knowledge/{entry.get('type', 'note')}] {entry.get('title', '')}{badge}{_why(entry)}{fqn_tag}",
        *_mark_lines(entry), *_contradiction_lines(entry),
    ]
    content = entry.get("content", "")
    if content:
        lines.extend(f"    {line}" for line in content.splitlines())
    return lines


def _titled_lines(entry: Mapping[str, Any]) -> list[str]:
    """The middle tier (KC-1.1): title and address, never the opening — the address on the FIRST line,
    where the delivery instrument reads an entry's form; the warnings under it."""
    size = (len(entry.get("content") or "") + 512) // 1024
    return [
        f"  [Knowledge/{entry.get('type', 'note')}] {entry.get('title', '')}{_why(entry)}"
        f"  {NAMED_MARK}{size} KB); read it with "
        f"get_knowledge(\"{_short_fqn(entry.get('fqn', ''))}\")",
        *_mark_lines(entry), *_contradiction_lines(entry),
    ]


def _omission_line(entry: Mapping[str, Any]) -> str:
    """An entry named, not silently dropped — with the anchor, the one thing that tells the reader
    whether it is worth a fetch, and the clause it cannot afford to lose."""
    anchors = ", ".join(a for a in (entry.get("matched_by") or []) if a)
    why = f" — on {anchors}" if anchors else ""
    size = (len(entry.get("content") or "") + 512) // 1024
    return (
        f"  [Knowledge/{entry.get('type', 'note')}] {entry.get('title', '')}{why}"
        f"  {NAMED_MARK}{size} KB); read it with "
        f"get_knowledge(\"{_short_fqn(entry.get('fqn', ''))}\")"
        f"{_supersession_note(entry)}{_mark_clause(entry.get('claim') or {})}{_history_clause(entry)}"
    )


def _held_line(row: Mapping[str, Any]) -> str:
    """The address of what this session already holds, the reason ON the line. No body and no size:
    a row that carries `content` anyway still gets only its address."""
    return (
        f"  [Knowledge/{row.get('type') or 'note'}] {row.get('title') or ''}"
        f"  — delivered to this session earlier and not repeated; re-read it with "
        f"get_knowledge(\"{_short_fqn(str(row.get('fqn') or ''))}\")"
        f"{_held_review_note(row)}"
    )


def _history_count_line(histories: list[Any]) -> str:
    """The one line standing for every ticket history about this file (CD-1), carrying R-KR-47's
    mark and the not-shown marker on its first line, where `delivery_audit` reads an entry's form."""
    one = len(histories) == 1
    return (
        f"  [Knowledge/history] {_entries(len(histories))} distilled from tickets {'applies' if one else 'apply'}"
        f" here {NAMED_MARK}{HISTORY_MARK}). brief_me_on on this file names {'it' if one else 'them'} by"
        " title; get_knowledge(fqn) reads one."
    )


def _histories_told(histories: list[Any]) -> str:
    """The header's clause for them, so its arithmetic still closes. Nothing when there are none."""
    if not histories:
        return ""
    verb = "is" if len(histories) == 1 else "are"
    return f" {len(histories)} of them {verb} ticket history, counted on the line below."


def _trailing_lines(smells: list[Any], findings: list[Any], co_change: list[Any]) -> list[str]:
    """The short lines after knowledge, the first to yield to a person's session total: the file's
    problems (native smells and external findings in one line), then the files that change with it."""
    lines: list[str] = []
    if smells or findings:
        items = [f"{s['type']} ({s['severity']})" for s in smells]
        for f in findings:
            loc = f":{f['line']}" if f.get("line") else ""
            items.append(f"{f.get('kind', '')} ({f.get('severity', '')}, {f.get('source', '')}{loc})")
        lines.append(f"  Problems: {', '.join(items)}")
    names = [str(c.get("path", "")) for c in co_change[:5] if c.get("path")]
    if names:
        lines.append("  Usually changes with (git co-change): " + ", ".join(names))
    return lines


# ---------------------------------------------------------------------------------------------
# Knowledge: what review marked and what contradicts it


def _supersession_note(entry: Mapping[str, Any]) -> str:
    """The one clause an OMITTED entry cannot afford to lose: that it is superseded."""
    for c in entry.get("contradictions") or []:
        if isinstance(c, dict) and c.get("direction") == "this_is_stale":
            sibling = _short_fqn(c.get("fqn", "")) or c.get("title", "")
            return f"  ⚠ SUPERSEDED by {sibling} — prefer that entry"
    return ""


def _contradiction_lines(entry: Mapping[str, Any]) -> list[str]:
    """Which side of a declared supersession this entry is on, and what to do (AF-134): the two
    directed shapes only — a declaration always names its stale end."""
    out: list[str] = []
    for c in entry.get("contradictions") or []:
        if not isinstance(c, dict):
            continue
        sibling = _short_fqn(c.get("fqn", "")) or c.get("title", "")
        reason = c.get("reason", "")
        direction = c.get("direction", "")
        if direction == "this_is_stale":
            why = c.get("stale_reason", "")
            head = f"⚠ SUPERSEDED ON THIS POINT by {sibling} — prefer that entry"
            if why:
                head += f" ({why.rstrip('.')})"
        elif direction == "sibling_is_stale":
            head = f"⚠ {sibling} still states the older claim; this entry is the corrected one"
        else:
            continue
        out.append(f"    {head}")
        if reason:
            out.append(f"      why: {reason}")
    return out


def _told(entry: Mapping[str, Any]) -> list[str]:
    """What the reader is told beside an entry: that it supersedes an entry this code names (R-KR-25), that it
    describes work not on its line yet (R-KR-55), that its writer's branch was not measured (HK-D25 rule 8), that the
    text its line reads conflicts with another branch's (BR-D5, BR-4.6c)."""
    mark = entry.get("uncommitted")
    replaced = [r for r in entry.get("inherited_from") or [] if isinstance(r, dict) and r.get("fqn")]
    unmeasured = str(entry.get("line_unmeasured") or "").strip()
    conflict = conflict_sentence(dict(entry))
    return [
        *([inherited_sentence(replaced)] if replaced else []),
        *([uncommitted_sentence(mark)] if isinstance(mark, dict) else []),
        *([unmeasured_sentence(unmeasured)] if unmeasured else []),
        *([conflict] if conflict else []),
    ]


def _mark_lines(entry: Mapping[str, Any]) -> list[str]:
    """`_told`, then what review marked — the sentences every MCP surface prints too
    (`formatters.review_marks`) — indented as the body is: a mark must not read as a rule."""
    return [f"    {line}" for line in (*_told(entry), *review_marks(dict(entry.get("claim") or {})))]


def _history_clause(entry: Mapping[str, Any]) -> str:
    """`_told` for a line that names an entry rather than showing it."""
    return "".join(f" — {line}" for line in _told(entry))


def _mark_clause(claim: Mapping[str, Any]) -> str:
    """The warning marks in one clause, for a line that names an entry rather than showing it."""
    warnings = [m for m in review_marks(dict(claim)) if m.startswith("⚠")]
    return " — " + " ".join(warnings) if warnings else ""


def _held_review_note(row: Mapping[str, Any]) -> str:
    """What review marked since a held entry was shown: its body is in the reader's context, and a
    later «outdated» or «superseded» must reach the address line or the reader keeps the old text — as must another
    branch's edit of it that reached the line since (a revision conflict, BR-4.6c)."""
    warnings = [m for m in review_marks(dict(row.get("claim") or {})) if m.startswith("⚠")]
    marked = " — since then " + " ".join(m.removeprefix("⚠ ") for m in warnings) if warnings else ""
    conflict = conflict_sentence(dict(row))
    return marked + (f" — {conflict}" if conflict else "")


# ---------------------------------------------------------------------------------------------
# The names, within what the channel can still afford


def _place_the_names(section: _Section, parts: list[str], request: FileContextRequest) -> None:
    """Name the omitted entries and the held addresses the delivery can still afford, put the header
    in its place, and record how many went unnamed.

    Names never decide the channel (ADR-157): when everything else fits the inline channel — header
    and tail at their longest — the names fill what is left of it rather than pushing the whole
    delivery into the queue. `+ 1`: weights count one newline per line; the text has one fewer.
    """
    pointer_lines = section.omission_lines + section.held_lines
    spent = sum(_weight(p) for p in parts)
    header_cost: Callable[[int], int] = (
        (lambda n: _weight(section.header(n))) if section.header_at is not None else (lambda _n: 0)
    )
    ceiling = None if section.cap is None else spent - section.body_cost + section.cap
    if request.inline is not None and pointer_lines:
        worst = spent + header_cost(len(pointer_lines)) + _weight(_unnamed_tail(len(pointer_lines)))
        if worst <= request.inline + 1:
            ceiling = request.inline + 1 if ceiling is None else min(ceiling, request.inline + 1)
    limit = request.total if ceiling is None else min(request.total, ceiling)
    rendered, section.unnamed = _omissions_that_fit(pointer_lines, spent, header_cost, limit)
    parts.extend(rendered)
    if section.header_at is not None:
        parts.insert(section.header_at, section.header(section.unnamed))


def _omissions_that_fit(
    lines: list[str], spent: int, header_cost: Callable[[int], int], limit: int,
) -> tuple[list[str], int]:
    """Name as many omitted entries as the WHOLE delivery can still afford, then say how many were
    not named; returns the lines and that count.

    It prices the names against the total and never against what a reader would find useful: the
    last entry is dropped because it is last. Rules are never touched — a name yields first, being
    the cheap form of an entry already. The header is re-priced as names drop, since dropping one
    lengthens it, and the tail must fit: without it a clipped list reads as a complete one.
    """
    if not lines:
        return [], 0
    spent += header_cost(0)
    kept: list[str] = []
    for line in lines:
        if spent + _weight(line) > limit:
            break
        spent += _weight(line)
        kept.append(line)
    unnamed = len(lines) - len(kept)
    if not unnamed:
        return kept, 0
    spent += header_cost(unnamed) - header_cost(0)
    tail = _unnamed_tail(unnamed)
    while kept and spent + _weight(tail) > limit:
        spent -= _weight(kept.pop())
        spent += header_cost(unnamed + 1) - header_cost(unnamed)
        unnamed += 1
        tail = _unnamed_tail(unnamed)
    return [*kept, tail], unnamed


def _unnamed_tail(unnamed: int) -> str:
    """The one line that counts the names a delivery could not afford."""
    return (
        f"  [Knowledge] {unnamed} further entr{'y' if unnamed == 1 else 'ies'} apply here and "
        f"are not named — this delivery is at its size limit. "
        f"list_knowledge(name_match=...) or brief_me_on(...) reaches them."
    )


# ---------------------------------------------------------------------------------------------
# What the render showed: the reader's ledger, the person's receipt, the render report


def _accounted(
    section: _Section, text: str, keys: list[str], delivery_id: str, request: FileContextRequest,
) -> FileContextRender:
    """The render with its accounts. The report partitions what reached this hook, so it is given the
    OMISSIONS' share of `unnamed`; entries a limit left out, stand-ins already shown and ticket
    histories reached it and were not shown, so they join the not-shown tier."""
    omissions = len(section.omission_lines)
    named_total = omissions + len(section.held_lines) - section.unnamed
    named_omissions = min(named_total, omissions)
    named = section.omitted[:named_omissions]
    unshown = [*section.dropped, *section.repeated, *section.histories]
    report = _render_report(
        section.whole, [*section.titled, *section.omitted, *unshown],
        omissions - named_omissions + len(unshown), delivery_id, request.reader,
    )
    addressed = section.fresh_rows[:named_total - named_omissions]
    return FileContextRender(
        text=text, convention_keys=keys,
        shown=_shown_rows(section.whole, [*section.titled, *named, *addressed]),
        receipt=_receipt(request.place, section.whole, len(section.titled) + len(named)),
        report=report,
    )


def _shown_rows(whole: list[Any], others: list[Any]) -> list[tuple[str, str | None]]:
    """Every entry the render showed, once, in the order the budget kept it — and for one shown
    WHOLE the key of the version shown (KC-0.1). A name or an address carries no key, nor does a
    row that names no version: a key over the empty version would claim every version."""
    keys = {
        str(k["fqn"]): delivery_key(str(k["fqn"]), str(k["content_hash"]))
        for k in whole if k.get("fqn") and k.get("content_hash")
    }
    fqns = [str(k.get("fqn") or "") for k in [*whole, *others]]
    return [(fqn, keys.get(fqn)) for fqn in dict.fromkeys(fqns) if fqn]


def _entries(n: int) -> str:
    return f"{n} entry" if n == 1 else f"{n} entries"


def _receipt(place: str, whole: list[Any], named: int) -> str:
    """The line the PERSON is shown: which entries were sent, about which place — whole ones by
    title, the rest as a count, nothing for an entry already held. No `[Knowledge/` tag and no fqn,
    so no reader of hook output can take it for the delivery itself."""
    about = place or "this file"
    if not whole:
        if not named:
            return ""
        what = "the title of 1 entry" if named == 1 else f"the titles of {_entries(named)}"
        text = "its text" if named == 1 else "their text"
        return f"AI Council: sent the agent {what} about {about}, not {text} (off-screen)."
    more = ""
    if named:
        more = f" in full, and the {'title' if named == 1 else 'titles'} of {named} more"
    titles = [" ".join(str(k.get("title") or _short_fqn(str(k.get("fqn") or ""))).split()) for k in whole]
    lines = [f"AI Council: sent the agent {_entries(len(titles))} about {about}{more} (off-screen):"]
    lines += [f"  {title}" for title in titles[:RECEIPT_TITLES]]
    if len(titles) > RECEIPT_TITLES:
        lines.append(f"  and {len(titles) - RECEIPT_TITLES} more")
    return "\n".join(lines)


def _fqns(entries: list[Any]) -> list[str]:
    return [k.get("fqn") or "" for k in entries]


def _report_tiers(whole: list[Any], named: list[Any], unnamed: int) -> dict[str, list[str]]:
    """The four tiers of one delivery: a name the reader can act on, and an entry that reached it in
    no form at all, are both "not delivered whole" and only one is recoverable by the reader.
    "quoted" is empty since KC-1.1; the ingest reads the four tiers as one partition of a delivery."""
    cut = len(named) - unnamed if unnamed else len(named)
    return {"whole": _fqns(whole), "quoted": [], "named": _fqns(named[:cut]), "not_shown": _fqns(named[cut:])}


def _render_report(
    whole: list[Any], named: list[Any], unnamed: int, delivery_id: str, reader: ReportAddress | None,
) -> dict[str, Any] | None:
    """Which entries this render SHOWED, and at which tier — the whole POST body.

    It cannot say what the reader RECEIVED: the client may still evict the text, so the tiers are an
    upper bound. Nor does it see entries the delivery limit or the redelivery filter cut upstream. A
    render with no delivery to join to is an orphan row, not a report.
    """
    if reader is None or not (reader.session_id and reader.project_id and delivery_id):
        return None
    tiers = _report_tiers(whole, named, unnamed)
    if not any(tiers.values()):
        return None
    return {
        "session_id": reader.session_id,
        "event_type": RENDER_REPORT_EVENT_TYPE,
        "occurred_at_ms": int(time.time() * 1000),
        # Full fqns: `safe_identifier` at the gateway drops anything not shaped `<uuid>::kind/...`.
        "payload": {
            "project_id": reader.project_id,
            "delivery_id": delivery_id,
            **{key: ",".join(f for f in fqns if f) for key, fqns in tiers.items()},
        },
    }
