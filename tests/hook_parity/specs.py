"""Per hook, what the parity instrument needs to judge it: the states each recorded payload is replayed
under, the cases whose answer is known before the run, and what the Council double answers.

A hook without a spec here is not judged — and says so: a comparison with no known answer cannot
tell "the same" from "both saw nothing". A spec is written with the port of its hook (HK-2 step 4,
HK-3) by whoever learns, porting it, which states reach which branch. Its known answers are checked
against the REFERENCE on every run, so a spec that drifts from its hook makes the sample unjudged
rather than wrong.

What a spec does not do: guarantee that its scenarios reach every branch. A replayed payload
reaches the branches its scenario opens; ``update-notice.sh``'s common path (no notice) reaches
almost none, which is why it has a scenario with a notice.
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tests.hook_parity.corpus import Row
from tests.hook_parity.double import Answer
from tests.hook_parity.run import Case, Expectation
from tests.hook_table import Registration


@dataclass(frozen=True)
class HookSpec:
    """``reference`` is the commit whose bash ``script`` the program's ``subcommand`` answers to:
    the last one that holds the bash version, since its move deleted it (HK invariant 1). It is a
    commit of the history the hook was ported in; a tree whose history starts later cannot run the
    comparison, and ``trees.tree_at`` says so."""

    script: str
    subcommand: str
    reference: str
    scenarios: tuple[Mapping[str, str], ...]
    known: tuple[Case, ...]
    answers: dict[tuple[str, str], Answer] = field(default_factory=dict)


def cases(spec: HookSpec, rows: Iterable[Row], registrations: Iterable[Registration],
          limit: int | None = None) -> list[Case]:
    """The known cases, then every row of an event the hook takes (the first ``limit`` of them),
    once under each scenario."""
    own = [r for r in registrations if r.script == spec.script or (r.on_program and r.args == (spec.subcommand,))]
    replayed = [row for row in rows if any(r.takes(row.event, row.tool) for r in own)][:limit]
    return [
        *spec.known,
        *(Case(row.payload, scenario, None, f"{row.first_seen} {row.event} {row.tool} scenario {index}".strip())
          for row in replayed for index, scenario in enumerate(spec.scenarios)),
    ]


_NOTICE = "home/.claude/hooks/.ai-council-update-notice"
_KNOWN_NOTICE = "[AI Council] The last hooks update replaced 1 file you had edited; your copy is kept."


def _prompt(session: str) -> dict[str, str]:
    return {"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": "hello", "cwd": "/"}


UPDATE_NOTICE = HookSpec(
    script="update-notice.sh",
    subcommand="update-notice",
    reference="bc3ba08681ce70d6c37cbb670f8e8d35b3db2506",
    scenarios=(
        {},
        {_NOTICE: "The last hooks update replaced files you had edited.\nCopies: ~/.claude/hooks/.edited/\n"},
        {_NOTICE: ""},
    ),
    known=(
        Case(_prompt("parity-known-notice"), {_NOTICE: _KNOWN_NOTICE + "\n"},
             Expectation(exit_code=0, stdout=_KNOWN_NOTICE + "\n", requests=(), files_absent=(_NOTICE,)),
             "known: a notice is printed once and removed"),
        Case(_prompt("parity-known-quiet"), {},
             Expectation(exit_code=0, stdout="", requests=()),
             "known: no notice, nothing printed"),
    ),
)

_PROJECT = "p-parity"
_WROTE = "mcp__ai-council__store_knowledge"


def _written(session: str, answer: str) -> dict[str, str]:
    """A knowledge write's PostToolUse in no working tree: the session's directory does not exist, so
    the sandbox stands in as the project directory and git cannot read the tree."""
    return {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": _WROTE,
            "cwd": "/nonexistent/parity-tree", "tool_response": answer}


#: Every replayed write finds its project and is answered; the tree it reads is the payload's own
#: ``cwd`` — a live checkout on this machine, so a run whose tree moved between the two is unstable.
KNOWLEDGE_TREE = HookSpec(
    script="knowledge-tree.sh",
    subcommand="knowledge-tree",
    reference="e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125",
    scenarios=({},),
    known=(
        Case(_written("parity-known-tree", '{"result": "<knowledge_stored fqn=\\"p::knowledge/note/k\\">"}'), {},
             Expectation(exit_code=0, stdout="", files_present=("state/parity-known-tree/",),
                         requests=(("GET", "/mcp/hooks/project"),
                                   ("POST", f"/api/v1/projects/{_PROJECT}/knowledge-tree"))),
             "known: a written entry outside any tree is sent as an unknown reading"),
        Case(_written("parity-known-refused", "Entry NOT written: branch unknown"), {},
             Expectation(exit_code=0, stdout="", requests=()),
             "known: an answer naming no written entry sends nothing"),
    ),
    answers={
        ("GET", "/mcp/hooks/project"): Answer(200, {"project_id": _PROJECT, "matched_by": "name"}),
        ("GET", f"/api/v1/projects/{_PROJECT}"): Answer(
            200, {"repositories": [{"name": "ai-council", "default_branch": "stable"}]}),
        ("POST", f"/api/v1/projects/{_PROJECT}/knowledge-tree"): Answer(200, {}),
    },
)



def _read(session: str) -> dict[str, str]:
    """A knowledge read's PostToolUse: what session-link reports, whatever the answer was."""
    return {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": "mcp__ai-council__get_knowledge",
            "cwd": "/", "tool_response": "{}"}


SESSION_LINK = HookSpec(
    script="session-link.sh",
    subcommand="session-link",
    reference="e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125",
    scenarios=({},),
    known=(
        Case(_read("parity-known-link"), {},
             Expectation(exit_code=0, stdout="", requests=(("POST", "/api/v1/telemetry/session-link"),)),
             "known: a knowledge read is reported once"),
        Case({k: v for k, v in _read("parity-known-nameless").items() if k != "session_id"}, {},
             Expectation(exit_code=0, stdout="", requests=()),
             "known: a payload with no session sends nothing"),
    ),
    answers={("POST", "/api/v1/telemetry/session-link"): Answer(200, {"linked": True})},
)



def _wrote(session: str, path: str) -> dict[str, object]:
    """A Write's PostToolUse with no session directory named: the path is taken as the hook's
    project directory gives it, so a relative one is the project's own."""
    return {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": "Write",
            "tool_input": {"file_path": path, "content": "x = 1\n"}}


REANALYZE = HookSpec(
    script="reanalyze.sh",
    subcommand="reanalyze",
    reference="e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125",
    scenarios=({},),
    known=(
        Case(_wrote("parity-known-write", "src/app.py"), {},
             Expectation(exit_code=0, stdout="", requests=(
                 ("GET", "/mcp/hooks/project"), ("POST", f"/api/v1/projects/{_PROJECT}/reanalyze-file"))),
             "known: a written file of the project is sent for re-analysis"),
        Case(_wrote("parity-known-excluded", "node_modules/x/index.js"), {},
             Expectation(exit_code=0, stdout="", requests=()),
             "known: a path the exclude pattern names is not even looked up"),
    ),
    answers={
        ("GET", "/mcp/hooks/project"): Answer(200, {"project_id": _PROJECT, "matched_by": "name"}),
        ("GET", f"/api/v1/projects/{_PROJECT}"): Answer(
            200, {"repositories": [{"name": "ai-council", "canonical_url": "https://gitlab.example.com/ai-council/ai-council.git"}]}),
        ("POST", f"/api/v1/projects/{_PROJECT}/reanalyze-file"): Answer(202, {"status": "queued"}),
    },
)

_LISTED = f"state/_projects/changed-{_PROJECT}"


def _stop(session: str) -> dict[str, str]:
    """A Stop in no working tree: the sandbox stands in as the project directory, and git cannot add
    to the list the reanalyze hook left."""
    return {"session_id": session, "hook_event_name": "Stop", "cwd": "/nonexistent/parity-tree"}


#: A replayed Stop names its session's live checkout, whose uncommitted files git adds to the list —
#: a tree that moved between the two runs makes the row unstable.
FINISH_ANALYSIS = HookSpec(
    script="finish_analysis.sh",
    subcommand="finish-analysis",
    reference="e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125",
    scenarios=({}, {_LISTED: "src/b.py\nsrc/a.py\nsrc/b.py\n"}),
    known=(
        Case(_stop("parity-known-batch"), {_LISTED: "src/b.py\nsrc/a.py\n"},
             Expectation(exit_code=0, stdout="", requests=(
                 ("GET", "/mcp/hooks/project"), ("POST", "/api/v1/analysis"))),
             "known: the listed files are sent as one batch"),
        Case(_stop("parity-known-idle"), {},
             Expectation(exit_code=0, stdout="", requests=(("GET", "/mcp/hooks/project"),)),
             "known: a turn that changed nothing sends nothing"),
    ),
    answers={
        ("GET", "/mcp/hooks/project"): Answer(200, {"project_id": _PROJECT, "matched_by": "name"}),
        ("POST", "/api/v1/analysis"): Answer(
            202, {"job_id": "", "status": "ignored", "message": "auto-reanalysis disabled"}),
    },
)

_CITING = "parity-known-cite"


def _cited(session: str, **tool_input: object) -> dict[str, object]:
    """A store_knowledge's PostToolUse in no working tree, its answer naming the entry it stored."""
    return {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": "mcp__ai-council__store_knowledge",
            "cwd": "/nonexistent/parity-tree", "tool_input": {"title": "t", **tool_input},
            "tool_response": '{"result": "<knowledge_stored fqn=\\"p-parity::knowledge/note/k\\">"}'}


#: A replayed write asks the window of its own session, which the double does not answer (404): both
#: implementations then record nothing. The known case's session is answered, so its POST is judged.
KNOWLEDGE_PROVENANCE = HookSpec(
    script="knowledge-provenance.sh",
    subcommand="knowledge-provenance",
    reference="e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125",
    scenarios=({},),
    known=(
        Case(_cited(_CITING), {},
             Expectation(exit_code=0, stdout="", requests=(
                 ("GET", "/mcp/hooks/project"), ("GET", f"/api/v1/telemetry/sessions/{_CITING}/cited-files"),
                 ("POST", f"/api/v1/projects/{_PROJECT}/knowledge/p-parity%3A%3Aknowledge%2Fnote%2Fk/provenance"))),
             "known: the session's files are recorded on the entry the write named"),
        Case(_cited("parity-known-named", cited_files=["docs/x.md"]), {},
             Expectation(exit_code=0, stdout="", requests=()),
             "known: files the writer named itself are left alone"),
    ),
    answers={
        ("GET", "/mcp/hooks/project"): Answer(200, {"project_id": _PROJECT, "matched_by": "name"}),
        ("GET", f"/api/v1/telemetry/sessions/{_CITING}/cited-files"): Answer(200, {"cited_files": ["src/a.py"]}),
        ("POST", f"/api/v1/projects/{_PROJECT}/knowledge/p-parity%3A%3Aknowledge%2Fnote%2Fk/provenance"): Answer(
            200, {"recorded": True}),
    },
)

_ORPHAN = "state/orphaned-render-outbox/s0-context-o.json"
_REPORT = '{"event_type":"knowledge_rendered","payload":{"delivery_id":"d-parity"}}'
_SENDING = "parity-known-render"


def _ended(session: str) -> dict[str, str]:
    return {"session_id": session, "hook_event_name": "Stop", "cwd": "/nonexistent/parity-tree"}


#: A replayed Stop is judged twice: with nothing to send, and with a report a closed session left in
#: the shared heap, which every session adopts — the one scenario whose state names no session.
KNOWLEDGE_RENDER_REPORT = HookSpec(
    script="knowledge-render-report.sh",
    subcommand="knowledge-render-report",
    reference="e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125",
    scenarios=({}, {_ORPHAN: _REPORT}),
    known=(
        Case(_ended(_SENDING), {f"state/{_SENDING}/render-outbox/context-a.json": _REPORT},
             Expectation(exit_code=0, stdout="", requests=(("POST", "/api/v1/telemetry/hook-events"),),
                         files_absent=(f"state/{_SENDING}/render-outbox/context-a.json",)),
             "known: a report in the outbox is sent and, taken, removed"),
        Case(_ended("parity-known-quiet-render"), {},
             Expectation(exit_code=0, stdout="", requests=()),
             "known: a turn with nothing to report sends nothing"),
    ),
    answers={("POST", "/api/v1/telemetry/hook-events"): Answer(202, {"status": "accepted"})},
)

#: The checkout most recorded payloads were made in: their `cwd` is a directory of this machine, and
#: the sandbox runs each hook there (`run._cwd_of`).
_CHECKOUT = Path(__file__).resolve().parents[2]


def _resolution(directory: Path) -> str:
    """The sandbox file of a resolution some hook cached for ``directory`` — `hook_project_resolution_file`'s
    name for it, ``resolved-<name, / as _>@<path, / as %>`` — so the directory is a Council project
    the telemetry hook knows without the network."""
    return f"state/_projects/resolved-{directory.name.replace('/', '_')}@{str(directory).replace('/', '%')}"


def _read_in_checkout(session: str) -> dict[str, object]:
    return {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": "Read", "cwd": str(_CHECKOUT),
            "tool_input": {"file_path": str(_CHECKOUT / "README.md")}}


#: A replayed payload is judged outside a Council project (nothing is sent) and inside the checkout
#: it was recorded in, known from a cached resolution — where a Read, a write, a prompt and a
#: session's start and end are each sent. A session's start finds the project over the network.
AGENT_TELEMETRY = HookSpec(
    script="agent-telemetry.sh",
    subcommand="agent-telemetry",
    reference="e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125",
    scenarios=({}, {_resolution(_CHECKOUT): _PROJECT}),
    known=(
        Case(_read_in_checkout("parity-known-read"), {_resolution(_CHECKOUT): _PROJECT},
             Expectation(exit_code=0, stdout="", requests=(("POST", "/api/v1/telemetry/hook-events"),)),
             "known: a Read in a Council project is reported"),
        Case(_read_in_checkout("parity-known-outside"), {},
             Expectation(exit_code=0, stdout="", requests=()),
             "known: outside a Council project nothing leaves the machine"),
        Case({"session_id": "parity-known-start", "hook_event_name": "SessionStart", "cwd": str(_CHECKOUT)}, {},
             Expectation(exit_code=0, stdout="", requests=(
                 ("GET", "/mcp/hooks/project"), ("POST", "/api/v1/telemetry/hook-events"))),
             "known: a session's start finds its project and is reported"),
    ),
    answers={
        ("GET", "/mcp/hooks/project"): Answer(200, {"project_id": _PROJECT, "matched_by": "name"}),
        ("POST", "/api/v1/telemetry/hook-events"): Answer(202, {"status": "accepted"}),
    },
)

_STATE = "home/.claude/hooks/.ai-council-hooks-state.json"
_STATUS = "home/.claude/hooks/.self-update-status"
_ADVERTISED = "c" * 64
_DIGEST = ("GET", "/agent/ai-council-hooks.tar.gz.sha256")
_INSTALLER = ("GET", "/install-hooks.sh")


def _installed(version: str, mode: str = "download") -> str:
    return (f'{{"mode": "{mode}", "version": "{version}", "download_base": "{{council}}", '
            f'"mcp_url_override": ""}}')


def _started(session: str) -> dict[str, str]:
    return {"session_id": session, "hook_event_name": "SessionStart", "source": "startup", "cwd": "/"}


#: A replayed session start is judged on a machine with nothing installed, on a checkout, on a
#: current install, and on one Council has moved past — where the installer it fetches (here one that
#: changes nothing) runs, and the install still records the old version.
SELF_UPDATE = HookSpec(
    script="self-update.sh",
    subcommand="self-update",
    reference="e51b74dd4d656bf29d3bfb2a6bfe87aaefb0b125",
    scenarios=({}, {_STATE: _installed("", "link")}, {_STATE: _installed(_ADVERTISED)},
               {_STATE: _installed("a" * 64)}),
    known=(
        Case(_started("parity-known-current"), {_STATE: _installed(_ADVERTISED)},
             Expectation(exit_code=0, stdout="", requests=(_DIGEST,), files_present=(_STATUS,)),
             "known: a current install asks for the digest and nothing more"),
        Case(_started("parity-known-moved"), {_STATE: _installed("a" * 64)},
             Expectation(exit_code=0, stdout="", requests=(_DIGEST, _INSTALLER), files_present=(_STATUS,)),
             "known: an install Council has moved past fetches the installer"),
        Case(_started("parity-known-nothing"), {"home/.claude/hooks/.keep": ""},
             Expectation(exit_code=0, stdout="", requests=(), files_present=(_STATUS,)),
             "known: with nothing installed nothing is asked"),
    ),
    answers={_DIGEST: Answer(200, _ADVERTISED + "\n", "text/plain"),
             _INSTALLER: Answer(200, "echo the installer ran\nexit 0\n", "text/x-sh")},
)

#: The client's own registration of Council's MCP server, in the sandbox's home: without one the gate
#: lets every call through (it cannot send an agent to a base it does not have).
_REGISTERED = {"home/.claude.json": '{"mcpServers": {"ai-council": {"type": "http", "url": "{council}/mcp"}}}'}
#: A Council project the gate knows without the network, with the client's registration.
_GATED = {_resolution(_CHECKOUT): _PROJECT, **_REGISTERED}


def _touch(session: str, path: str) -> dict[str, object]:
    return {"session_id": session, "hook_event_name": "PreToolUse", "tool_name": "Read", "cwd": str(_CHECKOUT),
            "tool_input": {"file_path": path}}


#: A replayed payload is judged with no project known (the gate asks Council for it and is answered
#: nothing, so it lets the call through) and in the checkout it was recorded in, known from a cached
#: resolution with the server registered — where it refuses, or opens on what the payload's frozen
#: transcript asked. Its payloads carry no context hook's outcome, so the gate waits out the 300 ms
#: for one on every Read, Bash and write, on both sides alike.
KB_GATE = HookSpec(
    script="kb-gate.sh",
    subcommand="kb-gate",
    reference="16a1ad7caa244fa586a8cbc257c2224eb671dd5b",
    scenarios=({}, _GATED),
    known=(
        Case(_touch("parity-known-deny", str(_CHECKOUT / "council-hooks" / "src" / "lib.rs")), _GATED,
             Expectation(exit_code=0, requests=(), files_present=(
                 f"state/parity-known-deny/kb-pending-{_PROJECT}", f"state/parity-known-deny/kb-denials-{_PROJECT}")),
             "known: code of a Council project read before the base is refused, its territory left behind"),
        # A service keeps two segments of its path as its territory; a gate that kept one would leave
        # `services` behind, and only a refusal inside a service can show it.
        Case(_touch("parity-known-service",
                    str(_CHECKOUT / "services" / "graph-service" / "src" / "graph_service" / "main.py")), _GATED,
             Expectation(exit_code=0, requests=(), files_present=(
                 f"state/parity-known-service/kb-pending-{_PROJECT}",)),
             "known: code of a service read before the base is refused, the service left behind"),
        Case(_touch("parity-known-outside", "/etc/hostname"), _GATED,
             Expectation(exit_code=0, stdout="", requests=(),
                         files_absent=(f"state/parity-known-outside/kb-pending-{_PROJECT}",)),
             "known: a file outside the project is not the project's code"),
        Case(_touch("parity-known-unknown", str(_CHECKOUT / "council-hooks" / "src" / "lib.rs")), _REGISTERED,
             Expectation(exit_code=0, stdout="", requests=(("GET", "/mcp/hooks/project"),)),
             "known: a directory Council does not know is asked about once and let through"),
    ),
)

def _session(event: str, session: str) -> dict[str, str]:
    return {"session_id": session, "hook_event_name": event, "source": "startup", "cwd": "/"}


#: A replayed session event of another session must leave a planted session's fresh state alone; a
#: known end drops its own session and rescues its delivery report, a known start keeps its own.
CLEANUP_DEDUP = HookSpec(
    script="cleanup-dedup.sh",
    subcommand="cleanup-dedup",
    reference="16a1ad7caa244fa586a8cbc257c2224eb671dd5b",
    scenarios=({}, {"state/parity-neighbour/doc-reminder": ""}),
    known=(
        Case(_session("SessionEnd", "parity-known-end"),
             {"state/parity-known-end/doc-reminder": "", "state/parity-known-end/render-outbox/context-a.json": "{}"},
             Expectation(exit_code=0, stdout="", requests=(),
                         files_absent=("state/parity-known-end/doc-reminder",),
                         files_present=("state/orphaned-render-outbox/parity-known-end-context-a.json",)),
             "known: an ended session's state goes and its delivery report is rescued"),
        Case(_session("SessionStart", "parity-known-start"), {"state/parity-known-start/doc-reminder": ""},
             Expectation(exit_code=0, stdout="", requests=(), files_present=("state/parity-known-start/doc-reminder",)),
             "known: a session start keeps the live session's state"),
    ),
)

#: The marker is keyed by the nearest `claude` among the hook's ancestors — the same process for the
#: reference and the candidate, both started by the instrument — so its name is not known in advance,
#: only that the directory holding it appears.
SESSION_MARKER = HookSpec(
    script="session-marker.sh",
    subcommand="session-marker",
    reference="16a1ad7caa244fa586a8cbc257c2224eb671dd5b",
    scenarios=({},),
    known=(
        Case(_session("SessionStart", "parity-known-marker"), {},
             Expectation(exit_code=0, stdout="", requests=(), files_present=("places/session_marker_dir/",)),
             "known: a session start publishes the client's session"),
        Case(_session("SessionStart", ""), {},
             Expectation(exit_code=0, stdout="", requests=(), files_absent=("places/session_marker_dir/",)),
             "known: no session id, no marker"),
    ),
)

_READ_TOOLS = "mcp__ai-council__"
_WINDOW = "window-0"


def _kb_read(session: str, tool: str, answer: str) -> dict[str, object]:
    """A knowledge tool's PostToolUse as Claude Code hands it: the answer a string holding JSON."""
    return {"session_id": session, "hook_event_name": "PostToolUse", "tool_name": _READ_TOOLS + tool,
            "cwd": str(_CHECKOUT), "tool_input": {}, "tool_response": json.dumps({"result": answer})}


_KNOWN_PROJECT = {_resolution(_CHECKOUT): _PROJECT}

#: A replayed knowledge call is judged with no project known (the marker asks Council, is answered
#: nothing and marks nothing) and in the checkout it was recorded in, known from a cached resolution —
#: where it opens the window of the payload's frozen transcript.
KB_MARKER = HookSpec(
    script="kb-marker.sh",
    subcommand="kb-marker",
    reference="16a1ad7caa244fa586a8cbc257c2224eb671dd5b",
    scenarios=({}, _KNOWN_PROJECT),
    known=(
        Case(_kb_read("parity-known-open", "list_knowledge", "<knowledge/>"),
             {**_KNOWN_PROJECT, f"state/parity-known-open/kb-pending-{_PROJECT}": "council-hooks\n",
              f"state/parity-known-open/kb-denials-{_PROJECT}": "2\n"},
             Expectation(exit_code=0, stdout="", requests=(), files_present=(
                 f"state/parity-known-open/{_WINDOW}/kb-ok-{_PROJECT}",
                 f"state/parity-known-open/{_WINDOW}/kb-ok-{_PROJECT}-council-hooks"),
                 files_absent=(f"state/parity-known-open/kb-pending-{_PROJECT}",
                               f"state/parity-known-open/kb-denials-{_PROJECT}")),
             "known: a knowledge call opens the window and the refused territory, and ends the refusals"),
        Case(_kb_read("parity-known-brief", "brief_me_on",
                      '<brief target="X" type="Class" file="ai-council/council-hooks/src/lib.rs"></brief>'),
             _KNOWN_PROJECT,
             Expectation(exit_code=0, stdout="", requests=(), files_present=(
                 f"state/parity-known-brief/{_WINDOW}/kb-ok-{_PROJECT}-council-hooks",)),
             "known: a brief opens the place its target lives in"),
        Case(_kb_read("parity-known-nowhere", "list_knowledge", "<knowledge/>"), {},
             Expectation(exit_code=0, stdout="", requests=(("GET", "/mcp/hooks/project"),),
                         files_absent=(f"state/parity-known-nowhere/{_WINDOW}/kb-ok-{_PROJECT}",)),
             "known: a directory Council does not know opens nothing"),
    ),
)

_WHOLE = '<knowledge_entry fqn="p::knowledge/note/x" content_hash="h1"><content>a</content></knowledge_entry>'
_PART = '<knowledge_entry fqn="p::knowledge/note/x" content_hash="h1"><body_window from="0"/></knowledge_entry>'

#: A replayed read is recorded the same in any state: it needs neither a project nor the network.
KNOWLEDGE_READ = HookSpec(
    script="knowledge-read.sh",
    subcommand="knowledge-read",
    reference="16a1ad7caa244fa586a8cbc257c2224eb671dd5b",
    scenarios=({},),
    known=(
        Case(_kb_read("parity-known-whole", "get_knowledge", _WHOLE), {},
             Expectation(exit_code=0, stdout="", requests=(), files_present=(
                 f"state/parity-known-whole/{_WINDOW}/knowledge-whole",)),
             "known: an entry read whole is held"),
        Case(_kb_read("parity-known-part", "get_knowledge", _PART), {},
             Expectation(exit_code=0, stdout="", requests=(), files_absent=(
                 f"state/parity-known-part/{_WINDOW}/knowledge-whole",)),
             "known: a window of an entry is not holding it"),
    ),
)


_RULES = "Project rules:\n  [MUST] Parity rule, whole. (convention/parity)"
#: The rules route answers every prompt; a prompt in the checkout is a Council project's prompt.
_RULES_ANSWERS = {
    ("GET", "/mcp/hooks/project"): Answer(200, {"project_id": _PROJECT, "matched_by": "name"}),
    ("POST", "/mcp/hooks/project-rules"): Answer(
        200, {"text": _RULES, "versions": [["convention/parity", 4]], "next_cursor": "convention/next"}),
}


def _typed(session: str, prompt: str = "hello") -> dict[str, str]:
    return {"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": prompt,
            "cwd": str(_CHECKOUT), "transcript_path": f"/nonexistent/{session}.jsonl"}


#: The rotation's cursor and the window's record are the state the next prompt sends; the request
#: body — cursor, held, window, spent — is compared with the bash hook's.
PROJECT_CONVENTIONS = HookSpec(
    script="project-conventions.sh",
    subcommand="project-conventions",
    reference="16a1ad7caa244fa586a8cbc257c2224eb671dd5b",
    scenarios=({_resolution(_CHECKOUT): _PROJECT},),
    known=(
        Case(_typed("parity-known-rules"), {_resolution(_CHECKOUT): _PROJECT},
             Expectation(exit_code=0, stdout=_RULES + "\n",
                         requests=(("POST", "/mcp/hooks/project-rules"),),
                         files_present=("state/parity-known-rules/project-rules-cursor-" + _PROJECT,
                                        f"state/parity-known-rules/{_WINDOW}/rulebook-{_PROJECT}.by-prompt")),
             "known: a prompt brings the rules, moves the cursor and records what the window holds"),
        Case(_typed("parity-known-notice", "<task-notification>x</task-notification>"),
             {_resolution(_CHECKOUT): _PROJECT},
             Expectation(exit_code=0, stdout="", requests=()),
             "known: a background-task notice asks nothing"),
    ),
    answers=_RULES_ANSWERS,
)

_CHECKLIST = "Completion checkpoint for parity.\n<!--AGENT-ONLY-->\nRule bodies the agent reads."
#: The bash reference asks with a GET and a flag; the program, since 2026-12-07, POSTs the record of
#: the rules its reader's window holds (`knowledge/note/018a7b813ddc43c5872338ab2140be2a`). The two
#: differ in that request by design, so a comparison names it different; both get the checklist.
_CHECKPOINT_ANSWERS = {
    ("GET", "/mcp/hooks/project"): Answer(200, {"project_id": _PROJECT, "matched_by": "name"}),
    ("GET", "/mcp/hooks/completion-check"): Answer(200, _CHECKLIST),
    ("POST", "/mcp/hooks/completion-check"): Answer(200, _CHECKLIST),
    ("POST", "/api/v1/telemetry/hook-events"): Answer(202, {"accepted": 1}),
}


def _ended_turn(session: str, *, held: bool = False) -> dict[str, object]:
    """The end of a turn in this checkout, whose uncommitted files are the work the checklist is about."""
    return {"session_id": session, "hook_event_name": "Stop", "cwd": str(_CHECKOUT), "stop_hook_active": held,
            "transcript_path": f"/nonexistent/{session}.jsonl"}


#: A replayed Stop names its session's live checkout: a tree whose files moved between the two runs
#: asks for another list of files, which reads as an unstable row, not a different one.
COMPLETION_CHECK = HookSpec(
    script="completion-check.sh",
    subcommand="completion-check",
    reference="16a1ad7caa244fa586a8cbc257c2224eb671dd5b",
    scenarios=({_resolution(_CHECKOUT): _PROJECT},),
    known=(
        Case(_ended_turn("parity-known-checkpoint"), {_resolution(_CHECKOUT): _PROJECT},
             Expectation(exit_code=0, requests=(("GET", "/mcp/hooks/completion-check"),
                                                ("POST", "/api/v1/telemetry/hook-events")),
                         files_present=("state/parity-known-checkpoint/completion-check",
                                        "state/parity-known-checkpoint/pending-delivery/checkpoint")),
             "known: the end of a turn holds it once with the checklist and queues the agent's part"),
        Case(_ended_turn("parity-known-held", held=True), {_resolution(_CHECKOUT): _PROJECT},
             Expectation(exit_code=0, stdout="", requests=(),
                         files_absent=("state/parity-known-held/completion-check",)),
             "known: the end of a turn that follows a held one asks nothing"),
    ),
    answers=_CHECKPOINT_ANSWERS,
)

SPECS: dict[str, HookSpec] = {
    spec.subcommand: spec
    for spec in (UPDATE_NOTICE, KNOWLEDGE_TREE, SESSION_LINK, REANALYZE, FINISH_ANALYSIS, KNOWLEDGE_PROVENANCE,
                 KNOWLEDGE_RENDER_REPORT, AGENT_TELEMETRY, SELF_UPDATE, KB_GATE, CLEANUP_DEDUP,
                 SESSION_MARKER, KB_MARKER, KNOWLEDGE_READ, PROJECT_CONVENTIONS, COMPLETION_CHECK)
}
