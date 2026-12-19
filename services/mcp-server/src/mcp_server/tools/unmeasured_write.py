"""Where a NEW knowledge entry goes when its writer's line was not measured — HK-D25's writer rule.

Council never refuses a new entry over its branch, and never takes the branch of another session: the per-person
bucket of readings is not this session's measurement (`branch_anchors.resolve_anchors(new_entry=True)`). Where the
project has branches and nothing of THIS session was measured, the entry is written as knowledge of the project and
marked "the writer's branch was not measured", with why. When the person has working trees reporting on this project
elsewhere, the request also asks for a conditional hold: kept, not delivered, not listed — if the entry turns out tied
to code. That last fact is the graph's, decided in the write itself, so the receipt prints what the SERVER did. Such a
hold carries the branches those working trees reported on (`held_author_lines`): the knowledge review checks the entry
there after the default line (HK-D25, second amendment) — they are the system's question, never the agent's options.

What this module does NOT do: measure anything (`branch_anchors` does), decide whether an entry is tied to code
(graph-service does), or touch an existing entry — an edit or a move keeps the rules it had (HK-D25 rule 5). A held
entry released by a write from an established line is graph-service's decision too; the receipt only says it.
"""

from __future__ import annotations

from typing import Any

from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.xml_text import xml_attr

#: Why a held entry is held, in the words its readers see.
HELD_WORDS = (
    "the writer's branch was not measured, the entry is tied to code, and the writer has working trees reporting "
    "on this project elsewhere — which branch the claim holds on is not established"
)


def unmeasured_reason(resolution: AnchorResolution) -> str:
    """Why the writing session's branch was not measured, in words a person reads."""
    lookup = resolution.lookup
    if resolution.treeless:
        return "the caller declared it has no working tree"
    if lookup is not None and lookup.tree == "miss":
        return "the checkout this session works in has not reported a branch"
    if resolution.session_unattributed:
        return "this client names no session, so no reading of a working tree can be tied to it"
    return "no hook of this session has reported a branch"


def placement_fields(resolution: AnchorResolution) -> dict[str, Any]:
    """The create request's HK-D25 fields; none when the line was measured or the project has no branches."""
    if not (resolution.treeless or resolution.branch_unknown):
        return {}
    fields: dict[str, Any] = {"line_unmeasured": unmeasured_reason(resolution)}
    if len(resolution.origin_lines) > 1:
        # A conclusion from two lines that do not see each other is true on neither until they merge (HK-D25, third
        # amendment): held whatever it binds — the claim's line is unknown even when it names no file.
        fields["held_reason"] = (
            f"this session read knowledge of branches that are not one line ({', '.join(resolution.origin_lines)}) "
            "— which one the claim holds on is not established"
        )
        fields["held_lines"] = list(resolution.origin_lines)
    elif resolution.branch_unknown and resolution.coding_traces:
        fields.update(
            held_reason=HELD_WORDS, hold_only_if_bound=True, held_author_lines=list(resolution.coding_lines),
        )
    return fields


def receipt_lines(resolution: AnchorResolution, result: dict[str, Any]) -> list[str]:
    """What the receipt says about placement, from the server's answer — never from what this side asked."""
    if resolution.treeless:
        return [_NO_WORKING_TREE]
    if result.get("hold_released") is True:
        return [_released(result)]
    held, mark = str(result.get("held_reason") or ""), str(result.get("line_unmeasured") or "")
    lines = [str(line) for line in result.get("held_lines") or [] if line]
    if held and lines:
        return [_choice(str(result.get("fqn") or ""), held, lines)]
    if held:
        return [_held(result, held)]
    if mark:
        return [
            f'  <branch_not_measured reason="{xml_attr(mark)}">Your branch was not measured, so the entry was '
            "written as knowledge of the project — on its default branches, marked as written from an unmeasured "
            "branch. It was not refused, and no other session's branch was used. If it describes code of a branch, "
            "write it from a session whose working tree Council measures.</branch_not_measured>",
        ]
    return []


#: What the review does with the lines a hold by the table keeps beside it (HK-D25: the default branch first, then
#: the author's lines — `graph_service.domain.claim_author_lines`).
_AUTHOR_LINES_CHECKED = (
    " If it does not hold there, the review checks it on the branches your working trees reported on (author_lines) "
    "and places it on the one where it holds."
)


def _held(result: dict[str, Any], held: str) -> str:
    """The receipt of an entry the server kept held by the table, with the author's lines it stored beside it."""
    authors = ", ".join(str(line) for line in result.get("held_author_lines") or [] if line)
    kept = f' author_lines="{xml_attr(authors)}"' if authors else ""
    return (
        f'  <held reason="{xml_attr(held)}"{kept}>Saved and kept, never deleted — but held: hooks do not deliver it '
        "and listings leave it out until its branch is established. The knowledge review checks it against the "
        f"default branch and releases it there if it holds.{_AUTHOR_LINES_CHECKED if authors else ''} To put this "
        "knowledge on your branch now, write it from a session whose working tree Council measures (an agent "
        "with Council's hooks, after reading a file of the checkout).</held>"
    )


def _released(result: dict[str, Any]) -> str:
    """The receipt of a held entry this write found by title and resolved: where it was parked, where it is now."""
    parked = ", ".join(str(b) for b in result.get("released_from") or [] if b)
    now = ", ".join(sorted({str(b) for b in result.get("anchored_branches") or [] if b}))
    return (
        f'  <hold_released from="{xml_attr(parked)}" to="{xml_attr(now)}">An entry with this title was held — the '
        "branch its claim holds on was not established. This session's branch is, so the write put it there and "
        "released it: hooks deliver it and listings show it as knowledge of that branch.</hold_released>"
    )


def _choice(fqn: str, held: str, lines: list[str]) -> str:
    """The receipt of a hold between lines: the lines the SERVER stored, and the one call that chooses among them."""
    return (
        f'  <held reason="{xml_attr(held)}" lines="{xml_attr(", ".join(lines))}">Saved and kept, never deleted — but '
        "held: hooks do not deliver it and listings leave it out. What it was made from lives on branches that do "
        "not see each other, so it is true on neither until they merge. If it describes one of them, choose it: "
        f'update_knowledge(fqn="{xml_attr(fqn)}", choose_line="&lt;one of: {xml_attr(", ".join(lines))}&gt;") puts '
        "it on that branch and releases it. No other branch can be named, and there is no \"both\"; not choosing "
        "leaves it held.</held>"
    )


def derived_line(resolution: AnchorResolution) -> str:
    """The receipt's ``<branch_derived>``: the branch nobody named, and what found it — said out loud (AF-345)."""
    found_by = f' found_by="{xml_attr(resolution.derived_source)}"' if resolution.derived_source else ""
    if resolution.derived_source == "origin":
        source = (
            "the knowledge this session read through Council lives on this branch "
            f"({', '.join(resolution.origin_entries)}); your working tree was not measured"
        )
        branch = xml_attr(resolution.derived_branch)
        return f'  <branch_derived branch="{branch}"{found_by} source="{xml_attr(source)}"/>'
    # The age travels with a reading: it comes from the last time this session touched a file, and only the caller
    # knows whether they have switched branches since without editing anything.
    age = resolution.derived_age_seconds
    when = f' observed="{age}s ago"' if isinstance(age, int) else ""
    if resolution.derived_source == "bridge":
        # Measured for THIS call in the checkout the bridge names, before any hook of the session had
        # reported one (defect 09173aad) — said as what it is, so the reader can check it with git.
        return (
            f'  <branch_derived branch="{xml_attr(resolution.derived_branch)}"{when}{found_by} '
            'source="git in the working tree your client was started in, measured by the Council bridge for '
            'this call — no hook of this session had reported a branch yet"/>'
        )
    return (
        f'  <branch_derived branch="{xml_attr(resolution.derived_branch)}"{when}{found_by} source="git in your '
        'working tree — you were not asked, and cannot be: a branch stated from memory was wrong nine times in ten"/>'
    )


_NO_WORKING_TREE = (
    '  <no_working_tree reason="this job runs with no checkout, so there is '
    'no branch to measure and none was guessed. The entry is bound to the '
    'project&apos;s default branches — where a ticket or a document belongs, '
    'because it is a fact about the project rather than about a line of '
    'development. Nothing here needs fixing, and editing a file would not '
    'change it."/>'
)
