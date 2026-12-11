"""MCP tools for convention CRUD — create, list, update, delete conventions."""

from __future__ import annotations

import json
import logging

import httpx
from ai_council_shared.convention_binding import (
    BindingConditions,
    ConventionAudience,
    ConventionCategory,
    ConventionScope,
    ConventionSeverity,
    binding_contract_refusal,
)

from mcp_server.client import get_client, resolve_project
from mcp_server.enforcement import gateway_refusal_detail
from mcp_server.server import mcp
from mcp_server.tools.response_budget import take_within_budget
from mcp_server.xml_text import xml_attr, xml_text

logger = logging.getLogger(__name__)

#: What an agent can do about a name already taken (ADR-141 refuses the create). The server's
#: own sentence says "edit that rule instead"; for an agent that edit is update_convention.
_TAKEN_NAME_REMEDY = (
    "To change that rule, read it with list_conventions and edit it with update_convention; "
    "choose a different name if this is a different rule."
)

#: What an agent does when its compare-and-set edit met a body that moved (ADR-148). The server's
#: sentence says the body changed; this says where the current one is read.
_STALE_EDIT_REMEDY = (
    "Nothing was written. Read the rule again with list_conventions(name_match=...), compose "
    "your change over its current text, and pass the content_hash it prints."
)


def _not_found_answer(convention_fqn: str) -> str:
    """The 404 both the edit and the delete road meet, worded once.

    Written twice until 2026-10-13, and the duplication was found by a mutation that removed
    one copy and left the other answering for it — so the first run of that mutation said the
    delete road was covered when it was not.
    """
    return (
        f"<error>Convention not found: {xml_text(convention_fqn)}. list_conventions prints "
        "the FQN of every rule you can see.</error>"
    )


def _render_binding_diagnostics(result: dict, bound: int) -> list[str]:
    """Turn the domain's binding diagnostics into something the author can act on.

    A bare ``bound_count`` cannot say WHICH condition is dead (an ``OR`` hides it
    entirely) nor what a valid FQN looks like — and FQNs carry the repository
    segment (``file/<repo>/<path>``), which is exactly what a hand-written pattern
    gets wrong. So: name the dead conditions, show what actually bound, and on a
    zero binding print real FQNs to copy the shape from.
    """
    diagnostics = result.get("binding_diagnostics") or {}
    per_condition = diagnostics.get("per_condition") or []
    dead = [c for c in per_condition if not c.get("matched")]
    lines: list[str] = []

    if bound == 0:
        examples = diagnostics.get("entity_fqn_examples") or []
        # Not "re-create (same name upserts)": since ADR-141 a create under a taken name is
        # refused, so that advice would send the author into a 409.
        lines.append(
            "  <warning>Binding conditions matched 0 entities — the convention"
            " exists but will never surface in context. The usual cause: the FQN"
            " carries the REPOSITORY segment, so a pattern written from the repo"
            " layout (e.g. 'file/ui/src/...') matches nothing. Patterns are already"
            " substring-matched — do not add '.*' yourself. Look up the real FQN"
            " with search_code(query=\"<EntityName>\"), then fix the conditions with"
            " update_convention, passing the content_hash list_conventions prints."
            " If the entities it targets do not exist yet, the rule wants"
            " scope='path' instead.</warning>"
        )
        if examples:
            lines.append('  <entity_fqn_examples note="the shape your pattern must match">')
            lines.extend(f"    {xml_text(fqn)}" for fqn in examples)
            lines.append("  </entity_fqn_examples>")
        return lines

    if dead:
        # The pattern is the CALLER's own text — an agent writes binding_conditions —
        # so it reaches element content unescaped unless said otherwise.
        dead_patterns = xml_text(", ".join(
            f"[{c.get('index')}] {c.get('type')}: {c.get('pattern')!r}" for c in dead
        ))
        lines.append(
            f"  <warning>These conditions matched 0 entities and contribute nothing:"
            f" {dead_patterns}. The rest of the rule bound fine, so this is a silent"
            " gap in coverage — check the pattern against the FQNs below.</warning>"
        )

    sample = diagnostics.get("bound_sample") or []
    if sample:
        lines.append('  <bound_sample note="verify these are the entities you meant">')
        lines.extend(f"    {xml_text(fqn)}" for fqn in sample)
        lines.append("  </bound_sample>")
    return lines


# Kept ABOVE the `@mcp.tool()` decorator ON PURPOSE. A helper placed between the
# decorator and the function it decorates is what gets REGISTERED — measured here:
# the roster grew `_coerce_globs` and lost `create_convention`, and the PII gate is
# what said so.
#: Why a bare glob carrying a comma is refused, and the one way to mean a comma literally.
#:
#: Measured on the author of this check, 2026-10-13: `path_globs="services/*/src/**,
#: packages/shared/src/**"` was read as ONE glob — the `,` and the space are literal to
#: `glob_to_regex` — and the rule was stored matching nothing. It did not pass silently, because
#: `glob_preview` answered `matched=0 files_known=4733` (ADR-148), but the preview is a sentence a
#: reader must notice; the shape itself can be refused, and a refusal cannot be skimmed past.
_COMMA_IN_ONE_GLOB = (
    "a comma in a single glob is read as part of the path, not as a separator, so that rule "
    "would match nothing; pass the globs as a list — and a path that really contains a comma "
    "goes through as a one-element list"
)


def _coerce_globs(
    path_globs: str | list[str] | None,
) -> tuple[list[str] | None, str]:
    """A list of globs, or ``None`` with the reason the argument could not be read.

    Accepts a JSON string and a bare glob as well as a list: the tool is called
    through a schema that renders arrays differently across clients, and a rule
    refused for the SHAPE of its argument teaches its author nothing about the
    rule. One path typed bare is a list of one — unless it carries a comma, which
    is a list typed as one string far more often than it is a path.

    It returns the reason as PLAIN TEXT and never markup, and that is not a style
    choice: a helper that emits markup IS an XML emitter, and every emitter in
    this package must interpolate through ``xml_attr``/``xml_text`` or it can be
    made to produce a document no parser accepts. Message composition belongs to
    the tool, which renders this through ``_globs_refusal``.

    The reason is carried rather than left for the caller to re-derive: reading the
    argument twice is how the two readers of this same input are kept from drifting
    (`telemetry/fingerprints._glob_count` mirrors the shapes here, pinned by
    `tests/unit/test_mcp_server/test_a_path_rule_is_created_with_the_globs_its_author_typed.py`).
    """
    if path_globs is None:
        return [], ""
    if isinstance(path_globs, list):
        return [str(g) for g in path_globs if str(g).strip()], ""
    text = path_globs.strip()
    if not text:
        return [], ""
    if text.startswith("{"):
        # A JSON object is not a list of globs, and the glob grammar has no brace
        # expansion (`glob_to_regex` reads `{` literally), so keeping it as one
        # bare glob would store a path rule matching nothing — the silent-inert
        # failure the refusals at the call site exist to prevent.
        return None, "a JSON object is not a list of globs"
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None, "that is not valid JSON"
        if not isinstance(parsed, list):
            return None, "that JSON is not an array"
        return [str(g) for g in parsed if str(g).strip()], ""
    if text.startswith('"'):
        # A client that renders a list argument as a JSON string sends a JSON SCALAR when the
        # list holds one item. Stored verbatim the quotes become part of the glob, which then
        # matches a path beginning with a quote character — the same stored-and-inert failure
        # as the comma below. Found 2026-10-13 by the test for that one.
        #
        # No type check on what comes back: a JSON document that starts with `"` is a string
        # or nothing, so a branch for "parsed, but not a string" would be unreachable. The
        # first draft had one, and the test for this case is what showed it could not fire.
        try:
            one = json.loads(text)
        except json.JSONDecodeError:
            return None, "that is not valid JSON"
        text = str(one).strip()
        if not text:
            return [], ""
    if "," in text:
        return None, _COMMA_IN_ONE_GLOB
    return [text], ""


def _globs_refusal(reason: str) -> str:
    """The wording BOTH roads refuse with — written once.

    The create road and the edit road had a copy each. That duplication is not theoretical here:
    on 2026-10-13 a mutation of one copy of another duplicated sentence in this file passed
    green, because the surviving copy answered for the removed one.
    """
    return (
        f"<error>{xml_text(reason)}. path_globs takes a list of globs, or a JSON array of them. "
        'Example: path_globs=["scripts/hooks/**", "scripts/install-hooks.sh"]</error>'
    )


def _glob_preview_lines(result: dict) -> list[str]:
    """What a path rule's globs name in the analysed project today — the path rule's ``bound_count``.

    Zero is not a refusal: a path rule exists to reach files that do not exist yet. But a zero
    against analysed files is far more often a misspelt glob than a rule written ahead of its
    files, so the element leads with that reading and offers the other one last; ``0 of 0``
    (nothing analysed) says the preview cannot judge (ADR-148). A glob that names nothing beside
    globs that do is named by itself — the total cannot show it (defect f98e1d65).
    """
    preview = result.get("glob_preview")
    if not isinstance(preview, dict):
        return []
    matched = int(preview.get("matched") or 0)
    known = int(preview.get("files_known") or 0)
    attrs = f'matched="{xml_attr(matched)}" files_known="{xml_attr(known)}"'
    if known == 0:
        return [
            f"  <glob_preview {attrs}>The project has no analysed files yet, so nothing tells"
            " whether these globs name what you meant.</glob_preview>",
        ]
    if matched == 0:
        return [
            f"  <glob_preview {attrs}>None of the {xml_text(known)} analysed files matches these"
            " globs — usually a spelling: a glob is read from the repository root"
            " (services/**), `*` stops at a separator and `**` spans directories. Only if the rule"
            " is for files that do not exist yet is a zero expected.</glob_preview>",
        ]
    lines = [f'  <glob_preview {attrs} note="the files this rule governs today, e.g.">']
    lines.extend(f"    {xml_text(path)}" for path in preview.get("sample") or [])
    lines.extend(
        f"    <unmatched_glob>{xml_text(glob)}</unmatched_glob>"
        for glob in preview.get("unmatched_globs") or []
    )
    lines.append("  </glob_preview>")
    return lines


def _reach_line(scope: str, bound: int, globs: list[str]) -> str:
    """How the rule will reach agents, said the way its scope actually delivers it."""
    if scope == "project":
        return "  Project scope: delivered for every file in the project (no entity binding)."
    if scope == "path":
        # The globs are the caller's own text.
        return (
            f"  Path scope: delivered for any file whose path matches {xml_text(', '.join(globs))}"
            " — including files that do not exist yet. It binds by path, not to entities, so"
            " there is no bound count."
        )
    return f"  Bound to {bound} entities."


@mcp.tool()
async def create_convention(
    name: str,
    description: str,
    project: str,
    severity: ConventionSeverity = "should",
    category: ConventionCategory = "architecture",
    scope: ConventionScope = "entity",
    audience: ConventionAudience = "authoring",
    binding_conditions: BindingConditions | None = None,
    path_globs: str | list[str] | None = None,
) -> str:
    """Call when you or the user formulate a durable project rule ('gateway must be a thin proxy') — ALWAYS confirm
    with the user first. Creates the rule and answers with how it will reach agents.

    Pick `scope` by WHERE the rule applies — each scope binds exactly one way:
      entity   binds to entities the graph already holds, through `binding_conditions`
               (required). The answer reports `bound_count`; 0 means the rule is dead on
               arrival, and its diagnostics print real FQNs to copy the shape from.
      path     governs a PLACE, matched against file paths by `path_globs` (required); it
               reaches files that do not exist yet.
      project  reaches every file; it takes neither conditions nor globs.
    A pairing that would store a rule reaching no one is refused before anything is written.

    A name already carried by a rule you can see is refused (409) and the refusal names that
    rule; a deleted or retired rule does not hold its name. To change an existing rule — this
    one included — use update_convention.

    Afterwards, confirm delivery with check_conventions_before_editing(paths=[...]). The answer
    also lists the project's other conventions — review them before adding a near-duplicate.

    Args:
        name: Convention name, e.g. "No smart API gateway". It is also the rule's identity in the
            project.
        description: The full rule — what, why, how to apply. Delivered to agents verbatim.
        project: Project name or UUID.
        severity: "must", "should" or "note".
        category: "architecture", "code", "naming", "security" or "performance".
        scope: "entity" (default), "path" or "project" — see the description for what each one
            binds by. Choose "path" when the rule governs a place rather than a thing that already
            exists: an entity rule binds to nodes the graph holds, so it cannot reach a file the
            author is about to create — measured over 200 commits of this repository, that is 9.6%
            of changed files, and they receive the rule silently not at all.
        audience: WHO the rule is for — "authoring" (default), "review", or "both". An authoring
            rule reaches agents writing code; a review rule reaches automatic code review and
            nothing else, so it never spends an authoring turn's channel budget. Choose "review"
            for something a reviewer checks against a diff and a writer cannot act on, "both" when
            the rule genuinely governs each.
        binding_conditions: scope="entity" only, and required there. An operator ("AND" or "OR")
            over a non-empty list of conditions, each naming its kind in `type`; this schema lists
            every kind and the fields it needs. Example:
                {"operator": "OR", "conditions": [
                    {"type": "fqn_match", "pattern": "services/api-gateway/src/"},
                    {"type": "node_type_match", "labels": ["Class"]}]}
            Writing fqn_match — READ THIS BEFORE GUESSING A PATTERN. FQNs are NOT repo paths: they
            carry the REPOSITORY directory right after the type prefix
            (file/ai-council/ui/src/features/chat/components/ChatInput.tsx,
            python_class/ai-council.services.graph-service.src.graph_service.x.Y), so a pattern
            written from the repo layout — file/ui/src/... — matches nothing. Run
            search_code(query="<EntityName>") first and pattern against the FQNs it prints;
            leaving the repo segment out (ui/src/...) keeps the rule working when a second
            repository is added. Patterns are substring-matched for you: plain text is escaped,
            globs are converted, anything unanchored behaves as .*X.* — do NOT prepend .* by
            hand. A leading ^ anchors the FQN body, so you never write the <project_id>:: prefix.
        path_globs: scope="path" only, and required there. A list of globs (or a JSON array of
            them) matched against a file's PATH, which is what lets them name a file that does
            not exist yet. Write them from the repository root (`services/**`): every caller's
            spelling of a path is read that way, with or without the repository directory in
            front. A glob starting with a repository's name governs that repository only.
            `**` spans directories, `*` stops at a separator, and the match is anchored at both
            ends, so `docs/*.md` claims neither `docs/adr/x.md` nor `other/docs/x.md`. The
            answer says how many analysed files the globs match today.
            Example: ["scripts/hooks/**", "scripts/install-hooks.sh"].
    """
    globs, globs_refused = _coerce_globs(path_globs)
    if globs is None:
        return _globs_refusal(globs_refused)
    # The one rule the gateway also enforces (`ai_council_shared.convention_binding`), said
    # here before a single network call: a pairing that would store a rule reaching no one.
    refusal = binding_contract_refusal(
        scope, has_conditions=binding_conditions is not None, globs=globs,
    )
    if refusal:
        return f"<error>{xml_text(refusal)}</error>"

    project_id = await resolve_project(project)
    client = get_client()

    data: dict[str, object] = {
        "name": name,
        "description": description,
        "severity": severity,
        "category": category,
        "scope": scope,
        "audience": audience,
    }
    if globs:
        data["path_globs"] = globs
    if binding_conditions is not None:
        data["binding_conditions"] = binding_conditions.model_dump(mode="json")

    try:
        result = await client.create_convention(project_id, data)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != httpx.codes.CONFLICT:
            raise
        reason = gateway_refusal_detail(exc.response) or "the name is already taken"
        return f"<error>{xml_text(reason)} {xml_text(_TAKEN_NAME_REMEDY)}</error>"
    bound = result.get("bound_count", 0)
    fqn = result.get("fqn", "")

    # The other rules, so the author can see a near-duplicate. Never one an operator deleted:
    # the client's listing leaves those out, because shown here a just-deleted rule read as a
    # delete that had failed (2026-10-23).
    existing_data = await client.get_conventions(project_id)
    other_conventions = [
        c for c in existing_data.get("conventions", [])
        if c.get("fqn") != fqn
    ]

    is_draft = result.get("is_draft", False)
    draft_marker = " [DRAFT]" if is_draft else ""

    # `bound_count` only where the rule binds by conditions. A path or project rule is never
    # entity-bound, so its count is always 0 — the exact number an entity rule reports when its
    # pattern matched nothing. Printed on a path rule it read as "dead on arrival": a customer's
    # agent, shown it on 2026-09-23, rewrote a working path rule as an entity rule, which cannot
    # reach a file that does not exist yet.
    count = f' bound_count="{xml_attr(bound)}"' if scope == "entity" else ""
    # `name` and `severity` are the CALLER's own words — an agent writes a convention
    # title in prose — so this is the live half, not a machine identifier that merely
    # could carry markup one day.
    lines = [
        f'<convention_created fqn="{xml_attr(fqn)}" scope="{xml_attr(scope)}"{count}>',
        f'  {draft_marker}Convention "{xml_text(name)}" created ({xml_text(severity)}).',
        _reach_line(scope, bound, globs),
    ]

    if scope == "entity":
        lines.extend(_render_binding_diagnostics(result, bound))
    lines.extend(_glob_preview_lines(result))
    lines.extend(_existing_conventions_lines(other_conventions))

    lines.append("</convention_created>")
    return "\n".join(lines)


def _existing_conventions_lines(conventions: list[dict]) -> list[str]:
    """The create answer's list of the project's other rules, each with its standing."""
    if not conventions:
        return []
    lines = [f'  <existing_conventions count="{xml_attr(len(conventions))}">']
    for c in conventions:
        c_scope = c.get("scope", "entity")
        # The same rule as the create answer's header, one list down: this list used to print
        # `bound="0"` beside every project and path rule — measured live, twelve defaults in a
        # row, each reading as a dead rule.
        c_bound = f' bound="{xml_attr(c.get("bound_count", 0))}"' if c_scope == "entity" else ""
        lines.append(
            f'    <convention fqn="{xml_attr(c.get("fqn", ""))}" '
            f'severity="{xml_attr(c.get("severity", "should"))}" '
            f'scope="{xml_attr(c_scope)}"{c_bound} status="{_standing(c)}">'
            f'{xml_text(c.get("name", ""))}</convention>'
        )
    lines.append("  </existing_conventions>")
    return lines


def _standing(convention: dict) -> str:
    """Whether a listed rule is in force and, if not, why: `active`, `retired` or `disabled`.

    The reader acts differently on each: `retired` is policy, so switching it back on is undone
    on the next deploy; `disabled` is just switched off. Without the word, an inactive rule in a
    listing reads exactly like a live one. A rule an operator DELETED has no standing here because
    no MCP listing carries one (`AsyncHTTPClient.get_conventions`); restoring it is a person's act
    on the Conventions page.
    """
    if convention.get("enabled", True):
        return "active"
    if convention.get("retired_by"):
        return "retired"
    return "disabled"


def _binding_lines(convention: dict) -> list[str]:
    """What a listed rule binds by, as it is STORED: its globs, its conditions, both or neither.

    `update_convention` replaces the half of the binding it is sent — adding one glob means
    sending all of them — and the listing is where an agent reads a rule before editing it, so
    the current binding is printed there (ADR-148). As stored rather than as the scope reads it:
    a project rule's leftover conditions are what its `contract_issue` is about, and hiding them
    would leave the agent a finding it cannot see the subject of.
    """
    lines: list[str] = []
    globs = [str(g) for g in convention.get("path_globs") or [] if str(g).strip()]
    if globs:
        lines.append("    <path_globs>")
        lines.extend(f"      <glob>{xml_text(g)}</glob>" for g in globs)
        lines.append("    </path_globs>")
    conditions = convention.get("binding_conditions")
    if conditions:
        lines.append(
            f"    <binding_conditions>{xml_text(json.dumps(conditions, ensure_ascii=False))}"
            "</binding_conditions>",
        )
    return lines


@mcp.tool()
async def list_conventions(
    project: str | None = None,
    limit: int = 20,
    offset: int = 0,
    severity: str | None = None,
    name_match: str | None = None,
    scope: str | None = None,
) -> str:
    """Call to review the project's rulebook — before proposing a new convention (avoid duplicates) or when unsure
    how code should be written here. Returns conventions (full texts) with binding status, paginated.

    A rule an operator deleted is not listed: it no longer exists for agents, and a person restores
    it on the project's Conventions page.

    Args:
        project: Project UUID or name. Omit to see available projects.
        limit: Max conventions per response (default 20; full texts are large).
        offset: Skip the first N matches (pagination).
        severity: Filter: "must" | "should" | "note".
        name_match: Case-insensitive substring filter on the convention name.
        scope: Filter: "entity" | "project" | "path". Useful for answering "which
            rules govern a PLACE" before adding another — a path rule is the only
            kind that reaches a file the graph has never seen, so it is also the
            only kind whose absence cannot be diagnosed by looking at the graph.
    """
    project_id = await resolve_project(project)
    client = get_client()
    data = await client.get_conventions(project_id)

    conventions = data.get("conventions", [])
    total_bindings = data.get("total_bindings", 0)

    if severity:
        conventions = [
            c for c in conventions
            if c.get("severity", "should") == severity
        ]
    if scope:
        conventions = [c for c in conventions if c.get("scope", "entity") == scope]
    if name_match:
        needle = name_match.lower()
        conventions = [
            c for c in conventions
            if needle in c.get("name", "").lower()
        ]
    total = len(conventions)
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    # ``limit`` is the caller's upper bound; the SIZE budget is the real one. Full
    # convention texts are large and unevenly sized, so any fixed count overflows
    # for some projects (measured 2026-07-27: the default limit=20 over this
    # project's MUST rules rendered ~71 KB and blew the tool-result cap, leaving an
    # unsliceable single-line artifact — the mentor and the worker both failed on
    # it). Bound by characters and page the remainder instead; never clip a body.
    page, omitted = take_within_budget(
        conventions[offset : offset + limit],
        lambda c: (len(c.get("description", "")) + len(c.get("name", ""))
                   + sum(len(line) for line in _binding_lines(c))),
    )

    if not conventions:
        return "<conventions count=\"0\">No conventions match (project has none or filters excluded all).</conventions>"

    lines = [
        f'<conventions total="{total}" shown="{len(page)}" '
        f'offset="{offset}" total_bindings="{total_bindings}">'
    ]
    for c in page:
        sev = c.get("severity", "should")
        cat = c.get("category", "architecture")
        scope = c.get("scope", "entity")
        # Who the rule is written for. Printed always, because a rule that is
        # invisible to authoring turns looks identical in this listing to one
        # that arrives every turn, and the reader would have no way to tell why
        # it never appears in their context.
        audience = c.get("audience", "authoring")
        bound = c.get("bound_count", 0)
        status = _standing(c)

        draft_badge = " [DRAFT]" if c.get("is_draft") else ""
        # Only emitted when true, and only then: an entity rule with no
        # conditions at all can never bind, so listing it beside live rules
        # overstates what the project is actually enforcing. ``bound_count=0``
        # does NOT mean this — that rule works the moment something matches.
        inert = ' binds_nothing="true"' if c.get("binds_nothing") else ""
        # A count only where the rule binds by conditions: a path or project rule's is 0 by
        # construction, the number a dead entity rule prints (ADR-140).
        count = f' bound_count="{xml_attr(bound)}"' if scope == "entity" else ""
        # What update_convention takes back as `expected_content_hash` (ADR-148): the listing is
        # where an agent reads a rule before editing it, so the hash it signs the edit with is here.
        content_hash = c.get("content_hash") or ""
        signed = f' content_hash="{xml_attr(content_hash)}"' if content_hash else ""
        lines.append(
            f'  <convention severity="{xml_attr(sev)}" category="{xml_attr(cat)}" '
            f'scope="{xml_attr(scope)}" audience="{xml_attr(audience)}"{count} '
            f'status="{status}"{inert}{signed}>'
        )
        # Escaped like every other surface that delivers a rule (`check_conventions_before_editing`
        # does the same through `xml_text`): bodies carry `<repo>`, `<project_id>::`, `a && b`, and
        # raw they broke the whole document. The parser gives the text back exactly — whole.
        lines.append(f'    <name>{draft_badge}{xml_text(c.get("name", ""))}</name>')
        lines.append(f'    <fqn>{xml_text(c.get("fqn", ""))}</fqn>')
        lines.extend(_binding_lines(c))
        desc = c.get("description", "")
        if desc:
            lines.append(f"    <description>{xml_text(desc)}</description>")
        # Only when there is one: the stored rule binds by what its scope ignores, in the sentence
        # a write with this binding is refused with today (ADR-148). update_convention fixes it.
        issue = c.get("contract_issue") or ""
        if issue:
            lines.append(f"    <contract_issue>{xml_text(issue)}</contract_issue>")
        lines.append("  </convention>")

    if offset + len(page) < total:
        # The next offset is where THIS page actually stopped — using ``limit``
        # would skip whatever the size budget held back.
        reason = (
            "response size budget" if omitted else "limit"
        )
        lines.append(
            f'  <hint>Showing {offset + 1}-{offset + len(page)} of {total} '
            f'(page ended on: {reason}); next page: '
            f'offset={offset + len(page)}</hint>'
        )
    lines.append("</conventions>")
    return "\n".join(lines)


def _changed_fields(
    fields: dict[str, object | None],
    binding_conditions: BindingConditions | None,
    globs: list[str] | None,
) -> dict[str, object]:
    """The PUT body: only what the caller named, so a partial update resets nothing else."""
    data: dict[str, object] = {key: value for key, value in fields.items() if value is not None}
    if binding_conditions is not None:
        data["binding_conditions"] = binding_conditions.model_dump(mode="json")
    if globs is not None:
        # An empty list is an instruction — "this rule governs no path now" — never "leave it".
        data["path_globs"] = globs
    return data


@mcp.tool()
async def update_convention(
    convention_fqn: str,
    expected_content_hash: str,
    project: str | None = None,
    name: str | None = None,
    description: str | None = None,
    severity: ConventionSeverity | None = None,
    category: ConventionCategory | None = None,
    scope: ConventionScope | None = None,
    audience: ConventionAudience | None = None,
    binding_conditions: BindingConditions | None = None,
    path_globs: str | list[str] | None = None,
) -> str:
    """Call to fix an existing convention — its wording, severity, scope or binding — ALWAYS after the user
    confirmed the change. Changes only the fields you name and answers with how the rule now reaches agents.

    Read the rule first with list_conventions and pass the `content_hash` it prints. If the rule
    changed since you read it — a person on the Conventions page, another agent — nothing is
    written and the answer says so: read it again and compose over the current text.

    The result is judged whole, as create_convention judges a new rule: entity binds by
    `binding_conditions`, path by `path_globs`, project by neither. Moving a rule to another scope
    clears the half its old scope used (and an entity rule's bindings); a change that would leave
    the rule reaching no one is refused and nothing is written.

    Typical uses: an entity rule that bound 0 entities (fix its pattern), a rule list_conventions
    flags with a `contract_issue`, wording the user asked to change. To switch a rule off, use
    delete_convention.

    Args:
        convention_fqn: The rule's FQN. Either form is accepted: the full
            `<project>::convention/<slug>` list_conventions prints, or the short
            `convention/<slug>` the delivered rules and the hook print.
        expected_content_hash: The `content_hash` list_conventions printed for this rule — the body
            your change was composed over. Required.
        project: Project name or UUID. Omit to see available projects.
        name: New name. The rule keeps its FQN.
        description: New full text — what, why, how to apply. Replaces the old text whole and is
            delivered to agents verbatim.
        severity: New severity.
        category: New category.
        scope: New scope. Send the new scope's binding with it: `binding_conditions` for "entity",
            `path_globs` for "path", neither for "project".
        audience: WHO the rule is for — "authoring", "review" or "both".
        binding_conditions: scope="entity" only. Replaces the conditions whole — same form as
            create_convention's — and the rule is bound again; the answer reports the new
            bound_count and, at 0, real FQNs to copy the pattern's shape from.
        path_globs: scope="path" only. Replaces the globs whole — a list, or a JSON array of them;
            matched like create_convention's. An empty list clears them.
    """
    if not expected_content_hash.strip():
        return (
            "<error>expected_content_hash is required: read the rule with "
            "list_conventions(name_match=...) and pass the content_hash it prints — the body your "
            "change is composed over.</error>"
        )
    globs: list[str] | None = None
    if path_globs is not None:
        globs, globs_refused = _coerce_globs(path_globs)
        if globs is None:
            return _globs_refusal(globs_refused)
    data = _changed_fields(
        {
            "name": name, "description": description, "severity": severity,
            "category": category, "scope": scope, "audience": audience,
        },
        binding_conditions, globs,
    )
    if not data:
        return (
            "<error>Nothing to change: name at least one of name, description, severity, "
            "category, scope, audience, binding_conditions, path_globs.</error>"
        )
    # What THIS request contradicts by itself — the gateway's rule on a partial update. The half
    # it does not send is graph-service's to judge against the stored rule.
    refusal = binding_contract_refusal(
        scope, has_conditions=True if binding_conditions is not None else None, globs=globs,
    )
    if refusal:
        return f"<error>{xml_text(refusal)}</error>"
    data["expected_content_hash"] = expected_content_hash.strip()

    project_id = await resolve_project(project)
    client = get_client()
    try:
        result = await client.update_convention(project_id, convention_fqn, data)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == httpx.codes.CONFLICT:
            reason = gateway_refusal_detail(exc.response) or "the rule changed since you read it"
            return f"<error>{xml_text(reason)} {xml_text(_STALE_EDIT_REMEDY)}</error>"
        if status == httpx.codes.NOT_FOUND:
            return _not_found_answer(convention_fqn)
        # A 400 is the contract sentence for the merged state; the enforcement layer renders it.
        raise

    new_scope = str(result.get("scope") or "entity")
    bound = int(result.get("bound_count") or 0)
    new_globs = [str(glob) for glob in result.get("path_globs") or []]
    count = f' bound_count="{xml_attr(bound)}"' if new_scope == "entity" else ""
    changed = ", ".join(sorted(key for key in data if key != "expected_content_hash"))
    lines = [
        f'<convention_updated fqn="{xml_attr(result.get("fqn") or convention_fqn)}" '
        f'scope="{xml_attr(new_scope)}"{count} '
        f'content_hash="{xml_attr(result.get("content_hash") or "")}">',
        f'  Convention "{xml_text(result.get("name", ""))}" updated ({xml_text(changed)}).',
        _reach_line(new_scope, bound, new_globs),
    ]
    if new_scope == "entity" and (binding_conditions is not None or scope == "entity"):
        lines.extend(_render_binding_diagnostics(result, bound))
    lines.extend(_glob_preview_lines(result))
    issue = result.get("contract_issue") or ""
    if issue:
        lines.append(f"  <contract_issue>{xml_text(issue)}</contract_issue>")
    lines.append("</convention_updated>")
    return "\n".join(lines)


@mcp.tool()
async def delete_convention(
    convention_fqn: str,
    project: str | None = None,
) -> str:
    """Call only on explicit user request to retire a rule. Deletes the convention and removes all its bindings.

    Args:
        convention_fqn: The FQN of the convention to delete. Either form is accepted: the full
            `<project>::convention/<slug>` list_conventions prints, or the short
            `convention/<slug>` the delivered rules and the hook print.
        project: Project UUID or name. Omit to see available projects.
    """
    project_id = await resolve_project(project)
    client = get_client()
    try:
        result = await client.delete_convention(project_id, convention_fqn)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == httpx.codes.NOT_FOUND:
            return _not_found_answer(convention_fqn)
        if status == httpx.codes.FORBIDDEN:
            # Named here rather than left to the enforcement wrapper: its 403 message sends the
            # reader to Roles & Permissions, and this one is about WHOSE draft it is, which no
            # administrator can grant away.
            reason = gateway_refusal_detail(exc.response) or "you may not delete this rule"
            return f"<error>{xml_text(reason)}</error>"
        raise
    return _deletion_receipt(str(result.get("fqn") or convention_fqn), result)


def _deletion_receipt(fqn: str, result: dict) -> str:
    """What a delete the server answered with success actually did, in its own words."""
    if not result.get("deleted"):
        # The server matched the rule a moment ago and then switched nothing off — it went
        # between the two statements. Not "not found": that answer now arrives as a 404 above.
        return (
            f"<error>Convention not deleted: {xml_text(fqn)} — the server switched nothing "
            "off. Read it again with list_conventions.</error>"
        )
    if result.get("already_deleted"):
        # A true no-op, and saying "deleted" for it invites the reader to look for a change
        # this call did not make.
        return (
            f'<convention_deleted fqn="{xml_attr(fqn)}" already_deleted="true">'
            "Convention was already deleted; nothing changed.</convention_deleted>"
        )
    # Said here because a deleted rule now vanishes from every listing, and a vanished rule with no
    # word about where it went reads as lost. A draft is deleted for good, so it offers no restore.
    restore = (
        " A person can restore it on the project's Conventions page."
        if result.get("restorable") else ""
    )
    return (
        f'<convention_deleted fqn="{xml_attr(fqn)}">'
        f"Convention deleted: no tool lists or delivers it any more.{restore}</convention_deleted>"
    )
