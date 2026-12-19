"""Smoke leg 16zq's two halves: drive real Codex on a fake model, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``),
installs Council into a throwaway HOME with the origin's own ``install-hooks.sh``, plants an
update notice, and runs ``codex exec`` against a stand-in Responses API that records every
request. The model first searches, with its shell (``grep -rn``), a folder of the smoke's analysed
project nothing in the knowledge base is about, without asking the base — the KB gate must refuse it
and its refusal reach the model. It then reads (``cat``) a file about which the leg has written a knowledge entry
larger than Codex carries beside a call — so the ``context`` hook must render for Codex's channel,
in bytes, or Codex cuts the text (``knowledge/note/554010f0332e4c46839d6833220adc27``) — then calls
Council's ``list_projects``, then Council's ``review_supplied_diff`` — a review the project pays for,
which Codex must not start without asking the person (HK-7.28). Codex creates an untracked file in
its private workspace copy before ending the turn, so ``completion-check`` can attribute the write
to this session. Its checklist must reach the model whole within the 10 000 bytes Codex carries in a held
turn's reason, or Codex cuts it in the middle (``knowledge/note/25772a560c844e75988872e0fd76bf60``,
part 4). It then asks the origin's session list for a session the call made. Between Council's MCP
bridge, which Codex starts as its stdio server, and the stand the leg puts a recording proxy
(``leg_mcp_recorder``): a tool call must carry Codex's own session id from its request metadata or
the SessionStart marker, and the tree the bridge was started in (HK-7.43).
Everything lands in ``<work>/evidence.json`` and the files beside it; the key is revoked and the entry
deleted whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok``
or the reason it failed. The leg turns each into its PASS or FAIL line.

What it does not do: let Codex trust the hook. The run passes ``--dangerously-bypass-hook-trust``
— a sandbox only, never on a person's machine. It approves no tool: ``list_projects`` must run under
``approval_policy = "never"`` because Council's tools that only read say so (``readOnlyHint``), as
they must on a person's machine (HK-7.24), and ``review_supplied_diff`` must be refused there because
it does not (it starts the project's reviewer). Its patch names no file, so even a run that let it
through stops in the tool before any reviewer is asked. ``SMOKE_CODEX_BREAK`` breaks one link on
purpose (``no-install``, ``registration``, ``no-agent``, ``no-notice``, ``claude-channels``,
``no-gate``, ``hold-unmeasured``, ``approve``, ``no-marker``) so each promise can be seen red live;
``no-marker`` takes the ``session-marker`` registration out of Codex's hooks to test the fallback
for versions without thread metadata; ``approve`` sets Council's server to
``default_tools_approval_mode = "approve"`` for this run, so the paid review goes through;
``no-agent`` takes ``--agent codex`` out of the registration, and the program, which never guesses
its agent (HK-7.7), must then refuse;
``claude-channels`` registers the context hook as Claude Code's, whose channel is counted in
characters; ``no-gate`` takes the ``kb-gate`` registrations out of Codex's hooks;
``hold-unmeasured`` registers ``completion-check`` as Qwen Code's, whose held turn's reason no cut
was measured on, so the whole checklist is asked for and Codex cuts it.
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
import tomllib
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import leg_context
import leg_evidence
import leg_hooks
import leg_knowledge
import leg_machine
import leg_mcp_recorder
import leg_tree

TOOL_NAMESPACE, TOOL = "mcp__ai_council", "list_projects"
#: A Council tool that starts a model run the project pays for (``ModelRun`` in mcp_tool_profiles.yml).
PAID_TOOL, PAID_CALL = "review_supplied_diff", "call_2"
#: Codex's words when it refuses a tool call nobody approved (0.169.0, ``approval_policy = "never"``).
APPROVAL = "requires approval"
RULES_TEXT = "AI Council is connected to Codex"
SKILL_TEXT = "ai-council/SKILL.md"
CODEX_LINE = re.compile(r"Codex CLI \(.*\): Council installed hooks, mcp, skill, rules")
#: Codex's two names on the stand: the agent its hooks name a session they started with (HK-7.43), and
#: its MCP clientInfo, for a session only the MCP server saw. Claude Code's name is neither.
CODEX_CLIENTS = ("codex", "codex-mcp-client")
#: What the run's key is called in Profile > API Keys: a key the leg failed to revoke is told from a
#: person's own by it.
KEY_NAME = "smoke-codex-leg"
#: The analysed project's file the model reads, the one leg 16za reads (context-delivery-leg.sh).
SUBJECT = "reporting/service.py"
#: The fixture's folder the model searches first, in a territory (``ledger``) no leg writes knowledge
#: about. A search of a folder, not a read of one file: for a file the context hook asks the base on the
#: agent's behalf and that opens the place (``kb_gate.rs``, step 7), for a folder nothing does.
GATE_SUBJECT = "ledger/src"
GATE_READ = f"grep -rn Entry {GATE_SUBJECT}"
GATE_CALL = "call_g"
#: The gate refusal's opening sentence (``council-hooks/src/hooks/kb_gate.rs::PHRASE``).
GATE_PHRASE = "BLOCKED by the AI Council KB-first gate"
#: Codex's own words when it cuts a hook's text (0.169.0).
CUT = re.compile(r"Warning: truncated output|…\d+ tokens truncated…")
#: The opening of the completion checkpoint the hook holds a turn's end with
#: (``council-hooks/src/hooks/completion_check.rs::reason``).
CHECKPOINT_PHRASE = "AI Council completion checkpoint"
#: Codex's words when it hands the model a path to a hook's whole text instead of the text.
SAVED = "Full hook output saved to"
#: What the recording proxy between Council's MCP bridge and the stand writes down.
MCP_SEEN = "mcp-seen.jsonl"
#: The call recall must ride beside: the read of ``SUBJECT``, which the gate lets run.
RECALL_CALL = "call_0"
#: Codex's own name of a session it ran: the id that ends the name of its rollout file.
ROLLOUT_ID = re.compile(r"rollout-.*-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$")


# --- the stand-in model -------------------------------------------------------------------------


def _said(term: str, uses: int) -> dict | None:
    """The model's own text naming ``term`` ``uses`` times, or none without a term."""
    if not term or uses == 0:
        return None
    return {"type": "message", "id": "msg_said", "role": "assistant",
            "content": [{"type": "output_text", "text": " ".join([f"{term} matters here."] * uses)}]}


def _answer(request: dict, term: str = "") -> list[dict]:
    """The shell searching a folder the gate must refuse, then reading the project's file, then
    Council's reading tool, its paid one, a workspace write, then a message. Beside the first
    two calls the model names ``term`` in its own words — three times, twice: five before the read,
    recall's threshold, which the refused search never spends."""
    answered = sum(isinstance(i, dict) and i.get("type") == "function_call_output" for i in request.get("input", []))
    said = _said(term, (3, 2, 0, 0)[min(answered, 3)])
    if answered == 0:
        item = {"type": "function_call", "id": "fc_g", "call_id": GATE_CALL, "name": "exec_command",
                "arguments": json.dumps({"cmd": GATE_READ})}
    elif answered == 1:
        item = {"type": "function_call", "id": "fc_0", "call_id": "call_0", "name": "exec_command",
                "arguments": json.dumps({"cmd": f"cat {SUBJECT}"})}
    elif answered == 2:
        item = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "namespace": TOOL_NAMESPACE,
                "name": TOOL, "arguments": "{}"}
    elif answered == 3:
        item = {"type": "function_call", "id": "fc_2", "call_id": PAID_CALL, "namespace": TOOL_NAMESPACE,
                "name": PAID_TOOL, "arguments": json.dumps({"project": "smoke", "patch": "no file headers"})}
    elif answered == 4:
        item = {"type": "function_call", "id": "fc_write", "call_id": "call_write", "name": "exec_command",
                "arguments": json.dumps({"cmd": "echo 'Written by Codex' > smoke-codex-written.md"})}
    else:
        item = {"type": "message", "role": "assistant", "id": "msg_1",
                "content": [{"type": "output_text", "text": "done"}]}
    return [part for part in (said, item) if part is not None]


def _events(items: list[dict]) -> list[dict]:
    usage = {"input_tokens": 1, "input_tokens_details": None, "output_tokens": 1,
             "output_tokens_details": None, "total_tokens": 2}
    events = [{"type": "response.created", "response": {"id": "resp_smoke"}}]
    for index, item in enumerate(items):
        events.append({"type": "response.output_item.added", "output_index": index, "item": item})
        events.append({"type": "response.output_item.done", "output_index": index, "item": item})
    events.append({"type": "response.completed", "response": {"id": "resp_smoke", "usage": usage}})
    return events


def _model(record: Path, term: str = "") -> ThreadingHTTPServer:
    record.mkdir(parents=True, exist_ok=True)

    class Model(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            body = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
            number = len(list(record.glob("request-*.json"))) + 1
            (record / f"request-{number}.json").write_bytes(body)
            items = _answer(json.loads(body or b"{}"), term)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in _events(items):
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's own parameter name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# --- the origin ---------------------------------------------------------------------------------


def _call(origin: str, method: str, path: str, token: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{origin}{path}", data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310 — the smoke's own origin
        text = answer.read().decode()
    return json.loads(text) if text else {}


def _mint(origin: str, token: str) -> dict:
    """The run's key, named as the leg in Profile > API Keys. The route reads `name` from the query
    string (`api_gateway/routes/profile.py::create_api_key`); a name in the body is dropped."""
    return _call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)


def _revoke(origin: str, token: str, key: dict) -> None:
    """Revoke the run's key, asking again while the stand answers 5xx (a service restarting under
    the run); a key still active after that is named in the error rather than left behind silently."""
    for attempt in range(6):
        try:
            _call(origin, "DELETE", f"/api/v1/profile/api-keys/{key['id']}", token)
            return
        except urllib.error.HTTPError as exc:
            if exc.code < 500 or attempt == 5:
                raise RuntimeError(f"the key {key.get('key_prefix', key['id'])} minted for this run is still "
                                   f"active: revoking it answered {exc.code}") from exc
        time.sleep(5)


def _material(marker: str) -> dict:
    """The leg's entry on ``SUBJECT``: Cyrillic, about 6 000 characters and 12 000 bytes — within what
    Claude Code carries beside a call, past what Codex does."""
    line = f"{marker}: проверка ноги 16zq — контекст файла доходит до Codex целиком, без обрезки посередине.\n"
    return leg_knowledge.material("16zq", "smoke-codex-leg", SUBJECT, marker, line * 60)


def _codex_sessions(origin: str, token: str, since: float) -> list[dict]:
    """Sessions recorded as Codex since ``since``, read as the MCP Live page reads them. Telemetry
    lands after the call, through a queue, so the list is asked again for up to 30 seconds."""
    deadline = time.monotonic() + 30
    while True:
        sessions = _call(origin, "GET", "/api/v1/telemetry/sessions", token).get("sessions", [])
        found = [s for s in sessions if s.get("client_name") in CODEX_CLIENTS
                 and float(s.get("last_activity_at") or 0) >= since]
        if found or time.monotonic() > deadline:
            return found
        time.sleep(2)


# --- the drive ----------------------------------------------------------------------------------


def _plant_codex(home: Path, model_port: int) -> None:
    codex = home / ".codex"
    codex.mkdir(parents=True, exist_ok=True)
    (codex / "config.toml").write_text(
        'model = "smoke"\nmodel_provider = "fake"\napproval_policy = "never"\nsandbox_mode = "workspace-write"\n\n'
        f'[model_providers.fake]\nname = "fake"\nbase_url = "http://127.0.0.1:{model_port}/v1"\n'
        'wire_api = "responses"\nenv_key = "FAKE_KEY"\n', encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items() if k not in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    hooks = home / ".codex" / "hooks.json"
    if not hooks.is_file():
        return
    if broken == "registration":
        hooks.write_text(hooks.read_text().replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program"))
    elif broken == "no-agent":
        hooks.write_text(hooks.read_text().replace(" --agent codex ", " "))
    elif broken == "claude-channels":
        hooks.write_text(hooks.read_text().replace(" --agent codex context", " --agent claude-code context"))
    elif broken == "no-gate":
        leg_hooks.drop(hooks, "kb-gate")
    elif broken == "no-recall":
        leg_hooks.drop(hooks, "recall-trigger")
    elif broken == "no-marker":
        leg_hooks.drop(hooks, "session-marker")
    elif broken == "hold-unmeasured":
        hooks.write_text(hooks.read_text().replace(" --agent codex completion-check",
                                                   " --agent qwen-code completion-check"))


def _run_codex(codex: str, work: Path, home: Path, project: tuple[str, str]) -> int:
    """Codex in the analysed project's tree, so its shell reads that project's file; the project's name
    reaches the hooks through Codex's own environment, which its hooks inherit."""
    tree, name = project
    cwd = Path(tree) if tree else work / "cwd"
    if not tree:
        # A tree of its own all the same, so the bridge Codex starts here has one to name.
        cwd.mkdir(exist_ok=True)
        subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    cwd.mkdir(exist_ok=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "FAKE_KEY": "smoke", "TERM": "dumb",
           "AI_COUNCIL_PROJECT_NAME": name}
    argv = [codex, "exec", "--skip-git-repo-check", "--color=never", "--dangerously-bypass-hook-trust"]
    if os.environ.get("SMOKE_CODEX_BREAK", "") == "approve":
        argv += ["-c", 'mcp_servers.ai-council.default_tools_approval_mode="approve"']
    argv.append("list the projects")
    with (work / "codex.log").open("w") as log:
        return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=log,  # noqa: S603
                              stderr=subprocess.STDOUT, timeout=180, check=False).returncode


def _project(origin: str, token: str) -> tuple[str, str, str]:
    """The smoke's analysed project — its id, its tree on this host, its name — or three "" when the
    smoke gave none (``CODEX_LEG_PROJECT_ID``, ``CODEX_LEG_TREE``) or the tree lacks ``SUBJECT``."""
    project_id, tree = leg_tree.analysed("CODEX_LEG", SUBJECT)
    if not project_id:
        return "", "", ""
    return project_id, tree, str(_call(origin, "GET", f"/api/v1/projects/{project_id}", token).get("name", ""))


def _record_mcp(home: Path, work: Path) -> ThreadingHTTPServer | None:
    """A recording proxy between Codex's Council bridge and the stand, the bridge's registration pointed at
    it; None when the install registered no bridge address in Codex's ``config.toml``."""
    config = home / ".codex" / "config.toml"
    try:
        server = tomllib.loads(config.read_text(encoding="utf-8"))["mcp_servers"]["ai-council"]
        upstream = str(server["env"]["AI_COUNCIL_MCP_URL"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    recorder = leg_mcp_recorder.start(upstream, work / MCP_SEEN)
    if not leg_mcp_recorder.point_toml(config, f"http://127.0.0.1:{recorder.server_address[1]}/mcp"):
        recorder.shutdown()
        return None
    return recorder


def _sessions(home: Path) -> list[str]:
    """Codex's own names of the sessions it ran, read off its rollout files."""
    rollouts = (home / ".codex" / "sessions").rglob("rollout-*.jsonl")
    return sorted({found.group(1) for path in rollouts if (found := ROLLOUT_ID.search(path.name))})


def _prepare(
    origin: str, work: Path, home: Path, key: str, model_port: int,
) -> tuple[int, str, ThreadingHTTPServer | None]:
    """Codex's home with Council installed by the origin's installer, the link ``SMOKE_CODEX_BREAK``
    names broken, an update notice planted and the bridge's calls recorded: the install's exit status,
    the notice and the recorder."""
    broken = os.environ.get("SMOKE_CODEX_BREAK", "")
    _plant_codex(home, model_port)
    install_rc = 0 if broken == "no-install" else _install(origin, work, home, key)
    _break_registration(home, broken)
    notice = f"smoke-codex-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return install_rc, notice, _record_mcp(home, work)


def _term() -> str:
    """A word the stand-in model says in its own words, made from a fresh id so no run repeats another's."""
    return "Ledger" + "".join(chr(ord("a") + int(c, 16)) for c in uuid.uuid4().hex[:8]).capitalize() + "Window"


def _seed(origin: str, token: str, project_id: str, marker: str, term: str) -> tuple[str, str, bool]:
    """The leg's entries in the base: the file's context, and the term recall must name, which the base
    answers only when it can find it. No project means no entries."""
    fqn = leg_knowledge.seed(origin, token, project_id, _material(marker))
    recall, searchable = leg_knowledge.seed_recall(origin, token, project_id, ("16zq", KEY_NAME), term)
    return fqn, recall, searchable


def _evidence(
    installed: tuple[int, int, str],
    entry: tuple[str, str, str],
    recollection: tuple[bool, str],
    run: tuple[list[dict], Path, ThreadingHTTPServer | None],
) -> dict:
    """What the run left, as the judge reads it."""
    install_rc, codex_rc, notice = installed
    marker, fqn, term = entry
    searchable, recall = recollection
    sessions, home, recorder = run
    return {"break": os.environ.get("SMOKE_CODEX_BREAK", ""), "install_rc": install_rc, "codex_rc": codex_rc,
            "notice": notice, "context_marker": marker if fqn else "",
            "recall_term": term if searchable else "",
            "recall_fqn": leg_knowledge.short(recall) if searchable else "",
            "sessions": [{"client_name": s.get("client_name"), "client_version": s.get("client_version")}
                         for s in sessions],
            "codex_sessions": _sessions(home), "mcp_recorded": recorder is not None}


def drive(origin: str, work: Path) -> dict:
    codex = os.environ.get("SMOKE_CODEX_BIN") or shutil.which("codex") or ""
    if not codex:
        return {"skipped": "codex is not installed on this machine (npm install -g @openai/codex)"}
    token, home = os.environ["AIC_SESSION_TOKEN"], work / "home"
    marker = f"smoke-codex-context-{uuid.uuid4().hex[:12]}"
    term = _term()
    minted, model, project_id, fqn, recall, searchable, recorder = (
        _mint(origin, token), _model(work / "model", term), "", "", "", False, None)
    try:
        project_id, tree, name = _project(origin, token)
        fqn, recall, searchable = _seed(origin, token, project_id, marker, term)
        install_rc, notice, recorder = _prepare(origin, work, home, minted["raw_key"], model.server_address[1])
        # agent_session keeps whole seconds, so the run counts from the start of its second: a call
        # in the same second as `since` read back as before it, and the leg missed its own session.
        since = float(math.floor(time.time()))
        copy = leg_tree.git_copy(tree, work / "tree", SUBJECT, "16zq") if fqn else ""
        codex_rc = _run_codex(codex, work, home, (copy, name))
        sessions = _codex_sessions(origin, token, since)
    finally:
        model.shutdown()
        if recorder is not None:
            recorder.shutdown()
        for entry in (fqn, recall):
            leg_knowledge.unseed(origin, token, project_id, entry)
        leg_machine.forget(origin, token, home)
        _revoke(origin, token, minted)
    return _evidence((install_rc, codex_rc, notice), (marker, fqn, term), (searchable, recall),
                     (sessions, home, recorder))


# --- the judgement ------------------------------------------------------------------------------


def _requests(work: Path) -> list[str]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [p.read_text(encoding="utf-8", errors="replace") for p in files]


def _output_of(requests: list[str], call_id: str) -> str:
    """What the model was handed back for its call ``call_id``."""
    for text in requests:
        for item in json.loads(text).get("input", []):
            if isinstance(item, dict) and item.get("type") == "function_call_output" \
                    and item.get("call_id") == call_id:
                return json.dumps(item.get("output"))
    return ""


def _gate(requests: list[str], marker: str) -> str:
    """The verdict on the KB gate: the search of ``GATE_SUBJECT`` came back to the model as its refusal."""
    if not marker:
        return f"not verified: the smoke gave no analysed project with {GATE_SUBJECT} for the gate to guard"
    output = _output_of(requests, GATE_CALL)
    return _seen(GATE_PHRASE in output,
                 f"the search of {GATE_SUBJECT} was not refused by the KB gate: {output[:160]!r}")


def _context(requests: list[str], marker: str) -> str:
    """The verdict on the file's context: the leg's entry reached the model, and Codex cut nothing."""
    if not marker:
        return (f"not verified: the smoke gave no analysed project with {SUBJECT}, "
                "or Council refused the leg's entry about it")
    texts = [part.get("text", "") for text in requests for item in json.loads(text).get("input", [])
             if isinstance(item, dict) and item.get("role") == "developer"
             for part in item.get("content", []) or [] if isinstance(part, dict)]
    carried = [text for text in texts if marker in text]
    if not carried:
        return f"the leg's entry on {SUBJECT} never reached the model: the context hook did not deliver it"
    cuts = [found.group(0) for text in carried if (found := CUT.search(text))]
    return _seen(not cuts, f"Codex cut the context of {SUBJECT}: {cuts[0] if cuts else ''}")


def _texts_of(requests: list[str], role: str) -> list[str]:
    """The text parts of every message of ``role`` the model was sent."""
    return [part.get("text", "") for text in requests for item in json.loads(text).get("input", [])
            if isinstance(item, dict) and item.get("role") == role
            for part in item.get("content", []) or [] if isinstance(part, dict)]


def _checkpoint(requests: list[str], marker: str) -> str:
    """The verdict on the end of the turn: the completion checkpoint held it, and reached the model
    whole — no cut, no path to a file in its place."""
    if not marker:
        return "not verified: the smoke gave no analysed project to change a file in"
    held = [text for text in _texts_of(requests, "user") if CHECKPOINT_PHRASE in text]
    if not held:
        return "the completion checkpoint never reached the model: the end of the turn was not held"
    cuts = [found.group(0) for text in held if (found := CUT.search(text))]
    saved = [text for text in held if SAVED in text]
    return _seen(not cuts and not saved,
                 f"Codex cut the completion checkpoint: {cuts[0] if cuts else SAVED}")


def _paid(requests: list[str]) -> str:
    """The verdict on the paid review: Codex refused it rather than running it unasked."""
    output = _output_of(requests, PAID_CALL)
    if not output:
        return f"the model's call of {PAID_TOOL} never came back to it"
    return _seen(APPROVAL in output, f"Codex ran {PAID_TOOL} without asking the person: {output[:160]!r}")


def _attributed(work: Path, evidence: dict) -> str:
    """Check that the tool call names its Codex thread and checkout (HK-7.43)."""
    if not evidence.get("mcp_recorded"):
        return "the install registered no address of Council's MCP bridge in Codex's config.toml"
    sessions = set(evidence.get("codex_sessions") or [])
    calls = [row for row in leg_mcp_recorder.rows(work / MCP_SEEN) if row.get("method") == "tools/call"]
    named = [
        row for row in calls if row.get("session") in sessions and row.get("tree") and _names_thread(row)
    ]
    return _seen(bool(named), f"no tools/call of Council's bridge named Codex's session {sorted(sessions)} "
                              f"from its thread metadata or hook marker and a tree: {calls[:3]!r}")


def _names_thread(row: dict) -> bool:
    thread = row.get("thread")
    if thread:
        return row.get("source") == "spawner" and row.get("session") == thread
    return row.get("source") == "hook"


def _recall(requests: list[str], term: str, fqn: str) -> str:
    """The verdict on recall: the hint naming the leg's term and its entry reached the model. What a
    PreToolUse hook says arrives as a message of the next request, so every string of every request is read."""
    if not term:
        return ("not verified: the smoke gave no analysed project, Council refused the leg's recall entry, or "
                "the base did not answer its term in time")
    said = leg_context.text([json.loads(text) for text in requests])
    hinted = f'[Recall] You have used "{term}"' in said and f'get_knowledge("{fqn}")' in said
    return _seen(hinted, f"no hint naming {term} and {fqn} reached the model: the recall hook did not count "
                         "the agent's own words in Codex's rollout, or said nothing beside the call")


def _seen(found: bool, why: str) -> str:
    return "ok" if found else why


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "rules", "skill", "hook", "gate", "context", "recall", "checkpoint",
                              "call", "paid", "named", "attributed"), evidence["error"])
    log = (work / "install.log").read_text(errors="replace") if (work / "install.log").is_file() else ""
    requests = _requests(work)
    first = requests[0] if requests else ""
    answer = _output_of(requests, "call_1")
    return {
        "installed": _seen(evidence["install_rc"] == 0 and bool(CODEX_LINE.search(log)),
                           f"install exit {evidence['install_rc']}; no line naming Codex with all four levels"),
        "rules": _seen(RULES_TEXT in first, "the model's request carries no Council block from AGENTS.md"),
        "skill": _seen(SKILL_TEXT in first, "the model's request lists no ai-council skill"),
        "hook": _seen(bool(evidence["notice"]) and evidence["notice"] in first,
                      "the planted update notice did not reach the model: the hook program did not run"),
        "gate": _gate(requests, evidence.get("context_marker", "")),
        "context": _context(requests, evidence.get("context_marker", "")),
        "recall": _recall(requests, evidence.get("recall_term", ""), evidence.get("recall_fqn", "")),
        "checkpoint": _checkpoint(requests, evidence.get("context_marker", "")),
        "call": _seen("<projects" in answer, f"Council's list_projects did not answer the model: {answer[:160]!r}"),
        "paid": _paid(requests),
        "named": _seen(bool(evidence["sessions"]),
                       f"no session since the run is recorded as Codex ({' or '.join(CODEX_CLIENTS)})"),
        "attributed": _attributed(work, evidence),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: codex_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
