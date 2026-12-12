"""Smoke leg 16zr's two halves: drive real Qwen Code on a fake model, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``),
installs Council into a throwaway HOME with the origin's own ``install-hooks.sh``, plants an
update notice, and runs ``qwen -p`` in the smoke's analysed project against a stand-in OpenAI chat
API that records every request. The model first searches, with its shell, a folder of that project
the knowledge base knows nothing about, without asking the base — the KB gate must refuse it and its
refusal reach the model — then reads a file the leg wrote an entry about — the file's context must
reach the model whole, appended to the read's answer — then calls Council's ``list_projects``. It
then asks the origin's session list for a session the call made. Everything lands in
``<work>/evidence.json`` and the files beside it, and the key is revoked whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or
the reason it failed. The leg turns each into its PASS or FAIL line.

The main run passes ``--approval-mode yolo``, a sandbox only: ``qwen -p`` refuses the agent's own shell
command without it, and the gate and the context are judged on that shell's search and read. Council's
own tools need no bypass — the install trusts Council's server (``trust: true``, owner decision HK-D18)
— and a second run with no bypass holds that (``leg_trust``). ``SMOKE_QWEN_BREAK`` breaks one link on
purpose (``no-install``, ``registration``, ``no-agent``, ``no-notice``, ``no-gate``, ``claude-channels``,
``no-trust``, ``http-mcp``, ``no-marker``) so each promise can be seen red live; ``no-trust`` takes
``trust: true`` out and reddens the second run alone; between Council's MCP bridge and the stand sits a recording proxy
(``leg_mcp_recorder``), a tool call must name the working tree the bridge was started in, Qwen's working
folder (HK-7.43), and carry Qwen's own session id — the name of its record
``~/.qwen/projects/<folder>/chats/<id>.jsonl`` — from the marker the ``session-marker`` hook wrote under Qwen's
process; ``no-marker`` takes that registration out and reddens that alone; ``http-mcp`` puts back the remote entry
an earlier install wrote and reddens the tree alone;
``no-agent`` takes ``--agent qwen-code`` out of the registration, and the program, which never guesses
its agent (HK-7.7), must then refuse; ``no-gate`` takes the ``kb-gate`` registrations out of Qwen's
hooks; ``claude-channels`` registers the context hook as Claude Code's, whose 8 000 characters beside
a call the leg's entry outgrows, so the render waits in a queue nothing drains for Qwen.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import leg_evidence
import leg_hooks
import leg_knowledge
import leg_machine
import leg_mcp_recorder
import leg_tree
import leg_trust

TOOL = "list_projects"
DEFERRED = re.compile(r"mcp__ai-council__" + TOOL + r"\b")
RULES_TEXT = "AI Council is connected to Qwen Code"
#: How Qwen lists a skill to the model: <skill> <name> ai-council </name> … (0.25.0, measured 2026-11-18).
SKILL_ENTRY = re.compile(r"<name>(?:\\n|\s)*ai-council(?:\\n|\s)*</name>")
QWEN_LINE = re.compile(r"Qwen Code \(.*\): Council installed hooks, mcp, skill, rules")
#: What the run's key is called in Profile > API Keys: a key the leg failed to revoke is told from a
#: person's own by it.
KEY_NAME = "smoke-qwen-leg"
#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"
#: The fixture's folder the model searches first, in a territory (``ledger``) no leg writes knowledge
#: about. A search of a folder, not a read of one file: for a file the context hook asks the base on the
#: agent's behalf and that opens the place (``kb_gate.rs``, step 7), for a folder nothing does.
GATE_SUBJECT = "ledger/src"
GATE_READ = f"grep -rn Entry {GATE_SUBJECT}"
GATE_CALL = "call_g"
#: The gate refusal's opening sentence (``council-hooks/src/hooks/kb_gate.rs::PHRASE``).
GATE_PHRASE = "BLOCKED by the AI Council KB-first gate"
#: The fixture's file the leg writes an entry about, and the model then reads (leg 16za reads it too).
SUBJECT = "reporting/service.py"
CONTEXT_CALL = "call_c"
#: What Qwen 0.25.0 appends to a hook's text it cut past its threshold (``boundToolHookContext``).
CUT = "[hook additional context truncated]"


# --- the stand-in model -------------------------------------------------------------------------


def _council_tool(request: dict) -> str:
    """The name Qwen gave Council's ``list_projects`` in this request's tools, or ''."""
    for tool in request.get("tools", []):
        name = str(tool.get("function", {}).get("name", ""))
        if name.endswith(TOOL) and "council" in name:
            return name
    return ""


def _deferred_tool(request: dict) -> str:
    """Council's list_projects as Qwen names it among deferred tools (0.25.0: by name only, in the
    startup reminder; its schema is fetched with tool_search and it runs through tool_call)."""
    found = DEFERRED.search(json.dumps(request))
    return found.group(0) if found else ""


def _call_of(name: str, arguments: dict, number: int | str, said: str | None = None) -> dict:
    delta: dict[str, object] = {"tool_calls": [{"index": 0, "id": f"call_{number}", "type": "function",
                                                "function": {"name": name, "arguments": json.dumps(arguments)}}]}
    if said:
        delta["content"] = said
    return delta


def _said(term: str, uses: int) -> str | None:
    """The model's own text naming ``term`` ``uses`` times, or none without a term."""
    return " ".join([f"{term} matters here."] * uses) if term and uses else None


def _answer(request: dict, term: str = "") -> dict:
    """Search ``GATE_SUBJECT`` with the shell, read ``SUBJECT`` with it, then call Council's
    list_projects once — directly when it is in the tool list, else the way Qwen offers a deferred
    tool: tool_search ``select:<name>``, then tool_call; then close the turn. Beside the first two
    calls the model names ``term`` in its own words — three times, then three more: six before the
    last call. The turn being written is not always in Qwen's record when its hook runs (measured
    2026-12-10, HK-7.42), so the term is said one turn before the hook that must offer it."""
    answered = sum(1 for m in request.get("messages", []) if m.get("role") == "tool")
    if answered == 0:
        return _call_of("run_shell_command", {"command": GATE_READ}, GATE_CALL.removeprefix("call_"),
                        _said(term, 3))
    if answered == 1:
        return _call_of("run_shell_command", {"command": f"cat {SUBJECT}"}, CONTEXT_CALL.removeprefix("call_"),
                        _said(term, 3))
    answered -= 2
    direct, deferred = _council_tool(request), _deferred_tool(request)
    if direct and answered == 0:
        return _call_of(direct, {}, 1)
    if deferred and answered == 0:
        return _call_of("tool_search", {"query": f"select:{deferred}"}, 1)
    if deferred and answered == 1:
        return _call_of("tool_call", {"name": deferred, "arguments": {}}, 2)
    if answered == 2:
        return _call_of("run_shell_command", {"command": "echo settle"}, 3)
    return {"content": "smoke done"}


def _chunks(delta: dict) -> list[dict]:
    finish = "tool_calls" if "tool_calls" in delta else "stop"
    base = {"id": "chatcmpl-smoke", "object": "chat.completion.chunk", "created": 1, "model": "smoke"}
    return [
        {**base, "choices": [{"index": 0, "delta": {"role": "assistant", **delta}, "finish_reason": None}]},
        {**base, "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
         "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}},
    ]


def _model(record: Path, term: str = "") -> ThreadingHTTPServer:
    record.mkdir(parents=True, exist_ok=True)

    class Model(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — stdlib naming
            body = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
            number = len(list(record.glob("request-*.json"))) + 1
            (record / f"request-{number}.json").write_bytes(body)
            request = json.loads(body or b"{}")
            delta = _answer(request, term)
            if not request.get("stream"):
                message = {"role": "assistant", **{k: v for k, v in delta.items() if k != "tool_calls"}}
                if "tool_calls" in delta:
                    message["tool_calls"] = [{k: v for k, v in c.items() if k != "index"} for c in delta["tool_calls"]]
                answer = {"id": "chatcmpl-smoke", "object": "chat.completion", "created": 1, "model": "smoke",
                          "choices": [{"index": 0, "message": message, "finish_reason": "stop"}]}
                self._send(json.dumps(answer).encode(), "application/json")
                return
            events = "".join(f"data: {json.dumps(c)}\n\n" for c in _chunks(delta)) + "data: [DONE]\n\n"
            self._send(events.encode(), "text/event-stream")

        def _send(self, body: bytes, kind: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# --- the stand ----------------------------------------------------------------------------------


def _call(origin: str, method: str, path: str, token: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{origin}{path}", data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310 — the smoke's own origin
        text = answer.read().decode()
    return json.loads(text) if text else {}


def _mint(origin: str, token: str) -> dict:
    """The run's key, named as the leg in Profile > API Keys (the route reads ``name`` from the query)."""
    return _call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)


def _revoke(origin: str, token: str, key: dict) -> None:
    """Revoke the run's key, asking again while the stand answers 5xx; a key still active is named."""
    for attempt in range(6):
        try:
            _call(origin, "DELETE", f"/api/v1/profile/api-keys/{key['id']}", token)
            return
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 5:
                raise RuntimeError(f"the key {key.get('key_prefix', key['id'])} minted for this run is still "
                                   f"active: revoking it answered {exc.code}") from exc
        time.sleep(5)


def _qwen_sessions(origin: str, token: str, since: float) -> list[dict]:
    """Sessions whose client names Qwen, since ``since``; telemetry lands through a queue, so asked again."""
    deadline = time.monotonic() + 30
    while True:
        sessions = _call(origin, "GET", "/api/v1/telemetry/sessions", token).get("sessions", [])
        found = [s for s in sessions if "qwen" in str(s.get("client_name", "")).lower()
                 and float(s.get("last_activity_at") or 0) >= since]
        if found or time.monotonic() > deadline:
            return found
        time.sleep(2)


# --- the drive ----------------------------------------------------------------------------------


def _plant_qwen(home: Path) -> None:
    qwen = home / ".qwen"
    qwen.mkdir(parents=True, exist_ok=True)
    settings = {"security": {"auth": {"selectedType": "openai"}}, "model": {"name": "smoke"}}
    (qwen / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items() if k not in ("QWEN_HOME", "CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    settings = home / ".qwen" / "settings.json"
    if not settings.is_file():
        return
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(settings)
    elif broken == "no-trust":
        doc = json.loads(settings.read_text())
        doc.get("mcpServers", {}).get("ai-council", {}).pop("trust", None)
        settings.write_text(json.dumps(doc, indent=2) + "\n")
    elif broken == "registration":
        text = settings.read_text()
        settings.write_text(text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program"))
    elif broken == "no-agent":
        settings.write_text(settings.read_text().replace(" --agent qwen-code ", " "))
    elif broken == "no-gate":
        leg_hooks.drop(settings, "kb-gate")
    elif broken == "no-recall":
        leg_hooks.drop(settings, "recall-trigger")
    elif broken == "no-marker":
        leg_hooks.drop(settings, "session-marker")
    elif broken == "claude-channels":
        settings.write_text(settings.read_text().replace(" --agent qwen-code context", " --agent claude-code context"))


#: How many entries the leg writes on ``SUBJECT``: a file's render hands knowledge no more than 12 000
#: characters and no single body past 8 000 (knowledge/note/f722c0bae1304452bf1002dc2aa2b858), so a
#: render past Claude Code's 8 000 beside a call takes two bodies that fit that share together.
ENTRIES = 2


def _materials(marker: str) -> list[dict]:
    """The leg's entries on ``SUBJECT``: Cyrillic, about 4 300 characters each and 8 600 together — past
    the 8 000 Claude Code carries beside a call, within the 24 500 Qwen does. Each ends on a line of its
    own (``<marker>-end-<n>``): only a body handed over whole carries it."""
    line = f"{marker}: проверка ноги 16zr — контекст файла доходит до Qwen Code целиком, рядом с вызовом.\n"
    return [leg_knowledge.material(f"16zr-{n}", "smoke-qwen-leg", SUBJECT, marker, line * 40 + f"{marker}-end-{n}\n")
            for n in range(ENTRIES)]


def _project(origin: str, token: str) -> tuple[str, str, str]:
    """The smoke's analysed project — its id, its tree on this host, its name — or three "" when the
    smoke gave none (``QWEN_LEG_PROJECT_ID``, ``QWEN_LEG_TREE``) or the tree lacks ``GATE_SUBJECT`` or
    ``SUBJECT``."""
    project_id, tree = os.environ.get("QWEN_LEG_PROJECT_ID", ""), os.environ.get("QWEN_LEG_TREE", "")
    fixture = Path(tree) if tree else None
    if not project_id or fixture is None or not (fixture / GATE_SUBJECT).is_dir() or not (fixture / SUBJECT).is_file():
        return "", "", ""
    return project_id, tree, str(_call(origin, "GET", f"/api/v1/projects/{project_id}", token).get("name", ""))


def _argv(qwen: str) -> list[str]:
    """The main run's command: ``--approval-mode yolo`` lets the agent's own shell run (a sandbox only)."""
    return [qwen, "-p", "list the projects", "--approval-mode", "yolo", "--output-format", "json"]


def _run_qwen(argv: list[str], work: Path, home: Path, model_port: int, project: tuple[str, str]) -> int:
    """Qwen in the analysed project's tree, so its shell reads that project's file; the project's name
    reaches the hooks through Qwen's own environment, which its hooks inherit."""
    tree, name = project
    cwd = Path(tree) if tree else work / "cwd"
    cwd.mkdir(exist_ok=True)
    if not tree:  # a working tree for Council's bridge to name, as the project's tree is one
        subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
           "OPENAI_API_KEY": "smoke", "OPENAI_BASE_URL": f"http://127.0.0.1:{model_port}/v1", "OPENAI_MODEL": "smoke",
           "AI_COUNCIL_PROJECT_NAME": name}
    with (work / "qwen.log").open("w") as log:
        return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=log,  # noqa: S603
                              stderr=subprocess.STDOUT, timeout=180, check=False).returncode


def _prepare(origin: str, work: Path, home: Path, key: str) -> tuple[int, str]:
    """Qwen's home with Council installed by the origin's installer, the link ``SMOKE_QWEN_BREAK``
    names broken, and an update notice planted: the install's exit status and the notice."""
    broken = os.environ.get("SMOKE_QWEN_BREAK", "")
    _plant_qwen(home)
    install_rc = 0 if broken == "no-install" else _install(origin, work, home, key)
    _break_registration(home, broken)
    notice = f"smoke-qwen-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return install_rc, notice


def _clients(sessions: list[dict]) -> list[dict]:
    """What the stand recorded of each session the run made: its client's name and version."""
    return [{"client_name": s.get("client_name"), "client_version": s.get("client_version")} for s in sessions]


def _term() -> str:
    """A word the stand-in model says in its own words, made from a fresh id so no run repeats another's."""
    return "Ledger" + "".join(chr(ord("a") + int(c, 16)) for c in uuid.uuid4().hex[:8]).capitalize() + "Window"


def _seed(origin: str, token: str, project_id: str, marker: str, term: str) -> tuple[list[str], str, bool]:
    """The leg's entries in the base: the file's context, and the term recall must name, which the base
    answers only when it can find it. No project means no entries."""
    fqns = [leg_knowledge.seed(origin, token, project_id, entry) for entry in _materials(marker)]
    recall, searchable = leg_knowledge.seed_recall(origin, token, project_id, ("16zr", KEY_NAME), term)
    return fqns, recall, searchable


def drive(origin: str, work: Path) -> dict:
    qwen = os.environ.get("SMOKE_QWEN_BIN") or shutil.which("qwen") or ""
    if not qwen:
        return {"skipped": "Qwen Code is not installed on this machine (npm install -g @qwen-code/qwen-code)"}
    token, home = os.environ["AIC_SESSION_TOKEN"], work / "home"
    marker = f"smoke-qwen-context-{uuid.uuid4().hex[:12]}"
    term = _term()
    minted, model, project_id, fqns, recall, searchable, recorder = (
        _mint(origin, token), _model(work / "model", term), "", [], "", False, None)
    try:
        project_id, tree, name = _project(origin, token)
        fqns, recall, searchable = _seed(origin, token, project_id, marker, term)
        install_rc, notice = _prepare(origin, work, home, minted["raw_key"])
        recorder = leg_mcp_recorder.record_bridge(home / ".qwen" / "settings.json", work / MCP_SEEN)
        # agent_session keeps whole seconds, so the run counts from the start of its second.
        since = float(math.floor(time.time()))
        port = model.server_address[1]
        # A tree the bridge can name. The smoke's analysed fixture is a bare directory on purpose
        # — a `local` project without `.git` is a supported shape — and a folder in no git tree
        # has no identity to send, so `qwen[call-names-the-tree]` could never pass here. The Codex
        # leg has run in such a copy since it was written; this one was red on 2026-12-11/12
        # (tree: '' on every call) against a bridge that behaved as designed.
        copy = leg_tree.git_copy(tree, work / "tree", SUBJECT, "16zr") if tree else ""
        qwen_rc = _run_qwen(_argv(qwen), work, home, port, (copy, name))
        trusted = leg_trust.rerun(work, _argv(qwen), lambda argv, where: _run_qwen(
            argv, where, home, port, (copy, name)))
        sessions = _qwen_sessions(origin, token, since)
    finally:
        model.shutdown()
        if recorder is not None:
            recorder.shutdown()
        _clear(origin, token, (project_id, [*fqns, recall]), (home, minted))
    return _evidence((install_rc, qwen_rc, notice), (marker, fqns, term), (searchable, recall),
                     (sessions, trusted, home, recorder, tree))


def _clear(origin: str, token: str, planted: tuple[str, list[str]], machine: tuple[Path, dict]) -> None:
    """What the run planted, taken back whatever happened: its entries, its computer and its key."""
    project_id, entries = planted
    home, minted = machine
    for fqn in entries:
        leg_knowledge.unseed(origin, token, project_id, fqn)
    leg_machine.forget(origin, token, home)
    _revoke(origin, token, minted)


def _evidence(
    run: tuple[int, int, str],
    entry: tuple[str, list[str], str],
    recollection: tuple[bool, str],
    rest: tuple[list[dict], dict, Path, ThreadingHTTPServer | None, str],
) -> dict:
    """What the run left, as the judge reads it."""
    install_rc, qwen_rc, notice = run
    marker, fqns, term = entry
    searchable, recall = recollection
    sessions, trusted, home, recorder, tree = rest
    return {"break": os.environ.get("SMOKE_QWEN_BREAK", ""), "install_rc": install_rc, "qwen_rc": qwen_rc,
            "notice": notice, "gate_project": tree != "", "context_marker": marker if fqns and all(fqns) else "",
            "recall_term": term if searchable else "",
            "recall_fqn": leg_knowledge.short(recall) if searchable else "",
            "sessions": _clients(sessions), "mcp_recorded": recorder is not None, leg_trust.RUN: trusted,
            "qwen_sessions": leg_mcp_recorder.sessions_named(home, ".qwen/projects/*/chats/*.jsonl")}


# --- the judgement ------------------------------------------------------------------------------


def _tool_messages(requests: list[dict], call_id: str = "") -> list[object]:
    """What the tools answered the model — for ``call_id``, or every call — over all the requests: the
    last request is not always the turn's (Qwen 0.25.0 ends a run with its memory subagent's)."""
    seen: dict[str, object] = {}
    for request in requests:
        for m in request.get("messages", []):
            if m.get("role") == "tool" and (not call_id or m.get("tool_call_id") == call_id):
                seen.setdefault(str(m.get("tool_call_id")), m.get("content"))
    return list(seen.values())


def _tool_answer(requests: list[dict]) -> str:
    """What the tools answered the model: the search, then the call."""
    return json.dumps(_tool_messages(requests))


def _seen(found: bool, why: str) -> str:
    return "ok" if found else why


def _gate(requests: list[dict], on_project: bool) -> str:
    """The verdict on the KB gate: the shell's search of ``GATE_SUBJECT`` came back as its refusal."""
    if not on_project:
        return f"not verified: the smoke gave no analysed project with {GATE_SUBJECT} for the gate to guard"
    answer = json.dumps(_tool_messages(requests, GATE_CALL))
    return _seen(GATE_PHRASE in answer,
                 f"the search of {GATE_SUBJECT} was not refused by the KB gate: {answer[:160]!r}")


def _context(requests: list[dict], marker: str) -> str:
    """The verdict on the file's context: every body of the leg's entries reached the model whole, in
    the read's answer, and Qwen cut nothing of it."""
    if not marker:
        return (f"not verified: the smoke gave no analysed project with {SUBJECT}, "
                "or Council refused the leg's entries about it")
    answer = json.dumps(_tool_messages(requests, CONTEXT_CALL), ensure_ascii=False)
    if CUT in answer:
        return f"Qwen cut the context of {SUBJECT}: {CUT}"
    missing = [n for n in range(ENTRIES) if f"{marker}-end-{n}" not in answer]
    return _seen(not missing, f"the bodies of the leg's entries {missing} on {SUBJECT} did not reach the model "
                              f"whole: {answer[-200:]!r}")


def _recall(requests: list[dict], term: str, fqn: str) -> str:
    """The verdict on recall: the hint naming the leg's term and its entry reached the model, in the
    answer of the read it rides beside (Qwen appends a PreToolUse hook's text to the tool's answer)."""
    if not term:
        return ("not verified: the smoke gave no analysed project, Council refused the leg's recall entry, or "
                "the base did not answer its term in time")
    said = json.dumps(_tool_messages(requests), ensure_ascii=False)
    hinted = f'[Recall] You have used \\"{term}\\"' in said and f'get_knowledge(\\"{fqn}\\")' in said
    return _seen(hinted, f"no hint naming {term} and {fqn} reached the model: the recall hook did not count "
                         "the agent's own words in Qwen's chat record, or said nothing beside the call")


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    names = ("installed", "rules", "skill", "hook", "gate", "context", "recall", "call", "trusted", "named",
             "tree", "attributed")
    if "error" in evidence or "skipped" in evidence:
        return dict.fromkeys(names, evidence.get("error") or evidence.get("skipped"))
    log = (work / "install.log").read_text(errors="replace") if (work / "install.log").is_file() else ""
    requests, trusted = leg_trust.split(work, evidence)
    first = json.dumps(requests[0]) if requests else ""
    answer = _tool_answer(requests)
    return {
        "installed": _seen(evidence["install_rc"] == 0 and bool(QWEN_LINE.search(log)),
                           f"install exit {evidence['install_rc']}; no line naming Qwen Code with all four levels"),
        "rules": _seen(RULES_TEXT in first, "the model's request carries no Council block from QWEN.md"),
        "skill": _seen(bool(SKILL_ENTRY.search(first)), "the model's request lists no ai-council skill"),
        "hook": _seen(bool(evidence["notice"]) and evidence["notice"] in first,
                      "the planted update notice did not reach the model: the hook program did not run"),
        "gate": _gate(requests, bool(evidence.get("gate_project"))),
        "context": _context(requests, evidence.get("context_marker", "")),
        "recall": _recall(requests, evidence.get("recall_term", ""), evidence.get("recall_fqn", "")),
        "call": _seen("<projects" in answer, f"Council's list_projects did not answer the model: {answer[:160]!r}"),
        "trusted": leg_trust.verdict(trusted, _tool_answer),
        "named": _seen(bool(evidence["sessions"]), "no session since the run is recorded with a Qwen client"),
        "tree": leg_mcp_recorder.names_a_tree(work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Qwen Code"),
        "attributed": leg_mcp_recorder.carries_the_session(
            work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Qwen Code", evidence.get("qwen_sessions") or []),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        try:
            evidence = drive(argv[2].rstrip("/"), work)
        except (OSError, RuntimeError, KeyError, ValueError) as exc:
            evidence = {"error": f"the drive stopped: {exc}"}
        leg_evidence.record(work, evidence)
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: qwen_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
