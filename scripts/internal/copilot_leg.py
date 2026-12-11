"""Smoke leg 16zzb: drive real GitHub Copilot CLI on a fake OpenAI-compatible model, and judge what it left.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), plants Copilot
CLI's own state in a throwaway HOME (``~/.copilot/config.json`` — what the installer finds it by), installs
Council there with the origin's own ``install-hooks.sh``, plants an update notice, and runs ``copilot -p``
offline (``COPILOT_OFFLINE``) in a git copy of the smoke's analysed project against the stand-in, which
records every request (``hermes_leg._model``, reached as Copilot's own model provider,
``COPILOT_PROVIDER_BASE_URL``). The stand-in first searches, with Copilot's shell, a folder of that project
the knowledge base knows nothing about, without asking the base — the KB gate must refuse it and its
refusal reach the model — then reads ``reporting/service.py`` of that project with Copilot's ``view``: the
leg wrote entries about that file, and the context hook must hand their bodies to the model whole beside
the call — then calls Council's ``list_projects`` by the name Copilot lists it under
(``ai-council-list_projects``), then runs a shell command with no path, then answers in text. Beside its
calls the stand-in names a term of the run (``Ledger<letters>Window``) in its own words five times before
that last call; the leg wrote an entry about the term on a file the model never reads and waited until the
base answers the term, and the recall hook must name that entry beside the last call (HK-7.37 part 2c).
Copilot hands a prompt hook's top-level ``additionalContext`` to the model in the user's message, so the
update notice must reach the model there. Copilot loads Council's skill (``~/.copilot/skills``) and its
block in ``~/.copilot/copilot-instructions.md`` by itself; the judge holds both to the model's requests.
After the run the drive waits for the self-update hook's status: the session's start checks the install
against the origin it was just taken from, so the verdict is known in advance — ``up-to-date``.
Everything lands in ``<work>/evidence.json`` and the files beside it, and the key is revoked whatever
happened.

Between Council's MCP bridge and the stand the leg puts a recording proxy (``leg_mcp_recorder``: the
installed registration's address is pointed at it): the model's call must reach Council carrying Copilot's own
session id — the name of its record's directory — from the marker the ``session-marker`` hook wrote for
Copilot's process (HK-7.37 part 2d).

The window's first call the hooks see is refused by ``deliver-to-agent``, which hands the project's rulebook
over in that refusal; the stand-in then sends the same call again under ``<id>r``, as the refusal says to,
and Copilot's own record must confirm the hand-over, or the hook hands it over again on a later call
(HK-7.37 part 2b).

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

Copilot CLI is the program ``SMOKE_COPILOT_BIN`` names, else ``copilot`` on PATH; without one the leg says
so and verifies nothing. ``SMOKE_COPILOT_BREAK`` breaks one link on purpose (``no-install``,
``registration``, ``no-agent``, ``no-notice``, ``no-gate``, ``no-context``, ``no-deliver``, ``no-recall``,
``no-marker``) so each promise can be seen red live; ``no-gate``, ``no-context``, ``no-deliver``, ``no-recall``
and ``no-marker`` take the ``kb-gate``, the ``context``, the ``deliver-to-agent``, the ``recall-trigger`` or the
``session-marker`` registrations out of Copilot's hooks.

What it does not do: skip Copilot's approval prompts. ``copilot -p`` refuses a call of Council's tools
when no one can approve it, and Copilot has no setting that trusts a server for good (measured on
1.0.118, HK-7.35); the installer tells the person to add ``--allow-tool=ai-council`` to such a run, and
the leg runs exactly that — no ``--allow-all-tools``, so the agent's own tools stay as guarded as a
person's. The search needs no flag: ``copilot -p`` runs a reading shell command like it without asking
(measured on 1.0.118, HK-7.37 — with ``kb-gate`` taken out the search ran), so only the gate refuses it,
and the judge requires the gate's own words — Copilot refuses a call whose hook failed in words of its
own. Nor sign in: the model is the stand-in; the skill is judged by its description, as Copilot lists a
skill by name and description with no path, and no other agent's skill place is planted.
"""
from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

import hermes_leg
import leg_context
import leg_evidence
import leg_hooks
import leg_knowledge
import leg_machine
import leg_mcp_recorder
import leg_tree

REPORTED = re.compile(r"(?m)^\s*- GitHub Copilot CLI \(.*\): Council installed hooks, mcp, skill, rules")
#: What the installer tells the person a run with no one to approve needs, and what the leg runs with.
ALLOW_COUNCIL = "--allow-tool=ai-council"
KEY_NAME = "smoke-copilot-leg"
RULES_NAME = "GitHub Copilot CLI"
MODEL = "smoke-model"
PROMPT = "list the projects"
#: The fixture's folder the model searches first, in a territory (``ledger``) no leg writes knowledge
#: about. A search of a folder, not a read of one file: for a file the context hook asks the base on the
#: agent's behalf and that opens the place (``kb_gate.rs``, step 7), for a folder nothing does.
GATE_SUBJECT = "ledger/src"
GATE_READ = f"grep -rn Entry {GATE_SUBJECT}"
GATE_CALL = "call_g"
#: The gate refusal's opening sentence (``council-hooks/src/hooks/kb_gate.rs::PHRASE``).
GATE_PHRASE = "BLOCKED by the AI Council KB-first gate"
#: The analysed project's file the model reads with ``view``, the one legs 16za, 16zq, 16zr and 16zzh read.
SUBJECT = "reporting/service.py"
READ_CALL = "call_v"
#: How many entries the leg writes on ``SUBJECT``: two bodies of about 4 300 characters, 8 600 together —
#: past the 8 000 Claude Code carries beside a call, within what Copilot does and within the 12 000 a file's
#: render gives knowledge bodies (``mcp_server/hook_delivery/file_context.py``), past which a body is named.
ENTRIES = 2
#: The sentence a hand-over's refusal is recognised by (``council-hooks/src/drain.rs::PHRASE``), and the
#: words that say the text before them is the project's whole rulebook (``drain::what_it_is``).
HANDOVER = "was not run yet — this session is receiving"
WHOLE_RULEBOOK = "That text is the project's own rulebook, delivered whole"
#: How often the stand-in sends one call again after a hand-over: a hook that hands over on every call
#: must not hold the run forever.
AGAIN_MAX = 2
#: The call recall must ride beside: a shell call with no path, which the gate does not hold.
RECALL_CALL = "call_e"
BREAKS = {"no-gate": "kb-gate", "no-context": "context", "no-deliver": "deliver-to-agent",
          "no-recall": "recall-trigger", "no-marker": "session-marker"}
#: Where the leg's recording proxy writes what each request of Council's MCP bridge said about its session.
MCP_SEEN = "mcp-seen.jsonl"


def _tool_call(call_id: str, name: str, arguments: dict, said: str | None = None) -> dict:
    """One call, with ``said`` as the model's own text beside it."""
    return {"role": "assistant", "content": said, "tool_calls": [{
        "id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def _first_id(call_id: str) -> str:
    """The id a call was first sent under: the stand-in sends a handed-over call again as ``<id>r``."""
    return call_id.rstrip("r")


def _again(messages: list[dict]) -> dict | None:
    """The last call sent again under ``<id>r`` when its answer was a hand-over, as the refusal says to."""
    answers = [message for message in messages if message.get("role") == "tool"]
    if not answers or HANDOVER not in "".join(leg_context.strings(answers[-1].get("content"))):
        return None
    call_id = answers[-1].get("tool_call_id", "")
    if len(call_id) - len(_first_id(call_id)) >= AGAIN_MAX:
        return None
    sent = next(call for message in messages for call in message.get("tool_calls") or [] if call["id"] == call_id)
    return {"role": "assistant", "content": None, "tool_calls": [{**sent, "id": call_id + "r"}]}


def _said(term: str, uses: int) -> str | None:
    """The model's own text naming ``term`` ``uses`` times, or none without a term."""
    return " ".join([f"{term} matters here."] * uses) if term else None


def _answer(body: dict, term: str = "") -> dict:
    """The shell searching a folder the gate must refuse, then ``view`` of ``SUBJECT``, then Council's
    tool by the name Copilot lists, then a shell call with no path, then text: one step per call answered,
    a call handed over sent again. Beside its calls the model names ``term`` in its own words — twice,
    twice, once, once: five times before the last call, recall's threshold."""
    if not body.get("tools"):
        return {"role": "assistant", "content": "smoke"}
    messages = body.get("messages", [])
    again = _again(messages)
    if again is not None:
        return again
    answered = len({_first_id(m.get("tool_call_id", "")) for m in messages if m.get("role") == "tool"})
    if answered == 0:
        return _tool_call(GATE_CALL, "bash", {"command": GATE_READ, "description": "search the ledger"},
                          _said(term, 2))
    if answered == 1:
        return _tool_call(READ_CALL, "view", {"path": SUBJECT}, _said(term, 2))
    council = next((name for name in hermes_leg._tool_names(body) if name.endswith("list_projects")), "")
    if answered == 2 and council:
        return _tool_call("call_0", council, {}, _said(term, 1))
    if answered == 3:
        return _tool_call(RECALL_CALL, "bash", {"command": "echo recall", "description": "say"}, _said(term, 1))
    return {"role": "assistant", "content": "done"}


def _plant(home: Path) -> None:
    """Copilot CLI's own state, as a person's machine has it after a first run."""
    config = home / ".copilot" / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("{}\n", encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "COPILOT_HOME", "XDG_CONFIG_HOME")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    hooks = home / ".copilot" / "hooks" / "ai-council.json"
    if broken not in ("registration", "no-agent", *BREAKS) or not hooks.is_file():
        return
    if broken in BREAKS:
        leg_hooks.drop(hooks, BREAKS[broken])
        return
    text = hooks.read_text(encoding="utf-8")
    if broken == "registration":
        text = text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
    else:
        text = text.replace(" --agent copilot-cli ", " ")
    hooks.write_text(text, encoding="utf-8")


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-copilot-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


def _record_mcp(home: Path, work: Path) -> ThreadingHTTPServer | None:
    """A recording proxy between Copilot's Council bridge and the stand, the bridge's registration pointed
    at it; None when the install registered no bridge address (nothing is recorded then)."""
    config = home / ".copilot" / "mcp-config.json"
    upstream = ""
    try:
        upstream = str(json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["ai-council"]["env"]
                       ["AI_COUNCIL_MCP_URL"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    recorder = leg_mcp_recorder.start(upstream, work / MCP_SEEN)
    leg_mcp_recorder.point(config, "ai-council", f"http://127.0.0.1:{recorder.server_address[1]}/mcp")
    return recorder


def _prepare(
    origin: str, work: Path, home: Path, key: str, broken: str,
) -> tuple[int, str, ThreadingHTTPServer | None]:
    """Council installed in Copilot's HOME and broken as the run asks, the update notice planted, and the
    recording proxy before the bridge: the installer's exit, the notice, the proxy."""
    _plant(home)
    install_rc = 0 if broken == "no-install" else _install(origin, work, home, key)
    _break_registration(home, broken)
    return install_rc, _plant_notice(home, broken), _record_mcp(home, work)


def _sessions(home: Path) -> list[str]:
    """Copilot's own names of the sessions it ran: its record's directories (``session-state/<id>``), not
    its own bookkeeping beside them (``.session-operation-locks``)."""
    state = home / ".copilot" / "session-state"
    if not state.is_dir():
        return []
    return sorted(p.name for p in state.iterdir() if p.is_dir() and not p.name.startswith("."))


def _project(origin: str, token: str, work: Path) -> tuple[str, str, str]:
    """The smoke's analysed project — its id, a git copy of its tree, its name — or three "" when the
    smoke gave none (``COPILOT_LEG_PROJECT_ID``, ``COPILOT_LEG_TREE``) or its tree lacks ``GATE_SUBJECT``
    or ``SUBJECT``."""
    project_id, tree = leg_tree.analysed("COPILOT_LEG", f"{GATE_SUBJECT}/entry.rs")
    if not project_id or not (Path(tree) / SUBJECT).is_file():
        return "", "", ""
    name = str(hermes_leg._call(origin, "GET", f"/api/v1/projects/{project_id}", token).get("name", ""))
    return project_id, leg_tree.git_copy(tree, work / "tree", f"{GATE_SUBJECT}/entry.rs", "16zzb"), name


def _materials(marker: str) -> list[dict]:
    """The leg's entries on ``SUBJECT``: Cyrillic, each ending on a line of its own (``<marker>-end-<n>``)
    that only a body handed over whole carries."""
    line = f"{marker}: проверка ноги 16zzb — контекст файла доходит до Copilot целиком, рядом с вызовом.\n"
    return [leg_knowledge.material(f"16zzb-{n}", "smoke-copilot-leg", SUBJECT, marker,
                                   line * 44 + f"{marker}-end-{n}\n") for n in range(ENTRIES)]


def _run_copilot(copilot: str, work: Path, home: Path, port: int, project: tuple[str, str]) -> int:
    """Copilot in the analysed project's copy, so its shell searches that project; the project's name
    reaches the hooks through Copilot's own environment, which its hooks inherit."""
    tree, name = project
    cwd = Path(tree) if tree else work / "cwd"
    cwd.mkdir(exist_ok=True)
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
           "COPILOT_OFFLINE": "true", "COPILOT_AUTO_UPDATE": "false", "COPILOT_MODEL": MODEL,
           "COPILOT_PROVIDER_BASE_URL": f"http://127.0.0.1:{port}/v1", "COPILOT_PROVIDER_API_KEY": "smoke",
           "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log"), "AI_COUNCIL_PROJECT_NAME": name}
    argv = [copilot, "-p", PROMPT, ALLOW_COUNCIL, "--no-auto-update"]
    with (work / "copilot.out").open("w") as out, (work / "copilot.log").open("w") as log:
        return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=300, check=False).returncode


def drive(origin: str, work: Path) -> dict:
    copilot = os.environ.get("SMOKE_COPILOT_BIN") or shutil.which("copilot") or ""
    if not copilot:
        return {"skipped": "copilot is not on this machine (SMOKE_COPILOT_BIN)"}
    broken, token, home = os.environ.get("SMOKE_COPILOT_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    marker = f"smoke-copilot-context-{uuid.uuid4().hex[:12]}"
    term = "Ledger" + "".join(chr(ord("a") + int(c, 16)) for c in uuid.uuid4().hex[:8]).capitalize() + "Window"
    model = hermes_leg._model(work / "model", functools.partial(_answer, term=term))
    project_id, fqns, tree, recall, searchable, recorder = "", [], "", "", False, None
    try:
        install_rc, notice, recorder = _prepare(origin, work, home, minted["raw_key"], broken)
        project_id, tree, name = _project(origin, token, work)
        fqns = [leg_knowledge.seed(origin, token, project_id, entry) for entry in _materials(marker)]
        recall, searchable = leg_knowledge.seed_recall(origin, token, project_id, ("16zzb", KEY_NAME), term)
        copilot_rc = _run_copilot(copilot, work, home, model.server_address[1], (tree, name))
        self_update = hermes_leg.self_update_status(home)
    finally:
        model.shutdown()
        if recorder is not None:
            recorder.shutdown()
        for fqn in [*fqns, recall]:
            leg_knowledge.unseed(origin, token, project_id, fqn)
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": hermes_leg._version(copilot), "install_rc": install_rc,
            "copilot_rc": copilot_rc, "notice": notice, "self_update": self_update, "gate_project": tree != "",
            "context_marker": marker if fqns and all(fqns) else "",
            "recall_term": term if searchable else "", "recall_fqn": leg_knowledge.short(recall) if searchable else "",
            "sessions": _sessions(home), "mcp_recorded": recorder is not None}


def _requests(work: Path) -> list[dict]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}") for p in files]


def _said_by(requests: list[dict], role: str) -> list[str]:
    """Every string of the requests' messages of ``role``."""
    return [text for body in requests for message in body.get("messages", []) if message.get("role") == role
            for text in leg_context.strings(message.get("content"))]


def _answers(requests: list[dict]) -> dict[str, str]:
    """Every tool call's answer, by the call's id."""
    return {message.get("tool_call_id", ""): "".join(leg_context.strings(message.get("content")))
            for body in requests for message in body.get("messages", []) if message.get("role") == "tool"}


def _gate(requests: list[dict], on_project: bool) -> str:
    """The verdict on the KB gate: the shell's search of ``GATE_SUBJECT`` — sent again after a hand-over —
    came back as its refusal."""
    if not on_project:
        return f"not verified: the smoke gave no analysed project with {GATE_SUBJECT} for the gate to guard"
    answers = [text for call_id, text in _answers(requests).items() if _first_id(call_id) == GATE_CALL]
    refused = any(GATE_PHRASE in text for text in answers)
    return hermes_leg._seen(refused, f"the search of {GATE_SUBJECT} was not refused by the KB gate: "
                                     f"{' | '.join(answers)[:160]!r}")


def _context(requests: list[dict], marker: str) -> str:
    """The verdict on the file's context: every body of the leg's entries reached the model whole, in the
    message Copilot adds after the ``view`` call's answer ("Additional context from preToolUse hook")."""
    if not marker:
        return (f"not verified: the smoke gave no analysed project with {SUBJECT}, "
                "or Council refused the leg's entries about it")
    said = "\n".join(_said_by(requests, "user"))
    missing = [n for n in range(ENTRIES) if f"{marker}-end-{n}" not in said]
    return hermes_leg._seen(not missing, f"the bodies of the leg's entries {missing} on {SUBJECT} did not reach "
                                         "the model whole: the context hook did not deliver them beside the call")


def _rulebook(requests: list[dict], on_project: bool) -> str:
    """The verdict on the hand-over: one call's answer was the refusal that carries the project's rulebook
    whole, and only one — a hand-over Copilot's record does not confirm is handed over again."""
    if not on_project:
        return "not verified: the smoke gave no analysed project whose rulebook the hook could hand over"
    handed = sorted(call_id for call_id, text in _answers(requests).items()
                    if HANDOVER in text and WHOLE_RULEBOOK in text)
    if len(handed) > 1:
        return (f"the rulebook was handed over {len(handed)} times ({', '.join(handed)}): Copilot's record did "
                "not confirm the first hand-over, so the hook handed it over again")
    return hermes_leg._seen(len(handed) == 1, "no call's answer carried the project's rulebook: "
                                              "the deliver-to-agent hook did not hand it over")


def _recall(requests: list[dict], term: str, fqn: str) -> str:
    """The verdict on recall: the hint naming the leg's term and its entry reached the model, in the message
    Copilot adds after a call's answer ("Additional context from preToolUse hook")."""
    if not term:
        return ("not verified: the smoke gave no analysed project, Council refused the leg's recall entry, or "
                "the base did not answer its term in time")
    said = "\n".join(_said_by(requests, "user"))
    hinted = f'[Recall] You have used "{term}"' in said and f'get_knowledge("{fqn}")' in said
    return hermes_leg._seen(hinted, f"no hint naming {term} and {fqn} reached the model: the recall hook did not "
                                    "count the agent's own words in Copilot's record, or said nothing beside the call")


def _attributed(work: Path, evidence: dict) -> str:
    """The verdict on the bridge naming the session: a ``tools/call`` Council's MCP bridge sent carried
    Copilot's own session id, from the marker the ``session-marker`` hook wrote for Copilot's process
    (source ``hook``). The bridge connects before the session's start hooks run, so its opening requests
    carry no id by construction; only a tool call is judged (HK-7.37 part 2d)."""
    if not evidence.get("mcp_recorded"):
        return "the install registered no address of Council's MCP bridge in Copilot's mcp-config.json"
    sessions = set(evidence.get("sessions") or [])
    calls = [row for row in leg_mcp_recorder.rows(work / MCP_SEEN) if row.get("method") == "tools/call"]
    named = [row for row in calls if row.get("session") in sessions and row.get("source") == "hook"]
    return hermes_leg._seen(bool(named), f"no tools/call of Council's bridge named Copilot's session "
                                         f"{sorted(sessions)} from the hook's marker: {calls[:3]!r}")


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "gate", "context", "rulebook", "recall", "call", "attributed",
                              "self_update", "skill", "rules"), evidence["error"])
    requests, log = _requests(work), hermes_leg._read(work, "install.log")
    answers, seen, notice = _said_by(requests, "tool"), hermes_leg._seen, evidence["notice"]
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)) and ALLOW_COUNCIL in log,
                          f"install exit {evidence['install_rc']}; no line naming GitHub Copilot CLI with hooks, "
                          f"mcp, skill, rules, or no word of {ALLOW_COUNCIL} for a run no one can approve"),
        "hook": seen(bool(notice) and any(notice in text for text in _said_by(requests, "user")),
                     "the planted update notice did not reach the model with the prompt: "
                     "Council's Copilot CLI hook did not run"),
        "gate": _gate(requests, bool(evidence.get("gate_project"))),
        "context": _context(requests, evidence.get("context_marker", "")),
        "rulebook": _rulebook(requests, bool(evidence.get("gate_project"))),
        "recall": _recall(requests, evidence.get("recall_term", ""), evidence.get("recall_fqn", "")),
        "call": seen(any("<projects" in answer for answer in answers),
                     f"Council's list_projects did not answer the model: {' | '.join(answers)[:160]!r}"),
        "attributed": _attributed(work, evidence),
        "self_update": hermes_leg.self_update_verdict(evidence),
        "skill": leg_context.skill(requests, None),
        "rules": leg_context.rules(requests, RULES_NAME),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: copilot_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
