"""Rendering a knowledge entry and storing it back is an identity (AF-229).

The defect this gate exists for was not a renderer bug. It was an ASYMMETRY: six
modules imported ``xml.sax.saxutils.escape`` on their own, so ``brief_me_on``
escaped a title while ``get_knowledge`` printed it raw, and **nothing anywhere
decoded** — ``saxutils.unescape`` appeared nowhere in the repository. The agent's
ordinary loop is *read → edit → store*, so a title read through the escaping half
came back through the write path carrying this server's own serialisation, and the
store took it:

    …FQNs carry the REPOSITORY segment (file/&lt;repo&gt;/…)

That string is the ``upsert_by_title`` key, it is most of the entry's embedding
text (``title | type``, ADR-077), and it is what a person reads on the screen. The
damage grew from ordinary use, so a one-off clean-up would not have held.

## Why the roster is discovered instead of listed

A test naming the renderers it checks would be written by the same person who
forgot one — and would forget the same one. So :func:`_discover_emitters` walks the
AST of every module under ``mcp_server`` and collects every function that builds an
f-string containing a knowledge element. A renderer added tomorrow appears here
without anyone remembering this file, and :meth:`TestEveryEmitterIsProbed` fails
until it is given a probe.

## Why the check is execution rather than a second AST rule

"Is this interpolation escaped?" cannot be answered statically without a list of
approved callees, and most attribute interpolations in this server are counts
(``len(...)``, scores, offsets) that need no escaping at all — a syntactic rule
flagged 214 of them. So each renderer is EXECUTED over a payload whose every string
carries ``< > & "`` and the output is handed to a real XML parser. The parser is the
independent judge: it fails precisely when a value leaked, and never when a number
did.

The control case that must give a different answer is a title containing a literal
``&lt;``. Rendering turns it into ``&amp;lt;`` and one decode step gives it back —
which is what distinguishes "one layer, symmetric" from "decode until it stops
changing", the version that would quietly eat text that always meant to say that.
"""

from __future__ import annotations

import ast
import json
import pathlib
import typing
import xml.etree.ElementTree as ET
from typing import Any

import httpx
import pytest
from mcp_server.knowledge_files import FilePart, ReadFile
from mcp_server.read_versions import Guard, Seen, changed_since_read
from mcp_server.tools import branch_placement as bp
from mcp_server.tools import defects_tool, enforcement, formatters, held_choice, task_workspace
from mcp_server.tools import knowledge_files_tool as kft
from mcp_server.tools import knowledge_tool as kt
from mcp_server.tools import tickets as tickets_tool
from mcp_server.xml_text import from_xml, xml_attr, xml_text

MCP_ROOT = pathlib.Path(enforcement.__file__).resolve().parents[1]

#: Every string field of every probe carries all four XML predefined entities plus a
#: closing tag, so a renderer that forgets to escape produces something a parser rejects
#: rather than something that merely looks odd.
NASTY = 'a < b & c > d "quoted" </title>'

#: The control case. Stored text that genuinely reads `&lt;` must come back reading
#: `&lt;`, not `<`: the write path undoes ONE layer, not as many as it can find.
PRE_ESCAPED = "FQNs carry file/&lt;repo&gt;/…"

#: The probe entry's TITLE, distinct from every other poisoned field. Needed because
#: "did this renderer print a knowledge title" is decided by looking for it in the
#: output, and a ticket's subject poisoned with the same string would answer yes.
TITLE_PROBE = f"{NASTY} — knowledge-title-probe"


def _discover_emitters() -> set[str]:
    """``module::function`` for every function that builds a knowledge element.

    Matched on f-strings only. A function that merely *mentions* ``<knowledge`` —
    the telemetry fingerprint extractors test for it in a response they did not
    write — is not a renderer and does not belong here.
    """
    found: set[str] = set()
    for path in sorted(MCP_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for piece in ast.walk(node):
                if not isinstance(piece, ast.JoinedStr):
                    continue
                literal = "".join(
                    part.value for part in piece.values
                    if isinstance(part, ast.Constant) and isinstance(part.value, str)
                )
                if "<knowledge" in literal or "<title>" in literal:
                    found.add(f"{path.relative_to(MCP_ROOT).as_posix()}::{node.name}")
                    break
    return found


# ---------------------------------------------------------------------------
# Probe payloads
# ---------------------------------------------------------------------------

def _entry() -> dict[str, Any]:
    return {
        "type": "decision",
        "format": "markdown",
        "title": TITLE_PROBE,
        "content": f"body {NASTY}",
        "tags": [NASTY, "plain"],
        "affected_patterns": [NASTY],
        "content_hash": "abc123",
        "fqn": "p::knowledge/decision/1",
        "linked_count": 2,
        # AF-232 rides on the same probe: every surface that prints this entry's title
        # has to print the fact that a merge built it. See TestTheAssemblyMarker below.
        "assembled_at": "2026-08-20T01:30:00Z",
        "assembled_from_count": 3,
    }


class _FakeClient:
    """Answers every gateway call the probed tools make, with poisoned payloads."""

    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.updated: list[dict[str, Any]] = []
        self.merged: list[dict[str, Any]] = []

    # --- reads -------------------------------------------------------------
    async def get_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return _entry()

    async def list_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"entries": [_entry()], "total": 1, "has_more": False}

    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": [{**_entry(), "score": 0.99}]}

    async def list_branches(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"branches": []}

    async def search_entities(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}

    async def get_ticket_links(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"links": []}

    async def list_tickets(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {
            "tickets": [{
                "external_id": "1", "subject": NASTY, "status": NASTY,
                "tracker": NASTY, "distill_state": "distilled", "source_id": "s1",
                "url": "http://x/1",
            }],
            "total": 1,
        }

    async def get_ticket_advice(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {
            "ticket": {"external_id": "1", "subject": NASTY, "status": NASTY},
            "code_areas": [], "conventions": [], "risks": [],
            "related_tickets": [], "knowledge": [_entry()],
        }

    # --- writes ------------------------------------------------------------
    async def create_knowledge(
        self, _project_id: str, data: dict[str, Any], *, line: object,
    ) -> dict[str, Any]:
        self.created.append(data)
        return {"fqn": "p::knowledge/decision/1", "linked_count": 1, "title": data["title"]}

    # AF-281: the write paths report the assembly too, so these stand-ins carry it.
    # NOT invented here — TestTheWritePathsReportTheAssembly below reads the producer's
    # own return dicts and fails if this fixture claims a key the domain never emits.
    async def update_knowledge(
        self, _project_id: str, _fqn: str, data: dict[str, Any], *, line: object,
    ) -> dict[str, Any]:
        self.updated.append(data)
        return {"fqn": "p::knowledge/decision/1", "linked_count": 1,
                "title": data.get("title", ""),
                "assembled_at": "2026-08-20T01:30:00Z", "assembled_from_count": 3}

    async def merge_knowledge(
        self, _project_id: str, data: dict[str, Any], *, line: object,
    ) -> dict[str, Any]:
        self.merged.append(data)
        return {"fqn": "p::knowledge/decision/1", "linked_count": 1,
                "deleted_count": 1, "title": data.get("merged_title", ""),
                "assembled_at": "2026-08-20T01:30:00Z", "assembled_from_count": 3}

    async def delete_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"deleted": True}

    async def supersede_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        # Titles echoed back from the poisoned arguments, which is what the real server
        # does: it returns the two entries' own titles, and a title is user prose.
        return {
            "declared": True,
            "superseded_fqn": NASTY,
            "superseded_title": NASTY,
            "superseded_by_fqn": NASTY,
            "superseded_by_title": NASTY,
            "reason": NASTY,
        }


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _FakeClient:
    fake = _FakeClient()

    async def _project(_p: object) -> str:
        return "proj"

    async def _repo(_pid: str, r: str) -> str:
        return r

    for module in (kt, tickets_tool, defects_tool):
        monkeypatch.setattr(module, "get_client", lambda: fake)
        monkeypatch.setattr(module, "resolve_project", _project)
    monkeypatch.setattr(kt, "resolve_repo", _repo)
    monkeypatch.setattr(kt, "current_task_id", lambda: "task-1")
    return fake


def _fn(tool: Any) -> Any:
    """The plain coroutine behind an MCP tool (wrapped or not, per runtime)."""
    return getattr(tool, "fn", tool)


def _rejection() -> str:
    request = httpx.Request("POST", "http://gateway/knowledge")
    response = httpx.Response(
        400, request=request, json={"detail": {"message": NASTY}},
    )
    return kt._rejection_report(httpx.HTTPStatusError("bad", request=request, response=response)) or ""


async def _sent_update() -> str:
    """`_send_update` as the files tool and update_knowledge reach it, with a poisoned title back."""
    asked = kt.UpdateAsked(how="updated successfully", appended=False, patterns=[], patterns_given=False)
    return (await kt._send_update(
        _FakeClient(), "proj", "p::knowledge/decision/1", {"title": TITLE_PROBE}, asked,  # type: ignore[arg-type]
    ))[1]


async def _defect_status_changes() -> str:
    """`update_defect` both ways a write ends: a status change sent, and one already on the entry —
    the FQN, the note and the evidence are the caller's, the entry's tags and body the server's."""

    class _Defect(_FakeClient):
        def __init__(self, tags: list[str]) -> None:
            super().__init__()
            self.tags = tags

        async def get_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
            return {**_entry(), "tags": self.tags}

        async def find_defect_fix_commits(self, *_a: object, **_k: object) -> dict[str, Any]:
            # DF-7.5: the commits a defect left open is answered with — every value from the server, poisoned.
            repo = {"repo_id": NASTY, "repo_name": NASTY, "searched": NASTY, "shallow": True, "reason": ""}
            return {"commits": [{"repo_id": NASTY, "sha": NASTY, "subject": NASTY, "defect_ids": [NASTY]}],
                    "repositories": [repo, {**repo, "reason": NASTY}], "cut": True}

    tool = _fn(defects_tool.update_defect)
    changed = _Defect(["defect", "defect-status-open", NASTY])
    unchanged = _Defect(["defect", "defect-status-in-progress", NASTY])
    out = []
    for fake in (changed, unchanged):
        defects_tool.get_client = lambda fake=fake: fake  # restored by the `client` fixture's monkeypatch
        out.append(await tool(fqn=NASTY, status="in-progress", note=NASTY, evidence=NASTY))
    return "\n".join(out)


async def _edit_whose_move_did_not_land() -> str:
    """BR-1.2: an edit asked with a move that did not land answers with the move's refusal, whose
    branches and reasons come from the server — poisoned here."""

    class _NotMoving(_FakeClient):
        async def move_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
            return {"moved": False, "anchored_branches": [NASTY],
                    "anchor_failures": [{"branch": NASTY, "reason": NASTY}]}

    move = kt.AnchorResolution(anchors=[], derived_branch="b")
    return (await kt.line_for_edit(_NotMoving(), "proj", NASTY, move)).refused  # type: ignore[arg-type]


async def _a_chosen_line_council_cannot_place() -> str:
    """HK-D25: the line an agent chose is the caller's value, and the reason it could not be placed is the server's."""

    class _NoBranches(_FakeClient):
        async def list_branches(self, *_a: object, **_k: object) -> dict[str, Any]:
            return {"branches": [{"name": "other", "repo_id": "r1"}, {"name": "other", "repo_id": "r2"}]}

    out = await held_choice.chosen_line_move(_NoBranches(), "proj", NASTY)  # type: ignore[arg-type]
    assert isinstance(out, str)
    return out


#: ``module::function`` -> a callable returning the rendered XML. Async probes are
#: awaited by the test. The KEYS are checked against the discovered roster, so this
#: table cannot silently fall behind the code.
PROBES: dict[str, Any] = {
    "tools/knowledge_tool.py::_format_knowledge_entry":
        lambda: kt._format_knowledge_entry(NASTY, _entry()),
    "tools/knowledge_tool.py::_format_knowledge_list":
        lambda: kt._format_knowledge_list({"entries": [_entry()], "total": 1}),
    "tools/knowledge_tool.py::_append_refusal":
        lambda: kt._append_refusal(full_field=NASTY, full_value="x", delta="y"),
    "tools/knowledge_tool.py::_rejection_report": _rejection,
    # HK-7.30: the entry as it stands now — title, tags, anchors, updated_at — reaches the refusal.
    "read_versions.py::changed_since_read":
        lambda: changed_since_read(NASTY, Guard(
            "h0", "your_read", seen=Seen("h0", title="old", tags=("plain",), patterns=(), fmt="markdown"),
        ), {**_entry(), "updated_at": NASTY}),
    # ADR-116: a move with nowhere to go names the branch the caller's tree reported — a value
    # from outside this module, so it is poisoned.
    "tools/branch_placement.py::line_for_edit": _edit_whose_move_did_not_land,
    "tools/held_choice.py::chosen_line_move": _a_chosen_line_council_cannot_place,
    "tools/branch_placement.py::_move_refusal":
        lambda: bp._move_refusal(kt.AnchorResolution(
            anchors=[], derived_branch=NASTY, unplaceable="ambiguous_repository",
        )),
    "tools/knowledge_tool.py::_render_stored":
        lambda: kt._render_stored(
            _FakeClient(),  # type: ignore[arg-type]
            "proj",
            {"fqn": NASTY, "linked_count": 1, "title": NASTY,
             # AF-147's refusal rides in the same report, so it is poisoned too.
             "upsert_refused": {"held_by": NASTY, "wrote": NASTY},
             # BR-1.3: so does the namesake a writer's line did not see — its address and branches.
             "upsert_unseen": {"entries": [{"fqn": NASTY, "branches": [NASTY]}]}},
            title=NASTY, content=NASTY, entry_type="decision",
            patterns=[NASTY],
            resolution=kt.AnchorResolution(anchors=[], warning=NASTY),
        ),
    "tools/knowledge_tool.py::get_knowledge":
        lambda: _fn(kt.get_knowledge)(fqn=NASTY, project="proj"),
    "tools/knowledge_tool.py::delete_knowledge":
        lambda: _fn(kt.delete_knowledge)(fqn=NASTY, project="proj"),
    # Both titles come back from the server and both are rendered, so both are poisoned:
    # a declaration names the entry it retires AND the one replacing it, and either title
    # can carry an angle bracket someone typed in a heading.
    "tools/knowledge_tool.py::supersede_knowledge":
        lambda: _fn(kt.supersede_knowledge)(
            fqn=NASTY, superseded_by=NASTY, reason=NASTY, project="proj",
        ),
    # update_knowledge renders nothing itself since 2026-11-12: its receipt is `_update_receipt`
    # below and its refusals are the body-planning helpers that follow. Each of them prints the
    # caller's fqn, so each is poisoned through it.
    "tools/knowledge_tool.py::_plan_append":
        lambda: kt._plan_append(_FakeClient(), "proj", NASTY, NASTY),  # type: ignore[arg-type]
    "tools/knowledge_tool.py::_plan_replacement":
        lambda: kt._plan_replacement(_FakeClient(), "proj", NASTY, "absent piece", "x"),  # type: ignore[arg-type]
    "tools/knowledge_tool.py::_unreplaced":
        lambda: kt._unreplaced(NASTY, kt.Ambiguous(2, (0, 5)), cut=False, total=10),
    "tools/knowledge_tool.py::_not_found_report":
        lambda: kt._not_found_report(
            NASTY, kt.NotFound(matched=3, at=1, body_next=NASTY, sent_next=NASTY),
            cut=True, total=10,
        ),
    # TITLE_PROBE rather than bare NASTY, and it costs the poison invariant nothing:
    # TITLE_PROBE CONTAINS NASTY. Before AF-281 the update echo printed a title that was not
    # the probe, so TestTheAssemblyMarker skipped it — the renderer that prints a title the
    # WRITER just produced went unchecked by the invariant about printed titles.
    # The receipt every update prints — update_knowledge's and the files tool's. Everything it
    # prints comes from the server's answer or the caller's fqn, so all of it is poisoned.
    "tools/knowledge_tool.py::_update_receipt":
        lambda: "\n".join(kt._update_receipt(NASTY, {
            "fqn": NASTY, "title": TITLE_PROBE, "linked_count": 1,
            "assembled_at": "2026-08-20T01:30:00Z", "assembled_from_count": 3,
        }, kt.UpdateAsked(how="updated successfully", appended=False, patterns=[], patterns_given=False))),
    "tools/knowledge_tool.py::_send_update": lambda: _sent_update(),
    "tools/defects_tool.py::update_defect": lambda: _defect_status_changes(),
    "tools/knowledge_tool.py::merge_knowledge":
        lambda: _fn(kt.merge_knowledge)(
            target_fqn="p::knowledge/decision/1", source_fqns=["p::knowledge/decision/2"],
            project="proj", merged_content=NASTY, merged_title=TITLE_PROBE,
        ),
    "tools/enforcement.py::_fmt_brief":
        lambda: enforcement._fmt_brief({
            "target_fqn": NASTY, "target_type": NASTY,
            "knowledge": [_entry()], "conventions": [],
        }),
    "tools/enforcement.py::_fmt_similar":
        lambda: enforcement._fmt_similar({
            "total_searched": 1,
            "results": [{"fqn": NASTY, "node_type": NASTY, "file_path": NASTY,
                         "score": 0.5, "snippet": NASTY, "knowledge": [_entry()]}],
            "matched_knowledge": [_entry()],
        }),
    # The page's three parts, each judged on its own: `_fmt_similar` drops whatever the budget
    # cannot carry, so a poisoned value in a part it dropped would never reach the parser above.
    "tools/enforcement.py::_similar_result_block":
        lambda: enforcement._similar_result_block({
            "fqn": NASTY, "node_type": NASTY, "file_path": NASTY, "score": 0.5,
            "snippet": NASTY, "patterns": [NASTY], "knowledge": [_entry()],
        }),
    "tools/enforcement.py::_linked_rows":
        lambda: "\n".join(enforcement._linked_rows([{"knowledge": [_entry() | {"fqn": NASTY}]}])),
    "tools/enforcement.py::_matched_knowledge_row":
        lambda: enforcement._matched_knowledge_row(_entry() | {"fqn": NASTY, "type": NASTY}),
    "tools/formatters.py::format_entity":
        lambda: formatters.format_entity({
            "entity": {"fqn": NASTY, "name": NASTY, "node_type": NASTY},
            "knowledge": [_entry()],
        }),
    "tools/task_workspace.py::_fmt_brief_me_on_diff":
        lambda: task_workspace._fmt_brief_me_on_diff(
            task_id="t1", head_sha="abc", working_tree_hash="def",
            fqn_briefs=[(NASTY, {"target_type": NASTY, "summary": NASTY,
                                 "knowledge": [_entry()]})],
        ),
    "tools/tickets.py::find_tickets_for":
        lambda: _fn(tickets_tool.find_tickets_for)(query=NASTY, project="proj"),
    "tools/tickets.py::recommend_for_ticket":
        lambda: _fn(tickets_tool.recommend_for_ticket)(external_id="1", project="proj"),
    # store_knowledge_files: every path, digest and doubt comes from the agent's machine, every title
    # and hash from the server — all of it poisoned. The receipt it appends is already rendered XML.
    "tools/knowledge_files_tool.py::_refusal": lambda: kft._refusal([NASTY, NASTY]),
    "tools/knowledge_files_tool.py::_proven":
        lambda: kft._proven(_FakeClient(), _files_call(), (NASTY, NASTY), '<knowledge_stored fqn="x"/>'),  # type: ignore[arg-type]
    "tools/knowledge_files_tool.py::_dry_run":
        lambda: kft._dry_run(_FakeClient(), _files_call(), None),  # type: ignore[arg-type]
}


def _files_call() -> Any:  # noqa: ANN401 — the tool's private call record
    """A `store_knowledge_files` call whose every outside value is poisoned."""
    doubt = [{"line": NASTY, "pattern": NASTY, "length": NASTY, "starts": NASTY}]
    arrived = kft._Arrived(read={NASTY: ReadFile(shown=NASTY, text=NASTY, sha256=NASTY)},
                           notes=kft._note_lines(NASTY, doubt))
    header = kft.EntryHeader(title=TITLE_PROBE, lead=NASTY, about=NASTY, refs=NASTY)
    return kft._Call("proj", header, NASTY, arrived, [FilePart(path=NASTY, what=NASTY)])


#: Emitters that render only their OWN prose — no caller value, no server value.
#:
#: They still must PARSE (an em dash or a stray bracket in someone's sentence breaks
#: a reader exactly as a knowledge title would), but the poison probe cannot apply to
#: them: there is no external value to poison, so demanding one back would force a
#: fake argument into the probe and prove nothing about the real call.
#:
#: Declared here rather than skipped silently, and checked in BOTH directions below:
#: an emitter must be in exactly one of these two sets, so a renderer that starts
#: carrying a value cannot drift into the exempt list unnoticed.
PROSE_ONLY: dict[str, Any] = {
    # AF-345: refuses a write whose branch could be neither given nor measured. Every
    # word is this module's own; the branch name is precisely what is NOT known here.
    # The no-bridge refusal: the session source only chooses which of two sentences, and is not printed.
    "tools/knowledge_files_tool.py::_no_bridge": lambda: kft._no_bridge(),
    "tools/branch_placement.py::_branch_refusal":
        lambda: bp._branch_refusal(
            kt.AnchorResolution(anchors=[], branch_unknown=True),
        ),
    # The refusals of an update's body arguments: every caller of `_edit_error` passes a
    # sentence of this module's own; the argument names it quotes are literals.
    "tools/knowledge_tool.py::_edit_error":
        lambda: kt._edit_error("old_text and new_text are the same text."),
    # A read refused for its arguments: the only value it prints is max_chars, an integer the
    # input schema validated — there is no text to poison.
    "tools/knowledge_tool.py::_read_refusal": lambda: kt._read_refusal("", -1),
}


async def _render(name: str) -> str:
    produced = (PROBES | PROSE_ONLY)[name]()
    if isinstance(produced, typing.Awaitable):
        produced = await produced
    return str(produced)


class TestEveryEmitterIsProbed:
    def test_the_roster_is_discovered_not_listed(self) -> None:
        discovered = _discover_emitters()
        assert discovered, (
            "the AST walk found no knowledge renderers at all — the detection broke, "
            "which would make every check below vacuously green"
        )
        overlap = set(PROBES) & set(PROSE_ONLY)
        assert not overlap, (
            f"{sorted(overlap)} is declared both poisoned and prose-only; one of the "
            "two claims is wrong and the reader cannot tell which"
        )
        missing = discovered - set(PROBES) - set(PROSE_ONLY)
        assert not missing, (
            "these functions render a knowledge element and nothing proves their output "
            f"survives a parser: {sorted(missing)}. Add a probe to PROBES — or, if the "
            "function renders only its own prose and carries no caller or server value, "
            "to PROSE_ONLY with a comment saying so. The roster is derived from the code "
            "on purpose, so it grows without anyone remembering this file."
        )

    def test_no_probe_names_a_function_that_no_longer_renders(self) -> None:
        stale = (set(PROBES) | set(PROSE_ONLY)) - _discover_emitters()
        assert not stale, f"PROBES names functions that render nothing: {sorted(stale)}"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(PROBES | PROSE_ONLY))
class TestOutputParses:
    """Every emitter, poisoned or not — a stray bracket in prose breaks a reader too."""

    async def test_the_output_parses(self, name: str, client: _FakeClient) -> None:
        rendered = await _render(name)
        try:
            ET.fromstring(f"<probe>{rendered}</probe>")  # noqa: S314 — our own output
        except ET.ParseError as exc:  # pragma: no cover - the failure message is the point
            pytest.fail(
                f"{name} produced XML a parser rejects ({exc}). A knowledge value reached "
                f"the output unescaped; use xml_text() inside an element and xml_attr() "
                f"inside an attribute.\n{rendered[:600]}"
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(PROBES))
class TestRenderedOutputIsWellFormed:
    async def test_the_poisoned_value_survives_rendering(
        self, name: str, client: _FakeClient,
    ) -> None:
        rendered = await _render(name)
        root = ET.fromstring(f"<probe>{rendered}</probe>")  # noqa: S314 — our own output
        carried = list(root.itertext()) + [
            v for el in root.iter() for v in el.attrib.values()
        ]
        assert any(NASTY in value for value in carried), (
            f"{name} escaped its knowledge values but no field came back through the "
            f"parser intact — the value was mangled, clipped or dropped, not merely quoted"
        )


@pytest.mark.asyncio
class TestWriteUndoesExactlyOneLayer:
    """The write path is the inverse of the renderer — for every writing tool."""

    async def test_store_decodes_what_the_renderer_produced(
        self, client: _FakeClient,
    ) -> None:
        await _fn(kt.store_knowledge)(
            title=xml_text(NASTY), content=xml_text(NASTY), project="proj",
            type="decision", tags=[xml_text(NASTY)],
            affected_patterns=[xml_text(NASTY)],
        )
        sent = client.created[-1]
        assert sent["title"] == NASTY
        assert sent["content"] == NASTY
        assert sent["tags"] == [NASTY]
        assert sent["affected_patterns"] == [NASTY]

    async def test_the_batch_door_decodes_the_same_way(
        self, client: _FakeClient,
    ) -> None:
        await _fn(kt.batch_store_knowledge)(
            entries=json.dumps([{
                "type": "decision", "title": xml_text(NASTY), "content": xml_text(NASTY),
                "tags": [xml_text(NASTY)],
            }]),
            project="proj",
        )
        assert client.created[-1]["title"] == NASTY, (
            "the batch tool is the same write path (AF-158); a decode on one door only "
            "is a rule that applies to whichever door you happened to use"
        )

    async def test_update_decodes(self, client: _FakeClient) -> None:
        await _fn(kt.update_knowledge)(
            fqn="p::knowledge/decision/1", project="proj",
            title=xml_attr(NASTY), content=xml_text(NASTY), tags=[xml_text(NASTY)],
        )
        sent = client.updated[-1]
        assert sent["title"] == NASTY
        assert sent["content"] == NASTY
        assert sent["tags"] == [NASTY]

    async def test_merge_decodes(self, client: _FakeClient) -> None:
        await _fn(kt.merge_knowledge)(
            target_fqn="p::knowledge/decision/1",
            source_fqns=["p::knowledge/decision/2"], project="proj",
            merged_content=xml_text(NASTY), merged_title=xml_attr(NASTY),
        )
        sent = client.merged[-1]
        assert sent["merged_content"] == NASTY
        assert sent["merged_title"] == NASTY

    async def test_the_report_echoes_what_was_stored_not_what_was_typed(
        self, client: _FakeClient,
    ) -> None:
        """Found live, 2026-08-20, on the rebuilt stack.

        The write report was rendering the tool ARGUMENT. After the decode landed, an
        author who sent `&lt;repo&gt;` (the shape they had just read) was told their
        entry reads `&lt;repo&gt;` while the graph held `<repo>` — a report describing
        a value that exists nowhere. It has to echo the stored side of the seam.
        """
        report = await _fn(kt.store_knowledge)(
            title=xml_text(NASTY), content="body", project="proj", type="note",
        )
        stored = client.created[-1]["title"]

        assert stored == NASTY
        assert xml_text(stored) in report, (
            "the report must render the STORED title (escaped once), not the argument "
            "(which would come back escaped twice and describe nothing that exists)"
        )
        assert xml_text(xml_text(NASTY)) not in report

    async def test_a_title_that_genuinely_reads_an_entity_keeps_reading_it(
        self, client: _FakeClient,
    ) -> None:
        """The control case: one layer off, not every layer.

        A fixpoint decode would repair today's damage and then keep going, turning
        an entry that is ABOUT escaping into an entry that demonstrates the bug.
        """
        await _fn(kt.store_knowledge)(
            title=xml_text(PRE_ESCAPED), content="body", project="proj", type="note",
        )
        assert client.created[-1]["title"] == PRE_ESCAPED

    async def test_a_value_that_never_left_this_server_is_untouched(
        self, client: _FakeClient,
    ) -> None:
        """Only the four XML entities are decoded — `&copy;` is somebody's text."""
        plain = "Ticket #10599 — Corefy &copy; mermaid #quot; label"
        await _fn(kt.store_knowledge)(
            title=plain, content="body", project="proj", type="note",
        )
        assert client.created[-1]["title"] == plain


class TestThePairIsInverse:
    """`from_xml` undoes `xml_text` and `xml_attr` for every input, including entities."""

    @pytest.mark.parametrize("value", [
        NASTY, PRE_ESCAPED, "", "plain", "&amp;", "&", '"', "<>&", "&copy;", "#quot;",
    ])
    def test_text_roundtrip(self, value: str) -> None:
        assert from_xml(xml_text(value)) == value

    @pytest.mark.parametrize("value", [NASTY, PRE_ESCAPED, '"', "&quot;", "&"])
    def test_attr_roundtrip(self, value: str) -> None:
        assert from_xml(xml_attr(value)) == value

    def test_an_attribute_value_is_safe_to_put_between_quotes(self) -> None:
        """`saxutils.escape` leaves `"` alone, which is why titles broke attributes."""
        assert '"' not in xml_attr('He said "no"')


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(PROBES))
class TestTheAssemblyMarker:
    """Every surface that prints a knowledge title prints that a merge built it (AF-232).

    The roster is not listed here either — it is DECIDED BY THE OUTPUT. Each renderer is
    executed over an entry that was assembled out of three others; if the entry's title
    does not appear in what it produced, that renderer is not a surface this invariant is
    about and the case skips itself. Every renderer that DOES print the title must also
    say the entry is an assembly.

    Why it has to hold everywhere rather than on the detail screen: a merge keeps the
    surviving entry's own title and appends the others' bodies under ``*Merged from …*``
    headings — and a source already contained in the target leaves no heading at all. On
    the live journal 37 of 44 applied merges destroyed the distinction between the entries
    they consumed, so an entry built out of nine others is delivered into an agent's
    context looking exactly like one somebody sat down and wrote.
    """

    async def test_it_says_the_entry_was_assembled(
        self, name: str, client: _FakeClient,
    ) -> None:
        rendered = await _render(name)
        root = ET.fromstring(f"<probe>{rendered}</probe>")  # noqa: S314 — our own output
        carried = list(root.itertext()) + [
            v for el in root.iter() for v in el.attrib.values()
        ]
        # Decided by the OUTPUT, not by a list: the title is escaped on the way out, so
        # the question "did this renderer print the title" is asked of the parsed values.
        if not any(TITLE_PROBE in value for value in carried):
            pytest.skip(f"{name} does not print a knowledge title")
        assert "assembled" in rendered.lower(), (
            f"{name} prints an assembled entry's title and nothing about the assembly. "
            f"Use formatters.assembled_badge() beside the title, and fmt_assembled() "
            f"above a body.\n{rendered[:600]}"
        )


class TestTheWritePathsReportTheAssembly:
    """The fixture above claims the write paths return the assembly — check the producer.

    A stand-in for another component's output is written by the same author as the
    assumption it stands for, so it cannot contradict it: the fake returns whatever was
    typed into it, and every test below would pass over a producer that emits nothing.
    So the claim is checked against the PRODUCER's own return dicts, read out of the
    domain module by AST rather than from anyone's memory of it.

    Structural rather than executed: running the real `update_knowledge` needs a Neo4j
    double. So the check has TWO halves, because one alone goes green when the other
    side disappears — the shape that has cost this repository several gates:

        the response dict NAMES the keys        <- without this the renderer gets nothing
        the cypher PROJECTS them                <- without this the keys arrive empty,
                                                   and the dict still names them

    **What is NOT checked here, said plainly:** that the projected value is the right
    one. An earlier draft of this docstring claimed the graph-service tests catch that
    one layer down; measured, they do not — `assembled` appears in those tests only for
    the UNMERGE path. Naming a check that does not exist is the defect this file is
    about, so the claim is withdrawn rather than softened.
    """

    #: Read off the fixture rather than restated, so the two cannot drift apart.
    _CLAIMED: tuple[str, ...] = ("assembled_at", "assembled_from_count")

    @staticmethod
    def _returned_keys(func_name: str) -> set[str]:
        """Every literal key of a dict on the function's road — the steps it answers through too."""
        from tests.knowledge_modules import knowledge_road

        keys: set[str] = set()
        for node, _text in knowledge_road(func_name):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Dict):
                    keys |= {
                        k.value for k in sub.keys
                        if isinstance(k, ast.Constant) and isinstance(k.value, str)
                    }
        return keys

    #: The cypher that FILLS the keys lives in the response function for the update
    #: path and in its helper for the merge path, so the projection is checked over the
    #: module rather than per function — the constant is spliced nowhere else.
    _PROJECTION = "KNOWLEDGE_ASSEMBLY_PROJECTION"

    #: The two functions that BUILD a write's own RETURN. Named because the projection
    #: has to be spliced inside them; the population is not "lines that look like a
    #: RETURN" — the read cyphers share that shape, and a line-window check went red on
    #: a clean tree the moment a read path was edited.
    _WRITE_CYPHER_BUILDERS = ("update_knowledge", "_update_merge_target")

    def test_the_write_cyphers_project_the_assembly(self) -> None:
        from tests.knowledge_modules import knowledge_road_source

        # Each builder is read as its road: `update_knowledge` builds its RETURN in the step
        # `_write_edit` since RF-2.7, and its own body alone no longer holds the splice.
        bodies = {name: knowledge_road_source(name) for name in self._WRITE_CYPHER_BUILDERS}
        # Control: a walk that found neither function would make the loop below vacuous.
        assert set(bodies) == set(self._WRITE_CYPHER_BUILDERS), (
            f"expected both write-cypher builders, found {sorted(bodies)} — the walk "
            "is broken and every assertion below would be green over any producer"
        )
        # The head's edit reads its row back through `line_edits.EDITED_HEAD_ROW` (BR-4.3), one constant for the
        # edit on the head and the edit recorded on its own line — the projection is checked inside it.
        from graph_service.domain.knowledge import line_edits
        from graph_service.domain.knowledge.queries import KNOWLEDGE_ASSEMBLY_PROJECTION

        assert KNOWLEDGE_ASSEMBLY_PROJECTION in line_edits.EDITED_HEAD_ROW
        missing = [
            n for n, body in bodies.items() if self._PROJECTION not in body and "EDITED_HEAD_ROW" not in body
        ]
        assert not missing, (
            f"{missing} no longer splice {self._PROJECTION} into the RETURN of the write "
            "they perform, so `assembled_from_count` arrives EMPTY while the response "
            "dict still names it — the badge silently stops appearing (AF-281)"
        )

    @pytest.mark.parametrize("func_name", ["update_knowledge", "merge_knowledge"])
    def test_the_producer_returns_what_the_fixture_claims(self, func_name: str) -> None:
        keys = self._returned_keys(func_name)
        # Control: a walk that found nothing would make the assertion below vacuous.
        assert "linked_count" in keys, (
            f"the AST walk read no recognisable response dict out of {func_name}; "
            "every assertion in this class would then be green over any producer"
        )
        missing = set(self._CLAIMED) - keys
        assert not missing, (
            f"{func_name} does not return {sorted(missing)}, but _FakeClient hands them "
            "to the renderer — so the assembly badge is proved against a payload the "
            "real write path never sends (AF-281)"
        )


class TestTheBadgeItself:
    """The wording is the mechanism, so it has one definition (`fmt_contradictions` rule)."""

    def test_an_ordinary_entry_gets_no_badge(self) -> None:
        """The control case. A badge on every entry is a badge nobody reads."""
        assert formatters.assembled_badge({"title": "x"}) == ""
        assert formatters.assembled_badge({"assembled_from_count": 0}) == ""
        assert formatters.fmt_assembled({"assembled_from_count": 0}) == []

    def test_it_carries_the_count(self) -> None:
        assert "×3" in formatters.assembled_badge({"assembled_from_count": 3})

    def test_the_long_form_names_the_date_when_there_is_one(self) -> None:
        lines = formatters.fmt_assembled(
            {"assembled_from_count": 2, "assembled_at": "2026-08-20T01:30:00Z"},
        )
        assert lines and "2026-08-20T01:30:00Z" in lines[0]

    def test_a_missing_date_does_not_print_an_empty_one(self) -> None:
        lines = formatters.fmt_assembled({"assembled_from_count": 2})
        assert lines and 'at=""' not in lines[0]
