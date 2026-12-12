"""The defect register's tools (ADR-234, decision 10): file a defect, move its status, read the list.

Thin by design. Each tool composes a call the knowledge roads already carry — `create_knowledge`, `update_knowledge`
— or graph-service's narrow read of the register (`GetDefectRegister`, DF-7.7), and the rules on a defect's tags stay
where they live, in graph-service (`defect_tags.defect_tags_refusal` judges a write, `defect_tags.register_counts`
counts the register, including how many entries carry `defect` with no status): a write composed here that
graph-service refuses comes back with graph-service's sentence. What lives here is what the knowledge tools cannot
know: the body template and which status may follow which.

What it does NOT see: drafts (the listing is read without them); entries outside the caller's line unless
`all_branches` is asked for; and the search for a similar defect before filing reads the vector index, which ranks by
wording, so a defect described in other words is not offered.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import httpx

from mcp_server.client import get_client, project_named_by_an_address, resolve_project, resolve_repo
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.server import mcp

# The module, not its names: `knowledge_tool` imports `mcp_server.server`, which imports this module, so when
# `knowledge_tool` is imported first its names do not exist yet. They are read at call time.
from mcp_server.tools import knowledge_tool as kt
from mcp_server.tools.branch_anchors import read_line
from mcp_server.tools.defect_fix_commits import FixSearch, fix_commits_block, search_fix_commits
from mcp_server.writer_line import ReaderLine
from mcp_server.xml_text import from_xml, xml_attr, xml_text

logger = logging.getLogger(__name__)

Status = Literal["open", "in-progress", "fixed", "wontfix", "duplicate"]
Severity = Literal["blocker", "major", "minor"]
#: What `list_defects` lists: a status, `active` (open and in-progress), `none` (no status tag) or `all`.
Listed = Literal["active", "open", "in-progress", "fixed", "wontfix", "duplicate", "none", "all"]

DEFECT = "defect"
STATUS_PREFIX = "defect-status-"
SEVERITY_PREFIX = "defect-severity-"
COMPONENT_PREFIX = "defect-component-"
STATUSES: tuple[str, ...] = ("open", "in-progress", "fixed", "wontfix", "duplicate")
SEVERITIES: tuple[str, ...] = ("blocker", "major", "minor")
ACTIVE: tuple[str, ...] = ("open", "in-progress")

#: Which status may follow which. An entry with no status tag (or several) may take any: that is how an old entry is
#: brought into the register. A closed defect only reopens.
NEXT_STATUS: Mapping[str, frozenset[str]] = {
    "": frozenset(STATUSES),
    "open": frozenset({"in-progress", "fixed", "wontfix", "duplicate"}),
    "in-progress": frozenset({"open", "fixed", "wontfix", "duplicate"}),
    "fixed": frozenset({"open"}),
    "wontfix": frozenset({"open"}),
    "duplicate": frozenset({"open"}),
}

#: Shown before filing: open defects whose wording is near the symptom.
_SIMILAR_SHOWN = 5
_PAGE = 50


@dataclass(frozen=True)
class DefectTags:
    """The register's three groups as an entry's tags hold them — read, never judged (graph-service judges)."""

    statuses: tuple[str, ...]
    severities: tuple[str, ...]
    components: tuple[str, ...]

    @classmethod
    def of(cls, tags: Iterable[object]) -> DefectTags:
        held = [str(t) for t in tags]

        def group(prefix: str) -> tuple[str, ...]:
            return tuple(dict.fromkeys(t.removeprefix(prefix) for t in held if t.startswith(prefix)))

        return cls(group(STATUS_PREFIX), group(SEVERITY_PREFIX), group(COMPONENT_PREFIX))

    @property
    def status(self) -> str:
        """The one status, or "" when the entry has none or several."""
        return self.statuses[0] if len(self.statuses) == 1 else ""

    @property
    def status_label(self) -> str:
        return _label(self.statuses)

    @property
    def severity(self) -> str:
        return _label(self.severities)

    @property
    def component(self) -> str:
        return _label(self.components)


def _label(values: tuple[str, ...]) -> str:
    """The one value of a group, `none` when the entry has none, `several` when it has more than one."""
    if len(values) > 1:
        return "several"
    return values[0] if values else "none"


def component_slug(component: str) -> str:
    """The component as its tag spells it: lowercase, `_` written as `-` (ADR-234, amendment of 2026-12-04)."""
    return from_xml(component).strip().lower().replace("_", "-").removeprefix(COMPONENT_PREFIX)


def short_id(fqn: str) -> str:
    """A defect's id: the first 8 characters of the hash that ends its FQN (ADR-234, decision 3)."""
    return fqn.rsplit("/", 1)[-1][:8]


def _err(sentence: str) -> str:
    return f"<defect_error>{xml_text(sentence)}</defect_error>"


# ---------------------------------------------------------------------------
# create_defect
# ---------------------------------------------------------------------------


@mcp.tool()
async def create_defect(
    title: str,
    component: str,
    severity: Severity,
    symptom: str,
    project: str,
    observed: str = "",
    affected_patterns: str | list[str] | None = None,
    confirm_new: bool = False,
) -> str:
    """Call when you found a defect in the product — wrong behaviour, a silent failure, lost or corrupted data — and
    want it on the project's defect register. Files ONE knowledge entry tagged `defect`, `defect-status-open`,
    `defect-severity-<severity>` and `defect-component-<component>`, its body written from the register's template.

    Before filing it looks for OPEN defects whose wording is near the symptom. If it finds any, it files nothing and
    lists them: when one of them is your defect, update that entry (`update_defect`) instead; when none is, call again
    with `confirm_new=true`. One defect per entry, and the title never changes: an entry is upserted by title and
    type, so a new title is a second entry.

    A refusal from graph-service (a malformed component, a branch that could not be measured) comes back as its own
    sentence and nothing is written.

    Args:
        title: `Defect: <symptom> — <component>` in the language of the project's knowledge base, with no status and
            no date.
        component: The project's architecture group the code belongs to (`get_architecture_overview`), or the first
            segment of its path in the repository when it is in no group; `_` becomes `-`.
        severity: How bad it is: blocker, major or minor.
        symptom: What is wrong, as the person who meets it would say.
        project: Project name or UUID.
        observed: How it was observed or reproduced, and the cause if known.
        affected_patterns: The code involved — substring patterns, as store_knowledge takes them; the entry reaches
            whoever opens that code.
        confirm_new: Set after reading the similar open defects this tool listed, when none of them is yours.
    """
    project_id = await resolve_project(project)
    client = get_client()
    if not confirm_new:
        similar = await _similar_open_defects(client, project_id, symptom)
        if similar:
            return _similar_report(similar)
    tags = [
        DEFECT, f"{STATUS_PREFIX}open", f"{SEVERITY_PREFIX}{severity}",
        f"{COMPONENT_PREFIX}{component_slug(component)}",
    ]
    prepared = await kt._prepare_entry(
        client, project_id, type="note", title=title, content=defect_body(symptom, observed), format="markdown",
        tags=tags, affected_patterns=affected_patterns, cited_files=None, repo_id=await resolve_repo(project_id, ""),
    )
    return (await kt._store_prepared(client, project_id, prepared, entry_type="note"))[1]


def defect_body(symptom: str, observed: str) -> str:
    """The body template of the defect rule: the symptom, then how it was observed and the cause if known."""
    parts = ["## Symptom", "", from_xml(symptom).strip()]
    if observed.strip():
        parts += ["", "## Observed", "", from_xml(observed).strip()]
    return "\n".join(parts) + "\n"


async def _similar_open_defects(client: AsyncHTTPClient, project_id: str, symptom: str) -> list[dict[str, Any]]:
    """Open defects on the caller's line whose wording is near ``symptom``, best first."""
    return await near_open_defects(
        client, project_id, await active_defects(client, project_id), symptom, line=await read_line(client, project_id),
    )


async def active_defects(client: AsyncHTTPClient, project_id: str) -> dict[str, dict[str, Any]]:
    """The open and in-progress defects the caller's line sees, by FQN — the set a similar defect is looked up in."""
    listing = await _defect_rows(client, project_id, all_branches=False)
    return {str(r.get("fqn")): r for r in listing if DefectTags.of(r.get("tags") or []).status in ACTIVE}


async def near_open_defects(
    client: AsyncHTTPClient, project_id: str, active: Mapping[str, dict[str, Any]], text: str, *, line: ReaderLine,
) -> list[dict[str, Any]]:
    """The defects of ``active`` whose wording is near ``text``, best first — the one similar-defect search, shared by
    `create_defect` and the review (DF-7.6).

    The search reads on ``line`` (BR-4.5b), and a hit is kept only when ``active`` (read from the caller's line) holds
    it. A failed search raises rather than reading as "nothing similar": an empty list here would file a
    duplicate on a silent instrument.
    """
    if not active:
        return []
    data = await client.find_similar_knowledge(project_id, from_xml(text), limit=20, bar="relevance", line=line)
    hits = [str(r.get("fqn") or "") for r in data.get("results", []) or []]
    return [active[fqn] for fqn in hits if fqn in active][:_SIMILAR_SHOWN]


def _similar_report(similar: Sequence[Mapping[str, Any]]) -> str:
    lines = [
        f'<similar_open_defects count="{len(similar)}" filed="false">',
        "  Nothing was filed. If one of these is your defect, update it with update_defect; if none is, call "
        "create_defect again with confirm_new=true.",
    ]
    lines += [f"  {_row_line(row)}" for row in similar]
    lines.append("</similar_open_defects>")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# update_defect
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StatusChange:
    """What `update_defect` was asked to do, before anything is read."""

    status: str
    note: str
    evidence: str
    severity: str = ""
    component: str = ""


def change_refusal(current: DefectTags, change: StatusChange) -> str:
    """Why this change may not be made from these tags; "" when it may."""
    allowed = NEXT_STATUS[current.status]
    # The same status is no transition: it comes here only with a severity or component to set.
    if change.status not in allowed and change.status != current.status:
        return (
            f"a defect that is {current.status_label} cannot become {change.status}: from here it can become "
            f"{', '.join(sorted(allowed))}"
        )
    if change.status == "fixed" and not change.evidence.strip():
        return (
            "fixed needs evidence: what changed and what proves it — a test seen red on the old code and green on "
            "the new, or a live run"
        )
    if change.status == "duplicate" and not change.evidence.strip():
        return "duplicate needs evidence: the canonical entry this defect duplicates (its FQN or short id)"
    if change.status == "wontfix" and not change.note.strip():
        return "wontfix needs a note saying why"
    return ""


def changed_tags(tags: Sequence[object], change: StatusChange) -> list[str]:
    """The entry's tags with the status swapped (and severity / component when asked); every other tag kept."""
    replaced = {STATUS_PREFIX: change.status, SEVERITY_PREFIX: change.severity, COMPONENT_PREFIX: change.component}
    swapped = {prefix: f"{prefix}{value}" for prefix, value in replaced.items() if value}
    out: list[str] = []
    for tag in (str(t) for t in tags):
        prefix = next((p for p in swapped if tag.startswith(p)), "")
        out.append(swapped[prefix] if prefix else tag)  # in place, so an unchanged entry keeps its order
    out += [tag for tag in swapped.values() if tag not in out]
    return list(dict.fromkeys(out))


def status_section(before: str, change: StatusChange, today: str) -> str:
    """The lines a status change appends to the body: what and why, never a commit or a deployment."""
    lines = [f"## Status {today}: {before} → {change.status}"]
    if change.note.strip():
        lines += ["", from_xml(change.note).strip()]
    if change.evidence.strip():
        lines += ["", f"Evidence: {from_xml(change.evidence).strip()}"]
    return "\n".join(lines) + "\n"


def appended(body: str, section: str) -> str:
    """``section`` after ``body``, one blank line between — as `update_knowledge(append_content=)` joins them."""
    if not body:
        return section
    separator = "" if body.endswith("\n\n") else ("\n" if body.endswith("\n") else "\n\n")
    return body + separator + section


@mcp.tool()
async def update_defect(
    fqn: str,
    status: Status,
    project: str = "",
    note: str = "",
    evidence: str = "",
    severity: Severity | None = None,
    component: str = "",
) -> str:
    """Call when a defect's status changes — work starts, it is fixed, it will not be fixed, it duplicates another, or
    it came back. Swaps the entry's `defect-status-*` tag, keeps every other tag, and appends a dated `## Status`
    section to the body; the title is never touched.

    Refused, with nothing written: a change the register does not allow (a closed defect only reopens; an entry with
    no status may take any), `fixed` or `duplicate` without `evidence`, `wontfix` without a `note`, and an entry not
    tagged `defect` (an `incident` has no status). The write carries the version this tool read, so an edit another
    session made in between is refused rather than overwritten. graph-service refuses the first write to an old entry
    that lacks a severity or component tag until you pass them here. A defect left open or in-progress is answered
    with the commits on your line that say they fix it (`Fixes <short id>`), computed from git, never stored.

    Args:
        fqn: The defect's FQN, as list_defects or list_knowledge print it.
        status: The new status: open, in-progress, fixed, wontfix or duplicate.
        project: Project name or UUID. May be omitted when `fqn` already names one.
        note: Why the status changes, in a sentence or two; required for wontfix.
        evidence: For fixed — what changed and what proves it (a test seen red on the old code and green on the new,
            or a live run); for duplicate — the canonical entry. Never a commit hash or a deployment status.
        severity: Replace the severity tag (blocker, major or minor); omit to keep it.
        component: Replace the component tag; omit to keep it. `_` becomes `-`.
    """
    project_id = await resolve_project(project or project_named_by_an_address(fqn))
    client = get_client()
    change = StatusChange(status, note, evidence, severity or "", component_slug(component) if component else "")
    current = await client.get_knowledge(project_id, fqn)
    if current.get("error"):
        return _err(str(current["error"]))
    tags = [str(t) for t in current.get("tags") or []]
    if DEFECT not in tags:
        return _err(f"{fqn} is not tagged defect, so it has no defect status; an incident links its defects instead")
    if set(changed_tags(tags, change)) == set(tags):
        # A retry, or the status the entry already has: a second `## Status` section would record a change nobody made.
        return (
            f'<knowledge_unchanged fqn="{xml_attr(fqn)}">This defect is already {xml_text(change.status)} with these '
            "tags; nothing was written.</knowledge_unchanged>"
        )
    refusal = change_refusal(DefectTags.of(tags), change)
    if refusal:
        return _err(refusal)
    written, receipt = await _write_change(client, project_id, fqn, current, change)
    if written is None or change.status not in ACTIVE:
        return receipt
    return await _with_fix_commits(client, project_id, fqn, receipt)


async def _with_fix_commits(client: AsyncHTTPClient, project_id: str, fqn: str, receipt: str) -> str:
    """The receipt of a defect left open, with the commits on the writer's line that say they fix it (DF-7.5)."""
    search = await search_fix_commits(client, project_id, [short_id(fqn)], await read_line(client, project_id))
    return "\n".join([receipt, *fix_commits_block(search)])


async def _write_change(
    client: AsyncHTTPClient, project_id: str, fqn: str, current: Mapping[str, Any], change: StatusChange,
) -> tuple[dict[str, Any] | None, str]:
    """Send the swapped tags and the composed body together, under the hash of the read they were composed from:
    ``(the server's answer, the receipt)``, the answer ``None`` when refused."""
    tags = [str(t) for t in current.get("tags") or []]
    before = DefectTags.of(tags).status_label
    section = status_section(before, change, datetime.now(UTC).date().isoformat())
    body = str(current.get("content") or "")
    read_hash = str(current.get("content_hash") or "")
    asked = kt.UpdateAsked(
        how=f"status {before} → {change.status}", appended=True, patterns=[], patterns_given=False,
        caller_hash=read_hash, read_hash=read_hash,
    )
    data: dict[str, object] = {"tags": changed_tags(tags, change), "content": appended(body, section)}
    return await kt._send_update(client, project_id, fqn, data, asked)


# ---------------------------------------------------------------------------
# list_defects
# ---------------------------------------------------------------------------


@mcp.tool()
async def list_defects(
    project: str,
    status: Listed = "active",
    severity: Severity | None = None,
    component: str = "",
    all_branches: bool = False,
    offset: int = 0,
) -> str:
    """Call to answer "how many defects are open, and which" — one call, counted from the entries' tags. Every answer
    carries the counts by status and the open ones by severity, whatever the filter, and always the number of entries
    tagged `defect` with NO status tag: until that number is 0, "0 open" is not "0 open". `in-progress` counts as open;
    open and in-progress are shown apart and together. It also names the components the defects use that are neither
    an architecture group nor a top directory of the project (never refused on write — this line is where a misspelt
    one shows), or says the project has no vocabulary yet because it was not analysed. For the open defects it names
    the commits on your line whose message says `Fixes <short id>`, computed from git in Council's clones and never
    stored — a proposal to close with evidence, not a closure — and which repositories could not be searched.

    Rows: short id (the first 8 characters of the FQN's hash), status, severity, component, age in days, title, FQN —
    50 per page, newest first. It reads your own line of development; `all_branches` reads every branch.

    Response size: 50 rows per page — `offset` moves that window and never widens it.

    Args:
        project: Project name or UUID.
        status: Which rows to list: active (open and in-progress, the default), a single status, none (entries with no
            status tag) or all. The counts are never filtered.
        severity: Only rows of this severity: blocker, major or minor.
        component: Only rows of this component (`_` becomes `-`).
        all_branches: Read every branch instead of your own line.
        offset: Skip this many rows, for the next page.
    """
    project_id = await resolve_project(project)
    client = get_client()
    line = await read_line(client, project_id, all_branches=all_branches)
    try:
        register = await client.defect_register(project_id, line=line, rows=True)
    except httpx.HTTPStatusError as exc:
        logger.warning("list_defects: the defect register read failed for %s", project_id, exc_info=True)
        return _err(f"the defect register could not be read ({exc.response.status_code}); nothing was counted")
    rows = _defect_entries(register)
    wanted = RowFilter(status, severity or "", component_slug(component) if component else "")
    vocabulary = await _component_vocabulary(client, project_id)
    active = sorted(
        {short_id(str(r.get("fqn") or "")) for r in rows if DefectTags.of(r.get("tags") or []).status in ACTIVE},
    )
    fixes = await search_fix_commits(client, project_id, active, line) if active else None
    return render_defects(
        register, wanted, offset=max(offset, 0), today=datetime.now(UTC), computed=Computed(vocabulary, fixes),
    )


async def _component_vocabulary(client: AsyncHTTPClient, project_id: str) -> Vocabulary:
    """graph-service's vocabulary, or the sentence saying why it could not be read — never an empty one."""
    try:
        return await client.get_component_vocabulary(project_id)
    except httpx.HTTPStatusError as exc:
        logger.warning("list_defects: the component vocabulary failed for %s", project_id, exc_info=True)
        return VocabularyUnread(f"the gateway answered {exc.response.status_code}")
    except httpx.HTTPError as exc:
        logger.warning("list_defects: the component vocabulary failed for %s", project_id, exc_info=True)
        return VocabularyUnread(f"the gateway could not be reached ({type(exc).__name__})")


async def _defect_rows(client: AsyncHTTPClient, project_id: str, *, all_branches: bool) -> list[dict[str, Any]]:
    """Every entry tagged `defect` the caller's line sees (every branch with ``all_branches``), drafts left out —
    graph-service's narrow read of the register (DF-7.7), not the enriched knowledge listing."""
    line = await read_line(client, project_id, all_branches=all_branches)
    return _defect_entries(await client.defect_register(project_id, line=line, rows=True))


def _defect_entries(register: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [e for e in register.get("rows") or [] if DEFECT in (e.get("tags") or [])]


@dataclass(frozen=True)
class VocabularyUnread:
    """The component vocabulary was not read, and why: no component may then be called foreign or not."""

    cause: str


#: graph-service's `GetComponentVocabulary` answer (`analysed`, `components`, …), or why it is missing.
Vocabulary = Mapping[str, Any] | VocabularyUnread


@dataclass(frozen=True)
class RowFilter:
    """Which rows `list_defects` prints; the counts above them are never filtered."""

    status: str
    severity: str
    component: str

    def keeps(self, tags: DefectTags) -> bool:
        listed = {"active": ACTIVE, "all": (tags.status_label,)}.get(self.status, (self.status,))
        if tags.status_label not in listed:
            return False
        return (not self.severity or tags.severity == self.severity) and (
            not self.component or tags.component == self.component
        )


@dataclass(frozen=True)
class Computed:
    """What the register prints beside its rows that the rows do not carry: the component vocabulary (DF-7.3) and the
    search for commits that say they fix the open defects (DF-7.5) — ``None`` when there was no open defect."""

    vocabulary: Vocabulary
    fixes: FixSearch | None = None


def render_defects(
    register: Mapping[str, Any], wanted: RowFilter, *, offset: int, today: datetime, computed: Computed,
) -> str:
    """The register as `GetDefectRegister` answers it: graph-service's counts (`defect_tags.register_counts`, never
    recounted here), then the page of its rows the filter keeps, newest first."""
    counts: Mapping[str, Any] = register.get("counts") or {}
    tagged = [(row, DefectTags.of(row.get("tags") or [])) for row in _defect_entries(register)]
    by_status: Mapping[str, int] = counts.get("by_status") or {}
    kept = sorted(
        (pair for pair in tagged if wanted.keeps(pair[1])),
        key=lambda p: str(p[0].get("created_at") or ""), reverse=True,
    )
    page = kept[offset : offset + _PAGE]
    lines = [_header(int(counts.get("total") or 0), by_status, len(kept), len(page), offset)]
    lines.append(_no_status_line(by_status))
    lines.append(_vocabulary_line(tagged, computed.vocabulary))
    if computed.fixes is not None:
        lines += fix_commits_block(computed.fixes)
    lines += _count_lines(by_status, counts.get("open_by_severity") or {})
    lines += [f"  {_row_line(row, today)}" for row, _ in page]
    if offset + len(page) < len(kept):
        lines.append(f"  <more {_attrs({'next_offset': offset + len(page)})}/>")
    lines.append("</defects>")
    return "\n".join(lines)


def _attrs(values: Mapping[str, object]) -> str:
    return " ".join(f'{name}="{xml_attr(str(value))}"' for name, value in values.items())


def _header(total: int, by_status: Mapping[str, int], matched: int, shown: int, offset: int) -> str:
    open_, progress = by_status.get("open", 0), by_status.get("in-progress", 0)
    return "<defects " + _attrs({
        "total": total, "open": open_, "in_progress": progress, "open_total": open_ + progress,
        "no_status": by_status.get("none", 0), "several_statuses": by_status.get("several", 0),
        "matched": matched, "shown": shown, "offset": offset,
    }) + ">"


def _no_status_line(by_status: Mapping[str, int]) -> str:
    """Printed on every answer, zero included: the open count is only as true as this number is close to zero."""
    none, several = by_status.get("none", 0), by_status.get("several", 0)
    if not none and not several:
        return (
            '  <no_status count="0">Every entry tagged defect has exactly one status tag: the open count is '
            "whole.</no_status>"
        )
    return (
        f"  <no_status {_attrs({'count': none, 'several': several})}>{xml_text(str(none))} entries tagged defect have "
        f"no defect-status-* tag and {xml_text(str(several))} have more than one: they are in no status count above, "
        'so there may be more open defects than the count says. List them with status="none" and give each a status '
        "with update_defect.</no_status>"
    )


def _vocabulary_line(tagged: Sequence[tuple[Mapping[str, Any], DefectTags]], vocabulary: Vocabulary) -> str:
    """Which components the defects name that are neither an architecture group nor a top directory (DF-7.3).

    Counted over every row, like the counts. A component outside the vocabulary was never refused (ADR-234,
    amendment DF-0.1): this line is where a misspelt or stale one shows.
    """
    if isinstance(vocabulary, VocabularyUnread):
        return (
            f'  <component_vocabulary read="false">The project\'s component vocabulary could not be read '
            f"({xml_text(vocabulary.cause)}), so no component is called foreign here — not that none is."
            "</component_vocabulary>"
        )
    if not vocabulary.get("analysed"):
        return (
            '  <component_vocabulary analysed="false">The project has not been analysed, so it has no component '
            "vocabulary yet and no component can be called foreign.</component_vocabulary>"
        )
    known = {str(c) for c in vocabulary.get("components") or []}
    outside = Counter(c for _, tags in tagged for c in tags.components if c not in known)
    entries = sum(1 for _, tags in tagged if any(c not in known for c in tags.components))
    if not outside:
        return (
            '  <components_outside_vocabulary count="0" entries="0">Every component a defect names is an '
            "architecture group or a top directory of this project.</components_outside_vocabulary>"
        )
    named = ", ".join(f"{name} ({count})" for name, count in sorted(outside.items()))
    return (
        f"  <components_outside_vocabulary {_attrs({'count': len(outside), 'entries': entries})}>These components "
        f"are neither an architecture group nor a top directory of this project: {xml_text(named)}. The writes were "
        "not refused; a misspelt one is fixed with update_defect(component=...).</components_outside_vocabulary>"
    )


def _count_lines(by_status: Mapping[str, int], open_by_severity: Mapping[str, int]) -> list[str]:
    statuses = _attrs({s.replace("-", "_"): by_status.get(s, 0) for s in STATUSES})
    severities = _attrs({s: open_by_severity.get(s, 0) for s in (*SEVERITIES, "none", "several")})
    return [f"  <by_status {statuses}/>", f"  <open_by_severity {severities}/>"]


def _row_line(row: Mapping[str, Any], today: datetime | None = None) -> str:
    fqn = str(row.get("fqn") or "")
    tags = DefectTags.of(row.get("tags") or [])
    age = _age_days(str(row.get("created_at") or ""), today or datetime.now(UTC))
    return (
        f'<defect id="{xml_attr(short_id(fqn))}" status="{xml_attr(tags.status_label)}" '
        f'severity="{xml_attr(tags.severity)}" component="{xml_attr(tags.component)}" age_days="{age}" '
        f'fqn="{xml_attr(fqn)}">{xml_text(str(row.get("title") or ""))}</defect>'
    )


def _age_days(created_at: str, today: datetime) -> str:
    """Whole days since the entry was created; "?" when the listing carried no date it could read."""
    try:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
    except ValueError:
        return "?"
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return str(max((today - created).days, 0))
