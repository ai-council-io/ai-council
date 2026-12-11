"""Smoke leg 16zzd: drive real CodeBuddy Code on a fake OpenAI-compatible model, and judge what it left.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``), makes a
throwaway HOME whose ``~/.codebuddy`` is what the installer finds CodeBuddy by, gives CodeBuddy the
stand-in as a custom model (``~/.codebuddy/models.json`` — CodeBuddy needs no sign-in for one, measured on
2.188.1), installs Council there with the origin's own ``install-hooks.sh``, plants an update notice and
runs ``codebuddy -p`` in a git copy of the smoke's analysed project. The stand-in records every request
(``hermes_leg._model``). It first searches, with ``Bash``, a folder of that project the knowledge base
knows nothing about, without asking the base — the KB gate must refuse it and its refusal reach the model
(HK-7.39); then it reads ``SUBJECT``, on which the leg wrote two entries, with ``Read``; then, as CodeBuddy
offers an MCP server's tools only through ``ToolSearch`` and calls one through ``DeferExecuteTool``, it
searches for Council's ``list_projects`` and calls it by the name the search found
(``mcp__ai-council__list_projects``); then the two shell calls of recall; then it answers in text. A call
whose refusal says to send it again is sent again as it was (``leg_handover``). CodeBuddy hands its model
none of a hook's text beside a call, so a file's knowledge is queued and handed over as the refusal of the
next call: the bodies of the leg's entries must reach the model in a refusal of the read, and the project's
rulebook in exactly one refusal. Beside its calls the model names a term of the leg's own — twice, twice,
once, once — on which the leg wrote an entry anchored on a file the model never reads; at the fifth use the
recall hook asks the base, and the hint is queued and handed over as the refusal of the call after it. Of
two refusals of one call CodeBuddy hands over only the later-registered hook's (measured on 2.188.1), so
Council registers the hand-over last and the gate refuses the call again when it is sent again. The
project's name reaches the hooks through CodeBuddy's own environment, which its hooks inherit; a smoke with
no analysed project runs CodeBuddy in an empty git folder, and the gate, the file's knowledge, the hand-over
and recall are not verified.

CodeBuddy hands a prompt hook's plain stdout to the model with the prompt, so the update notice must reach
the model there. CodeBuddy loads Council's skill (``~/.codebuddy/skills``) and its block in
``~/.codebuddy/CODEBUDDY.md`` by itself; the judge holds both to the model's requests. After the run the
drive waits for the self-update hook's status: the session's start checks the install against the origin it
was just taken from, so the verdict is known in advance — ``up-to-date``. Everything lands in
``<work>/evidence.json`` and the files beside it, and the key is revoked whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

CodeBuddy is the program ``SMOKE_CODEBUDDY_BIN`` names, else ``codebuddy`` on PATH; without one the leg says
so and verifies nothing. ``SMOKE_CODEBUDDY_BREAK`` breaks one link on purpose (``no-install``,
``registration``, ``no-agent``, ``no-notice``, ``http-mcp`` — Council's entry back in the remote form an
earlier install wrote, ``no-marker``, ``no-gate``, ``no-context``, ``no-deliver``, ``no-recall`` — the
``session-marker``, ``kb-gate``, ``context``, ``deliver-to-agent`` or ``recall-trigger`` registration taken
out) so each promise can be seen red live.

CodeBuddy reaches Council through the hook program's MCP bridge, which it starts in its working folder
(HK-7.43): a recording proxy stands between the bridge and the stand (``leg_mcp_recorder``), and a tool call
must name the working tree and carry CodeBuddy's own session id — the name of its record
``~/.codebuddy/projects/<project>/<id>.jsonl`` — from the marker the ``session-marker`` hook wrote under
CodeBuddy's process.

What it does not do: skip CodeBuddy's approval prompts. ``codebuddy -p`` refuses ``DeferExecuteTool`` when
no one can approve it (measured on 2.188.1, HK-7.35); the installer tells the person to add
``--allowedTools='DeferExecuteTool(mcp__ai-council__*)'`` to such a run, and the leg runs exactly that —
no ``-y``, so the agent's own tools stay as guarded as a person's: a ``Bash`` call Council's hooks let
through is then refused by CodeBuddy itself, after them (its PreToolUse hooks run before its own approval,
measured on 2.188.1), and ``Read`` runs. Nor sign in: the model is the stand-in.
"""
from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path

import hermes_leg
import leg_context
import leg_evidence
import leg_handover
import leg_hooks
import leg_knowledge
import leg_machine
import leg_mcp_recorder
import leg_tree

REPORTED = re.compile(r"(?m)^\s*- CodeBuddy Code \(.*\): Council installed hooks, mcp, skill, rules")
#: What the installer tells the person a run with no one to approve needs, and what the leg runs with.
ALLOWED = "DeferExecuteTool(mcp__ai-council__*)"
ALLOW_COUNCIL = f"--allowedTools={ALLOWED}"
KEY_NAME = "smoke-codebuddy-leg"
#: The leg's number and the tag of the entries it writes.
LEG = ("16zzd", KEY_NAME)
RULES_NAME = "CodeBuddy Code"
#: The custom model's id in ``models.json``, which ``--model`` names.
MODEL = "smoke"
PROMPT = "list the projects"
#: How many times the stand-in searches for Council's tool while CodeBuddy is still connecting to it.
SEARCHES = 10
COUNCIL_TOOL = re.compile(r"mcp__ai-council__list_projects")
#: The fixture's folder the model searches first, in a territory (``ledger``) no leg writes knowledge
#: about: a search of a folder, for which nothing asks the base on the agent's behalf (``kb_gate.rs``, step 7).
GATE_SUBJECT = "ledger/src"
GATE_READ = f"grep -rn Entry {GATE_SUBJECT}"
#: The analysed project's file the model reads with ``Read``, the one legs 16za, 16zq, 16zr, 16zzb, 16zzc read.
SUBJECT = "reporting/service.py"
#: How many entries the leg writes on ``SUBJECT``: two bodies of about 4 300 characters, 8 600 together.
ENTRIES = 2
#: The shell call at which the model's own words reach recall's threshold — the hint is queued there — and
#: the call after it, whose refusal hands the hint over. Neither names a path, so the gate holds neither.
RECALL_SAY = "echo recall"
RECALL_AFTER = "echo after"
BREAKS = {"no-marker": "session-marker", "no-gate": "kb-gate", "no-context": "context",
          "no-deliver": "deliver-to-agent", "no-recall": "recall-trigger"}


def _searched_and_found(body: dict) -> tuple[int, str]:
    """How many searches the conversation holds, and Council's tool's name once a search found it."""
    results = hermes_leg._results(body)
    found = next((m.group(0) for text in results for m in [COUNCIL_TOOL.search(text)] if m), "")
    searched = sum(1 for name, _ in leg_handover.sent(body.get("messages", [])) if name == "ToolSearch")
    return searched, found


def _shell(call_id: str, command: str, said: str | None = None) -> dict:
    return leg_handover.call(call_id, "Bash", {"command": command, "description": "say"}, said)


def _answer(body: dict, read: dict, term: str = "") -> dict:
    """``Bash`` searching a folder the gate must refuse, then ``Read`` of ``read["path"]`` (the copy's
    ``SUBJECT``, when the smoke gave a project), then the search for Council's tool and the tool through
    ``DeferExecuteTool``, then the two shell calls of recall, then text — a call sent again whenever its
    refusal says to. Beside the search, the read, Council's tool and ``RECALL_SAY`` the model names ``term``."""
    if not body.get("tools"):
        return {"role": "assistant", "content": "smoke"}
    messages = body.get("messages", [])
    again = leg_handover.again(messages)
    if again is not None:
        return again
    sent = leg_handover.sent(messages)
    if not any(name == "Bash" and GATE_READ in arguments for name, arguments in sent):
        return _shell("call_g", GATE_READ, leg_handover.said(term, 2))
    if read.get("path") and not any(name == "Read" for name, _ in sent):
        return leg_handover.call("call_v", "Read", {"file_path": read["path"]}, leg_handover.said(term, 2))
    return _council(body, sent, term) or _recall_calls(sent, term)


def _council(body: dict, sent: list[tuple[str, str]], term: str) -> dict | None:
    """A search for Council's tool, asked again a second apart while CodeBuddy connects, then the tool
    through ``DeferExecuteTool`` by the name the search found; ``None`` once it was called or searched for
    in vain."""
    searched, found = _searched_and_found(body)
    if any(name == "DeferExecuteTool" for name, _ in sent) or (not found and searched >= SEARCHES):
        return None
    if not found and searched:
        time.sleep(1)
    if found:
        return leg_handover.call(f"call_{len(sent)}", "DeferExecuteTool", {"toolName": found, "params": {}},
                                 leg_handover.said(term, 1))
    return leg_handover.call(f"call_{len(sent)}", "ToolSearch", {"queries": ["list_projects"]})


def _recall_calls(sent: list[tuple[str, str]], term: str) -> dict:
    """``RECALL_SAY``, at which the model's own words reach the threshold, then ``RECALL_AFTER``, then text."""
    def made(command: str) -> bool:
        return any(name == "Bash" and command in arguments for name, arguments in sent)

    if not made(RECALL_SAY):
        return _shell("call_e", RECALL_SAY, leg_handover.said(term, 1))
    if not made(RECALL_AFTER):
        return _shell("call_f", RECALL_AFTER)
    return {"role": "assistant", "content": "done"}


def _plant_model(home: Path, port: int) -> None:
    """The stand-in as CodeBuddy's custom model: CodeBuddy's own file, which Council does not write."""
    models = home / ".codebuddy" / "models.json"
    models.parent.mkdir(parents=True, exist_ok=True)
    models.write_text(json.dumps({"models": [{
        "id": MODEL, "name": MODEL, "vendor": "OpenAI", "url": f"http://127.0.0.1:{port}/v1/chat/completions",
        "apiKey": "smoke", "maxInputTokens": 128000, "maxOutputTokens": 4096, "supportsToolCall": True,
        "supportsImages": False}], "availableModels": [MODEL]}), encoding="utf-8")


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "CODEBUDDY_CONFIG_DIR", "XDG_CONFIG_HOME")}
    env.update(HOME=str(home), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


def _break_registration(home: Path, broken: str) -> None:
    settings = home / ".codebuddy" / "settings.json"
    dropped = BREAKS.get(broken)
    if dropped and settings.is_file():
        leg_hooks.drop(settings, dropped)
    if broken not in ("registration", "no-agent") or not settings.is_file():
        return
    text = settings.read_text(encoding="utf-8")
    if broken == "registration":
        text = text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
    else:
        text = text.replace(" --agent codebuddy ", " ")
    settings.write_text(text, encoding="utf-8")


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-codebuddy-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"


def _bridge(work: Path, home: Path, broken: str) -> ThreadingHTTPServer | None:
    config = home / ".codebuddy" / ".mcp.json"
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(config, url_key="url", remote={"type": "http"})
    return leg_mcp_recorder.record_bridge(config, work / MCP_SEEN)


def _project(origin: str, token: str, work: Path) -> tuple[str, str, str]:
    """The smoke's analysed project — its id, a git copy of its tree, its name — or three "" when the smoke
    gave none (``CODEBUDDY_LEG_PROJECT_ID``, ``CODEBUDDY_LEG_TREE``) or its tree lacks ``GATE_SUBJECT``."""
    project_id, tree = leg_tree.analysed("CODEBUDDY_LEG", f"{GATE_SUBJECT}/entry.rs")
    if not project_id:
        return "", "", ""
    name = str(hermes_leg._call(origin, "GET", f"/api/v1/projects/{project_id}", token).get("name", ""))
    return project_id, leg_tree.git_copy(tree, work / "tree", f"{GATE_SUBJECT}/entry.rs", LEG[0]), name


def _seed(origin: str, token: str, project: tuple[str, str, str], marker: str) -> list[str]:
    """The fqns of the leg's entries on ``SUBJECT``, each ending on a line of its own (``<marker>-end-<n>``)
    that only a body handed over whole carries; none when the copy has no such file."""
    project_id, tree, _ = project
    if not tree or not (Path(tree) / SUBJECT).is_file():
        return []
    line = f"{marker}: leg 16zzd checks that a file's knowledge reaches CodeBuddy whole, as a call's refusal.\n"
    return [leg_knowledge.seed(origin, token, project_id, leg_knowledge.material(
        f"16zzd-{n}", KEY_NAME, SUBJECT, marker, line * 44 + f"{marker}-end-{n}\n")) for n in range(ENTRIES)]


def _run_codebuddy(codebuddy: str, work: Path, home: Path, project: tuple[str, str]) -> int:
    """CodeBuddy in the analysed project's copy, so its ``Bash`` searches that project; without one, in an
    empty git folder — a working tree for Council's bridge to name, as a person's project is one."""
    tree, name = project
    cwd = Path(tree) if tree else work / "cwd"
    if not tree:
        cwd.mkdir(exist_ok=True)
        subprocess.run(["git", "init", "-q", str(cwd)], check=False)  # noqa: S603, S607
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
           "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log"), "AI_COUNCIL_PROJECT_NAME": name}
    argv = [codebuddy, "-p", "--model", MODEL, ALLOW_COUNCIL, PROMPT]
    with (work / "codebuddy.out").open("w") as out, (work / "codebuddy.log").open("w") as log:
        return subprocess.run(argv, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, stdout=out,  # noqa: S603
                              stderr=log, timeout=300, check=False).returncode


def _run(codebuddy: str, work: Path, home: Path, project: tuple[str, str], broken: str) -> tuple[int, bool]:
    """CodeBuddy's exit, run with the recording proxy before Council's bridge; whether the proxy recorded."""
    recorder = _bridge(work, home, broken)
    try:
        return _run_codebuddy(codebuddy, work, home, project), recorder is not None
    finally:
        if recorder:
            recorder.shutdown()


def _prepare(origin: str, places: tuple[Path, Path], install: tuple[str, str], port: int) -> tuple[int, str]:
    """Council installed into the sandbox HOME with ``key`` (unless broken so), the break applied, the notice
    planted and the stand-in given to CodeBuddy as its model: the installer's exit and the notice."""
    (work, home), (key, broken) = places, install
    _plant_model(home, port)
    install_rc = 0 if broken == "no-install" else _install(origin, work, home, key)
    _break_registration(home, broken)
    return install_rc, _plant_notice(home, broken)


def _recalled(term: str, recall: dict) -> dict:
    """The recall term and its entry's address for the judge — both "" when the base did not answer the term."""
    if not recall["searchable"]:
        return {"recall_term": "", "recall_fqn": ""}
    return {"recall_term": term, "recall_fqn": leg_knowledge.short(str(recall["fqn"]))}


def drive(origin: str, work: Path) -> dict:
    codebuddy = os.environ.get("SMOKE_CODEBUDDY_BIN") or shutil.which("codebuddy") or ""
    if not codebuddy:
        return {"skipped": "codebuddy is not on this machine (SMOKE_CODEBUDDY_BIN)"}
    broken, token, home = os.environ.get("SMOKE_CODEBUDDY_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    marker, read, project, fqns = f"smoke-codebuddy-context-{uuid.uuid4().hex[:12]}", {}, ("", "", ""), []
    term = "Ledger" + "".join(chr(ord("a") + int(c, 16)) for c in uuid.uuid4().hex[:8]).capitalize() + "Buddy"
    recall = {"fqn": "", "searchable": False}
    model = hermes_leg._model(work / "model", functools.partial(_answer, read=read, term=term))
    try:
        install_rc, notice = _prepare(origin, (work, home), (minted["raw_key"], broken), model.server_address[1])
        project = _project(origin, token, work)
        fqns = _seed(origin, token, project, marker)
        recall["fqn"], recall["searchable"] = leg_knowledge.seed_recall(origin, token, project[0], LEG, term)
        read["path"] = str(Path(project[1]) / SUBJECT) if fqns else ""
        codebuddy_rc, recorded = _run(codebuddy, work, home, (project[1], project[2]), broken)
        self_update = hermes_leg.self_update_status(home)
    finally:
        model.shutdown()
        for fqn in [*fqns, recall["fqn"]]:
            leg_knowledge.unseed(origin, token, project[0], fqn)
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": hermes_leg._version(codebuddy), "install_rc": install_rc,
            "codebuddy_rc": codebuddy_rc, "notice": notice, "self_update": self_update,
            "gate_project": project[1] != "", "context_marker": marker if fqns and all(fqns) else "",
            "mcp_recorded": recorded, **_recalled(term, recall),
            "sessions": leg_mcp_recorder.sessions_named(home, ".codebuddy/projects/*/*.jsonl")}


def _requests(work: Path) -> list[dict]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}") for p in files]


def _said_by(requests: list[dict], role: str) -> list[str]:
    """Every string of the requests' messages of ``role``."""
    return [text for body in requests for message in body.get("messages", []) if message.get("role") == role
            for text in leg_context.strings(message.get("content"))]


def _handed(requests: list[dict], evidence: dict) -> dict:
    """The verdicts on what Council hands CodeBuddy's model as refusals: the gate's, a file's knowledge,
    the rulebook and the recall hint."""
    on_project = bool(evidence.get("gate_project"))
    return {
        "gate": leg_handover.gate(requests, on_project, ("Bash", GATE_READ), GATE_SUBJECT),
        "context": leg_handover.context(requests, str(evidence.get("context_marker") or ""), ("Read", SUBJECT),
                                        ENTRIES),
        "rulebook": leg_handover.rulebook(requests, on_project, "CodeBuddy"),
        "recall": leg_handover.recall(requests, str(evidence.get("recall_term") or ""),
                                      str(evidence.get("recall_fqn") or ""), "CodeBuddy"),
    }


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "call", "self_update", "skill", "rules", "tree", "attributed",
                              "gate", "context", "rulebook", "recall"), evidence["error"])
    requests, log = _requests(work), hermes_leg._read(work, "install.log")
    answers, seen, notice = _said_by(requests, "tool"), hermes_leg._seen, evidence["notice"]
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)) and ALLOWED in log,
                          f"install exit {evidence['install_rc']}; no line naming CodeBuddy Code with hooks, "
                          f"mcp, skill, rules, or no word of {ALLOWED} for a run no one can approve"),
        "hook": seen(bool(notice) and any(notice in text for text in _said_by(requests, "user")),
                     "the planted update notice did not reach the model with the prompt: "
                     "Council's CodeBuddy hook did not run"),
        "call": seen(any("<projects" in answer for answer in answers),
                     f"Council's list_projects did not answer the model: {' | '.join(answers)[:160]!r}"),
        "self_update": hermes_leg.self_update_verdict(evidence),
        "skill": leg_context.skill(requests, None),
        "rules": leg_context.rules(requests, RULES_NAME),
        "tree": leg_mcp_recorder.names_a_tree(work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "CodeBuddy"),
        "attributed": leg_mcp_recorder.carries_the_session(
            work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "CodeBuddy", evidence.get("sessions") or []),
        **_handed(requests, evidence),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: codebuddy_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
