"""Enforcement MCP tools — brief_me_on, check_conventions_before_editing, find_similar_implementations.

These tools help AI agents work safely with the codebase by providing
pre-edit context, convention checks, and similar implementation search.
"""
from __future__ import annotations

import logging
import math
from typing import Any, Literal, Protocol

from mcp_server.caller_paths import outside_lines, place_caller_paths
from mcp_server.client import get_client, resolve_project, resolve_repo
from mcp_server.hook_delivery.person_limits import DeliveryLimits
from mcp_server.server import mcp
from mcp_server.tools.branch_anchors import read_line
from mcp_server.tools.formatters import (
    assembled_badge,
    clean_fqn,
    fmt_assembled,
    fmt_contradictions,
    fmt_degraded,
    fmt_history,
    fmt_inherited,
    fmt_replaced_approach,
    fmt_review,
    fmt_uncommitted,
    history_numbers,
    history_sentence,
    inherited_from,
    review_mark_clause,
    uncommitted_state,
)
from mcp_server.tools.line_marks import fmt_line_unmeasured
from mcp_server.tools.response_budget import (
    KNOWLEDGE_RESPONSE_BUDGET_CHARS,
    LATIN_CHARS_PER_TOKEN,
    OTHER_CHARS_PER_TOKEN,
    RESPONSE_TOKEN_BUDGET,
    SEARCH_RESPONSE_BUDGET_CHARS,
    severity_rank,
    share_budget,
    take_within_budget,
    take_within_share,
)
from mcp_server.tools.revision_marks import fmt_revision_conflict
from mcp_server.writer_line import ReaderLine
from mcp_server.xml_text import xml_attr, xml_text

logger = logging.getLogger(__name__)

#: Semantic shape of a file, by extension. A path is a bag of tokens, not prose:
#: measured against the live index, querying with the raw path returns UI pages
#: and changelogs, while "a React component file at <path>" surfaces the entries
#: that talk about such files. NOT the kind of registry the anti-registry
#: convention forbids — completeness is not required, an unknown extension falls
#: back to "a source file" and the query still works (measured on a .py path).
_FILE_KIND = {
    ".tsx": "a React component file",
    ".jsx": "a React component file",
    ".ts": "a TypeScript module",
    ".js": "a JavaScript module",
    ".py": "a Python module",
    ".go": "a Go source file",
    ".proto": "a protobuf contract",
    ".sh": "a shell script",
    ".sql": "a SQL migration",
    ".yml": "a configuration file",
    ".yaml": "a configuration file",
}

#: Cap for the nearby-knowledge block. Titles only, so ~2 KB buys ten candidates
#: (measured: 1903 chars for 10). Deliberately tiny next to the conventions
#: budget — this is a pointer list, not a second rulebook.
_NEARBY_BUDGET_CHARS = 2_500

# ---------------------------------------------------------------------------
# Formatters
# ---------------------------------------------------------------------------

def _within_knowledge_budget(
    entries: list[dict[str, Any]],
    spent: int = 0,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split a brief's knowledge into what it can carry whole and what it must name.

    Nothing is force-admitted, unlike the render's old character budget, which always let its first item
    through. A MUST that does not render is gone — the agent has no way to learn it existed.
    A knowledge entry that does not render is NAMED, and one `get_knowledge` away. Forcing a
    392 KB entry through would cost the reader the whole response.

    An entry a ticket's distillation wrote is always NAMED, never carried whole (CD-1): of 194 entries
    keycloak-bench briefs carried, 188 were ticket histories, and the agent named the ticket of 2. The
    budget is still priced with them, so the room they leave goes to no other body (decision β of CD-1).
    """
    whole: list[int] = []
    for i, entry in enumerate(entries):
        cost = len(str(entry.get("content", ""))) + len(str(entry.get("title", "")))
        if spent + cost <= KNOWLEDGE_RESPONSE_BUDGET_CHARS:
            spent += cost
            whole.append(i)
    shown = {i for i in whole if history_numbers(entries[i]) is None}
    return (
        [e for i, e in enumerate(entries) if i in shown],
        [e for i, e in enumerate(entries) if i not in shown],
    )


def _brief_tag(data: dict[str, Any]) -> str:
    """The brief's opening tag: what it is about, and — ``file`` — where that IS.

    For a class asked about by name, ``file`` is the file it lives in. The reader is spared finding it,
    and the KB-first gate's marker (`council-hooks kb-marker`) reads this attribute to open that
    place in the gate (``tool_answer.rs``): a question by name used to open nothing there.
    """
    target_file = str(data.get("target_file") or "")
    file_attr = f' file="{xml_attr(target_file)}"' if target_file else ""
    return (
        f'<brief target="{xml_attr(clean_fqn(data.get("target_fqn", "")))}" '
        f'type="{xml_attr(data.get("target_type", ""))}"{file_attr}>'
    )


#: What a brief carries besides its tag, its architecture group and its summary. A brief with none of
#: them is answered in one line (CD-5).
_BRIEF_CONTENT = ("knowledge", "replaced_approach", "conventions", "dependencies", "smells", "findings",
                  "similar", "degraded")


def _brief_reply(data: dict[str, Any]) -> str:
    """The brief as `brief_me_on` answers it: one line when the base holds nothing about the place.

    On keycloak-bench 54 of 117 briefs carried no entry (`knowledge/note/572982348c904182ac21d13f6d6f807c`).
    The line keeps the tag — `file=` is what the KB-first gate's marker opens the gate's place by — and the
    summary; a failure marker is content, so a brief that could not read a section is never folded.
    """
    if any(data.get(key) for key in _BRIEF_CONTENT):
        return _fmt_brief(data)
    summary = str(data.get("summary") or "Nothing is recorded about this place.")
    return f"{_brief_tag(data)}{xml_text(summary)}</brief>"


def _history_attrs(entry: dict[str, Any]) -> str:
    numbers = history_numbers(entry)
    if numbers is None:
        return ""
    details = history_sentence(entry["history"])
    return f' history="{xml_attr(",".join(numbers))}" ticket_details="{xml_attr(details)}"'


def _fmt_brief(data: dict[str, Any]) -> str:
    """Format brief_me_on result as XML."""
    lines: list[str] = [_brief_tag(data)]
    lines.extend(fmt_degraded(data))

    # Arch context
    arch = data.get("arch_context", {})
    if arch.get("arch_group"):
        lines.append(
            f'  <arch_context group="{xml_attr(arch["arch_group"])}" '
            f'bounded_context="{xml_attr(arch.get("bounded_context", ""))}" />'
        )

    # Summary / knowledge prompt
    summary = data.get("summary", "")
    if summary:
        lines.append(f"  <summary>{xml_text(summary)}</summary>")

    # Knowledge entries — full text, never clipped. brief_me_on is often the
    # ONLY surface a knowledge entry reaches the agent through (get_knowledge is
    # not reliably called), so a mid-sentence excerpt is worse than useless.
    #
    # Bounded by SIZE as well as count since 2026-08-23. "Never clipped" was right and
    # "bounded only by a count" was the gap beside it: ten entries of unbounded weight is
    # ~36 KB at the median and 392 KB in the worst single case, and the client truncates the
    # WHOLE response — so one heavy entry took down the conventions that had been fitted into
    # their own budget, and the `<omitted>` block that was supposed to say what was missing.
    # Recorded as measured-not-fixed by three sessions the day before this line was written.
    #
    # Whole entries only, exactly like `_ResponseBudget`: an entry either appears entire or
    # is named with its anchor and its fqn, and `get_knowledge` fetches it.
    # KC-2.19: every entry is handed over as its author wrote it, and what knowledge review marked on
    # it — outdated, replaced, disputed — travels beside it, above the body (R-KR-48).
    entries = list(data.get("knowledge", []))
    lines.extend(fmt_replaced_approach([r for r in data.get("replaced_approach") or [] if isinstance(r, dict)]))

    shown, omitted_knowledge = _within_knowledge_budget(entries, 0)
    for k in shown:
        # Which branches the entry lives on (ADR-061). An agent weighs a note
        # written on somebody's feature branch differently from one on the
        # default, and it cannot do that unless told which it is holding —
        # the omission is what let a private entry be merged into a shared one
        # and published (D21). Absent when the entry is on no branch: the
        # pre-branch shape, visible to everyone, which is not an unknown.
        branches = ", ".join(str(b) for b in k.get("branches", []) if b)
        placement = f' branches="{xml_attr(branches)}"' if branches else ""
        # AF-134: the contradiction warning goes INSIDE the element, above the body, not
        # after it. An agent that has already read 20 KB of a decision has made up its mind
        # by the time a trailing note arrives.
        warnings = (
            fmt_inherited(k, indent="    ") + fmt_history(k, indent="    ") + fmt_uncommitted(k, indent="    ")
            + fmt_line_unmeasured(k, indent="    ") + fmt_revision_conflict(k, indent="    ")
            + fmt_review(k, indent="    ") + fmt_assembled(k, indent="    ")
            + fmt_contradictions(k, indent="    ")
        )
        # WHY this entry is in front of this reader. Measured 2026-08-23: across three
        # sessions on one question for a night, delivery never failed — the answer reached
        # two of our contexts, twice each, verbatim and with the exact figure, and neither
        # recognised it. What it lacked was a phrase tying it to the work in hand. The anchor
        # that matched IS that phrase; it was computed at bind time and dropped at read time.
        # An attribute rather than a child element, because it has to be read in the same
        # glance as the title or it does not do its job. Absent when the edge predates the
        # property (7 842 of 28 515) — silence, never a guessed reason.
        anchors = ", ".join(str(a) for a in k.get("matched_by", []) if a)
        matched = f' matched_by="{xml_attr(anchors)}"' if anchors else ""
        # The project-scoped FQN and the body's version on an entry handed over WHOLE: the
        # agent's hook records it by both (`delivery_key`, KC-0.1), so the next file it touches
        # does not send this body again, and an edit made since does. An entry only NAMED below
        # keeps the short form and carries no version — the reader does not hold it.
        full_fqn = str(k.get("fqn") or "")
        address = f' fqn="{xml_attr(full_fqn)}"' if full_fqn else ""
        version = str(k.get("content_hash") or "")
        version_attr = f' content_hash="{xml_attr(version)}"' if full_fqn and version else ""
        lines.append(
            f'  <knowledge type="{xml_attr(k.get("type", ""))}" '
            f'title="{xml_attr(k.get("title", ""))}{assembled_badge(k)}"'
            f'{address}{version_attr}{matched}{placement}>'
        )
        lines.extend(warnings)
        lines.append(f'    {xml_text(k.get("content", ""))}')
        lines.append("  </knowledge>")

    # Named, not silently dropped — and named with the anchor, because that is the only thing
    # on the line telling the reader whether this one is worth fetching. An omission a reader
    # cannot evaluate is the same as no omission notice at all.
    for k in omitted_knowledge:
        anchors = ", ".join(str(a) for a in k.get("matched_by", []) if a)
        why = f' matched_by="{xml_attr(anchors)}"' if anchors else ""
        marked = review_mark_clause(k.get("claim") or {}) if isinstance(k.get("claim"), dict) else ""
        review = f' review="{xml_attr(marked)}"' if marked else ""
        review += _history_attrs(k)
        waits = uncommitted_state(k)
        review += f' uncommitted="{xml_attr(waits)}"' if waits is not None else ""
        # R-KR-25: named here only because it replaces an entry the target names — say which.
        replaced = inherited_from(k)
        review += f' inherits="{xml_attr(",".join(str(r["fqn"]) for r in replaced))}"' if replaced else ""
        lines.append(
            f'  <knowledge_omitted type="{xml_attr(str(k.get("type", "")))}" '
            f'title="{xml_attr(str(k.get("title", "")))}"{why}{review} '
            f'size_kb="{(len(str(k.get("content", ""))) + 512) // 1024}" '
            f'fqn="{xml_attr(clean_fqn(str(k.get("fqn", ""))))}" '
            f'read_with="get_knowledge" />'
        )

    # Conventions
    for c in data.get("conventions", []):
        lines.append(
            f'  <convention severity="{xml_attr(c.get("severity", ""))}" '
            f'name="{xml_attr(c.get("name", ""))}">'
            f'{xml_text(c.get("description", ""))}</convention>'
        )

    # Dependencies
    for d in data.get("dependencies", []):
        lines.append(
            f'  <dependency fqn="{xml_attr(clean_fqn(d.get("fqn", "")))}" '
            f'relationship="{xml_attr(d.get("relationship", ""))}" />'
        )

    # Problems — native smells + external findings unified (source is metadata,
    # ADR-040). One section so the agent sees all issues for the target together.
    for s in data.get("smells", []):
        lines.append(
            f'  <problem source="ai-council" '
            f'kind="{xml_attr(s.get("type", ""))}" '
            f'severity="{xml_attr(s.get("severity", ""))}">'
            f'{xml_text(s.get("description", ""))}</problem>'
        )
    for f in data.get("findings", []):
        loc_attr = f' location=":{xml_attr(f["line"])}"' if f.get("line") else ""
        lines.append(
            f'  <problem source="{xml_attr(f.get("source", ""))}" '
            f'kind="{xml_attr(f.get("kind", ""))}" '
            f'severity="{xml_attr(f.get("severity", ""))}"{loc_attr}>'
            f'{xml_text(f.get("message", ""))}</problem>'
        )

    # Similar implementations
    for sim in data.get("similar", []):
        lines.append(
            f'  <similar fqn="{xml_attr(clean_fqn(sim.get("fqn", "")))}" '
            f'score="{sim.get("score", 0):.2f}">'
            f'{xml_text(sim.get("snippet", "")[:200])}</similar>'
        )

    lines.append("</brief>")
    return "\n".join(lines)


class _ResponseBudget:
    """Token budget for the WHOLE response, spent section by section in priority order.

    Characters were the old unit and the client counts tokens; worse, only the rule bodies were
    ever charged. Measured on prod 2026-09-17: 107 000 characters in one answer, of which the
    per-path problem blocks — ~3 200 a path, unbudgeted — were the part nobody had ever counted.

    ## Why it accumulates CHARACTERS and rounds once

    `estimate_tokens` rounds up, so charging row by row and summing the results is not the same
    number as estimating the finished answer: the rounding cancels in one direction and the line
    separators push in the other. Measured at ~600 rows the two disagreed by 20 tokens — over the
    cap, which is the only direction that matters. Accumulating the characters and rounding once
    makes `spent` EQUAL to what the finished string estimates, so the budget and the answer can
    no longer drift apart.

    Nothing is force-admitted, and that is a change from the old character budget, which always
    let its first item through on the argument that dropping a lone rule hides it entirely. That
    argument was answered by the accounting block: an omitted rule is NAMED, so it is not hidden,
    and admitting one rule bigger than the whole budget would cost the answer rather than the
    rule.
    """

    #: Every row emitted becomes a LINE, so the separator is part of what it costs.
    _LINE = "\n"

    def __init__(self, budget: int = RESPONSE_TOKEN_BUDGET) -> None:
        self.budget = budget
        self._latin = 0
        self._other = 0
        self._held = 0

    @staticmethod
    def _split(text: str) -> tuple[int, int]:
        latin = sum(1 for ch in text if ord(ch) < 128)
        return latin, len(text) - latin

    @property
    def spent(self) -> int:
        return math.ceil(
            self._latin / LATIN_CHARS_PER_TOKEN + self._other / OTHER_CHARS_PER_TOKEN,
        ) + self._held

    def left(self) -> int:
        return max(0, self.budget - self.spent)

    def charge(self, text: str) -> None:
        """Spend on something already decided — a header, a closer, a note."""
        latin, other = self._split(text + self._LINE)
        self._latin += latin
        self._other += other

    def hold(self, tokens: int) -> None:
        """Set aside a number of TOKENS for a section rendered later.

        Tokens, not a string of placeholder characters: the first cut held `"x" * (share * 2)`
        and released `share * 2`, which is 3 000 tokens taken and 6 000 given back — a budget
        that silently grew by a third. A hold and its release must be in the same unit, and the
        unit here is the one the client counts.
        """
        self._held += tokens

    def release(self, tokens: int) -> None:
        """Give the hold back, at the moment the section it was held for is rendered."""
        self._held -= tokens

    def admits(self, text: str) -> bool:
        """Spend on ``text`` if it fits WHOLE, and say whether it did."""
        latin, other = self._split(text + self._LINE)
        would = math.ceil(
            (self._latin + latin) / LATIN_CHARS_PER_TOKEN
            + (self._other + other) / OTHER_CHARS_PER_TOKEN,
        ) + self._held
        if would > self.budget:
            return False
        self._latin += latin
        self._other += other
        return True


def _file_kind_query(paths: list[str]) -> str:
    """Ask what governs a file of this KIND — not what the change is about.

    Two different questions need two queries. Measured on the live index: folding
    the caller's ``intent`` in pulls the result toward the topic of the change
    (branch names, dialogs) and buries the structural entries, which are exactly
    the ones declared bindings cover worst. The intent is already served by the
    bound conventions; this query serves the other half.
    """
    kinds: list[str] = []
    for path in paths[:5]:
        ext = path[path.rfind("."):].lower() if "." in path else ""
        kinds.append(f"{_FILE_KIND.get(ext, 'a source file')} at {path}")
    if not kinds:
        return ""
    return (
        f"editing {', '.join(kinds)}. Which recorded rules govern a file of this "
        f"kind — its module structure, its exports, and what may live in it?"
    )


async def _retrieve_nearby_knowledge(
    client: _SimilarKnowledgeClient, project_id: str, paths: list[str],
    result: dict[str, Any],
    *,
    line: ReaderLine,
) -> list[dict[str, Any]]:
    """Entries semantically near a file of this kind that are NOT bound to it.

    Declared bindings stay the primary channel; this is the safety net for the
    entry whose bindings point at the wrong place. A knowledge entry's
    ``affected_patterns`` describe where the work was DONE, so a rule written
    after a cleanup binds to the files it FIXED — the files that no longer need
    it. Live 2026-07-27: a Fast Refresh rule bound to the 13 files its cleanup
    repaired, and an agent re-introduced the defect in a 14th that no binding
    could reach.

    Returns TITLES, not bodies, and makes no claim about what they are. An
    earlier version classified candidates as rule-shaped and shipped only those;
    measured against the real corpus that classifier was exactly backwards (the
    governing rule scored 1 normative marker in 3933 chars, a design note scored
    4), so the judgement stays with the reader — who is an agent, and can open
    what looks relevant. Best-effort: retrieval adds to the answer, it is never a
    precondition for it.
    """
    # What IS bound, by address, as each path reported it (`bound_knowledge_fqns`). Until
    # 2026-09-30 this read `results[].knowledge`, a field no producer ever emitted — the exclusion
    # was empty on every call, and entries bound to the file were listed below as NOT bound to it.
    already_bound = {
        str(fqn)
        for r in result.get("results", [])
        for fqn in r.get("bound_knowledge_fqns") or []
    }
    query = _file_kind_query(paths)
    if not query:
        return []
    try:
        # The relevance bar, not the duplicate one: the net asks "does this bear on these files?".
        data = await client.find_similar_knowledge(project_id, query, limit=10, bar="relevance", line=line)
    except Exception as exc:  # noqa: BLE001 — a retrieval blip must not fail the check
        # Non-critical for the CALL, not for the reader: this is the safety net
        # that catches rules whose bindings point at the wrong files, so its
        # silence used to read as "nothing nearby". Declared alongside the rest,
        # and left at debug in the log because the answer now carries it.
        logger.debug("nearby-knowledge retrieval failed (non-critical)", exc_info=True)
        detail = " ".join(str(exc).split())[:200] or exc.__class__.__name__
        result.setdefault("degraded", []).append(
            {"kind": "nearby_knowledge", "target": ",".join(paths[:3]), "detail": detail},
        )
        return []
    return [
        e for e in data.get("results", [])
        if str(e.get("fqn", "")) not in already_bound
    ]


def _bound_unread(results: list[dict[str, Any]]) -> int:
    """How many bound entries the paths counted but did not name — so `not_bound_here` cannot
    have excluded them. Summed over paths, so an entry bound to two of them may count twice: an
    upper bound, and said as one."""
    return sum(
        max(0, int(r.get("bound_knowledge_count") or 0) - len(r.get("bound_knowledge_fqns") or []))
        for r in results
    )


class _SimilarKnowledgeClient(Protocol):
    """The one gateway call this helper needs — narrower than the whole client."""

    async def find_similar_knowledge(
        self, project_id: str, query: str, *, limit: int, bar: Literal["duplicate", "relevance"], line: ReaderLine,
    ) -> dict[str, Any]: ...


def _rule_pool(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Every rule this answer could carry, most binding first, deduplicated by name.

    ONE pool, not one per block. The old render spent a per-block allowance, so a MUST bound to
    the third path competed with that path's neighbours instead of with a project-scope `note` —
    and lost. The order is MUST-on-a-path, MUST-project, SHOULD-on-a-path, SHOULD-project: within
    a tier the rule attached to a file the caller NAMED outranks one that applies to everything,
    because the caller is about to edit that file.
    """
    pool: list[dict[str, Any]] = []
    seen: set[str] = set()
    tiers = sorted({severity_rank(str(c.get("severity", "")))
                    for c in [*(data.get("project_conventions") or []),
                              *(c for r in (data.get("results") or [])
                                for c in (r.get("conventions") or []))]})
    for tier in tiers:
        for source in (
            [c for r in (data.get("results") or []) for c in (r.get("conventions") or [])],
            list(data.get("project_conventions") or []),
        ):
            for c in source:
                name = str(c.get("name", ""))
                if severity_rank(str(c.get("severity", ""))) != tier or name in seen:
                    continue
                seen.add(name)
                pool.append(c)
    return pool


def _path_groups(results: list[dict[str, Any]]) -> list[tuple[list[str], list[dict[str, Any]]]]:
    """Paths sharing a rule set answered once.

    Twelve modules of one package usually carry the same rules, and the old render paid for
    twelve copies of the block. Grouping is by the SET of rule names, so a path with one extra
    rule keeps its own block rather than being folded in.
    """
    groups: dict[tuple[str, ...], tuple[list[str], list[dict[str, Any]]]] = {}
    for r in results:
        rules = r.get("conventions") or []
        key = tuple(sorted(str(c.get("name", "")) for c in rules))
        if key not in groups:
            groups[key] = ([], rules)
        groups[key][0].append(str(r.get("path", "")))
    return list(groups.values())


def _problem_rows(results: list[dict[str, Any]]) -> list[str]:
    """Problems from every path, interleaved, most severe first.

    Round-robin ACROSS paths rather than path by path: a budget spent in file order stops
    somewhere inside the third file and says nothing about the other twenty-one, which is the
    shape that makes a partial answer read as a complete one. Interleaved, a cut costs every path
    its tail instead of costing most paths everything.
    """
    per_path: list[list[str]] = []
    for r in results:
        path = xml_attr(str(r.get("path", "")))
        rows: list[tuple[int, str]] = []
        for v in r.get("recent_violations") or []:
            rows.append((
                severity_rank(str(v.get("severity", ""))),
                f'    <problem path="{path}" source="ai-council" '
                f'kind="{xml_attr(str(v.get("type", "")))}" '
                f'severity="{xml_attr(str(v.get("severity", "")))}" />',
            ))
        for f in r.get("findings") or []:
            loc = f' location=":{xml_attr(str(f["line"]))}"' if f.get("line") else ""
            rows.append((
                severity_rank(str(f.get("severity", ""))),
                f'    <problem path="{path}" source="{xml_attr(str(f.get("source", "")))}" '
                f'kind="{xml_attr(str(f.get("kind", "")))}" '
                f'severity="{xml_attr(str(f.get("severity", "")))}"{loc}>'
                f'{xml_text(str(f.get("message", "")))}</problem>',
            ))
        for ex in r.get("positive_examples") or []:
            rows.append((
                len(_SEVERITY_TAIL),
                f'    <example path="{path}" '
                f'fqn="{xml_attr(clean_fqn(str(ex.get("fqn", ""))))}" '
                f'score="{ex.get("score", 0):.2f}">'
                f'{xml_text(str(ex.get("snippet", ""))[:200])}</example>',
            ))
        rows.sort(key=lambda row: row[0])
        per_path.append([row[1] for row in rows])

    out: list[str] = []
    depth = 0
    while any(len(ready) > depth for ready in per_path):
        for ready in per_path:
            if len(ready) > depth:
                out.append(ready[depth])
        depth += 1
    return out


#: The share of the response reserved for saying what did NOT fit.
#:
#: Measured rather than chosen: the live shape (24 project rules, 54 paths, 3 rules a path) needs
#: ~3 000 estimated tokens to name every omission, and 15 % of 20 000 is 3 000. Below that the
#: names start being replaced by a count; above it the accounting competes with the rules it is
#: accounting for.
_ACCOUNTING_SHARE = 0.15

#: What the answer's fixed scaffolding costs: five section headers with their notes, their
#: closing tags and the root element. Measured at ~530 estimated tokens on the live shape; held
#: at 600 so a reworded note does not silently reopen the overshoot.
_STRUCTURE_TOKENS = 600

#: The share of the response reserved for what is ALREADY wrong with the files being edited.
#:
#: Measured live 2026-09-18: `<problems shown="0" of="196">`. Rules are bought first and a real
#: rulebook spends everything, so the section that tells an agent what it is walking into
#: announced that 196 such facts existed and carried none of them. A section that always reads
#: zero is not observability, it is a label — the same shape as a counter whose only producer is
#: switched off.
#:
#: 10 % of 20 000 buys roughly thirty rows, which is a page an agent can act on rather than a
#: complete list nobody asked for. The remainder is still reported as `of=`.
_PROBLEMS_SHARE = 0.10

#: What a path block's reference says about a rule whose body this answer does not carry. True on
#: its own, whatever the omitted list below manages to print — `_block` records the defect the
#: previous wording had.
_REF_NOT_DELIVERED = "body not in this answer — fetch it with list_conventions by this name"

#: Sorts last among severities — an example is not a problem and must not outrank one.
_SEVERITY_TAIL = "\uffff"


def _fmt_check(
    data: dict[str, Any], *, nearby: list[dict[str, Any]] | None = None,
) -> str:
    """Format check_conventions result as XML, inside the client's tool-result cap.

    ## What bounds it, and why the unit changed

    The budget is the WHOLE response, counted in estimated TOKENS
    (`RESPONSE_TOKEN_BUDGET`), because tokens are what the client caps and an over-long result
    is not shortened — it is replaced by one unparseable line, taking the accounting about what
    was omitted with it. Measured on prod 2026-09-17: 107 000 characters in a single answer,
    because only the rule bodies were ever charged.

    ## Order of spending, which is the delivery policy

    1. the accounting blocks are RESERVED first, at their worst case: naming what did not fit is
       the one thing that must never be the thing that did not fit;
    2. rules, one pool, most binding first, bodies WHOLE or not at all
       (`never-truncate-convention-text-when-delivering-it`);
    3. the path blocks, which say which rules govern which file;
    4. problems and examples, interleaved across paths;
    5. procedures, warnings, and the not-bound-here pointers.

    Anything a step could not afford is NAMED by the block its step reserved. A rule leaves as
    `<unread_rule>` — a different element from a delivered rule, per
    `a-convention-arrives-whole-or-is-not-made-to-look-like-one`; a path leaves as `<unchecked>`
    with the call that would answer it.
    """
    results = list(data.get("results") or [])
    budget = _ResponseBudget()
    lines: list[str] = []

    def emit(*rows: str) -> None:
        """Append AND charge.

        Every line costs the reader, including the ones no decision was made about — headers,
        closers, notes. The first cut charged only the lines it chose BETWEEN and came out 16 %
        over budget: the same defect being fixed here, one level in.
        """
        for row in rows:
            budget.charge(row)
            lines.append(row)

    emit("<convention_check>")
    budget.charge("</convention_check>")
    emit(*fmt_degraded(data))

    pool = _rule_pool(data)
    groups = _path_groups(results)

    # The accounting blocks get a RESERVED SHARE, not a worst-case reservation.
    #
    # The first cut reserved every name it might have to print — 186 rules and 54 paths on the
    # live shape — and that reservation ate the answer: 0 rules delivered whole, all 186 named.
    # A budget that protects the accounting by destroying the content has the priority backwards.
    #
    # So the accounting is itself bounded, and when it does not fit it reports the remainder as a
    # COUNT. A count cannot be mistaken for a rule, which is what
    # `a-convention-arrives-whole-or-is-not-made-to-look-like-one` rule 4 asks of a stand-in — and
    # the hook channel one layer down already answers this way for the same reason.
    accounting = int(budget.budget * _ACCOUNTING_SHARE)
    budget.hold(accounting)
    # And a hold for the answer's own STRUCTURE, which is never released.
    #
    # Section headers, their notes and their closing tags are emitted unconditionally — they
    # cannot be refused, so a budget filled to the last token by the rows BETWEEN them overshoots
    # by exactly their weight. Measured: 20 020 tokens against a budget of 20 000, the difference
    # being five closing tags and two long notes nobody had paid for. Held once here rather than
    # pre-paid at seven call sites, because a payment that has to be remembered at each site is
    # the registry this project does not keep.
    budget.hold(_STRUCTURE_TOKENS)
    problems_share = int(budget.budget * _PROBLEMS_SHARE)
    budget.hold(problems_share)

    # --- the path blocks are RESERVED before any body is bought
    #
    # They are the skeleton of the answer: the caller named these files and a block says which
    # rules govern which one. Bought after the bodies they are never bought at all — a real
    # rulebook spends the whole allowance on prose, and the first cut of this render answered
    # 1 of 54 paths for exactly that reason. Reserved first, the bodies compete with each other
    # instead of with the question.
    #
    # Reserved at the LONGER of the two ref phrasings, since which one a rule gets is decided
    # below; a reservation that under-measures is not a reservation.
    #
    # A ref to a body this answer does not carry says so, and how to fetch it, where it stands.
    # It used to say "named in the omitted list below" — chosen HERE, before the list below had
    # spent its share, so a rule the list could only COUNT was pointed at a name that never
    # printed. Measured live 2026-09-23: 49 rules omitted, 32 named, the ref's rule among the 17
    # counted. A stand-in has to be true on its own (`a-convention-arrives-whole-or-is-not-made-
    # to-look-like-one`, rule 3), not true when a later section happens to fit.
    def _block(paths: list[str], rules: list[dict[str, Any]], *, resolved: bool) -> str:
        refs = [
            f'    <convention_ref severity="{xml_attr(str(c.get("severity", "")))}" '
            f'name="{xml_attr(str(c.get("name", "")))}">'
            + ("full text above" if resolved and str(c.get("name", "")) in emitted
               else _REF_NOT_DELIVERED)
            + "</convention_ref>"
            for c in rules
        ]
        # A path carrying no bound rule is answered in ONE line. Measured live: three such paths
        # rendered an open tag and a close tag with nothing between them, spending two lines to
        # say what the tag already says — this path was checked and no rule is bound to it.
        if len(paths) > 1:
            if not refs:
                return f'  <path_group files="{xml_attr(",".join(paths))}" rules="0" />'
            head = f'  <path_group files="{xml_attr(",".join(paths))}">'
            tail = "  </path_group>"
        else:
            if not refs:
                return f'  <path file="{xml_attr(paths[0])}" rules="0" />'
            head = f'  <path file="{xml_attr(paths[0])}">'
            tail = "  </path>"
        return "\n".join([head, *refs, tail])

    emitted: set[str] = set()
    unchecked: list[str] = []
    kept_groups: list[tuple[list[str], list[dict[str, Any]]]] = []
    for paths, rules in groups:
        if budget.admits(_block(paths, rules, resolved=False)):
            kept_groups.append((paths, rules))
        else:
            unchecked.extend(paths)

    # --- rules, one pool, bodies whole
    project_names = {str(c.get("name", "")) for c in (data.get("project_conventions") or [])}
    omitted: list[tuple[str, str]] = []
    for c in pool:
        name = str(c.get("name", ""))
        tag = "project_convention" if name in project_names else "convention"
        row = (
            f'  <{tag} severity="{xml_attr(str(c.get("severity", "")))}" '
            f'name="{xml_attr(name)}">'
            f'{xml_text(str(c.get("description", "")))}</{tag}>'
        )
        if budget.admits(row):
            emitted.add(name)
            lines.append(row)
        else:
            omitted.append((name, str(c.get("severity", ""))))

    # --- the path blocks, now that each rule's fate is known. Already paid for above.
    for paths, rules in kept_groups:
        lines.extend(_block(paths, rules, resolved=True).split("\n"))

    # --- problems and examples, interleaved across paths
    budget.release(problems_share)
    rows = _problem_rows([r for r in results if str(r.get("path", "")) not in set(unchecked)])
    shown: list[str] = []
    for row in rows:
        if not budget.admits(row):
            break
        shown.append(row)
    if rows:
        emit(f'  <problems shown="{len(shown)}" of="{len(rows)}">')
        lines.extend(shown)
        emit("  </problems>")

    # --- instructions matched against the stated intent (AM-11.4), in their own block.
    # A convention says what you must not do; a procedure says how to do the thing, so mixing
    # them in one list would make an instruction read as a constraint.
    procedures = list(data.get("procedures") or [])
    if procedures:
        carried = []
        for proc in procedures:
            row = (
                f'    <procedure name="{xml_attr(str(proc.get("title", "")))}" '
                f'applies_when="{xml_attr(str(proc.get("applies_when", "")))}">'
                f'{xml_text(str(proc.get("content", "")))}</procedure>'
            )
            if not budget.admits(row):
                break
            carried.append(row)
        if carried:
            emit(f'  <procedures matched_by_intent="{len(procedures)}" '
                         f'shown="{len(carried)}">')
            lines.extend(carried)
            emit("  </procedures>")

    for w in data.get("warnings") or []:
        row = (
            f'  <warning convention="{xml_attr(str(w.get("convention_name", "")))}" '
            f'severity="{xml_attr(str(w.get("severity", "")))}">'
            f'{xml_text(str(w.get("reason", "")))}</warning>'
        )
        if budget.admits(row):
            lines.append(row)

    # --- what did not fit. Silence here would read as "these are all the rules", which is worse
    # than a long answer: the agent proceeds believing it has the whole picture.
    #
    # The SHAPE is the rule, not the wording. These lines used to be
    # `<convention severity="must" name="X">full text not included…</convention>` — the same
    # element and attributes a DELIVERED rule uses, told apart only by reading the text. That is
    # what `a-convention-arrives-whole-or-is-not-made-to-look-like-one` clause 2 forbids: a reader
    # who must compare text to tell a rule from a name will eventually not compare. Measured on
    # this project 2026-08-25, four sessions each cited a rule they had never read.
    # The hold is released here: what follows is the accounting it was held for.
    budget.release(accounting)
    if omitted:
        musts = sum(1 for _, sev in omitted if sev.lower() == "must")
        note = (
            "NAMES ONLY - the body of each is unread. A name is not the rule and must "
            "not be cited, followed or summarised. Fetch one before acting on it."
        )
        emit(
            f'  <omitted count="{len(omitted)}" must_count="{musts}" '
            f'reason="response size budget" note="{xml_attr(note)}">'
        )
        named = 0
        for name, _severity in omitted:
            row = (
                f'    <unread_rule name="{xml_attr(name)}">'
                f'body not delivered — fetch with list_conventions('
                f'name_match="{xml_attr(name)}")</unread_rule>'
            )
            if not budget.admits(row):
                break
            named += 1
            lines.append(row)
        if named < len(omitted):
            # A COUNT, deliberately, and not more names: this answer is at its size limit, and a
            # name the reader cannot act on costs the characters that would have carried a body.
            emit(
                f'    <not_named count="{len(omitted) - named}">further rules apply and are '
                f'not named here — this answer is at its size limit. list_conventions() '
                f'returns all of them.</not_named>'
            )
        emit("  </omitted>")

    if unchecked:
        note = (
            "the rules for these paths were NOT delivered here — this answer reached its size "
            "limit. Call check_conventions_before_editing again with only these paths."
        )
        emit(f'  <unchecked_paths count="{len(unchecked)}" note="{xml_attr(note)}">')
        listed = 0
        for path in unchecked:
            row = f'    <unchecked path="{xml_attr(path)}" />'
            if not budget.admits(row):
                break
            listed += 1
            lines.append(row)
        if listed < len(unchecked):
            emit(
                f'    <not_named count="{len(unchecked) - listed}">further paths were not '
                f'checked and are not named here — this answer is at its size limit.'
                f'</not_named>'
            )
        emit("  </unchecked_paths>")

    # Pointers to entries NOT bound here but sitting semantically next to a file of this kind.
    # Titles only, and last: the rules are emitted first and on a real rulebook would spend the
    # whole allowance, which would make this block dead exactly when it is needed.
    if nearby:
        used = 0
        rows_nearby: list[str] = []
        for e in nearby:
            row = (
                f'    <entry title="{xml_attr(str(e.get("title", "")))}" '
                f'type="{xml_attr(str(e.get("type", "")))}" '
                f'score="{e.get("score", 0)}" '
                f'fqn="{xml_attr(str(e.get("fqn", "")))}" />'
            )
            if used + len(row) > _NEARBY_BUDGET_CHARS or not budget.admits(row):
                break
            used += len(row)
            rows_nearby.append(row)
        if rows_nearby:
            # The claim "NOT bound" is only as good as the bound set it was checked against. When a
            # path's context counted more bound entries than it named, say so here, beside the
            # claim — not in a header the reader met earlier.
            unread = _bound_unread(results)
            caveat = (
                f" Up to {unread} entries bound to these paths were counted but not named to this "
                "check, so one of those may still be listed here."
                if unread else ""
            )
            lines.append(
                '  <not_bound_here note="semantically near a file of this kind; NOT '
                'bound to these paths, so nothing else would surface them. Open any '
                f'that look relevant with get_knowledge.{caveat}">'
            )
            lines.extend(rows_nearby)
            emit("  </not_bound_here>")

    lines.append("</convention_check>")  # charged with the head
    return "\n".join(lines)


def _fmt_similar(data: dict[str, Any]) -> str:
    """Format find_similar result as XML, inside `SEARCH_RESPONSE_BUDGET_CHARS`.

    What it does NOT do: print every result and knowledge block a search can return. `limit`
    reaches 50, and each result carries a 400-character snippet, its pattern names and the title
    of every entry linked to it, beside up to 25 entries matching the description — ~130 000
    characters at the worst, while the tool's docstring promised the snippet clip made the answer
    finite. So the results and the two knowledge blocks SHARE the page (`share_budget`): results
    are kept whole and best-first, and whatever a section leaves out it counts as
    `budget_omitted` — the results on the envelope, beside `total`, which is how many the search
    returned. The linked block covers the results SHOWN: an entry linked only to a result that
    did not fit would be a body with nothing on the page to belong to.

    Knowledge entries repeat across results (the same 3-4 entries were
    duplicated into every result — ~80% of the payload, M13), so they are
    hoisted into one shared block; results carry only references.
    """
    results = list(data.get("results", []) or [])
    blocks = [_similar_result_block(r) for r in results]
    # Entries that match the DESCRIPTION rather than the code rows. Rendered separately and
    # labelled, because "written about what you are about to build" and "written about the
    # code most like it" are different claims and an agent acts on them differently.
    matched = [
        _matched_knowledge_row(k) for k in data.get("matched_knowledge", []) or [] if k.get("title")
    ]
    # First, above the content, like every other carrier: an empty result list here
    # means "nothing in this project resembles that", and acting on that reading is
    # exactly what this tool exists to prevent.
    degraded = fmt_degraded(data)
    head_room = len(_similar_head(data, len(results), shown=len(results), omitted=len(results)))
    budget = (
        SEARCH_RESPONSE_BUDGET_CHARS - head_room - len(_SIMILAR_TAIL)
        - _rows_cost(degraded) - 2 * _SECTION_ENVELOPE
    )

    # Results first claim their share against both blocks; the linked block is then rebuilt
    # for the results that fitted, and the two blocks divide what the results left.
    result_share = share_budget(
        [_rows_cost(blocks), _rows_cost(_linked_rows(results)), _rows_cost(matched)], budget,
    )[0]
    kept_blocks, results_omitted = take_within_budget(
        blocks, size_of=lambda block: len(block) + 1, budget=result_share,
    )
    linked = _linked_rows(results[: len(kept_blocks)])
    linked_share, matched_share = share_budget(
        [_rows_cost(linked), _rows_cost(matched)], budget - _rows_cost(kept_blocks),
    )
    kept_linked, linked_omitted = take_within_share(linked, linked_share)
    kept_matched, matched_omitted = take_within_share(matched, matched_share)

    lines = [_similar_head(data, len(results), shown=len(kept_blocks), omitted=results_omitted)]
    lines.extend(degraded)
    lines.extend(kept_blocks)
    if linked:
        lines.append(
            f'  <shared_knowledge count="{len(linked)}"{_budget_omitted(linked_omitted)}>'
        )
        lines.extend(kept_linked)
        lines.append("  </shared_knowledge>")
    if matched:
        lines.append(
            f'  <knowledge_about_this_description count="{len(matched)}"'
            f"{_budget_omitted(matched_omitted)}>"
        )
        lines.extend(kept_matched)
        lines.append("  </knowledge_about_this_description>")
    lines.append(_SIMILAR_TAIL)
    return "\n".join(lines)


_SIMILAR_TAIL = "</similar_implementations>"

#: What a knowledge block's own opening and closing lines cost, with room for its counts.
_SECTION_ENVELOPE = len('  <knowledge_about_this_description count="000" budget_omitted="000">') + len(
    "  </knowledge_about_this_description>",
) + 2


def _similar_head(data: dict[str, Any], total: int, *, shown: int, omitted: int) -> str:
    """The envelope: `total` is what the search returned, whatever the page could carry."""
    counts = f' shown="{shown}"{_budget_omitted(omitted)}' if omitted else ""
    return (
        f'<similar_implementations total_searched="{data.get("total_searched", 0)}" '
        f'total="{total}"{counts}>'
    )


def _budget_omitted(omitted: int) -> str:
    return f' budget_omitted="{omitted}"' if omitted else ""


def _rows_cost(rows: list[str]) -> int:
    return sum(len(row) + 1 for row in rows)


def _similar_result_block(r: dict[str, Any]) -> str:
    """One result whole — its snippet, pattern names and the titles of the entries linked to it."""
    lines = [
        f'  <result fqn="{xml_attr(clean_fqn(r.get("fqn", "")))}" '
        f'type="{xml_attr(r.get("node_type", ""))}" '
        f'file="{xml_attr(r.get("file_path", ""))}" '
        f'score="{r.get("score", 0):.2f}">'
    ]
    if r.get("snippet"):
        lines.append(f"    <snippet>{xml_text(r['snippet'][:400])}</snippet>")
    lines.extend(f"    <pattern>{xml_text(str(p))}</pattern>" for p in r.get("patterns", []) or [])
    # Each title carries its assembly badge here too: the shared block may be cut by the budget,
    # and then this reference is the only place the reader meets the title at all.
    linked = {k.get("title", ""): k for k in r.get("knowledge", []) or [] if k.get("title")}
    if linked:
        refs = "; ".join(f"{title}{assembled_badge(k)}" for title, k in sorted(linked.items()))
        lines.append(f"    <knowledge_refs>{xml_text(refs)}</knowledge_refs>")
    lines.append("  </result>")
    return "\n".join(lines)


def _linked_rows(results: list[dict[str, Any]]) -> list[str]:
    """The entries linked to ``results``, each once, in the order the results first name them."""
    shared: dict[str, dict[str, Any]] = {}
    for r in results:
        for k in r.get("knowledge", []) or []:
            title = k.get("title", "")
            if title and title not in shared:
                shared[title] = k
    return [
        f'    <knowledge title="{xml_attr(title)}{assembled_badge(k)}"'
        f'{_fqn_attr(k)} match="linked">{xml_text(str(k.get("content", ""))[:200])}</knowledge>'
        for title, k in shared.items()
    ]


def _matched_knowledge_row(k: dict[str, Any]) -> str:
    return (
        f'    <knowledge title="{xml_attr(str(k.get("title", "")))}{assembled_badge(k)}" '
        f'type="{xml_attr(str(k.get("type", "")))}"{_fqn_attr(k)} match="semantic">'
        f'{xml_text(str(k.get("content", ""))[:200])}</knowledge>'
    )


def _fqn_attr(k: dict[str, Any]) -> str:
    """Where the whole entry is read — its body here is an opening of 200 characters."""
    fqn = str(k.get("fqn", "") or "")
    return f' fqn="{xml_attr(clean_fqn(fqn))}"' if fqn else ""


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def brief_me_on(
    target: str,
    project: str | None = None,
    scope: Literal["edit", "review", "explore"] = "edit",
    all_branches: bool = False,
    repo: str = "",
) -> str:
    """Call FIRST when starting work on an unfamiliar file, module, or subsystem — INSTEAD of reading files one by one.
    Answers with what the knowledge base holds about the target: its entries and the rules bound to it.

    Call this BEFORE reading or editing any file. With scope "explore" or "review" the brief also
    carries the target's 1-hop dependencies, its recorded problems and similar implementations.

    When nothing is recorded about the target, the answer is one line, and it suggests calling
    store_knowledge after your work to document decisions and context.

    Args:
        target: File path, FQN, or entity name to get context for. A path from the repository's
            root is read as written. An absolute path is checked against git on your machine, and
            a file that is not this project's gets a brief saying so instead of another file's.
        project: Project UUID or name. Omit to see available projects.
        scope: "edit" (default) — the target's own entries and bound rules; "explore" or "review" —
            also its dependencies, problems and similar code, for surveying or reviewing around it.
        all_branches: Read EVERY branch instead of the one your working tree is
            on — the view for surveying a project. There is no way to NAME a
            branch: it is measured from your tree (`git rev-parse --abbrev-ref
            HEAD`, run by the hook there), because a name stated from memory was
            measured wrong nine times in ten. Knowledge written on other branches is
            then left out, and knowledge about code that exists only on yours is
            included. Where nothing could be measured you get the default-branch
            view, which is how this tool behaved before branches existed.
            Ask for `all_branches` deliberately: "I want everything" and "nobody
            knows where I am" are different requests, and only the first is a
            choice. Each entry names the branches it lives on either way.
        repo: Repository id, when the project has several and the branch belongs
            to exactly one of them.
    """
    project_id = await resolve_project(project)
    repo_id = await resolve_repo(project_id, repo)
    client = get_client()
    placed = await place_caller_paths(client, project_id, [target])
    if placed.outside:
        opening = f'<brief target="{xml_attr(target)}" type="NotThisProject">'
        return "\n".join((opening, *outside_lines(placed.outside), "</brief>"))
    # Project-scope conventions are delivered in full to every client via the
    # always-on UserPromptSubmit conventions hook (verified for both local Claude
    # Code and the VM council-agent), so repeating them here is pure duplication.
    # The brief carries only entity-bound conventions (specific to the target);
    # the backend flag stays wired for a hypothetical hookless caller.
    result = await client.brief_me_on(
        project_id,
        placed.asked[0],
        scope=scope,
        entity_conventions_only=True,
        line=await read_line(client, project_id, repo_id, all_branches=all_branches),
    )
    return _brief_reply(result)


@mcp.tool()
async def check_conventions_before_editing(
    paths: list[str],
    project: str | None = None,
    intent: str = "",
    all_branches: bool = False,
    repo: str = "",
    include_project_rules: bool = False,
) -> str:
    """Call BEFORE editing any file, stating your intent — you get the rules that apply plus a warning when the intent
    conflicts with a must-convention. Returns per-path conventions, known problems, and positive examples.

    ALWAYS call this tool before making any code changes. It returns:
    - The conventions bound to the files you're about to edit; project-wide rules are counted, not
      repeated, as the AI Council hooks bring them in the rulebook (returned when it is switched off)
    - Recent violations (smells) in nearby code
    - Positive examples of correct implementations from the same project
    - Warnings if your stated intent conflicts with must-conventions
    - Pointers to knowledge that is NOT bound to these paths but sits
      semantically next to a file of this kind (bindings record where work was
      DONE, so a rule written after a cleanup often binds to the wrong files)

    Args:
        paths: List of file paths you plan to edit, from the repository's root or absolute. An
            absolute path is checked against git on your machine: a file that is not this
            project's is named in the answer, with why, and gets no rules.
        project: Project UUID or name. Omit to see available projects.
        intent: Free-text description of what you plan to change.
        all_branches: Read every branch rather than the one your working tree is
            on. The branch itself is measured, never stated — a file you created
            on this branch lives only in its overlay, so without the measurement a rule bound
            to that file never reaches you. Omit it and you get the base graph,
            which is how this tool behaved before branches existed.
        repo: Repository id, when the project has several and the branch belongs
            to exactly one of them.
        include_project_rules: Also return the project-wide rules that apply to this edit. Leave it off
            with the AI Council hooks: they bring the rulebook before your first Read, Bash, Edit,
            MultiEdit or Write of a context window, and a person's limit that switches it off returns
            these rules here unasked. Set it without the hooks, or when the rulebook left rules out.
    """
    project_id = await resolve_project(project)
    repo_id = await resolve_repo(project_id, repo)
    client = get_client()
    placed = await place_caller_paths(client, project_id, paths)
    if placed.outside and not placed.asked:
        return "\n".join(("<convention_check>", *outside_lines(placed.outside), "</convention_check>"))
    asked = list(placed.asked)
    line = await read_line(client, project_id, repo_id, all_branches=all_branches)
    result = await client.check_conventions_before_editing(project_id, asked, intent=intent, line=line)
    nearby = await _retrieve_nearby_knowledge(client, project_id, asked, result, line=line)
    result, not_repeated = await _project_rules_for_the_reader(client, result, asked=include_project_rules)
    return "\n".join((*outside_lines(placed.outside), *not_repeated, _fmt_check(result, nearby=nearby)))


class _LimitsClient(Protocol):
    """The one gateway call the project-rule decision needs — narrower than the whole client."""

    async def context_delivery_limits(self) -> dict[str, Any]: ...


async def _project_rules_for_the_reader(
    client: _LimitsClient, result: dict[str, Any], *, asked: bool,
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The project-wide rules the check returns to this reader, and the line that counts the rest.

    Returned when the reader asked, or when the person's Context delivery limits switch the rulebook
    off — then no hook brings these rules, and the check is the agent's own ask (Profile says so).
    Otherwise they are counted, not repeated (CD-3). The limits are read only when there is a rule
    to decide about.
    """
    if asked or not result.get("project_conventions") or await _rulebook_switched_off(client):
        return result, ()
    return _without_project_rules(result)


async def _rulebook_switched_off(client: _LimitsClient) -> bool:
    """Whether the person's Context delivery limits stop the hooks handing over the rulebook.

    What it does NOT see: a `session_total` that has run out — that count lives in the hook on the
    person's machine — nor a client without the hooks. For those the line of `_without_project_rules`
    says when to ask again. Limits that cannot be read count as not switched off, cause in the log:
    the same line still reaches the reader.
    """
    try:
        limits = await client.context_delivery_limits()
    except Exception:  # noqa: BLE001 — any failure leaves the default, and the cause is logged
        logger.warning("could not read the caller's context-delivery limits; project rules counted, not returned",
                       exc_info=True)
        return False
    return DeliveryLimits.from_profile(limits).cap("rulebook_at_start", spent=0) == 0


def _without_project_rules(result: dict[str, Any]) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The check's answer without the project-wide rules, and the one line that counts them (CD-3).

    What it does NOT do: know whether the reader's window holds the rulebook. Only the client sees a
    compaction, so the server cannot; the omission is the default instead, and it is safe for a
    session with the AI Council hooks by construction — the delivery hook hands the rulebook over
    before the first Read, Bash, Edit, MultiEdit or Write of every window, so no edit runs without it.
    Nor does it claim the window holds the WHOLE book: a rulebook over its channel or the person's
    limit says how many rules it left out, and the line names that case, the window before its first
    such call, and a client without the hooks as the times to ask with `include_project_rules=True`.
    """
    project_rules = list(result.get("project_conventions") or [])
    if not project_rules:
        return result, ()
    count = len(project_rules)
    line = (
        f'<project_rules_not_repeated count="{count}">{count} project-wide rules apply to this edit '
        "and are not repeated here: the AI Council hooks hand them to your context window in the "
        "project rulebook, before its first Read, Bash, Edit, MultiEdit or Write. Call again with "
        "include_project_rules=True in a client without those hooks, if one of those calls has run in "
        "this window and no rulebook is in your context, or if the rulebook says it left rules out; "
        "list_conventions() lists every rule.</project_rules_not_repeated>"
    )
    return {**result, "project_conventions": []}, (line,)


@mcp.tool()
async def find_similar_implementations(
    description: str,
    project: str | None = None,
    entity_type: str = "",
    limit: int = 10,
) -> str:
    """Call BEFORE writing new code — INSTEAD of inventing a pattern from scratch. Returns semantically similar existing
    implementations to align with.

    Use this to discover how similar things are already done in this
    project before implementing something new. Returns ranked results
    with code fragments, detected patterns, and linked knowledge entries.

        Response size: one page. Results are kept whole, best first, beside the knowledge
        blocks that share the page; `total` is how many the search returned and
        `budget_omitted` how many did not fit (audit AF-107).

    Args:
        description: Natural language description of what you're looking for.
        project: Project UUID or name. Omit to see available projects.
        entity_type: Optional filter — "Class", "Function", "Module", etc.
        limit: Maximum results (1-50, default 10).
    """
    project_id = await resolve_project(project)
    client = get_client()
    result = await client.find_similar_implementations(
        project_id, description, entity_type=entity_type, limit=limit, line=await read_line(client, project_id),
    )
    return _fmt_similar(result)
