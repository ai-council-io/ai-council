"""Where a knowledge write may land, and why not: the branch refusals and the move (ADR-061, ADR-116).

Every tool that places an entry asks `_branch_refusal` before it writes; `update_knowledge`'s
`move_to_current_branch` asks `_move_refusal` and sends the move through `_move_entry`. The
refusals print how the caller's branch was looked for (`BranchLookup`), because each cause has
its own remedy. Moved out of `knowledge_tool` whole, unchanged (BR-1.1, size ratchet).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from ai_council_shared.mcp_config import SESSION_SOURCE_SPAWNER

from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools.branch_anchors import AnchorResolution, BranchLookup, measured_writer_line
from mcp_server.writer_line import WriterLine
from mcp_server.xml_text import xml_attr, xml_text


def _listed(val: object) -> list[object]:
    """A list from a response field, or nothing — what an older server sent instead must not raise."""
    return val if isinstance(val, list) else []


def _branch_refusal(resolution: AnchorResolution, *, action: str = "moved") -> str | None:
    """The message for a move whose branch could not be measured.

    Only ``update_knowledge(move_to_current_branch=True)`` asks it. A NEW entry is never refused over its branch any
    more (HK-D25: `unmeasured_write`), while a move puts an entry where the caller's checkout IS, and with nothing
    measured there is nowhere to put it — moving it to the project's default branches would be a guess that no later
    edit corrects (ADR-116). A caller who sees this can fix it in the same turn.

    Both ways out are named, because a refusal that does not say what to do instead
    is a wall. The first is free — a READ in this session makes the hook report the
    tree — and the second always works.

    The remedy says READ, not EDIT, and the difference is the whole usefulness of it
    (corrected 2026-09-10). The context hook (`council-hooks context`) runs before a Read as
    well as before Write, Edit, MultiEdit and Bash, so a read is sufficient — and prescribing
    the edit named an action strictly stronger than the mechanism needs, in exactly the
    place where the extra strength is what the blocked caller lacks. The AI-chat bridge
    is that caller: its cwd is a Council clone owned by root, so it can read every file
    and write none, and the refusal handed it the one instruction it could not follow.

    This project has a name for that shape and three prior instances of it —
    `knowledge/note/29ec47e39e0941a78e7b66a9867765cc`, "a guard measures correctly and
    prescribes something destructive or inapplicable"; `title_carries_subject` gave 109
    authors advice their titles could never satisfy. A refusal is read as an instruction,
    so the cheapest action that actually works is the only honest one to name.

    Pinned by `tests/unit/test_mcp_server/test_the_branch_refusal_prescribes_an_action_the_hook_fires_on.py`,
    which reads the remedy against `hook-registrations.json` rather than against this comment: narrow
    the context hook back to edits and the gate goes red instead of the advice going stale.
    """
    if not resolution.branch_unknown:
        return None
    lookup = resolution.lookup
    # Four causes, and telling them apart is most of what makes this message worth printing.
    # "You have not edited anything yet" is actionable — and it is FALSE for a caller whose
    # client names no session: they have edited all day and still cannot be asked. Wrong
    # advice in a refusal costs more than none.
    if lookup is not None and lookup.tree == "miss":
        # The caller's tree is KNOWN and has not reported. The gateway deliberately did not
        # fall back to the project: every reading left there describes another checkout, and
        # an entry anchored on it would stay on that checkout's branch for good.
        unused = ", ".join(
            f"{branch} ({age}s ago)" if age is not None else branch
            for branch, age in lookup.readings
        )
        cause = (
            "The checkout your session works in has not reported a branch inside the "
            "window, so there is nothing measured to anchor to. "
            + (
                f"Readings from your OTHER checkouts exist — {xml_text(unused)} — and were "
                "not used: an entry anchored on another checkout's branch would stay there "
                "for good. "
                if unused else ""
            )
            + "READ any file of THIS checkout with the Read tool: Council's context hook runs "
            "`git rev-parse --abbrev-ref HEAD` beside that file and reports the branch, after "
            "which this write succeeds."
        )
    elif resolution.ambiguous_branches:
        named = ", ".join(sorted(resolution.ambiguous_branches))
        # States the READINGS, never a count of working trees. The memo holds values,
        # not checkouts, and the earlier wording ("two working trees reported…") was a
        # claim about the world nothing on this side can see — and false in the case
        # that mattered: keyed on the branch name, one tree's `git checkout` left both
        # names alive for the window, so an ordinary switch was reported as a second
        # tree that did not exist.
        cause = (
            f"Two different branches were reported by YOUR OWN checkouts inside the "
            f"window ({xml_text(named)}), and nothing here can tell which of them you "
            "are calling from. Taking the freshest would be a guess wearing a "
            "measurement's clothes.\n\n"
            "Readings never cross accounts — a colleague working on this project is "
            "never one of these candidates — and each reading is keyed by the working "
            "tree that made it, so your own `git checkout` replaces that tree's "
            "reading rather than adding to it. Two surviving readings therefore mean "
            "you have a second checkout genuinely on another branch (a `git worktree`, "
            "a second clone): finish or close its work, or wait for its reading to age "
            "out of the window, and this write succeeds without anything else being "
            "done here."
        ) + _how_long_the_wait_is(lookup) + _why_no_tree_was_asked(lookup)
    elif resolution.session_unattributed:
        cause = (
            "No checkout of YOURS has reported this project inside the window (a "
            "colleague's reading is never used for your entry), and your MCP client "
            "names no session, so Council could not narrow the question to the exact "
            "tree either (AF-347). READ any file of this project with the Read "
            "tool: Council's context hook runs `git rev-parse --abbrev-ref HEAD` beside "
            "that file and reports it, after which this write succeeds."
        )
    else:
        cause = (
            "Council learns your branch from its context hook, which runs "
            "`git rev-parse --abbrev-ref HEAD` beside a file you touch. Nothing has "
            "been measured yet, so there is nothing to anchor to. READING any file of "
            "this project with the Read tool is enough — the hook fires on reads as "
            "well as on edits, and a read is available to you even where the checkout "
            "is read-only or belongs to somebody else."
        )
    return (
        f"<knowledge_error>Branch unknown, so the entry was NOT {action}.\n\n"
        "A knowledge entry is anchored to the branch its writer's working tree is on, "
        "and an edit never moves that anchor — so placing one on a guess misfiles it, "
        "nothing downstream reports it as wrong, and only a deliberate move by its "
        "author or a project admin puts it right.\n\n"
        f"{cause}\n\n"
        f"{_lookup_block(lookup)}"
        "There is deliberately no `branch=` argument to reach for. It existed until "
        "2026-08-26 and was the defect: measured across four authors, nine entries of "
        "ten named a branch the tree had not been on for two days. The tree is the "
        "only source now."
        "</knowledge_error>"
    )


def _move_refusal(resolution: AnchorResolution) -> str | None:
    """Why a move cannot even be attempted, or ``None`` when it can (ADR-116).

    Everything that stops a write stops a move, plus one thing that does not stop a write: a
    caller with NO working tree. A treeless job is exempt from the write refusal because a
    ticket or a document belongs on the project's defaults anyway — but a move goes where the
    CALLER's checkout is, and that caller has none, so there is nothing to move to.
    """
    if resolution.treeless:
        return (
            "<knowledge_error>This caller has no working tree, so there is no branch to "
            "move the entry to: a move puts the entry where the calling checkout IS, "
            "measured, and a branch cannot be named instead. Nothing was changed. Move it "
            "from a session working in the checkout whose branch it belongs on."
            "</knowledge_error>"
        )
    refusal = _branch_refusal(resolution, action="moved")
    if refusal is not None:
        return refusal
    if not resolution.anchors:
        # Measured, and still nowhere to go. NOT the resolution's `warning`: that sentence is
        # written for a write ("the entry was bound to the default branches", "name one with
        # `repo`"), and for a move both halves are false — nothing is bound, and this tool
        # takes no repository.
        branch = resolution.derived_branch
        if resolution.unplaceable == "lookup_failed":
            why = (
                f"your working tree is on {branch!r}, and the project's branches could not "
                "be read to find which repository holds it — a failed lookup, not an answer "
                "about the project. Try again in a moment"
            )
        elif resolution.unplaceable == "ambiguous_repository":
            why = (
                f"your working tree is on {branch!r}, which no repository of this "
                "multi-repository project knows yet, so Council cannot tell which one to "
                "record it in. Push the branch, let the next branch sweep record it, and "
                "move the entry again"
            )
        else:
            why = (
                "this project has no branches in the graph yet, so its knowledge is not "
                "branch-scoped and there is nowhere else to put the entry"
            )
        return (
            f"<knowledge_error>Nothing to move the entry to: {xml_text(why)}. "
            "Nothing was changed.</knowledge_error>"
        )
    return None


async def _move_entry(
    client: AsyncHTTPClient, project_id: str, fqn: str, resolution: AnchorResolution,
) -> str:
    """Send the measured target to the server and render what the GRAPH says happened."""
    try:
        result = await client.move_knowledge(project_id, fqn, resolution.anchors, resolution.chosen_line)
    except httpx.HTTPStatusError as exc:
        # Every refusal graph-service raises names who can fix it — a wrong fqn, a missing
        # right, a deleted entry — in its own sentence. Handing the model httpx's
        # "Client error '403 Forbidden' for url" instead would drop that sentence one hop
        # short of the only reader who can act on it.
        if exc.response.status_code not in (400, 403, 404, 409, 422):
            raise
        try:
            detail = exc.response.json().get("detail", "")
        except ValueError:
            detail = exc.response.text
        message = detail.get("message", str(detail)) if isinstance(detail, dict) else detail
        return (
            f'<branch_not_moved fqn="{xml_attr(fqn)}" '
            f'status="{exc.response.status_code}">{xml_text(str(message))}</branch_not_moved>'
        )
    return _render_move(fqn, result)


@dataclass(frozen=True)
class EditLine:
    """The line an edit by address goes out from, and what a move asked with it did first."""

    line: WriterLine
    #: The move's receipt, when one was asked and the entry moved.
    moved: str = ""
    #: The whole answer, when an asked move did not land: the edit is not sent.
    refused: str = ""


async def line_for_edit(
    client: AsyncHTTPClient, project_id: str, fqn: str, move: AnchorResolution | None,
) -> EditLine:
    """Measure the writer's line for an edit — and, when a move is asked with it, move FIRST (BR-1.2).

    A misfiled entry is off its author's line until it is moved, and graph-service refuses an
    edit from a line that does not see the entry; edited first, the repair ADR-116 exists for
    would be refused before the move was sent. A move that did not land leaves the body as it
    was: half a request applied reads as all of it.
    """
    if move is None:
        return EditLine(await measured_writer_line(client, project_id))
    moved = await _move_entry(client, project_id, fqn, move)
    if moved.startswith("<branch_not_moved"):
        refused = (
            f"{moved}\n<knowledge_error>The body was not changed: the entry did not move onto your "
            "line.</knowledge_error>"
        )
        return EditLine(move.writer_line(), refused=refused)
    return EditLine(move.writer_line(), moved=moved)


def _render_move(fqn: str, result: dict[str, Any]) -> str:
    """Where the entry was, where it is now, and whether its hold was lifted — all as the graph reports them."""
    moved = _moved_text(fqn, result)
    if result.get("hold_released") is not True:
        return moved
    return (
        f'{moved}\n<hold_released fqn="{xml_attr(fqn)}">The line you chose is established: hooks deliver the entry '
        "and listings show it as knowledge of that branch.</hold_released>"
    )


def _moved_text(fqn: str, result: dict[str, Any]) -> str:
    before = ", ".join(str(b) for b in _listed(result.get("anchored_before")))
    after = ", ".join(str(b) for b in _listed(result.get("anchored_branches")))
    failures = [f for f in _listed(result.get("anchor_failures")) if isinstance(f, dict)]
    if failures:
        lines = [
            f'<branch_not_moved fqn="{xml_attr(fqn)}" still_on="{xml_attr(after)}">',
            "  The target did not take the entry, so its old branches were kept rather "
            "than leave it anchored nowhere. Nothing a reader relies on was lost.",
        ]
        lines.extend(
            f'  <branch_not_anchored branch="{xml_attr(str(f.get("branch", "")))}" '
            f'reason="{xml_attr(str(f.get("reason", "")))}"/>'
            for f in failures
        )
        lines.append("</branch_not_moved>")
        return "\n".join(lines)
    if result.get("unchanged"):
        return (
            f'<branch_unchanged fqn="{xml_attr(fqn)}" on="{xml_attr(after)}">'
            "The entry is already on the branch your working tree is on; nothing was moved."
            "</branch_unchanged>"
        )
    return (
        f'<branch_moved fqn="{xml_attr(fqn)}" from="{xml_attr(before)}" '
        f'to="{xml_attr(after)}">Readers on {xml_text(after)} see it now; readers on '
        f"{xml_text(before)} no longer do.</branch_moved>"
    )


def _span(seconds: int) -> str:
    """A duration a person reads at a glance: ``11 h 39 min``, ``20 min``, ``45 s``."""
    if seconds < 60:
        return f"{seconds} s"
    hours, minutes = divmod(seconds // 60, 60)
    if not hours:
        return f"{minutes} min"
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def _how_long_the_wait_is(lookup: BranchLookup | None) -> str:
    """What "wait for a reading to age out" costs: the window, and when each reading leaves it.

    Said only when the gateway named its window. The ambiguity's advice includes waiting, and
    before this existed the reader got no number at all — production, 2026-09-22: a user refused
    for half a day, with no way to tell a wait of minutes from one that would never end.

    What it cannot promise, and says: a reading is renewed by every hook call in its checkout,
    so the times hold only while that checkout is left alone. And the reading that outlasts the
    others answers the NEXT write whichever checkout the writer is in, so the text names the
    branch waiting would put the entry on.
    """
    if lookup is None or lookup.window_seconds is None or not lookup.readings:
        return ""
    lines: list[str] = []
    leaving: list[tuple[int, str]] = []
    for branch, age in lookup.readings:
        left = lookup.leaves_window_in(age)
        if age is None or left is None:
            lines.append(f"\n  - {xml_text(branch)}: its age was not reported")
            continue
        lines.append(
            f"\n  - {xml_text(branch)}: reported {_span(age)} ago, leaves the window in {_span(left)}",
        )
        leaving.append((left, branch))
    text = (
        f"\n\nThe window is {_span(lookup.window_seconds)}, and every file read or edited in a "
        "checkout renews that checkout's reading:" + "".join(lines)
    )
    if len(leaving) == len(lookup.readings) and len(leaving) >= 2:
        # One reading has to remain for the write to be answered, so the refusal ends when the
        # SECOND-longest-lived reading leaves, and the longest-lived one then decides the branch.
        by_time = sorted(leaving)
        ends_in, last_to_leave = by_time[-2]
        stays = by_time[-1][1]
        text += (
            f"\nLeft alone, this refusal ends in {_span(ends_in)}, when {xml_text(last_to_leave)}'s "
            f"reading leaves; the next write then lands on {xml_text(stays)}, so waiting is right "
            "only if that is the checkout you are writing from."
        )
    return text


def _why_no_tree_was_asked(lookup: BranchLookup | None) -> str:
    """Why an ambiguity could not be narrowed to the calling checkout — said only when it is known.

    Two readings are an ambiguity only when the caller's tree is unknown, and the tree is unknown
    for one of two reasons with different repairs. Nothing is said for a gateway that reported no
    lookup: a reason guessed at would be advice with nothing under it.

    "No bridge" is the case whose old advice failed in production (2026-09-22): "re-run
    install-hooks.sh" — the user did, and was refused on. The bridge WAS registered; a
    `.mcp.json` defining `ai-council` in a directory above the session overrode it, and
    `claude mcp get ai-council` still reported the bridge. Measured on Claude Code 2.1.280, with a
    control: without that file the same session connects through the bridge. So the text sends the
    reader to that file first, and to the registration only when there is none.
    """
    if lookup is None or lookup.tree_sent or lookup.tree not in {"not_sent", ""} or not lookup.project:
        return ""
    if lookup.session_source == SESSION_SOURCE_SPAWNER:
        return (
            "\n\nCouncil could not narrow this to one checkout because this session was named by "
            "the process that started it — an AI Chat dialog or a background job — which names no "
            "working tree, and nothing read in this session has reported this project yet. READ a "
            "file of the checkout you mean with the Read tool: the hook reports that checkout's "
            "branch under this very session, and the write then succeeds without choosing between "
            "the readings above."
        )
    if not lookup.session_source:
        return (
            "\n\nCouncil could not narrow this to the checkout you are calling from because "
            "this client talks to Council without the session bridge, so it names neither its "
            "session nor its tree. The usual cause is not a missing registration but a hidden "
            "one: a `.mcp.json` that defines `ai-council` in the directory the session was "
            "started in, or in ANY directory above it — your home directory included — "
            "overrides the bridge install-hooks.sh registers for your user, and "
            "`claude mcp get ai-council` still reports the bridge, so the override does not "
            "show there. Installers before 2026-06-30 wrote exactly such a file into whatever "
            "directory they were run from. Look for `.mcp.json` from the session's directory up "
            "to `/`: install-hooks.sh, and its self-update, remove an uncommitted copy that "
            "points at this Council (keeping a backup beside it) and warn about any other; take "
            "the `ai-council` entry out of a committed one yourself. With no such file, the "
            "registration itself predates the bridge — re-run install-hooks.sh. Either way, start "
            "a new session: a running client keeps the servers it started with."
        )
    return (
        "\n\nCouncil could not narrow this to the checkout you are calling from because the "
        "session bridge running for this client named no tree — it is older than the tree "
        "identity, or the client was started outside a working tree. Re-run install-hooks.sh "
        "and start a new session from inside the checkout."
    )


def _lookup_block(lookup: BranchLookup | None) -> str:
    """The facts the refusal's advice was chosen from, printed beside it.

    Values are the gateway's own words; one it did not report reads `not_reported`, never a
    default, so an older gateway cannot be mistaken for a lookup that found nothing.
    """
    if lookup is None:
        return ""
    attrs = {
        "session_sent": "yes" if lookup.session_sent else "no",
        "session_source": lookup.session_source or "no_bridge",
        "tree_sent": "yes" if lookup.tree_sent else "no",
        "session": lookup.session or "not_reported",
        "tree": lookup.tree or "not_reported",
        "tree_from": lookup.tree_source or "none",
        "project": lookup.project or "not_reported",
        "window_seconds": (
            str(lookup.window_seconds) if lookup.window_seconds is not None else "not_reported"
        ),
    }
    head = "<lookup " + " ".join(f'{k}="{xml_attr(v)}"' for k, v in attrs.items())
    if not lookup.readings:
        return head + "/>\n\n"
    readings = "".join(_reading_element(lookup, branch, age) for branch, age in lookup.readings)
    return f"{head}>{readings}\n</lookup>\n\n"


def _reading_element(lookup: BranchLookup, branch: str, age: int | None) -> str:
    left = lookup.leaves_window_in(age)
    return (
        f'\n  <reading branch="{xml_attr(branch)}"'
        + (f' age_seconds="{xml_attr(str(age))}"' if age is not None else "")
        + (f' leaves_window_in_seconds="{left}"' if left is not None else "")
        + "/>"
    )
