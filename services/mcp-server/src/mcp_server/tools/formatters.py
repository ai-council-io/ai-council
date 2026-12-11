"""XML formatters for MCP tool responses.

LLMs (especially Claude) process XML-tagged context more accurately than raw JSON:
- XML tags act as semantic boundaries, not just formatting
- LLMs distinguish authoritative vs approximate data via source attributes
- Nested structure maps naturally to hierarchical code analysis data

See: knowledge/note/675edcb2b46343c0a5b137f09a5232b7 §4 (context format)
Ref: https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
"""

from __future__ import annotations

import re
from typing import Any, cast
from xml.sax.saxutils import quoteattr

from ai_council_shared.fqn import without_entity_suffix
from ai_council_shared.testness import is_test_fqn, is_test_node

from mcp_server.tools.path_explanation import explain_path, explain_usage
from mcp_server.tools.response_budget import (
    ARCHITECTURE_RESPONSE_BUDGET_CHARS,
    GRAPH_RESPONSE_BUDGET_CHARS,
    SEARCH_RESPONSE_BUDGET_CHARS,
    share_budget,
    take_within_budget,
    take_within_share,
)
from mcp_server.xml_text import xml_attr, xml_text

# UUID::type/path → type/path (strip project UUID prefix from FQN)
_PROJECT_PREFIX_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}::"
)


def _attr(key: str, value: object) -> str:
    """Format a single XML attribute."""
    return f" {key}={quoteattr(str(value))}"


# Attribute keys whose values are FQNs and should be cleaned.
_FQN_KEYS = frozenset({"fqn", "source", "target"})


def _attrs(**kwargs: object) -> str:
    """Format multiple XML attributes, skipping None values."""
    parts: list[str] = []
    for k, v in kwargs.items():
        if v is not None:
            val = clean_fqn(str(v)) if k in _FQN_KEYS else v
            parts.append(_attr(k, val))
    return "".join(parts)


# ---------------------------------------------------------------------------
# Architecture overview
# ---------------------------------------------------------------------------


def format_architecture(data: dict[str, Any]) -> str:
    """Format architecture overview as XML, inside `ARCHITECTURE_RESPONSE_BUDGET_CHARS`.

    What it does NOT do: show every member and every pattern of a large project. The size of
    this page is set by the PROJECT — no argument bounds it — and Keycloak's came to 355 698
    characters (1 954 patterns, 998 subsystem members) that no client could take. So the four
    sections SHARE the budget (`share_budget`, the `format_graph` shape): a section that needs
    less than its share keeps it whole and the rest rolls to the sections still short. Inside
    groups and subsystems every element's own tag is kept — the names are the map of the
    system — and only their MEMBERS divide what remains, so one subsystem of 326 packages cannot
    push the other ten off the page. Patterns are kept most-confident first.

    Every `count` is what the project HAS; what did not fit is named separately as
    `budget_omitted` on the element that lost it. A page that simply ends reads as a small
    architecture, which is a false fact rather than a shorter answer.

    Empty means: this project has no architecture groups, not that a query missed
    them. The caller supplies no words here — the page is the whole of what L6
    produced — so an empty one is a fact about the analysis, and the honest next
    step is to run one, not to rephrase (audit AF-119).
    """
    style = data.get("architecture_style") or "unknown"
    groups = [_group_item(g) for g in data.get("groups", []) or []]
    subsystems = [
        _MemberedItem(_attrs(name=s.get("name")), _member_lines(s.get("members") or []))
        for s in data.get("subsystems", []) or []
    ]
    violations = [_violation_line(v) for v in data.get("violations", []) or []]
    by_type = _patterns_by_type(data.get("patterns", []) or [])
    patterns = [_pattern_line(p) for p in _interleave_by_type(by_type)]
    type_counts = _type_counts_attr(by_type)

    head = f"<architecture_overview style={quoteattr(style)}>"
    tail = "</architecture_overview>"
    group_share, subsystem_share, violation_share, pattern_share = share_budget(
        [
            _membered_cost("groups", groups),
            _membered_cost("subsystems", subsystems),
            _rows_cost(violations),
            _rows_cost(patterns),
        ],
        ARCHITECTURE_RESPONSE_BUDGET_CHARS - len(head) - len(tail) - len(_PATTERN_NOTE)
        - len(type_counts) - 3,
    )

    lines: list[str] = [head]
    lines.extend(_render_membered("groups", groups, group_share))
    # Detected subsystems (Leiden communities) are a different lens from declared groups:
    # the de-facto module boundaries. When they diverge from the package layout, that gap is
    # architecture drift. Absent entirely when the analysis produced none.
    if subsystems:
        lines.extend(_render_membered("subsystems", subsystems, subsystem_share))
    lines.extend(_render_rows("violations", violations, violation_share))
    pattern_lines = _render_rows("patterns", patterns, pattern_share, extra=type_counts)
    lines.extend(pattern_lines)
    if "budget_omitted" in pattern_lines[0]:
        lines.append(_PATTERN_NOTE)
    lines.append(tail)
    return "\n".join(lines)


#: Where the patterns a cut left out can still be read — the one section with a tool that lists
#: it. Charged to the page before the sections share it, so printing it cannot overshoot.
_PATTERN_NOTE = (
    "  <note>Patterns: by_type counts every one; the examples take turns across the types, most "
    "confident first within a type. The rest of one type: "
    "search_code(label=&quot;DetectedPattern&quot;, query=&quot;&lt;type&gt;&quot;).</note>"
)


class _MemberedItem:
    """An element with its own attributes and its rendered child lines.

    A group or subsystem of the overview with its members, a riskiest target with its problems.
    """

    __slots__ = ("attrs", "members")

    def __init__(self, attrs: str, members: list[str]) -> None:
        self.attrs = attrs
        self.members = members


#: Room reserved in every element's tag for a ` budget_omitted="…"` it may yet need, so the
#: allowance computed before the cut still holds after it.
_OMITTED_ATTR_RESERVE = len(' budget_omitted="000000"')

#: The element names of the overview — a CLOSED set, looked up rather than passed in, so no
#: helper below can print a tag name nobody chose. Each value: the section's opening and closing
#: text, then (for sections that hold elements) the element's opening and closing text.
_ARCH_SECTIONS: dict[str, tuple[str, ...]] = {
    "groups": ("  <groups", "  </groups>", "    <group", "    </group>"),
    "subsystems": ("  <subsystems", "  </subsystems>", "    <subsystem", "    </subsystem>"),
    "violations": ("  <violations", "  </violations>"),
    "patterns": ("  <patterns", "  </patterns>"),
}

#: Attributes a section carries after its counts — fixed text, part of the same closed set.
_ARCH_SECTION_ATTRS: dict[str, str] = {"subsystems": ' detected_by="community_detection"'}


def _group_item(group: dict[str, Any]) -> _MemberedItem:
    attrs = _attrs(
        name=group.get("name"),
        type=group.get("group_type"),
        layer=group.get("layer_name"),
        style=group.get("architecture_style"),
    )
    return _MemberedItem(attrs, _member_lines(group.get("members") or []))


def _member_lines(members: list[Any]) -> list[str]:
    """Member elements in FQN order — deterministic, and neighbours in one package sit together.

    A list by contract: the gateway declares `members: list[str]` on both groups and subsystems.
    """
    return [
        f"      <member fqn={quoteattr(clean_fqn(m))} />"
        for m in sorted(str(m) for m in members)
    ]


def _violation_line(v: dict[str, Any]) -> str:
    attrs = _attrs(
        source=v.get("source_group"),
        target=v.get("target_group"),
        source_layer=v.get("source_layer"),
        target_layer=v.get("target_layer"),
    )
    evidence = v.get("evidence", [])
    if evidence:
        return f"    <violation{attrs}>{xml_text(', '.join(evidence))}</violation>"
    return f"    <violation{attrs} />"


def _pattern_rank(p: dict[str, Any]) -> tuple[float, str]:
    """Most confident first; the FQN breaks ties, so the cut is the same on every read."""
    try:
        confidence = float(p.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return (-confidence, str(p.get("fqn") or ""))


def _patterns_by_type(patterns: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Patterns grouped by type — most numerous type first — each group most confident first."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for p in sorted(patterns, key=_pattern_rank):
        groups.setdefault(str(p.get("pattern_type") or "unknown"), []).append(p)
    return dict(sorted(groups.items(), key=lambda item: (-len(item[1]), item[0])))


def _interleave_by_type(by_type: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """One of each type in turn, so any prefix of the list samples every type.

    Not "most confident first" across the whole list: confidence ties at 1.0 by the hundred, and
    the tie then went to the type name — measured on Keycloak 2026-09-23, 110 `factory` rows and
    no other type on the page.
    """
    queues = list(by_type.values())
    longest = max((len(q) for q in queues), default=0)
    return [q[i] for i in range(longest) for q in queues if i < len(q)]


def _type_counts_attr(by_type: dict[str, list[dict[str, Any]]]) -> str:
    """` by_type="factory=812 builder=301 …"` — every pattern counted, whatever the page shows."""
    if not by_type:
        return ""
    counts = " ".join(f"{t}={len(group)}" for t, group in by_type.items())
    return f" by_type={quoteattr(counts)}"


def _pattern_line(p: dict[str, Any]) -> str:
    attrs = _attrs(
        type=p.get("pattern_type"),
        level=p.get("level"),
        confidence=p.get("confidence"),
    )
    fqn = p.get("fqn", "") or ""
    # The FQN tail is the pattern's subject, shown whole (AF-199: no `name` property exists).
    short = fqn.rsplit("/", 1)[-1] if "/" in fqn else fqn
    return f"    <pattern{attrs}>{xml_text(short)}</pattern>"


def _rows_cost(rows: list[str]) -> int:
    return sum(len(row) + 1 for row in rows)


def _item_tag_cost(section: str, item: _MemberedItem) -> int:
    """What an element costs with no members: its tags, its count, and the reserved omission."""
    _, _, opening, closing = _ARCH_SECTIONS[section]
    count = f" members={quoteattr(str(len(item.members)))}>"
    return len(opening) + len(item.attrs) + len(count) + len(closing) + 2 + _OMITTED_ATTR_RESERVE


def _membered_cost(section: str, items: list[_MemberedItem]) -> int:
    return sum(_item_tag_cost(section, item) + _rows_cost(item.members) for item in items)


def _omitted_attr(omitted: int) -> str:
    return f" budget_omitted={quoteattr(str(omitted))}" if omitted else ""


def _render_rows(section: str, rows: list[str], budget: int, extra: str = "") -> list[str]:
    """A flat section: `count` is the project's, `budget_omitted` names what did not fit.

    ``extra`` is already-quoted attribute text the caller charged to the page itself.
    """
    opening, closing = _ARCH_SECTIONS[section][:2]
    if not rows:
        return [f'{opening} count="0" />']
    kept, omitted = take_within_share(rows, budget)
    return [
        f"{opening} count={quoteattr(str(len(rows)))}{_omitted_attr(omitted)}{extra}>",
        *kept,
        closing,
    ]


def _render_membered(section: str, items: list[_MemberedItem], budget: int) -> list[str]:
    """Groups or subsystems: every element's own tag first, then members share what is left.

    Only when not even the tags fit are whole elements dropped — in order, and named by
    `budget_omitted` on the section.
    """
    section_open, section_close, element_open, element_close = _ARCH_SECTIONS[section]
    tag_costs = [_item_tag_cost(section, item) for item in items]
    if sum(tag_costs) > budget:
        kept, dropped = take_within_budget(
            list(range(len(items))), size_of=lambda i: tag_costs[i], budget=budget,
        )
        member_shares = dict.fromkeys(kept, 0)
    else:
        kept, dropped = list(range(len(items))), 0
        shares = share_budget(
            [_rows_cost(item.members) for item in items], budget - sum(tag_costs),
        )
        member_shares = dict(enumerate(shares))

    lines = [
        f"{section_open} count={quoteattr(str(len(items)))}{_omitted_attr(dropped)}"
        f"{_ARCH_SECTION_ATTRS.get(section, '')}>"
    ]
    for i in kept:
        item = items[i]
        members, cut = take_within_share(item.members, member_shares[i])
        opening = (
            f"{element_open}{item.attrs} members={quoteattr(str(len(item.members)))}"
            f"{_omitted_attr(cut)}"
        )
        if members:
            lines.append(opening + ">")
            lines.extend(members)
            lines.append(element_close)
        else:
            lines.append(opening + " />")
    lines.append(section_close)
    return lines


# ---------------------------------------------------------------------------
# Quality dashboard
# ---------------------------------------------------------------------------


#: What a score reads as when the project carries no input for it. A WORD, not a
#: number: this attribute is read by an agent, and every numeric stand-in for
#: absence — 0.0, -1, "" — is a value it can compare, average and act on. The
#: whole point of the L9 change that made `score` nullable was to stop the
#: product publishing a verdict it never computed.
NOT_MEASURED = "not measured"


def _score_text(item: dict[str, Any] | None) -> str:
    """Rounded score, or `not measured` when the score is genuinely absent.

    `score` is `float | None` all the way from L9 (which omits it on a
    sub-attribute whose inputs the project does not have) through graph-service
    and the gateway. `str(None)` would print the word `None`, and `… or "0.0"`
    would print a perfect-failure score — the older forms did one each.
    """
    if item is None:
        return NOT_MEASURED
    rounded = _round(item.get("score"))
    return NOT_MEASURED if rounded is None else rounded


#: A fitness check whose input nothing measured — the status L9 writes (`not_measured`).
_FITNESS_NOT_MEASURED = "not_measured"

#: Each convention score the dashboard carries, beside the count of entities it stands on. The
#: pairs graph-service reads; held equal to `graph_service.domain.quality.CONVENTION_SCORES` by
#: `tests/unit/test_contracts/test_quality_absence_survives_to_the_reader.py`. Printing the dict
#: key by key would have shown each count as a convention of its own.
CONVENTION_SCORES: tuple[tuple[str, str], ...] = (
    ("naming_style_score", "naming_judged"),
    ("type_hint_coverage", "type_hint_measured"),
    ("docstring_coverage", "docstring_applicable"),
)


def _evidence_attrs(item: dict[str, Any] | None) -> str:
    """What an attribute's score stands on, and why one is missing — where the agent reads it.

    L9 writes three of these into the evidence, and each is a blind spot or a denominator that a
    bare number hides:

    * `unmeasured` — the sub-attributes left out of an average, so an overall score cannot be
      mistaken for a complete one;
    * `basis` — what the number was computed over (reliability: how many production packages,
      how many named by a smell);
    * `reason` — why there is no number (security: nothing native measures it, and what would).

    A blind spot recorded only in a report nobody opens is not declared.
    """
    if not item:
        return ""
    evidence = item.get("evidence") or {}
    attrs = ""
    missing = evidence.get("unmeasured")
    if isinstance(missing, list) and missing:
        attrs += f" unmeasured={quoteattr(', '.join(str(m) for m in missing))}"
    for key in ("basis", "reason"):
        value = evidence.get(key)
        if isinstance(value, str) and value:
            attrs += f" {key}={quoteattr(value)}"
    return attrs


def format_quality(data: dict[str, Any]) -> str:
    """Format quality dashboard as XML.

    A failed counting check lists the offenders the analysis named for it (`offenders`), with
    file paths and line numbers. Nothing here guesses them: the complexity check used to borrow
    the `long_method` smells through a map keyed by its display name, and listed long, simple
    methods under a count of complex ones.
    """
    lines: list[str] = ["<quality_dashboard>"]
    # First, above the scores: a section listed here was NOT read, so its absence below is not a
    # finding about the project.
    lines.extend(fmt_degraded(data))

    # ISO 25010 scores — API returns flat list with attribute+sub_attribute
    scores = data.get("quality_scores", data.get("scores", []))
    if scores:
        # Group by top-level attribute
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in scores:
            attr_name = item.get("attribute", "")
            grouped.setdefault(attr_name, []).append(item)

        lines.append("  <iso25010_scores>")
        for attr_name, items in grouped.items():
            overall = next((i for i in items if i.get("sub_attribute") == "overall"), None)
            subs = [i for i in items if i.get("sub_attribute") != "overall"]
            top_score = _score_text(overall)

            if subs:
                lines.append(
                    f"    <attribute name={quoteattr(attr_name)} "
                    f"score={quoteattr(top_score)}{_evidence_attrs(overall)}>",
                )
                for sub in subs:
                    sub_name = sub.get("sub_attribute") or sub.get("name", "")
                    lines.append(f"      <sub name={quoteattr(sub_name)} score={quoteattr(_score_text(sub))} />")
                lines.append("    </attribute>")
            else:
                lines.append(
                    f"    <attribute name={quoteattr(attr_name)} "
                    f"score={quoteattr(top_score)}{_evidence_attrs(overall)} />",
                )
        lines.append("  </iso25010_scores>")

    # Fitness functions
    fitness = data.get("fitness_functions", data.get("fitness", []))
    if fitness:
        statuses = [f.get("status") or _FITNESS_NOT_MEASURED for f in fitness]
        lines.append(
            f"  <fitness_functions total={quoteattr(str(len(fitness)))}"
            f" pass={quoteattr(str(statuses.count('pass')))}"
            f" warning={quoteattr(str(statuses.count('warning')))}"
            f" fail={quoteattr(str(statuses.count('fail')))}"
            f" not_measured={quoteattr(str(statuses.count(_FITNESS_NOT_MEASURED)))}>"
        )
        for f, ff_status in zip(fitness, statuses, strict=True):
            # `current_value`, the field the API carries — this read `value`, which nothing
            # sends, so no check's measured value ever reached an agent (found 2026-09-23). A
            # `not_measured` check has none, and `_attrs` leaves the attribute out.
            attrs = _attrs(name=f.get("name"), status=ff_status, value=f.get("current_value"))

            offenders = (f.get("offenders") or []) if ff_status == "fail" else []
            if offenders:
                lines.append(f"    <function{attrs}>")
                lines.extend(_offender_lines(offenders, f.get("current_value")))
                lines.append("    </function>")
            else:
                lines.append(f"    <function{attrs} />")
        lines.append("  </fitness_functions>")

    # Fitness summary (if present)
    summary = data.get("fitness_summary")
    if summary:
        attrs = _attrs(
            total=summary.get("total"),
            **{k: v for k, v in summary.items() if k != "total"},
        )
        lines.append(f"  <fitness_summary{attrs} />")

    # Conventions — every score, `not measured` where nothing could be, beside its count
    conventions = data.get("conventions")
    if isinstance(conventions, dict) and conventions:
        lines.append(f"  <conventions count={quoteattr(str(len(CONVENTION_SCORES)))}>")
        for score_key, count_key in CONVENTION_SCORES:
            score = _round(conventions.get(score_key))
            attrs = _attrs(
                name=score_key, compliance=NOT_MEASURED if score is None else score,
                entities=conventions.get(count_key),
            )
            lines.append(f"    <convention{attrs} />")
        lines.append("  </conventions>")

    lines.append("</quality_dashboard>")
    return "\n".join(lines)


def _offender_lines(offenders: list[dict[str, Any]], current_value: str | None) -> list[str]:
    """The named offenders of a failed check, and how many of its count they leave unnamed.

    The remainder is the check's own count minus the names shown — the analysis names its first
    few and counts them all, so the length of the list is not the number of offenders.
    """
    lines = [
        f"      <violation{_attrs(path=o.get('file_path'), line=o.get('start_line'), fqn=o.get('fqn'))}>"
        f"{xml_text(o.get('name') or '')} ({xml_text(o.get('detail') or '')})</violation>"
        for o in offenders
    ]
    total = int(current_value) if current_value and current_value.isdigit() else len(offenders)
    if total > len(offenders):
        lines.append(f"      <truncated remaining={quoteattr(str(total - len(offenders)))} />")
    return lines


# ---------------------------------------------------------------------------
# Entity context
# ---------------------------------------------------------------------------


def _pattern_subject(fqn: str) -> str:
    """The participants a detected pattern is about, read off its FQN.

    `{project}::pattern/{type}:{participant names, sorted, dash-joined}@{hash}`. Only
    the tail after the first `:` is taken, without the hash of the participants'
    FQNs that tells two patterns of one name apart — it names no participant a
    person could read. The names are shown VERBATIM rather than split on `-`: a
    participant whose own name contains a dash would make the split wrong, and a
    subject shown wrongly is worse than one shown whole.

    Empty for a pattern whose FQN did not arrive, which is a fact about the
    payload rather than about the pattern.
    """
    if not fqn:
        return ""
    tail = fqn.rsplit("/", 1)[-1]
    return without_entity_suffix(tail.split(":", 1)[1] if ":" in tail else tail)


def format_entity(data: dict[str, Any], exclude_tests: bool = True) -> str:
    """Format entity context as XML.

    Empty means: this ENTITY has none of that axis — the caller named an FQN, not a
    search term, so nothing here can be a vocabulary miss. The axes whose absence a
    reader could misread anyway carry `count="0"` explicitly; see the conventions and
    knowledge blocks below (audit AF-105, AF-119).
    """
    entity = data.get("entity", data)
    fqn = clean_fqn(entity.get("fqn", ""))
    name = entity.get("name", "")
    node_type = entity.get("node_type", "")

    lines: list[str] = [f"<entity fqn={quoteattr(fqn)} type={quoteattr(node_type)} name={quoteattr(name)}>"]

    # Location (file_path + start_line)
    file_path = entity.get("file_path")
    start_line = entity.get("start_line")
    if file_path:
        loc_attrs = _attrs(path=file_path, line=start_line)
        lines.append(f"  <location{loc_attrs} />")

    # Breadcrumb
    breadcrumb = data.get("breadcrumb", [])
    if breadcrumb:
        crumbs = " > ".join(
            b.get("name", "") for b in breadcrumb
        )
        lines.append(f"  <breadcrumb>{xml_text(crumbs)}</breadcrumb>")

    # Properties
    props = entity.get("properties", {})
    if props:
        prop_attrs = _attrs(
            loc=props.get("loc"),
            complexity=props.get("cyclomatic_complexity"),
            methods=props.get("method_count"),
        )
        if prop_attrs.strip():
            lines.append(f"  <properties{prop_attrs} />")

    # Dependencies
    deps = data.get("dependencies", [])
    if deps:
        external = [d for d in deps if not d.get("internal")]
        internal = [d for d in deps if d.get("internal")]
        lines.append(f"  <dependencies count={quoteattr(str(len(deps)))}>")
        # `candidates`: the call was drawn to each of that many declarations it may reach (ADR-197) —
        # this row may not be its target. Absent on an exact edge.
        for d in external:
            attrs = _attrs(
                fqn=d.get("fqn"), name=d.get("name"), type=d.get("edge_type"), candidates=d.get("candidates"),
            )
            lines.append(f"    <dep{attrs} />")
        if internal:
            lines.append(f"    <internal count={quoteattr(str(len(internal)))}>")
            for d in internal:
                attrs = _attrs(name=d.get("name"), type=d.get("edge_type"), candidates=d.get("candidates"))
                lines.append(f"      <dep{attrs} />")
            lines.append("    </internal>")
        lines.append("  </dependencies>")

    # Dependents (reverse dependencies)
    dependents = data.get("dependents", [])
    if exclude_tests:
        dependents = [d for d in dependents if not is_test_fqn(d.get("fqn", ""))]
    if dependents:
        lines.append(f"  <dependents count={quoteattr(str(len(dependents)))}>")
        for d in dependents:
            attrs = _attrs(
                fqn=d.get("fqn"), name=d.get("name"), type=d.get("edge_type"), candidates=d.get("candidates"),
                path=d.get("file_path"), line=d.get("start_line"),
            )
            lines.append(f"    <dep{attrs} />")
        lines.append("  </dependents>")

    # Children (methods/nested classes)
    children = data.get("children", [])
    if children:
        lines.append(f"  <children count={quoteattr(str(len(children)))}>")
        for c in children:
            attrs = _attrs(
                fqn=c.get("fqn"), name=c.get("name"),
                type=c.get("node_type"), line=c.get("start_line"),
            )
            lines.append(f"    <child{attrs} />")
        lines.append("  </children>")

    # Smells
    smells = data.get("smells", [])
    if smells:
        lines.append(f"  <smells count={quoteattr(str(len(smells)))}>")
        for s in smells:
            attrs = _attrs(type=s.get("smell_type"), severity=s.get("severity"))
            desc = s.get("description") or s.get("evidence") or ""
            if desc:
                lines.append(f"    <smell{attrs}>{xml_text(str(desc))}</smell>")
            else:
                lines.append(f"    <smell{attrs} />")
        lines.append("  </smells>")

    # Patterns
    #
    # `role` and `fqn` are rendered here since audit AF-199. Both were already
    # produced and declared at every hop — the Cypher selected `r.role`, the
    # gateway schema named it, the TS type named it — and this renderer, the last
    # reader, printed neither. `<pattern type="repository" confidence="0.9" />`
    # cannot answer WHICH repository or what this entity does in it.
    #
    # The subject comes from the FQN rather than from a `name` property, and that
    # is a decision recorded in the graph schema (`knowledge/note/1149a495468347efa78da9a106d06e8a`):
    # the participants are the authority, the FQN is derived from them, and a third copy on the node would
    # be the one that drifts.
    patterns = data.get("patterns", [])
    if patterns:
        lines.append(f"  <patterns count={quoteattr(str(len(patterns)))}>")
        for p in patterns:
            attrs = _attrs(
                type=p.get("pattern_type"),
                subject=_pattern_subject(str(p.get("fqn") or "")),
                role=p.get("role"),
                confidence=p.get("confidence"),
            )
            lines.append(f"    <pattern{attrs} />")
        lines.append("  </patterns>")

    # Conventions (user-defined project rules)
    #
    # An EMPTY axis still renders here, and the other axes above do not, and that
    # is a distinction rather than an inconsistency. For dependencies or children,
    # nothing shown reads correctly as "this entity has none". For conventions and
    # knowledge it does not: both ALSO reach an agent through channels of their own
    # (`check_conventions_before_editing`, `get_knowledge`), so silence here is
    # equally readable as "this tool does not carry them" — and an agent that
    # concludes that stops asking. `count="0"` is the project's own rule for a
    # signal a reader acts on: quiet and absent must not look alike.
    entity_conventions = data.get("conventions", [])
    if not entity_conventions:
        lines.append('  <conventions count="0" />')
    if entity_conventions:
        lines.append(f"  <conventions count={quoteattr(str(len(entity_conventions)))}>")
        for c in entity_conventions:
            attrs = _attrs(severity=c.get("severity"), category=c.get("category"))
            conv_name = c.get("name", "")
            desc = c.get("description", "")
            lines.append(f"    <convention{attrs}>")
            lines.append(f"      <name>{xml_text(conv_name)}</name>")
            if desc:
                lines.append(f"      <description>{xml_text(desc)}</description>")
            lines.append("    </convention>")
        lines.append("  </conventions>")

    # Knowledge entries (decisions, notes, diagrams, changelogs) —
    # excerpts only; full bodies made a single explore_entity response
    # multi-screen (M8). Conventions are NOT affected (always full text).
    knowledge_entries = data.get("knowledge", [])
    if not knowledge_entries:
        # Same reason as `conventions` above: an agent that reads nothing here can
        # conclude this tool does not deliver knowledge, and stop asking.
        lines.append('  <knowledge count="0" />')
    if knowledge_entries:
        lines.append(f"  <knowledge count={quoteattr(str(len(knowledge_entries)))}>")
        for k in knowledge_entries:
            attrs = _attrs(
                type=k.get("type"), format=k.get("format"), fqn=k.get("fqn"),
            )
            title = k.get("title", "")
            content = k.get("content", "")
            lines.append(f"    <entry{attrs}>")
            lines.append(
                f"      <title>{xml_text(title)}{assembled_badge(k)}</title>",
            )
            if content:
                excerpt = content.strip()
                if len(excerpt) > 300:
                    excerpt = excerpt[:300] + "…"
                lines.append(f"      <excerpt>{xml_text(excerpt)}</excerpt>")
            lines.append("    </entry>")
        lines.append(
            "    <hint>Full texts: get_knowledge(fqn=...)</hint>"
        )
        lines.append("  </knowledge>")

    # Architecture group — API returns "arch_group" as a string name
    arch_group = data.get("arch_group") or data.get("architecture_group")
    if arch_group:
        if isinstance(arch_group, dict):
            attrs = _attrs(name=arch_group.get("name"), style=arch_group.get("style"))
        else:
            attrs = _attrs(name=arch_group)
        lines.append(f"  <architecture_group{attrs} />")

    lines.extend(_source_lines(data))
    lines.append("</entity>")
    return "\n".join(lines)


def _source_lines(data: dict[str, Any]) -> list[str]:
    """The entity's source — or why there is none: a missing <source> alone reads as "this has no code"."""
    snippet = data.get("source_snippet")
    if snippet:
        return [f"  <source>{xml_text(snippet)}</source>"]
    if snippet == "":
        return ['  <source empty="true" />']
    unavailable = data.get("source_unavailable_reason")
    if unavailable:
        return [f"  <source_unavailable>{xml_text(unavailable)}</source_unavailable>"]
    return []


# ---------------------------------------------------------------------------
# Dependency graph
# ---------------------------------------------------------------------------


def _call_coverage_lines(data: dict[str, Any], indent: str = "  ") -> list[str]:
    """What a missing call edge means for each language on this page (ADR-158).

    Without it an empty neighbourhood reads as "this code calls nothing" in a language whose
    analysis builds no call edges. Nothing is rendered when the answer read no calls: the graph's
    `level` (package, module) or a target that is not code already says why, and an empty block
    would only be noise.
    """
    told = data.get("call_coverage") or []
    if not told:
        return []
    lines = [f"{indent}<call_coverage>"]
    for item in told:
        attrs = _attrs(language=item.get("language"), calls=item.get("coverage"))
        lines.append(f"{indent}  <coverage{attrs}>{xml_text(str(item.get('note') or ''))}</coverage>")
    lines.append(f"{indent}</call_coverage>")
    return lines


def format_graph(
    data: dict[str, Any],
    level: str = "module",
    depth: int = 2,
    exclude_tests: bool = True,
) -> str:
    """Format dependency graph as XML, optionally filtering test nodes.

    Empty means: nothing was found within `depth` of the entity the caller named —
    an isolated node, or a depth too small. The centre is an FQN, so this is never a
    wording result; widening `depth` is the move, not rephrasing (audit AF-119).
    """
    nodes = data.get("nodes", [])
    edges = data.get("edges", [])

    if exclude_tests:
        test_fqns: set[str] = set()
        filtered_nodes: list[dict[str, Any]] = []
        for n in nodes:
            fqn = n.get("fqn", "")
            if is_test_fqn(fqn):
                test_fqns.add(fqn)
            else:
                filtered_nodes.append(n)
        nodes = filtered_nodes
        edges = [
            e for e in edges
            if e.get("source") not in test_fqns and e.get("target") not in test_fqns
        ]

    lines: list[str] = [
        f"<dependency_graph level={quoteattr(level)} depth={quoteattr(str(depth))}>",
        *_call_coverage_lines(data),
    ]

    # Budgeted since audit AF-107. This was the ONE surface of fourteen taking a
    # size argument whose answer nothing bounded: `depth` reaches 5, every other
    # tool caps its row (a snippet at 400 chars, a body read through a window),
    # and this one rendered whatever the traversal returned. Measured on a real
    # project, package level, depth 2: 60 nodes and 83 edges — depth 5 is not a
    # number anyone chose.
    #
    # Nodes and edges share the budget rather than each taking it in turn: a graph
    # is unreadable without both, and letting the nodes spend it all would leave an
    # edge list pointing at names that are not on the page.
    def _node_line(n: dict[str, Any]) -> str:
        node_name = n.get("name") or _short_name(
            clean_fqn(n.get("fqn", "")).rsplit("/", 1)[-1]
        )
        return f"    <node{_attrs(fqn=n.get('fqn'), type=n.get('node_type'), name=node_name)} />"

    node_lines = [_node_line(n) for n in nodes]
    edge_lines = [
        f"    <edge{_attrs(source=e.get('source'), target=e.get('target'), type=e.get('edge_type'))} />"
        for e in edges
    ]
    node_budget, edge_budget = share_budget(
        [sum(len(x) + 1 for x in node_lines), sum(len(x) + 1 for x in edge_lines)],
        GRAPH_RESPONSE_BUDGET_CHARS,
    )
    kept_nodes, dropped_nodes = take_within_budget(
        node_lines, size_of=lambda line: len(line) + 1, budget=node_budget,
    )
    kept_edges, dropped_edges = take_within_budget(
        edge_lines, size_of=lambda line: len(line) + 1, budget=edge_budget,
    )

    # `count` keeps reporting what the TRAVERSAL found, never what fitted — the two
    # are different facts, and conflating them would tell the caller the graph is
    # smaller than it is. What did not fit is named separately.
    nodes_attr = f"  <nodes count={quoteattr(str(len(nodes)))}"
    if dropped_nodes:
        nodes_attr += f" budget_omitted={quoteattr(str(dropped_nodes))}"
    lines.append(nodes_attr + ">")
    lines.extend(kept_nodes)
    lines.append("  </nodes>")

    edges_attr = f"  <edges count={quoteattr(str(len(edges)))}"
    if dropped_edges:
        edges_attr += f" budget_omitted={quoteattr(str(dropped_edges))}"
    lines.append(edges_attr + ">")
    lines.extend(kept_edges)
    lines.append("  </edges>")

    lines.append("</dependency_graph>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Search results
# ---------------------------------------------------------------------------


def _render_search_result(r: dict[str, Any], semantic: bool) -> str:
    """One `<result>` element — the unit the response budget is allowed to cut on.

    ``test="true"`` marks test code and hides nothing (ADR-204, owner's decision). The lexical
    row carries the graph's own mark; a semantic row has none in its vector, so it is judged by
    the rule the graph is marked by (`is_test_node`) on its path and FQN — which cannot see a
    node a layer marked by its own reading, such as a table only test code declares.
    """
    if semantic:
        fqn = str(r.get("fqn") or "")
        attrs = _attrs(
            fqn=r.get("fqn"),
            score=_round(r.get("score")),
            collection=r.get("collection"),
            path=r.get("file_path"),
            test="true" if is_test_node(fqn, {"file_path": r.get("file_path") or ""}) else None,
        )
        text = _clean_text(r.get("text", ""))
        if text:
            return f"  <result{attrs}>{xml_text(text)}</result>"
        return f"  <result{attrs} />"
    attrs = _attrs(
        fqn=r.get("fqn"),
        name=r.get("name"),
        type=r.get("node_type"),
        loc=r.get("loc"),
        path=r.get("file_path"),
        line=r.get("start_line"),
        test="true" if r.get("is_test") is True else None,
    )
    return f"  <result{attrs} />"


def _empty_search_note(query: str, how: str) -> str:
    """Why a search came back with nothing — the caller cannot tell without being told.

    Audit AF-119. `list_knowledge` learned this distinction and the other search
    surfaces did not, so an empty page there reads as the reassuring half of an
    ambiguity it cannot resolve:

        the words missed          a different name for the same thing exists here
        the project has none      nothing like it was ever analysed

    A caller that reads the second when the first is true stops looking and writes
    the thing that was already beside them. This says which reading the surface can
    and cannot support — it does NOT guess which one holds, because the surface has
    no evidence either way. Naming the retrieval MODE is what it does have: a
    lexical miss is a vocabulary result, a cosine miss is a meaning result, and the
    caller's next move differs.
    """
    if not query:
        return (
            '  <no_matches>Nothing matched. No query was given, so this is the whole '
            "set for the other filters, not a search result.</no_matches>"
        )
    return (
        f"  <no_matches>Nothing matched {xml_text(how)}. This does NOT establish that the project "
        f"has no such code — only that nothing answered these words. Try other wording, "
        f"a broader term, or the other search tool (search_code matches meaning, grep_code "
        f"matches text).</no_matches>"
    )


def format_search(
    data: dict[str, Any],
    semantic: bool = False,
    source: str | None = None,
) -> str:
    """Format search results as XML, bounded by whole rows (AM-4.3).

    `total` keeps reporting what the SEARCH found, not what fitted: the budget is a
    delivery limit, and conflating the two would tell the caller the project contains
    less than it does. What did not fit is reported as `budget_omitted`, because a page
    that simply ends looks complete and a caller that believes it saw everything stops
    looking.
    """
    results = data.get("results", [])
    query = data.get("query", "")
    total = data.get("total", len(results))
    # `source` is explicit for the token backoff (AM-13.2.b): that path matches WHOLE tokens
    # and requires all of them, which is different semantics from either substring or cosine.
    # A page that hides which retriever produced it invites conclusions the match model does
    # not support.
    source = source or ("qdrant" if semantic else "neo4j")

    rendered = [_render_search_result(r, semantic) for r in results]
    if not rendered:
        # Emitted on the SEARCH being empty, never on the budget having cut
        # everything — those are different facts and the second is reported by
        # `budget_omitted` below (audit AF-119).
        rendered = [_empty_search_note(
            str(query), "by meaning" if source == "qdrant" else "by name",
        )]
    kept, omitted = take_within_budget(
        rendered, size_of=lambda line: len(line) + 1,
        budget=SEARCH_RESPONSE_BUDGET_CHARS,
    )

    header = (
        f"<search_results query={quoteattr(query)} total={quoteattr(str(total))}"
        f" source={quoteattr(source)}"
    )
    diversified = int(data.get("diversified_omitted") or 0)
    if omitted or diversified:
        header += f' shown="{len(kept)}"'
    if omitted:
        header += f' budget_omitted="{omitted}"'
    if diversified:
        # Held back by the per-file cap rather than by size — a different remedy
        # (narrow the query, or search that file directly), so a different name.
        header += f' diversified_omitted="{diversified}"'
    header += ">"

    # Declared FIRST: a part of the search that did not answer (the written-knowledge lookup,
    # the token index) is not "nothing matched" (ADR-204).
    return "\n".join([header, *fmt_degraded(data), *kept, "</search_results>"])


# ---------------------------------------------------------------------------
# Usages (find_usages)
# ---------------------------------------------------------------------------


def format_usages(data: dict[str, Any], exclude_tests: bool = True) -> str:
    """Format find_usages results as XML.

    Empty means: nothing in the analysed graph references the FQN the caller named —
    a fact about that entity, not about the caller's words. One caveat the page
    itself carries: with `exclude_tests` on, test callers were dropped before the
    count, so "unused" here can mean "used only by tests" (audit AF-119).
    """
    target = clean_fqn(data.get("target_fqn", ""))
    usages = data.get("usages", [])
    if exclude_tests:
        usages = [u for u in usages if not is_test_fqn(u.get("fqn", ""))]
    total = len(usages)

    target_label = without_entity_suffix(target.rpartition(".")[2] or target.rpartition("/")[2] or target)
    lines: list[str] = [
        f'<usages target={quoteattr(target)} total={quoteattr(str(total))}>',
        *_call_coverage_lines(data),
    ]
    for u in usages:
        attrs = _attrs(
            fqn=u.get("fqn"), name=u.get("name"),
            type=u.get("edge_type"), node_type=u.get("node_type"),
            provenance=u.get("provenance"), candidates=u.get("candidates"),
            path=u.get("file_path"), line=u.get("start_line"),
        )
        # AM-4.5: the relationship spelled out. The edge type was already an attribute,
        # but which side calls which was left for the reader to infer.
        explanation = explain_usage(
            {"name": u.get("name"), "type": u.get("node_type")},
            edge_type=str(u.get("edge_type") or ""),
            target_name=target_label,
            provenance=str(u.get("provenance") or ""),
            candidates=u.get("candidates"),
        )
        lines.append(f"  <usage{attrs}>{xml_text(explanation)}</usage>")
    lines.append("</usages>")
    return "\n".join(lines)


#: Character budget for one architecture-history answer. A real project's architecture is
#: hundreds of edges — 558 on this repo — and rendering all of them costs ~90 KB, which is
#: most of an agent's working context spent on a list it will scan once. Same reasoning and
#: same order of magnitude as the convention budget next door.
_HISTORY_BUDGET_CHARS = 20_000


def _history_edge_cost(row: dict[str, Any]) -> int:
    return len(_history_edge(row)) + 1


def _history_edge(row: dict[str, Any]) -> str:
    attrs = _attrs(
        source=clean_fqn(str(row.get("source") or "")),
        target=clean_fqn(str(row.get("target") or "")),
        kind=row.get("kind"),
        since=row.get("valid_from"),
        until=row.get("valid_until"),
        layer=row.get("layer"),
        branch=row.get("layer_branch"),
    )
    return f"  <edge{attrs}/>"


def format_architecture_history(data: dict[str, Any]) -> str:
    """Format an architecture-history answer (AM-9.2, ADR-064).

    The explanation goes FIRST and on its own, before any edge list. Three of the four things
    this tool can answer are "we do not know", and each of them renders as a short or empty
    edge list — which reads exactly like "the architecture had no dependencies then" unless the
    reason is stated before the reader reaches the data.

    Empty means: whichever of those four the `explanation` above names — and it always
    names one, which is why this page needs no separate note (audit AF-119).
    """
    status = str(data.get("status") or "")
    # `kinds` is rendered, not dropped: this tool covers ONLY architectural edges, so a reader
    # who does not see the list will read "no CALLS changed" out of an answer that never looked
    # at CALLS.
    kinds = ", ".join(str(k) for k in data.get("kinds") or [])
    lines: list[str] = [
        f"<architecture_history at={quoteattr(str(data.get('at') or ''))} "
        f"status={quoteattr(status)} covers={quoteattr(kinds)}>",
    ]

    if data.get("explanation"):
        lines.append(f"  <explanation>{xml_text(str(data['explanation']))}</explanation>")
    for note in data.get("notes") or []:
        lines.append(f"  <note>{xml_text(str(note))}</note>")

    line = data.get("line") or {}
    history = data.get("history") or {}
    lines.append(
        "  <line" + _attrs(
            branch=line.get("branch") or "(base)",
            own_history=str(bool(line.get("has_own_layer"))).lower(),
            recorded_from=history.get("starts_at"),
            # Where the retention window cuts, and when the history last moved.
            # Both are rendered because both bound what an answer can mean: a
            # question behind `retained_from` cannot be answered in full, and
            # "nothing changed" only makes sense next to the last time anything
            # was recorded at all.
            retained_from=history.get("retained_from") or None,
            last_change=history.get("last_change_at") or None,
            versions=history.get("versions"),
        ) + "/>",
    )
    resolution = data.get("resolution") or {}
    if resolution:
        # The scale's own resolution, said out loud (AF-64). Without it a reader
        # asks this timeline questions it cannot answer — "did this exist at
        # 14:05" — and reads the nearest run's answer as if it were one.
        lines.append(
            "  <resolution" + _attrs(unit=resolution.get("unit")) + ">"
            + xml_text(str(resolution.get("note") or "")) + "</resolution>",
        )

    diff = data.get("diff")
    if diff is not None:
        lines.append(
            f"  <diff from={quoteattr(str(data.get('at') or ''))} "
            f"to={quoteattr(str(data.get('compare_to') or ''))}>",
        )
        for bucket in ("appeared", "disappeared", "changed"):
            rows = diff.get(bucket) or []
            kept, omitted = take_within_budget(
                rows, _history_edge_cost, budget=_HISTORY_BUDGET_CHARS // 3,
            )
            lines.append(
                f"    <{bucket}{_attrs(count=len(rows), shown=len(kept), omitted=omitted or None)}>",
            )
            lines.extend(f"  {_history_edge(row)}" for row in kept)
            lines.append(f"    </{bucket}>")
        lines.append("  </diff>")
    else:
        rows = data.get("edges") or []
        kept, omitted = take_within_budget(
            rows, _history_edge_cost, budget=_HISTORY_BUDGET_CHARS,
        )
        lines.append(
            "  <edges" + _attrs(
                total=data.get("total", 0), shown=len(kept), omitted=omitted or None,
            ) + ">",
        )
        lines.extend(_history_edge(row) for row in kept)
        lines.append("  </edges>")
        if omitted:
            # A whole architecture does not fit in one answer, and a silently short list
            # reads as a small architecture. Naming the narrowing — and how to narrow it
            # deliberately instead — is the difference between a page and a wrong fact.
            lines.append(
                f"  <truncated>{omitted} more edges did not fit. Narrow with `kinds` "
                f"(e.g. kinds=\"DEPENDS_ON\"), or pass `compare_to` — the diff between two "
                f"moments is far smaller than either snapshot and is usually the real "
                f"question.</truncated>",
            )

    lines.append("</architecture_history>")
    return "\n".join(lines)


def format_path(data: dict[str, Any]) -> str:
    """Format find_path results as an ordered node/edge chain.

    Each hop carries its edge type, direction, and provenance so the agent can
    tell a ground-truth link ([EXTRACTED]) from a heuristic one ([INFERRED]).
    """
    src = clean_fqn(data.get("from_fqn", ""))
    dst = clean_fqn(data.get("to_fqn", ""))
    coverage = _call_coverage_lines(data)
    if not data.get("found"):
        reason = data.get("reason") or "no path found"
        head = f"<path from={quoteattr(src)} to={quoteattr(dst)} " f'found="false">{xml_text(str(reason))}'
        # "No path over CALLS" in a language whose calls are not built says nothing about calls.
        return "\n".join([head, *coverage, "</path>"]) if coverage else f"{head}</path>"

    nodes = data.get("nodes", [])
    edges = data.get("edges", [])
    length = str(data.get("length", len(edges)))
    lines: list[str] = [
        f"<path from={quoteattr(src)} to={quoteattr(dst)} "
        f'found="true" length={quoteattr(length)}>',
        *coverage,
    ]
    # AM-4.5: the same chain as one readable line, before the per-hop elements. The
    # elements stay for anything parsing the response; this is for the reader, who
    # otherwise reassembles the relationship across six lines of XML.
    explanation = explain_path(nodes, edges)
    if explanation:
        lines.append(f"  <explanation>{xml_text(explanation)}</explanation>")
    for i, node in enumerate(nodes):
        n_attrs = _attrs(
            fqn=clean_fqn(node.get("fqn", "")),
            name=node.get("name"),
            type=node.get("type"),
        )
        lines.append(f"  <node{n_attrs} />")
        if i < len(edges):
            edge = edges[i]
            arrow = "-->" if edge.get("source") == node.get("fqn") else "<--"
            prov = str(edge.get("provenance") or "INFERRED")
            lines.append(
                f"  <edge type={quoteattr(str(edge.get('type', '')))} "
                f"dir={quoteattr(arrow)} provenance={quoteattr(prov)} />"
            )
    lines.append("</path>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Code search (grep)
# ---------------------------------------------------------------------------


def _render_grep_match(m: dict[str, Any]) -> list[str]:
    """Render one match, interleaving context lines when present.

    Context entries arrive as ``"<line_no>: <text>"`` strings; the matched
    line is merged in at its own number and marked with ``>`` so the reader
    sees it among its neighbours in file order.
    """
    line_no = m.get("line_number", 0)
    content = m.get("line_content") or ""
    context = m.get("context") or []
    if not context:
        return [f"    <match line=\"{line_no}\">{xml_text(content.strip())}</match>"]

    # Keep the original indentation so the match aligns with its
    # context neighbours (which arrive with indentation preserved).
    rows: list[tuple[int, str]] = [(int(line_no), f"> {line_no}: {content}")]
    for entry in context:
        num_text, _, rest = entry.partition(":")
        try:
            rows.append((int(num_text), f"  {num_text}:{rest}"))
        except ValueError:
            rows.append((0, f"  {entry}"))
    rows.sort(key=lambda r: r[0])
    body = "\n".join(xml_text(text) for _, text in rows)
    return [f"    <match line=\"{line_no}\">", body, "    </match>"]


def format_code_search(
    data: dict[str, Any],
    *,
    regex: bool = False,
    regex_reading: dict[str, Any] | None = None,
) -> str:
    """Format code search (grep) results as XML, grouped per file.

    ``regex`` is how the caller ASKED, and it decides how an empty answer describes itself —
    "nothing matched as literal text" about a regex search was this renderer's own mistake
    until 2026-09-28. ``regex_reading`` is the second answer ``grep_code`` asks for when a
    LITERAL search found nothing for a pattern written as a regex. When that reading found
    something, IT is the answer rendered, marked ``read_as="regex"`` and explained before the
    first match, because matches of another question passed off as matches of this one would
    be worse than the zero.
    """
    if regex_reading is not None and (
        regex_reading.get("matches") or regex_reading.get("truncated")
    ):
        return _format_code_search(regex_reading, how="as a regex", read_as_regex=True)
    if regex:
        how = "as a regex"
    elif regex_reading is not None:
        how = "as literal text, nor as a regex"
    else:
        how = "as literal text"
    return _format_code_search(data, how=how, read_as_regex=False)


#: Said before the first match of a regex reading the caller did not ask for.
_REGEX_READING_NOTE = (
    "  <regex_reading literal_total=\"0\">Nothing matched this pattern as literal text, "
    "which is what grep_code searches unless regex=true. The pattern carries regex syntax, so "
    "it was also searched as a regex: the matches below are REGEX matches. Pass regex=true to "
    "ask for that directly; if you meant these characters literally, nothing in the project "
    "contains them.</regex_reading>"
)


def _format_code_search(data: dict[str, Any], *, how: str, read_as_regex: bool) -> str:
    matches = data.get("matches") or []
    query = data.get("query") or ""
    total = data.get("total", len(matches))
    truncated = data.get("truncated", False)
    # "" (completed) | "limit" (raise --limit) | "max_files"/"max_bytes"
    # /"max_walltime" (project too large; narrow --glob or --pattern).
    reason = data.get("truncation_reason") or ""
    caps = {
        c.get("file_path"): c.get("total_matches")
        for c in data.get("capped_files") or []
    }

    header = (
        f"<code_search query={quoteattr(query)}"
        f" total={quoteattr(str(total))}"
        f" truncated={quoteattr(str(truncated).lower())}"
    )
    if reason:
        header += f" truncation_reason={quoteattr(reason)}"
    if read_as_regex:
        header += ' read_as="regex"'
    header += ">"
    lines: list[str] = [header]
    if read_as_regex:
        lines.append(_REGEX_READING_NOTE)

    if not matches and truncated:
        # A zero from a scan that STOPPED is not a zero from a scan that looked. The
        # walker gives up at its own caps (`max_files`, `max_bytes`, `max_walltime`)
        # and still answers `total="0"`, and the ordinary note below would then say
        # "nothing answered these words" about files nobody opened.
        #
        # Reported by a user on 2026-09-10, who read `total=0 truncated=true
        # truncation_reason="max_files"` as evidence that new code was missing from the
        # analysed snapshot. It may well have been — but this answer could not tell
        # them, and it did not say so.
        lines.append(
            f'  <no_matches scan={quoteattr("incomplete")} stopped={quoteattr(reason)}>'
            "Nothing matched in the part of the project this scan reached, and it "
            f"stopped at its {xml_text(reason)} cap before covering the rest. So this "
            "zero says nothing about your pattern OR about the project — it is the "
            "scan giving up, not an answer. Anchor the glob at the project root so the "
            "scan enters only that part: a leading / and the path as this tool prints it, "
            "repository first — grep_code(glob=&quot;/my-repo/src/**/*.ts&quot;). A glob "
            "without the leading / still walks every file. Or use a more selective "
            "pattern, and run it again."
            "</no_matches>",
        )
    elif not matches:
        # A grep that found nothing is a statement about the PATTERN, not about the
        # project — and `total="0"` alone was equally readable as either (AF-119).
        lines.append(_empty_search_note(str(query), how))

    by_file: dict[str, list[dict[str, Any]]] = {}
    for m in matches:
        by_file.setdefault(m.get("file_path", ""), []).append(m)

    # A file block is the budget's unit (AM-4.3): an opened `<file>` without its
    # `</file>` is malformed XML, so a file is rendered whole or not at all.
    blocks: list[list[str]] = []
    for path, file_matches in by_file.items():
        file_attrs = f" path={quoteattr(path)} matches=\"{len(file_matches)}\""
        if path in caps:
            file_attrs += f' total="{xml_attr(str(caps[path]))}"'
        block = [f"  <file{file_attrs}>"]
        for m in file_matches:
            block.extend(_render_grep_match(m))
        block.append("  </file>")
        blocks.append(block)

    kept_blocks, omitted_files = take_within_budget(
        blocks,
        size_of=lambda block: sum(len(line) + 1 for line in block),
        budget=SEARCH_RESPONSE_BUDGET_CHARS,
    )
    if omitted_files:
        # Inserted into the header that was already composed above, so the caller sees
        # the omission before reading the rows rather than discovering it by counting.
        lines[0] = lines[0][:-1] + f' budget_omitted_files="{omitted_files}">'
    for block in kept_blocks:
        lines.extend(block)
    lines.append("</code_search>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Project overview
# ---------------------------------------------------------------------------


def format_project_overview(data: dict[str, Any]) -> str:
    """Format project overview as XML."""
    project = data.get("project", {})
    stats = data.get("stats", {})

    attrs = _attrs(
        id=project.get("id"),
        name=project.get("name"),
        language=project.get("language"),
    )
    lines: list[str] = [f"<project{attrs}>"]
    lines.extend(fmt_degraded(data))

    repo = project.get("repository_url", "")
    if repo:
        lines.append(f"  <repository>{xml_text(repo)}</repository>")

    # Stats: accept both dict {type: count} and list [{label, count}] formats
    nodes_by_type = stats.get("nodes_by_type", {})
    edges_by_type = stats.get("edges_by_type", {})
    node_counts = stats.get("node_counts", [])
    edge_counts = stats.get("edge_counts", [])
    total_nodes = stats.get("total_nodes")
    total_edges = stats.get("total_edges")

    has_stats = nodes_by_type or edges_by_type or node_counts or edge_counts
    if has_stats:
        total_attrs = _attrs(nodes=total_nodes, edges=total_edges)
        lines.append(f"  <stats{total_attrs}>")

        # Node counts
        if nodes_by_type:
            lines.append("    <node_counts>")
            for label, count in sorted(nodes_by_type.items(), key=lambda x: -int(x[1])):
                lines.append(f"      <label name={quoteattr(str(label))} count={quoteattr(str(count))} />")
            lines.append("    </node_counts>")
        elif node_counts:
            lines.append("    <node_counts>")
            for nc in node_counts:
                name = quoteattr(str(nc.get("label", "")))
                count = quoteattr(str(nc.get("count", 0)))
                lines.append(f"      <label name={name} count={count} />")
            lines.append("    </node_counts>")

        # Edge counts
        if edges_by_type:
            lines.append("    <edge_counts>")
            for rel_type, count in sorted(edges_by_type.items(), key=lambda x: -int(x[1])):
                lines.append(f"      <type name={quoteattr(str(rel_type))} count={quoteattr(str(count))} />")
            lines.append("    </edge_counts>")
        elif edge_counts:
            lines.append("    <edge_counts>")
            for ec in edge_counts:
                name = quoteattr(str(ec.get("rel_type", "")))
                count = quoteattr(str(ec.get("count", 0)))
                lines.append(f"      <type name={name} count={count} />")
            lines.append("    </edge_counts>")

        lines.append("  </stats>")

    lines.append("</project>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Answer (RAG pipeline)
# ---------------------------------------------------------------------------


def format_answer(data: dict[str, Any]) -> str:
    """Format the retrieved evidence as XML with cleaned sources.

    The ``or`` coercions are load-bearing rather than defensive: the gateway sends
    ``routing`` and ``model`` as ``null``, and ``dict.get(key, default)`` does NOT substitute
    the default when the key exists holding ``None`` — reading ``routing.get("path")`` off
    that null crashed this tool in April 2026.
    """
    answer = data.get("answer") or ""
    sources = data.get("sources") or []
    routing = data.get("routing") or {}

    lines: list[str] = ["<answer>"]

    # Declared degradation FIRST, in the wording every other degraded surface uses. The answer
    # text says it too, but only this block is machine-shaped, and only this block reads
    # identically here and in `brief_me_on` — one renderer means the sentence that does the
    # work cannot drift between the surfaces an agent reads.
    lines.extend(fmt_degraded(data))

    # Routing info
    path = routing.get("path", "")
    confidence = routing.get("confidence")
    if path:
        route_attrs = _attrs(path=path, confidence=_round(confidence))
        lines.append(f"  <routing{route_attrs} />")

    # Answer text
    lines.append(f"  <text>{xml_text(answer)}</text>")

    # Sources
    if sources:
        lines.append(f"  <sources count={quoteattr(str(len(sources)))}>")
        for s in sources:
            fqn = s.get("fqn", "")
            text = s.get("text", "")
            attrs = _attrs(
                fqn=fqn,
                score=_round(s.get("score")),
                type=s.get("source_type"),
            )
            clean = _clean_text(text) if text else ""
            if clean:
                lines.append(f"    <source{attrs}>{xml_text(clean)}</source>")
            else:
                lines.append(f"    <source{attrs} />")
        lines.append("  </sources>")

    lines.append("</answer>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Projects list
# ---------------------------------------------------------------------------


def format_projects(projects: list[dict[str, Any]]) -> str:
    """Format project list as XML, deduplicating by name (keep first).

    Empty means: this installation holds no projects the caller may see. No query
    narrows this list, so an empty one is a fact about the install or the caller's
    permissions, never a wording result (audit AF-119).

    Since T2.3 each ``<project>`` element also carries ``provider`` (one of
    ``gitlab``/``github``/``local``) and ``canonical_url`` so an LLM reading
    the MCP output can group or filter by origin without a second fetch.
    Projects lacking ``provider`` — e.g. legacy rows pre-T2.1 — default to
    ``local`` for consistency with the api-gateway ProjectResponse contract.
    """
    # Deduplicate: keep only the first project with each name
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for p in projects:
        name = p.get("name", "")
        if name not in seen:
            seen.add(name)
            unique.append(p)

    lines: list[str] = [f"<projects count={quoteattr(str(len(unique)))}>"]
    for p in unique:
        repos = p.get("repositories")
        attrs = _attrs(
            id=p.get("id"),
            name=p.get("name"),
            language=p.get("language"),
            provider=p.get("provider") or "local",
            canonical_url=p.get("canonical_url"),
            # ADR-046 (M7.1): repository composition at a glance —
            # ``repos="api(gitlab), web(local)"``; ``repos="none"`` for a
            # code-less project. Absent entirely on pre-ADR-046 responses.
            repos=_repos_summary(repos) if repos is not None else None,
        )
        lines.append(f"  <project{attrs} />")
    lines.append("</projects>")
    return "\n".join(lines)


def _repos_summary(repos: object) -> str:
    """``name(provider)`` list for the project element (ADR-046)."""
    if not isinstance(repos, list) or not repos:
        return "none"
    parts = [
        f"{r.get('name', '?')}({r.get('provider') or 'local'})"
        for r in repos
        if isinstance(r, dict)
    ]
    return ", ".join(parts) if parts else "none"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Segments in FQN paths that are filesystem noise, not architectural.
# Two patterns with different structure:
# - services.X.src. / packages.X.src.  (directory name between prefix and src)
# - tests.reference.projects.python_clean_arch.src.  (src directly follows prefix)
# Works after type prefix slash (python_class/services...) or at dot boundary.
_PATH_NOISE_RE = re.compile(
    r"(?:(?<=\/)|(?:^|(?<=\.)))"
    r"(?:"
    r"(?:services|packages)\.[^.]+\.src\."
    r"|"
    r"tests\.reference\.projects\.python_clean_arch\.src\."
    r")"
)


def _strip_pid(fqn: str) -> str:
    """Strip project UUID prefix from FQN.

    '852abb26-...-810db85a206b::python_class/pkg.Cls' → 'python_class/pkg.Cls'
    """
    return _PROJECT_PREFIX_RE.sub("", fqn)


def assembled_badge(entry: dict[str, Any]) -> str:
    """``[ASSEMBLED ×N]`` for an entry a merge built, or ``""`` (AF-232).

    Beside the title, in the one wording every surface uses — the same rule the draft
    and contradiction badges follow, and for the same reason. A listing is SCANNED, and
    an entry a merge composed out of nine others must not look identical to one
    somebody sat down and wrote.

    What made this necessary is that a merge is invisible from outside: the survivor
    keeps its OWN title and gains the other bodies as chapters under
    ``*Merged from …*`` — and a source whose body was already contained in the target
    leaves no chapter at all. Measured on the live journal, 37 of 44 applied merges
    destroyed the distinction between the entries they consumed.
    """
    count = int(entry.get("assembled_from_count") or 0)
    if count <= 0:
        return ""
    return f" [ASSEMBLED ×{count}]"


def fmt_assembled(entry: dict[str, Any], indent: str = "    ") -> list[str]:
    """The long form: what it was assembled from and when.

    Rendered ABOVE the body wherever there is a body, for the reason
    :func:`fmt_contradictions` is: a caveat printed after twenty kilobytes of decision
    record arrives after the reader has decided.
    """
    count = int(entry.get("assembled_from_count") or 0)
    if count <= 0:
        return []
    when = str(entry.get("assembled_at") or "")
    return [
        f'{indent}<assembled from_entries="{count}"'
        + (f' at="{xml_attr(when)}"' if when else "")
        + ">"
        "This entry was built by merging other entries into it. Its title is the "
        "title of the one that survived, and the absorbed bodies follow under "
        '"Merged from …" headings — so a claim below may come from an entry that '
        "was written about something else."
        "</assembled>",
    ]


def fmt_contradictions(
    entry: dict[str, Any], indent: str = "    ",
) -> list[str]:
    """The delivered supersession notice, in the one wording every surface uses (AF-134).

    This is the whole point of the tier, so it renders as an INSTRUCTION rather than a note.
    Two recorded claims cannot both be true — an author declared one replaces the other; an
    agent handed both of them with no marking picks one at random, which is exactly what
    happened before this existed.

    Two shapes, and the difference between them is what a reader should DO:

    * ``this_is_stale`` — the other entry carries the correction. Prefer it, here and now,
      with no queue and nobody to ask.
    * ``sibling_is_stale`` — this entry is the corrected one; the sibling still states the
      older claim.

    A declaration always names its stale end, and graph-service drops a row that does not, so
    nothing else reaches here; a row that still does is skipped rather than worded, because a
    notice that cannot say which side was replaced would hand the reader a question the
    author already settled. The undirected "read both" and "UNRESOLVED after N handovers"
    shapes belonged to the contradiction judge and went with it (KC-2.21).

    One renderer for the same reason `fmt_degraded` is one: the wording IS the mechanism, and
    a second copy on a second surface drifts into a milder version of itself.
    """
    lines: list[str] = []
    for raw in entry.get("contradictions") or []:
        if not isinstance(raw, dict):
            continue
        row = cast("dict[str, Any]", raw)
        sibling = xml_text(clean_fqn(str(row.get("fqn", ""))))
        title = xml_text(str(row.get("title", "")))
        reason = xml_text(str(row.get("reason", "")))
        source = xml_text(str(row.get("source", "")))
        direction = str(row.get("direction", ""))

        if direction == "this_is_stale":
            # The reason is phrased about the STALE side, so it belongs here and only here.
            # Printed on both, it reads as an accusation against whichever entry the reader
            # happens to be holding — measured on the live stand, where the corrected entry
            # was told "the correction reached the other entry and not this one".
            stale_reason = xml_text(str(row.get("stale_reason", ""))).rstrip(".")
            verdict = "SUPERSEDED ON THIS POINT — prefer the other entry" + (
                f" ({stale_reason})." if stale_reason else "."
            )
        elif direction == "sibling_is_stale":
            verdict = (
                "This entry is the corrected one; the other still states the older claim."
            )
        else:
            continue
        # `reason` is dropped when the verdict already carries it. On the stale side a
        # declaration's reason and its stale reason are one fact the author wrote once, and
        # printing it twice cost 233 characters of an 8 000-character delivery budget on the
        # first live declaration, saying the same sentence to the same reader.
        #
        # Compared rather than special-cased: a check on the VALUES holds for any row whose two
        # reasons coincide, whatever wrote them.
        why = f" Why they disagree: {reason}" if reason and reason not in verdict else ""
        lines.append(
            f'{indent}<contradiction with="{sibling}" source="{source}"'
            f' since="{xml_attr(str(row.get("since", "")))}">'
            f"{verdict} Conflicting entry: {title}.{why}"
            f"</contradiction>",
        )
    return lines


def fmt_degraded(data: dict[str, Any]) -> list[str]:
    """Render declared degradation, in words rather than a status code.

    Emitted FIRST, above the content, and deliberately explicit. The project
    ships a default convention telling agents that an empty result is a fact and
    must never be filled in from memory — which only holds if the system marks
    the cases where an empty section is NOT a fact. This is that mark.

    Kept quiet when nothing failed: a banner on every answer becomes furniture.

    It lives here rather than beside one tool because more than one tool now carries
    markers — `brief_me_on`, `check_conventions_before_editing`, and the chained
    `brief_me_on_diff`. One renderer means the wording, which is the part that does the
    work, cannot drift between the surfaces an agent reads.
    """
    raw = data.get("degraded") or []
    if not raw:
        return []
    lines = [
        '  <degraded note="This answer is INCOMPLETE. An empty section listed '
        'here means it could NOT be read — that is a failure, not a fact. Do not '
        'treat the missing part as absent.">',
    ]
    for d in raw:
        if not isinstance(d, dict):
            continue
        entry = cast("dict[str, Any]", d)
        # `xml_attr`, not `xml_text`: this value lands in an ATTRIBUTE two lines down and
        # `xml_text` leaves the quote character alone, so a target carrying one closes the
        # attribute early. The target is whatever the caller named — `brief_me_on(target=…)`
        # — which makes this the live half rather than a latent one.
        target = xml_attr(clean_fqn(str(entry.get("target", ""))))
        lines.append(
            f'    <unread kind="{xml_attr(str(entry.get("kind", "")))}"'
            + (f' target="{target}"' if target else "")
            + f'>{xml_text(str(entry.get("detail", "")))}</unread>',
        )
    lines.append("  </degraded>")
    return lines


def _related_name(related: dict[str, Any]) -> str:
    fqn = clean_fqn(str(related.get("fqn") or ""))
    title = str(related.get("title") or "")
    return f"{title} ({fqn})" if title else fqn


def review_marks(claim: dict[str, Any]) -> list[str]:
    """What knowledge review marked on an entry (KC-2.19, R-KR-48), one sentence per mark — the entry
    itself is delivered as its author wrote it. An entry review found to hold carries no mark.

    The Read hook prints these same sentences (`hook_delivery.file_context`). A label kind this file
    does not know is printed by its name rather than as nothing.

    A supersession is told as review found it (KR-41): the other entry supersedes this one, in whole
    or in part — the reviewer's words, printed beside it, say which; never that this one is history.
    """
    label = claim.get("label") or {}
    said = _review_label_mark(claim, label)
    marks: list[str] = [said] if said else []
    for r in claim.get("replaced_by") or []:
        marks.append(_relation_said(f"⚠ Review found it SUPERSEDED by {_related_name(r)}", r,
                                    " — read that one before relying on this."))
    for r in claim.get("disputes") or []:
        marks.append(_relation_said(f"⚠ Review found it DISPUTED by {_related_name(r)}", r,
                                    " — read both before relying on either"))
    for r in claim.get("replaces") or []:
        since = str(r.get("since_commit") or "")[:8]
        marks.append(_relation_said(f"Supersedes {_related_name(r)}{f' since {since}' if since else ''}", r, "."))
    if marks and label.get("of_earlier_text") is True:
        marks.append("(Review read an earlier version of this entry; it was edited since.)")
    return marks


def _relation_said(head: str, relation: dict[str, Any], unsaid: str) -> str:
    """A relation's mark: its head and the reviewer's words, or without them what to do (KR-41)."""
    wording = str(relation.get("wording") or "").strip()
    return f"{head}: {wording}" if wording else head + unsaid


def _review_label_mark(claim: dict[str, Any], label: dict[str, Any]) -> str:
    """The sentence a label of a code check is told in — "" for a label that marks nothing."""
    kind = str(label.get("kind") or "")
    commit = str(label.get("commit") or "")[:8] or "an unnamed commit"
    if kind in ("outdated", "code_diverges"):
        return _review_divergence_mark(claim, label, commit)
    if kind in ("verified_on_other_code", "check_pending"):
        return _review_compared_mark(claim, label, commit)
    if kind == "measured":
        return f"Measured {str(label.get('measured_at') or '')[:10] or 'at an unknown date'}."
    if kind not in ("", "verified_on_code", "not_checked_on_code", "superseded", "not_yet_verified"):
        return f"Review label: {kind}."
    return ""


def _review_divergence_mark(claim: dict[str, Any], label: dict[str, Any], commit: str) -> str:
    """A mark review set: a description outdated, or the code diverging from what the entry says —
    and that it was set on other code than the reader's, when it was."""
    divergence = str(label.get("divergence") or "").strip()
    what = f": {divergence}" if divergence else "."
    other_code = " It was found on other code than yours — read the code." if label.get("differs") else ""
    if label.get("kind") == "outdated":
        return f"⚠ Review marked this entry OUTDATED at {commit}. The code now{what}{other_code}"
    subject = "this decision" if claim.get("kind") == "decision" else "this description"
    older = (
        " The code checked is older than the entry, which may describe work not committed then."
        if label.get("code_predates_entry") is True else ""
    )
    return f"⚠ Review found the code diverging from {subject} at {commit}{what}{older}{other_code}"


def _review_compared_mark(claim: dict[str, Any], label: dict[str, Any], commit: str) -> str:
    """A verdict that holds, told against the reader's code: some of what it checked moved there
    (R-KR-30) — or some of it was never compared, because the line moved on before the answer was
    recorded (KR-14): an observation, never «the code moved»."""
    if label.get("kind") == "check_pending":
        pending = len(label.get("pending") or [])
        total = pending + int(label.get("measured") or 0)
        return (
            f"Review found it holding at {commit}; the line moved on before the answer was recorded, and "
            f"{pending} of {total} {'symbol' if total == 1 else 'symbols'} it names "
            f"{'is' if pending == 1 else 'are'} not compared with your code yet — read "
            f"{'it' if pending == 1 else 'them'} yourself."
        )
    # R-KR-58: under a DECISION the same label means more than a lag — nothing will re-check it
    # against code, so say so.
    changed = len(label.get("differs") or [])
    if claim.get("kind") == "decision":
        return (
            f"⚠ This is a decision; the code under it has moved since it was checked ({commit}): "
            f"{changed} symbol(s) changed on yours — it is not re-reviewed against code, read the code yourself."
        )
    return (
        f"⚠ Review found it holding on other code ({commit}); {changed} "
        f"{'symbol has' if changed == 1 else 'symbols have'} changed on yours since — read the code."
    )


#: R-KR-47's mark: what is said beside anything a ticket's distillation wrote — the opening words of
#: `history_sentence`, and of the one line the Read hook counts histories on (CD-1).
HISTORY_MARK = "History, not how the code works now"


def history_sentence(history: dict[str, Any]) -> str:
    """What an entry a ticket's distillation wrote is, said beside it (R-KR-47): history, with the
    ticket's number and the date its tracker last updated it — so it is not read as how the code
    works now. The Read hook names no history one by one (CD-1): it counts them on one line that opens
    with the same words (`HISTORY_MARK`)."""
    tickets = [t for t in history.get("tickets") or [] if isinstance(t, dict) and t.get("number")]
    named = ", ".join(
        f"#{t['number']}" + (f" (updated {t['date']})" if t.get("date") else "") for t in tickets
    )
    if named:
        source = f"ticket{'s' if len(tickets) > 1 else ''} {named}"
    else:
        written = str(history.get("written_at") or "")
        source = "a ticket" + (f", written {written}" if written else "")
    return f"{HISTORY_MARK}: distilled from {source}."


def history_numbers(entry: dict[str, Any]) -> list[str] | None:
    """The tickets an entry records, or None for an entry no ticket's distillation wrote."""
    history = entry.get("history")
    if not isinstance(history, dict):
        return None
    return [str(t["number"]) for t in history.get("tickets") or [] if isinstance(t, dict) and t.get("number")]


def fmt_history(entry: dict[str, Any], indent: str = "  ") -> list[str]:
    """A ``<history>`` element above the body of an entry a ticket's distillation wrote (R-KR-47);
    nothing for any other entry."""
    numbers = history_numbers(entry)
    if numbers is None:
        return []
    return [
        f'{indent}<history tickets="{xml_attr(",".join(numbers))}">'
        + xml_text(history_sentence(cast("dict[str, Any]", entry["history"]))) + "</history>",
    ]


def history_badge(entry: dict[str, Any]) -> str:
    """The ticket an entry records, as a listing badge beside its title (R-KR-47)."""
    numbers = history_numbers(entry)
    if numbers is None:
        return ""
    return " [HISTORY" + "".join(f" #{n}" for n in numbers) + "]"


def inherited_sentence(replaced: list[dict[str, Any]]) -> str:
    """Why an entry is delivered where the code names nothing of it (R-KR-25): on the reader's line it
    supersedes the entries the code does name. The Read hook prints it too (`hook_delivery.file_context`)."""
    named = ", ".join(f"«{r.get('title') or r['fqn']}» ({r['fqn']})" for r in replaced if r.get("fqn"))
    noun = "an entry" if len(replaced) == 1 else "entries"
    return f"Delivered here because review found it supersedes, on your line, {noun} this code names: {named}."


def inherited_from(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The entries ``entry`` replaces on the reader's line — empty for one found by its own anchors."""
    return [r for r in entry.get("inherited_from") or [] if isinstance(r, dict) and r.get("fqn")]


def fmt_inherited(entry: dict[str, Any], indent: str = "  ") -> list[str]:
    """An ``<inherits>`` element above the body of an entry delivered because it replaces one the code
    names (R-KR-25); nothing for any other entry."""
    replaced = inherited_from(entry)
    if not replaced:
        return []
    fqns = xml_attr(",".join(str(r["fqn"]) for r in replaced))
    return [f'{indent}<inherits replaces="{fqns}">{xml_text(inherited_sentence(replaced))}</inherits>']


def uncommitted_sentence(mark: dict[str, Any]) -> str:
    """What an entry written over its writer's uncommitted work is, said beside it (R-KR-55): the
    commit the writer stood on and the files not on this line yet — so the code's difference is read
    as the work's absence, not the entry's error. The Read hook prints it too (`hook_delivery.file_context`)."""
    state = str(mark.get("state") or "")
    if state == "unknown":
        return "Whether this describes work not committed yet is unknown: its writer's tree could not be read."
    files = [str(f) for f in mark.get("files") or [] if f]
    shown = ", ".join(files[:3]) + (f" and {len(files) - 3} more" if len(files) > 3 else "")
    over = str(mark.get("over") or "")[:12]
    head = "Describes work not committed when it was written" + (f" (on top of commit {over})" if over else "")
    if state == "overdue":
        return f"{head}: {shown} — still not on this line seven days later; review was asked."
    return f"{head}: {shown} — not on this line yet."


def uncommitted_state(entry: dict[str, Any]) -> str | None:
    """The state of the uncommitted work an entry was written over, or None when nothing is said."""
    mark = entry.get("uncommitted")
    return str(mark.get("state") or "") if isinstance(mark, dict) else None


def fmt_uncommitted(entry: dict[str, Any], indent: str = "  ") -> list[str]:
    """An ``<uncommitted>`` element above the body of an entry written over uncommitted work
    (R-KR-55); nothing for any other entry."""
    state = uncommitted_state(entry)
    if state is None:
        return []
    mark = cast("dict[str, Any]", entry["uncommitted"])
    over = f' over="{xml_attr(str(mark.get("over") or ""))}"' if mark.get("over") else ""
    said = xml_text(uncommitted_sentence(mark))
    return [f'{indent}<uncommitted state="{xml_attr(state)}"{over}>{said}</uncommitted>']


def uncommitted_badge(entry: dict[str, Any]) -> str:
    """Work an entry waits for, as a listing badge beside its title (R-KR-55). An unread tree gets no
    badge: it says nothing about the entry a reader could scan for, and `get_knowledge` says it."""
    state = uncommitted_state(entry)
    if state == "waiting":
        return " [WORK NOT ON LINE YET]"
    if state == "overdue":
        return " [WORK NOT ON LINE, 7 DAYS]"
    return ""


def review_mark_clause(claim: dict[str, Any]) -> str:
    """The warning marks in one clause, for an element that names an entry rather than showing it."""
    return " ".join(m for m in review_marks(claim) if m.startswith("⚠"))


def review_badge(entry: dict[str, Any]) -> str:
    """What review marked on an entry, as a listing badge — scanned beside the title (KC-2.19)."""
    claim = entry.get("claim") or {}
    if claim.get("standing") == "archived":
        return " [ARCHIVED BY REVIEW]"
    badges = []
    kind = str((claim.get("label") or {}).get("kind") or "")
    if kind == "outdated":
        badges.append("[OUTDATED]")
    elif kind == "code_diverges":
        badges.append("[CODE DIVERGES]")
    elif kind == "verified_on_other_code":
        badges.append("[CHECKED ON OTHER CODE]")
    elif kind == "check_pending":
        badges.append("[NOT COMPARED YET]")
    if claim.get("replaced_by"):
        badges.append("[SUPERSEDED, WHOLE OR PART]")
    if claim.get("disputes"):
        badges.append("[DISPUTED]")
    return "".join(f" {b}" for b in badges)


def fmt_review(entry: dict[str, Any], indent: str = "  ") -> list[str]:
    """What knowledge review marked on this entry for the reader's line (KC-2.19): a ``<review>``
    element with each mark, then the entries the marks name. Nothing for an entry review has marked
    nothing on — the entry itself is always delivered as its author wrote it.

    Above the body wherever a body follows, for the reason the contradiction block is: a reader who
    has taken in a decision has acted on it before a trailing note arrives.
    """
    claim = entry.get("claim")
    if not isinstance(claim, dict):
        return []
    if str(claim.get("standing") or "") == "archived":
        reason = str((claim.get("label") or {}).get("archive_reason") or "").strip()
        why = f" ({xml_text(reason)})" if reason else ""
        return [
            f'{indent}<review standing="archived">Archived by review: false since it was '
            f"written{why}. It is delivered to nobody; the archive is reversible.</review>",
        ]
    marks = review_marks(claim)
    if not marks:
        return []
    label = claim.get("label") or {}
    lines = [
        f'{indent}<review label="{xml_attr(str(label.get("kind") or ""))}"'
        f' commit="{xml_attr(str(label.get("commit") or ""))}"'
        f' reviewed_at="{xml_attr(str(claim.get("checked_at") or ""))}">'
        + xml_text(" ".join(marks)) + "</review>",
    ]
    for r in claim.get("replaced_by") or []:
        lines.append(
            f'{indent}<replaced_by fqn="{xml_attr(clean_fqn(str(r.get("fqn") or "")))}"'
            f' title="{xml_attr(str(r.get("title") or ""))}" read_with="get_knowledge"' + _ending("replaced_by", r),
        )
    for dispute in claim.get("disputes") or []:
        lines.append(
            f'{indent}<disputed_by fqn="{xml_attr(clean_fqn(str(dispute.get("fqn") or "")))}"'
            f' title="{xml_attr(str(dispute.get("title") or ""))}">'
            f"{xml_text(str(dispute.get('wording') or 'read both before relying on either'))}</disputed_by>",
        )
    for replaced in claim.get("replaces") or []:
        lines.append(
            f'{indent}<replaces fqn="{xml_attr(clean_fqn(str(replaced.get("fqn") or "")))}"'
            f' title="{xml_attr(str(replaced.get("title") or ""))}"'
            f' since="{xml_attr(str(replaced.get("since_commit") or ""))}"' + _ending("replaces", replaced),
        )
    return lines


def _ending(element: str, relation: dict[str, Any]) -> str:
    """How a relation's element ends: the reviewer's words as its text when it has them (KR-41)."""
    wording = str(relation.get("wording") or "").strip()
    return f">{xml_text(wording)}</{element}>" if wording else " />"


def fmt_replaced_approach(replacing: list[dict[str, Any]], indent: str = "  ") -> list[str]:
    """R-KR-32: review found every entry about the target superseded — in whole or in part, each
    entry's own marks say which — said once, above the entries, naming what superseded them (KC-2.8,
    KR-41). The hook's road says the same in its own words. Nothing when any entry about the code
    still stands.
    """
    if not replacing:
        return []
    lines = [
        f'{indent}<replaced_approach read_with="get_knowledge">Every entry about this code was superseded, '
        "in whole or in part. Read what superseded them before extending this code.",
    ]
    lines.extend(
        f'{indent}  <replaced_by fqn="{xml_attr(clean_fqn(str(r.get("fqn") or "")))}"'
        f' title="{xml_attr(str(r.get("title") or ""))}" />'
        for r in replacing
    )
    lines.append(f"{indent}</replaced_approach>")
    return lines


def clean_fqn(fqn: str) -> str:
    """Clean FQN for display: strip UUID prefix and filesystem noise.

    'UUID::python_class/services.mcp-server.src.mcp_server.client.Cls'
    → 'python_class/mcp_server.client.Cls'
    """
    stripped = _strip_pid(fqn)
    if "/" not in stripped:
        return _short_name(stripped)
    type_prefix, path = stripped.split("/", 1)
    clean_path = _PATH_NOISE_RE.sub("", path)
    if clean_path.startswith("."):
        clean_path = clean_path[1:]
    return f"{type_prefix}/{clean_path}" if clean_path else stripped


# Like _PROJECT_PREFIX_RE but without ^ anchor — matches UUID:: anywhere in text.
_UUID_INLINE_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}::"
)


def _clean_text(text: str) -> str:
    """Clean semantic search text: strip UUIDs and shorten FQN references."""
    cleaned = _UUID_INLINE_RE.sub("", text)
    return _PATH_NOISE_RE.sub("", cleaned)


def _short_name(name: str) -> str:
    """Extract short importable name from dotted path with .src. segments."""
    idx = name.rfind(".src.")
    if idx >= 0:
        return name[idx + 5:]
    if name.startswith("src."):
        return name[4:]
    return name


# ---------------------------------------------------------------------------
# Technology stack
# ---------------------------------------------------------------------------


def format_technology_stack(data: dict[str, Any]) -> str:
    """Format detected technology stack as XML."""
    techs = data.get("technologies", [])
    summary = data.get("summary", {})

    if not techs:
        return "<technology_stack>No technologies detected. Run analysis first.</technology_stack>"

    lines = ["<technology_stack>"]

    # Summary section — compact grouped view.
    lines.append("  <summary>")
    for field, label in [
        ("backend_frameworks", "Backend"),
        ("frontend_frameworks", "Frontend"),
        ("platforms", "Platforms"),
        ("databases", "Databases"),
        ("orms", "ORMs"),
        ("testing", "Testing"),
        ("build_tools", "Build Tools"),
        ("ci_cd", "CI/CD"),
        ("runtime", "Runtime"),
        ("libraries", "Libraries"),
    ]:
        items = summary.get(field, [])
        if items:
            lines.append(f"    <{field} label={quoteattr(label)}>{xml_text(', '.join(items))}</{field}>")
    lines.append("  </summary>")

    # Detailed list.
    lines.append("  <details>")
    for tech in techs:
        attrs = _attrs(
            name=tech.get("name"),
            display_name=tech.get("display_name"),
            category=tech.get("category"),
            version=tech.get("version") or None,
            confidence=_round(tech.get("confidence")),
        )
        lines.append(f"    <technology{attrs} />")
    lines.append("  </details>")

    lines.append("</technology_stack>")
    return "\n".join(lines)


def format_stack_guidance(
    stack_data: dict[str, Any],
    *,
    guide_content: str = "",
    note: str = "",
) -> str:
    """Format stack guidance: the detected stack, plus a curated guide or why there is none.

    There is no model branch. A third state used to exist — guidance generated through an
    API-key LLM client — and it was removed with that substrate (ADR-072); with it went the
    `corrected` attribute that carried AM-7.2's self-correction metric, whose only producer it
    was. The metric still exists where it has producers: the host agent substrate's run rows.

    ``note`` comes from the DOMAIN, never from this renderer. The reason no guide applies is a
    fact rag-service knows precisely (no stack detected at all vs. no guide covering the stack
    it found), and a sentence invented here would have to guess between them. The fallback
    below exists only so a caller that supplies neither still gets an answer that says so.
    """
    lines = ["<stack_guidance>"]

    # Always include the detected stack.
    lines.append(format_technology_stack(stack_data))

    if guide_content:
        # Curated expert guide — delivered as-is (markdown).
        lines.append(f"  <expert_guide>\n{guide_content}\n  </expert_guide>")
    elif note:
        lines.append(f"  <guidance>{xml_text(note)}</guidance>")
    else:
        lines.append(
            "  <guidance>No curated guide matched, and the service gave no reason — "
            "the detected stack above is all that is known.</guidance>",
        )

    lines.append("</stack_guidance>")
    return "\n".join(lines)


def _round(value: object, digits: int = 3) -> str | None:
    """Round a numeric value for display, or return None."""
    if value is None:
        return None
    try:
        return str(round(float(cast("Any", value)), digits))
    except (TypeError, ValueError):
        return str(value)


#: What a `base` row means on a branch, said once beside the rows it explains. The overlay keeps
#: only what differs from the base line (`knowledge/decision/235088dfade24597897f71dda4722d0f`), so a
#: base row was not looked at on the branch — which is not the same as "still true there".
_BRANCH_LINE_NOTE = (
    '  <note>This answer reads your branch over the project\'s base line. origin="branch" rows '
    'come from the branch\'s own analysis; origin="base" rows come from the base line and were '
    "not re-checked on your branch — the branch keeps only what differs.</note>"
)


def _branch_scoped(data: dict[str, Any]) -> bool:
    """Whether this answer mixes the base line with a branch overlay (graph-service `_branch_note`)."""
    return bool(data.get("branch_scoped"))


def _origin_attr(row: dict[str, Any], branch_scoped: bool) -> str:
    """The row's line, printed only when the answer mixes lines — a base reader's page is unchanged."""
    return f' origin="{xml_attr(str(row.get("origin") or "base"))}"' if branch_scoped else ""


def format_problem_kinds(data: dict[str, Any]) -> str:
    """Format the unified problem-kinds list (native + external) as XML."""
    kinds = data.get("kinds", [])
    if not kinds:
        return "<problem_kinds>No problems found across any source.</problem_kinds>"
    lines = [f'<problem_kinds total="{data.get("total", 0)}">']
    branch_scoped = _branch_scoped(data)
    if branch_scoped:
        lines.append(_BRANCH_LINE_NOTE)
    by_source = data.get("by_source") or {}
    if by_source:
        summary = ", ".join(f"{src}: {n}" for src, n in by_source.items())
        lines.append(f"  <by_source>{xml_text(summary)}</by_source>")
    for k in kinds:
        sev = k.get("by_severity") or {}
        sev_str = " ".join(
            f"{s}={sev[s]}" for s in ("critical", "high", "medium", "low") if sev.get(s)
        )
        lines.append(
            f'  <kind id="{xml_attr(k.get("kind"))}" source="{xml_attr(k.get("source"))}"'
            f'{_origin_attr(k, branch_scoped)} '
            f'category="{xml_attr(k.get("category"))}" total="{xml_attr(k.get("total"))}">'
            f'{xml_text(sev_str)}</kind>'
        )
    lines.append("</problem_kinds>")
    return "\n".join(lines)


def _problem_location(p: dict[str, Any]) -> str:
    """``file_path:line`` for a problem, or just the file when no line."""
    loc = p.get("file_path") or ""
    if p.get("line"):
        loc = f"{loc}:{p['line']}"
    return loc


def format_problems(data: dict[str, Any]) -> str:
    """Format one page of the problems of one kind as XML, inside `SEARCH_RESPONSE_BUDGET_CHARS`.

    What it does NOT do: print a page the client cannot take. graph-service sends up to its page
    ceiling and a problem row carries free text — 300 rows came to 71 757 characters on 2026-11-17.
    Rows that do not fit are counted by `budget_omitted` on `<problems>` and open the next page:
    `<more next_offset>` is the offset plus the rows SHOWN, never plus the limit, so a row the
    budget cut is not skipped. `total` is every problem of the kind; `shown` is this page.
    """
    total = int(data.get("total") or 0)
    if not total and not data.get("problems"):
        return f'<problems kind="{xml_attr(data.get("kind", ""))}">None found.</problems>'
    branch_scoped = _branch_scoped(data)
    rows = [_problem_row(p, branch_scoped) for p in data.get("problems") or []]
    preamble = [_BRANCH_LINE_NOTE] if branch_scoped else []
    reserve = (
        len(_problems_head(data, shown=len(rows), omitted=len(rows))) + _rows_cost(preamble)
        + len(_problems_more(data, next_offset=total, remaining=total)) + len("</problems>") + 3
    )
    kept, cut = take_within_budget(
        rows, size_of=lambda row: len(row) + 1, budget=SEARCH_RESPONSE_BUDGET_CHARS - reserve,
    )
    lines = [_problems_head(data, shown=len(kept), omitted=cut), *preamble, *kept]
    lines.extend(_problems_tail(data, shown=len(kept)))
    lines.append("</problems>")
    return "\n".join(lines)


def _problems_head(data: dict[str, Any], *, shown: int, omitted: int) -> str:
    """`<problems>` with the kind's count, where this page starts, and how many rows it holds."""
    attrs = "".join(
        f" {key}={quoteattr(str(value))}"
        for key, value in (
            ("total", int(data.get("total") or 0)),
            ("offset", int(data.get("offset") or 0)),
            ("shown", shown),
        )
    )
    if _branch_scoped(data):
        # The lines apart, as `list_problem_kinds` counts them: a sum over two populations is not a number.
        by_origin = data.get("by_origin") or {}
        attrs += "".join(f" {line}={quoteattr(str(by_origin.get(line, 0)))}" for line in ("base", "branch"))
    return f'<problems kind="{xml_attr(data.get("kind", ""))}"{attrs}{_omitted_attr(omitted)}>'


def _problem_row(p: dict[str, Any], branch_scoped: bool) -> str:
    blast = p.get("blast_radius")
    blast_attr = f' blast="{xml_attr(blast)}"' if blast else ""
    return (
        f'  <problem source="{xml_attr(p.get("source"))}"{_origin_attr(p, branch_scoped)}'
        f' severity="{xml_attr(p.get("severity"))}"{_title_attr(p)}'
        f'{blast_attr} location="{xml_attr(_problem_location(p))}">'
        f'{xml_text(p.get("message") or "")}</problem>'
    )


def _problems_tail(data: dict[str, Any], *, shown: int) -> list[str]:
    """Where the next page starts, or — on a page past the end — how many the kind holds."""
    total, offset = int(data.get("total") or 0), int(data.get("offset") or 0)
    next_offset = offset + shown
    if next_offset < total:
        return [_problems_more(data, next_offset=next_offset, remaining=total - next_offset)]
    if not shown:
        return [
            f"  <note>{xml_text(f'No problems at offset {offset}: this kind has {total}.')}</note>",
        ]
    return []


def _problems_more(data: dict[str, Any], *, next_offset: int, remaining: int) -> str:
    call = f'get_problems_of_kind(kind="{data.get("kind", "")}", offset={next_offset})'
    return (
        f"  <more next_offset={quoteattr(str(next_offset))} remaining={quoteattr(str(remaining))}>"
        f"{xml_text(call)} reads the next page.</more>"
    )


def _severity_summary(by_severity: dict[str, Any]) -> str:
    """``critical=1 high=2`` for the non-zero severities, highest first."""
    return " ".join(
        f"{s}={by_severity[s]}"
        for s in ("critical", "high", "medium", "low")
        if by_severity.get(s)
    )


def format_riskiest_problems(data: dict[str, Any]) -> str:
    """Format the riskiest refactor targets (hotspot files) as XML, inside `SEARCH_RESPONSE_BUDGET_CHARS`.

    What it does NOT do: print every problem of every target a caller can ask for. graph-service
    sends up to 100 targets with up to 8 problems each, and a problem row carries free text — a
    SonarQube message, a smell description — so `limit=100` came to ~190 000 characters, eight
    times what a client takes, while the tool's docstring said a row "carries no free text".

    So the RANKING is kept whole and the detail is spent where the risk is. Every target's own tag
    is printed, riskiest first; the problems fill what is left in the same order — the first
    target's rows before the second's, and none after the first target that had rows cut, so
    "which targets carry detail" is always a prefix of the ranking. Only when not even the tags
    fit are whole targets dropped from the tail, counted by `shown` and `budget_omitted` on
    `<riskiest_targets>`. A target that lost rows says how many with its own `budget_omitted`;
    its `problems` stays the file's real count either way.
    """
    hotspots = data.get("hotspots", []) or []
    if not hotspots:
        return (
            "<riskiest_targets>No problems found across any source.</riskiest_targets>"
        )
    branch_scoped = _branch_scoped(data)
    targets = [
        _riskiest_target(rank, h, branch_scoped) for rank, h in enumerate(hotspots, start=1)
    ]
    tail = "</riskiest_targets>"
    preamble = [_BRANCH_LINE_NOTE] if branch_scoped else []
    budget = (
        SEARCH_RESPONSE_BUDGET_CHARS
        - len(_riskiest_head(data, shown=len(targets), omitted=len(targets)))
        - len(tail) - len(_RISKIEST_NOTE) - 3 - _rows_cost(preamble)
    )
    tag_costs = [_target_tag_cost(target) for target in targets]
    kept, dropped = take_within_budget(
        list(range(len(targets))), size_of=lambda i: tag_costs[i], budget=budget,
    )
    rows_budget = budget - sum(tag_costs[i] for i in kept)

    lines = [_riskiest_head(data, shown=len(kept), omitted=dropped), *preamble]
    rows_cut = 0
    for i in kept:
        target = targets[i]
        rows, cut = take_within_share(target.members, rows_budget)
        # Once one target has lost rows, the rest get none: detail stays a prefix of the ranking.
        rows_budget = 0 if cut else rows_budget - _rows_cost(rows)
        rows_cut += cut
        opening = f"  <target{target.attrs}{_omitted_attr(cut)}"
        if rows:
            lines.extend([f"{opening}>", *rows, "  </target>"])
        else:
            lines.append(f"{opening} />")
    if dropped or rows_cut:
        lines.append(_RISKIEST_NOTE)
    lines.append(tail)
    return "\n".join(lines)


#: What the ranking is — fixed text, one place.
_RISKIEST_RANKED_BY = (
    "risk = blast-radius x total severity of the file's problems; "
    "blast-radius = packages that depend on the file's package, up to three hops away "
    "(0 for a test file: nothing depends on a test)"
)

#: Where the cut detail can still be read, and what the order of the cut means. Charged to the
#: page before anything else, so printing it cannot overshoot.
_RISKIEST_NOTE = (
    "  <note>Every target is named riskiest first, and problems are shown in the same order "
    "until the page is full: a target marked budget_omitted lost that many rows to the page "
    "size, not to its file. Drill into one with brief_me_on(target=&quot;&lt;file&gt;&quot;)."
    "</note>"
)


def _riskiest_head(data: dict[str, Any], *, shown: int, omitted: int) -> str:
    counts = f" shown={quoteattr(str(shown))}{_omitted_attr(omitted)}" if omitted else ""
    return (
        f"<riskiest_targets total={quoteattr(str(data.get('total', 0)))}{counts} "
        f"ranked_by={quoteattr(_RISKIEST_RANKED_BY)}>"
    )


def _riskiest_target(rank: int, hotspot: dict[str, Any], branch_scoped: bool) -> _MemberedItem:
    """One target: its attributes, and its problems rendered in the producer's order.

    The line is marked on each PROBLEM, not on the target: a file can carry problems from both.
    """
    sev = _severity_summary(hotspot.get("by_severity") or {})
    sev_attr = f' severity="{xml_attr(sev)}"' if sev else ""
    attrs = (
        f' rank="{rank}" risk="{xml_attr(hotspot.get("risk_score"))}" '
        f'blast="{xml_attr(hotspot.get("blast_radius", 0))}" '
        f'problems="{xml_attr(hotspot.get("problem_count", 0))}"{sev_attr} '
        f'file="{xml_attr(hotspot.get("file_path"))}"'
    )
    return _MemberedItem(attrs, [
        _riskiest_problem(p, branch_scoped) for p in hotspot.get("problems", []) or []
    ])


def _riskiest_problem(problem: dict[str, Any], branch_scoped: bool) -> str:
    loc = f':{problem["line"]}' if problem.get("line") else ""
    return (
        f'    <problem severity="{xml_attr(problem.get("severity"))}" '
        f'kind="{xml_attr(problem.get("kind"))}" source="{xml_attr(problem.get("source"))}"'
        f'{_origin_attr(problem, branch_scoped)}{_title_attr(problem)} '
        f'location="{xml_attr(loc)}">{xml_text(problem.get("message") or "")}</problem>'
    )


def _title_attr(problem: dict[str, Any]) -> str:
    """` title="…"` for a review finding, which the reviewer names (ADR-160); nothing else.

    An analyzer's row has no per-finding name — its kind names the group — so it
    gains no attribute at all rather than an empty one that reads as "named nothing".
    """
    title = str(problem.get("title") or "").strip()
    return f' title="{xml_attr(title)}"' if title else ""


def _target_tag_cost(target: _MemberedItem) -> int:
    """A target with no rows: its tag, its closing tag and the reserved omission count."""
    return len("  <target") + len(target.attrs) + len(">") + len("  </target>") + 2 + (
        _OMITTED_ATTR_RESERVE
    )


# ---------------------------------------------------------------------------
# Dead anchors (AF-39)
# ---------------------------------------------------------------------------

#: What to DO about each verdict, in the one wording every surface uses.
#:
#: Keyed by the vocabulary graph-service produces
#: (``graph_service.domain.pattern_bindings``), not by a copy of it: this side must not be
#: able to invent a verdict the linker never issues, and a verdict the linker adds later
#: shows up here as a missing key rather than as silence.
#:
#: The repairs genuinely differ, which is why the verdicts are not collapsed into "no links":
#: a topic word must be NARROWED, a stale path CORRECTED, a malformed string REMOVED, and a
#: severed edge merely re-linked — telling that last author to fix their pattern would send
#: them to correct text that was never wrong.
_ANCHOR_REPAIRS: dict[str, str] = {
    "topic_word": (
        "matches too much to be a reference, so it was dropped — name the module, class or "
        "file instead of the subsystem"
    ),
    "no_match": (
        "matches nothing in this project — check the path or name first, then run grep_code on "
        "the token, because the answer splits three ways and only one of them is a typo. "
        "grep_code finds NOTHING: it is not in the ANALYSED SNAPSHOT. A project analysed from a "
        "clone carries committed history only, so an uncommitted file cannot match there and "
        "re-running start_analysis will not add it; one analysed from a local path does see the "
        "working tree, and there a re-analysis is exactly the fix. grep_code FINDS it: the token "
        "is in the snapshot and this pattern is still dead, because patterns match ENTITY names "
        "— packages, modules, files, classes, functions — and a constant, a variable, a dict key "
        "or a string literal is never one of those, so no analysis will ever bind it. Anchor to "
        "the file path or to the function or class around it instead"
    ),
    "invalid_pattern": (
        "is not a usable pattern at all and can never link — remove it (a comma inside a "
        "pattern string splits it, so prose pasted here arrives as several)"
    ),
    "severed": (
        "linked when it was written and its edges are gone — a re-analysis recreated the "
        "entities; re-send the same patterns with update_knowledge to relink"
    ),
}

#: Verdicts a reader must be told about. Derived from the repairs above, so a verdict without
#: an actionable repair cannot become a warning nobody can act on.
_ANCHOR_ATTENTION = frozenset(_ANCHOR_REPAIRS)

#: The advice for a `no_match` anchor the linker DID find on a branch — the opposite repair of a
#: typo's. Production 2026-09-22: three anchors on files of branch `PROJ-10454` were reported under the
#: `no_match` advice and their author was sent to fix correct patterns.
_ONLY_ON_BRANCH_ADVICE = (
    "matches nothing in the base graph, but does match on the branch named beside it — knowledge "
    "binds to the base graph only (the code Council analyses as the project's), so an anchor on a "
    "file that exists only on a branch delivers nothing until that branch is merged and the base "
    "is analysed again. Nothing to fix in the pattern and nothing to re-run now"
)


#: How much of one pattern is printed. Measured on this project's base 2026-08-20 over the
#: 1 095 dead pattern occurrences: median 18 characters, p90 34, p99 194, max 740 — the tail
#: being prose that leaked into `affected_patterns` and was split on commas. 80 keeps 98 %+ of
#: real patterns whole and bounds the outlier that would otherwise spend a page identifying
#: itself. Truncation is marked, never silent.
MAX_ANCHOR_PATTERN_CHARS = 80


def fmt_bound_anchors(
    result: dict[str, Any],
    *,
    indent: str = "  ",
) -> list[str]:
    r"""Which entities each LIVE anchor of several actually reached, at the write.

    ## What it does NOT do

    It does not judge the pattern. Nothing can: measured on the live graph 2026-09-09,
    neither fan nor directory spread separates a legitimately wide anchor from an
    under-specified one — ``.*compose\.yml.*`` reaches 17 entities across 17 directories
    and is correct, ``.*i\.e.*`` reached 40 by catching prose and is garbage, and
    ``GitLabAdapter`` scores like the second while being as right as the first. The
    difference is what the author MEANT, which is not in the graph. So this prints the
    evidence and leaves the verdict to the one party that holds it.

    It also does not see everything the pattern caught: ``bound`` is what this write can
    name, ``matched`` is what the pattern reached. Both are printed, because three names
    without the total make a wide anchor read as a precise one.

    ## Why the guard and the dead-anchor report leave a gap for it

    ``MAX_PATTERN_MATCHES = 30`` refuses the too-wide, and :func:`fmt_dead_anchors` names
    the reaches-nothing. Between them sits the population where delivery is actually paid
    for: measured 2026-09-09, the miss-bindings that overload a hot file sit at fan 3-13 —
    under the guard by construction. ``branches.py`` binds ``graph_service/domain/
    branches.py``, the orchestrator's ``activities/`` AND ``workflows/sync_branches.py``,
    ``api_gateway/routes/test_branches.py`` and five tests. One subject that is not.

    ## Silence is part of the design

    A pattern that bound ONE entity prints nothing — 2 892 of 4 645 live bindings, so on
    most writes this block is absent entirely. Same discipline :func:`fmt_dead_anchors`
    keeps and for the same reason: a block that appears on every write stops being read,
    and it would take the dead-anchor warning down with it.
    """
    examples = result.get("bound_examples")
    if not isinstance(examples, dict) or not examples:
        return []
    bindings = [b for b in result.get("pattern_bindings") or [] if isinstance(b, dict)]
    by_pattern = {str(b.get("pattern", "")): b for b in bindings}

    rows: list[str] = []
    for pattern, fqns in examples.items():
        if not isinstance(fqns, (list, tuple)) or len(fqns) < 2:
            # One entity, or nothing this call could name. Both silent, for the two
            # different reasons in the docstring.
            continue
        binding = by_pattern.get(str(pattern))
        if binding is not None and str(binding.get("verdict", "")) in _ANCHOR_ATTENTION:
            # Dead: `fmt_dead_anchors` owns it, with the repair. One anchor described
            # twice in two vocabularies is worse than described once.
            continue
        shown = [clean_fqn(str(f)) for f in fqns if f]
        if len(shown) < 2:
            continue
        raw = str(pattern)
        cut = raw[:MAX_ANCHOR_PATTERN_CHARS]
        truncated = ' truncated="true"' if len(raw) > MAX_ANCHOR_PATTERN_CHARS else ""
        matched = binding.get("matched") if binding is not None else None
        # Only when it says something the `bound` count does not. Equal numbers printed
        # twice invite the reader to look for a difference that is not there.
        total = (
            f' matched="{xml_attr(str(matched))}"'
            if isinstance(matched, int) and matched > len(shown)
            else ""
        )
        rows.append(
            f'{indent}  <anchor pattern={quoteattr(cut)}{truncated} '
            f'bound="{len(shown)}"{total}>'
            f"{xml_text(', '.join(shown))}</anchor>",
        )

    if not rows:
        return []
    return [f"{indent}<bound_anchors>", *rows, f"{indent}</bound_anchors>"]


def _branches_of(binding: dict[str, Any]) -> list[str]:
    """The branches the linker found a `no_match` pattern on, as it recorded them."""
    raw = binding.get("on_branches")
    return [str(b) for b in raw if b] if isinstance(raw, list) else []


def fmt_dead_anchors(
    result: dict[str, Any],
    *,
    linked: int,
    patterns: list[str],
    indent: str = "  ",
) -> list[str]:
    """Which of this entry's anchors reach no code, and what to do about each.

    Replaces a warning that fired only when EVERY pattern was dead. Measured on this
    project's own base 2026-08-20: that covered 5 entries, while 412 carried a dead anchor
    beside live ones and were told nothing — `linked_count` answers "did any anchor land",
    and an entry with four good patterns and one typo answers yes.

    Grouped BY VERDICT rather than one line per pattern, because the repair is a property of
    the verdict: an entry with five stale paths needs the sentence once, not five times. The
    ungrouped shape cost about twice the characters and read as a wall.

    Renders nothing when every anchor is live, so the ordinary write stays quiet.
    """
    bindings = [b for b in result.get("pattern_bindings") or [] if isinstance(b, dict)]
    dead = [b for b in bindings if str(b.get("verdict", "")) in _ANCHOR_ATTENTION]

    if not bindings:
        # An older graph-service, or a path that does not link. Fall back to the only thing
        # such a deployment can say — and say it only in the case it can actually detect.
        if patterns and linked == 0:
            return [
                f"{indent}<pattern_warning>"
                "0 entities matched the affected_patterns. Patterns are matched as "
                "substrings against entity FQNs. Examples that work: "
                '"BookRepository", "services.foo.bar", "services/foo/bar.py", '
                '"**/repository.py", ".*Repository.*". '
                "Use update_knowledge to fix the patterns. If a path is right and the "
                "file is on disk, it is not in the analysed snapshot rather than "
                "misspelled — a project analysed from a clone carries committed history "
                "only, and re-running start_analysis will not add an uncommitted file."
                "</pattern_warning>",
            ]
        return []

    if not dead:
        return []

    by_verdict: dict[str, list[dict[str, Any]]] = {}
    on_a_branch: list[dict[str, Any]] = []
    for b in dead:
        # A `no_match` the linker found on a branch is not a typo, and gets its own advice — see
        # `_ONLY_ON_BRANCH_ADVICE`. Every other dead anchor is grouped by its verdict as before.
        if str(b.get("verdict", "")) == "no_match" and _branches_of(b):
            on_a_branch.append(b)
            continue
        by_verdict.setdefault(str(b.get("verdict", "")), []).append(b)

    lines = [
        f'{indent}<dead_anchors count="{len(dead)}" of="{len(bindings)}">',
        f"{indent}  These affected_patterns reach no code. The entry is stored; the "
        f"anchors below are not delivering it.",
    ]
    if on_a_branch:
        lines.append(
            f'{indent}  <only_on_branch count="{len(on_a_branch)}">'
            f"{xml_text(_ONLY_ON_BRANCH_ADVICE)}</only_on_branch>",
        )
        for b in on_a_branch:
            raw = str(b.get("pattern", ""))
            shown = raw[:MAX_ANCHOR_PATTERN_CHARS]
            cut = ' truncated="true"' if len(raw) > MAX_ANCHOR_PATTERN_CHARS else ""
            lines.append(
                f"{indent}    <anchor pattern={quoteattr(shown)} "
                f'branches="{xml_attr(", ".join(_branches_of(b)))}"{cut}/>',
            )
    # Ordered by the repair table so two reports of the same shape read the same way.
    for verdict in _ANCHOR_REPAIRS:
        rows = by_verdict.get(verdict)
        if not rows:
            continue
        lines.append(
            f'{indent}  <{verdict} count="{len(rows)}">'
            f"{xml_text(_ANCHOR_REPAIRS[verdict])}</{verdict}>",
        )
        for b in rows:
            lines.extend(_dead_anchor_lines(b, f"{indent}    "))
    lines.append(f"{indent}</dead_anchors>")
    return lines


def _dead_anchor_lines(binding: dict[str, Any], indent: str = "    ") -> list[str]:
    """One dead anchor, and — for a path naming no file — where files of its name lie.

    ``elsewhere`` is graph-service's (``anchor_whereabouts``): a path anchor answered "no match"
    while the file lived one module over, and its author took the answer to mean that a path
    cannot anchor that kind of file (defect eb3d62c3). Naming the place makes it a one-line fix.
    """
    matched = int(cast("Any", binding.get("matched", -1)) or 0)
    count_attr = f' matched="{matched}"' if matched >= 0 else ""
    raw = str(binding.get("pattern", ""))
    shown = raw[:MAX_ANCHOR_PATTERN_CHARS]
    cut = ' truncated="true"' if len(raw) > MAX_ANCHOR_PATTERN_CHARS else ""
    head = f"{indent}<anchor pattern={quoteattr(shown)}{count_attr}{cut}"
    elsewhere = [str(p) for p in binding.get("elsewhere") or [] if p]
    if not elsewhere:
        return [f"{head}/>"]
    return [
        f'{head} note="no file at this path; a file of this name is at">',
        *(f"{indent}  <file>{xml_text(path)}</file>" for path in elsewhere),
        f"{indent}</anchor>",
    ]
