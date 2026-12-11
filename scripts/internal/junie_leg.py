"""Smoke leg 16zzh: drive real Junie CLI on a fake LiteLLM proxy, and judge what it left behind.

``drive <origin> <work>`` mints an API key with the smoke's session (``AIC_SESSION_TOKEN``) and makes a
throwaway HOME with ``JUNIE_HOME`` inside it — Junie takes its home from the system's user record, not
from ``HOME``, so without ``JUNIE_HOME`` it would write into the real one (measured on 26.11.4). Junie's
first run there (``junie --version``) writes the state the installer finds Junie by (``logs``); Council
is installed with the origin's own ``install-hooks.sh``, an update notice is planted and ``junie --task``
runs with no JetBrains sign-in, its model a stand-in LiteLLM proxy (``--provider litellm``; Junie lists
the proxy's models at ``/v1/model/info`` and takes a model of its own catalog). The stand-in records every
request (``hermes_leg._model``). Junie offers an MCP server's tools only once a tool call enables them, so
the stand-in first reads ``reporting/service.py`` of a git copy of the smoke's analysed project with the
shell — the leg wrote two entries about it, and the context hook must hand both bodies to the model whole
beside that call — then calls ``enable_mcp`` for ``ai-council``, then Council's ``list_projects`` by the
name Junie gives it, again a second apart until Council answers, then ``submit`` — Junie ends a task only on that
call. Junie hands the model a prompt hook's plain stdout with the task, so the update notice must reach
the model there. Junie loads Council's skill (``$JUNIE_HOME/skills``) and its block in
``$JUNIE_HOME/AGENTS.md`` by itself; the judge holds both to the model's requests. After the run the drive
waits for the self-update hook's status: the session's start checks the install against the origin it was
just taken from, so the verdict is known in advance — ``up-to-date``. Junie's temporary directories go
into ``<work>`` (``-Djava.io.tmpdir``), not ``/tmp``. Everything lands in ``<work>/evidence.json`` and the
files beside it, and the key is revoked whatever happened.

``judge <work>`` reads that evidence and prints one JSON object: a verdict per promise, ``ok`` or the
reason it failed. The leg turns each into its PASS or FAIL line.

Junie is the program ``SMOKE_JUNIE_BIN`` names, else ``junie`` on PATH; without one the leg says so and
verifies nothing. ``SMOKE_JUNIE_BREAK`` breaks one link on purpose (``no-install``, ``registration``,
``no-agent``, ``no-notice``, ``claude-channels`` — the context hook registered as Claude Code's, which reads
the session's directory from ``cwd``, Junie's home — ``http-mcp`` — Council's entry back in the remote form an
earlier install wrote, ``no-marker`` — the ``session-marker`` registration taken out) so each promise can be
seen red live.

Junie reaches Council through the hook program's MCP bridge, which it starts in the project's folder when it
trusts the project (measured on 26.11.4, HK-7.43): Junie runs with ``--trust-project``, as in a project the
person trusted, in a git folder; a recording proxy stands between the bridge and the stand
(``leg_mcp_recorder``), and a tool call must name the working tree and carry Junie's own session id —
the name of its record ``$JUNIE_HOME/sessions/<id>/`` — from the marker the ``session-marker`` hook wrote under
Junie's process.

What it does not do: skip Junie's approval — ``junie --task`` calls Council's tools without asking
(measured on 26.11.4), and the leg passes no ``--brave``; or sign in — the model is the stand-in.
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

LEG = ("16zzh", "junie")
REPORTED = re.compile(r"(?m)^\s*- Junie \(JetBrains\) \(.*\): Council installed hooks, mcp, skill, rules")
KEY_NAME = "smoke-junie-leg"
RULES_NAME = "Junie (JetBrains)"
PROMPT = "list the projects"
#: A model of Junie's own catalog: Junie refuses a model it does not know, whatever the proxy lists.
MODEL = "gpt-5.5"
#: How many times the stand-in tries Council's tool while Junie is still connecting to it.
CALLS = 10
SUMMARY = "Listed the projects.\n### Changes\n- none\n### Verification\n- Council answered"
#: The analysed project's file the model reads, the one legs 16za, 16zq and 16zr read.
SUBJECT = "reporting/service.py"
READ = f"cat {SUBJECT}"
#: The place the model asks the base about before reading: the gate refuses a project path until then.
ASK_TOOL = "mcp_ai-council_brief_me_on"
ASK_TARGET = "reporting"
#: The shell call the gate must refuse — a search of a folder no question has opened yet — and the
#: folder's name (smoke leg 16zzg's, so the fixture's tree holds it).
GATE_READ = "grep -rn Entry ledger/src"
GATE_SUBJECT = "ledger/src"
#: Council's tool as Junie names it, and the shell calls of recall: neither names a path, so the gate
#: holds neither.
COUNCIL_TOOL = "mcp_ai-council_list_projects"
RECALL_SAY = "echo recall"
RECALL_AFTER = "echo after"
#: How many entries the leg writes on ``SUBJECT``: two bodies of about 4 300 characters, 8 600 together —
#: past the 8 000 Claude Code carries beside a call, within what Junie does (a render asks for 30 000).
ENTRIES = 2


def _tool_call(number: int, name: str, arguments: dict, said: str | None = None) -> dict:
    return {"role": "assistant", "content": said, "tool_calls": [{
        "id": f"call_{number}", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def _shell(call_id: str, command: str, said: str | None = None) -> dict:
    return leg_handover.call(call_id, "bash", {"command": command}, said)


def _answer(body: dict, read: dict, term: str = "") -> dict:
    """Text for Junie's helper requests (no ``submit`` offered); in the task — ``enable_mcp``, the search
    the KB-first gate must refuse, the question to the base that opens ``ASK_TARGET``, the shell reading
    ``SUBJECT`` (whose knowledge comes beside it), Council's ``list_projects`` by Junie's name until it
    answers, the two shell calls of recall, then ``submit``. Beside the search, the question and the read
    the model names ``term`` in its own words, which is what recall counts."""
    names = hermes_leg._tool_names(body)
    if "submit" not in names:
        return {"role": "assistant", "content": "smoke"}
    messages = body.get("messages", [])
    again = leg_handover.again(messages)
    if again is not None:
        return again
    sent = leg_handover.sent(messages)

    def made(tool: str, needle: str = "") -> bool:
        return any(name == tool and needle in arguments for name, arguments in sent)

    if not made("enable_mcp"):
        return _tool_call(len(sent), "enable_mcp", {"chosenMCP": "ai-council"})
    if not made("bash", GATE_READ):
        return _shell("call_g", GATE_READ, leg_handover.said(term, 2))
    if ASK_TOOL in names and not made(ASK_TOOL):
        return leg_handover.call("call_q", ASK_TOOL, {"target": ASK_TARGET}, leg_handover.said(term, 2))
    if read.get("command") and not made("bash", read["command"]):
        return _shell("call_r", read["command"], leg_handover.said(term, 2))
    return _council(body, sent, term) or _recall_calls(sent, term)


def _council(body: dict, sent: list[tuple[str, str]], term: str) -> dict | None:
    """Council's ``list_projects`` by its name, again a second apart while Junie connects; ``None`` once
    Council answered or the stand-in gave up."""
    calls = sum(1 for name, _ in sent if name == COUNCIL_TOOL)
    if any("<projects" in text for text in hermes_leg._results(body)) or calls >= CALLS:
        return None
    if calls:
        time.sleep(1)
    return _tool_call(len(sent), COUNCIL_TOOL, {}, None if calls else leg_handover.said(term, 1))


def _recall_calls(sent: list[tuple[str, str]], term: str) -> dict:
    """``RECALL_SAY``, at which the model's own words reach the threshold and the hint arrives beside it,
    then ``RECALL_AFTER``, then ``submit`` — the one call Junie ends a task on."""
    def made(command: str) -> bool:
        return any(name == "bash" and command in arguments for name, arguments in sent)

    if not made(RECALL_SAY):
        return _shell("call_e", RECALL_SAY, leg_handover.said(term, 1))
    if not made(RECALL_AFTER):
        return _shell("call_f", RECALL_AFTER)
    # Numbered: after a held turn's end the same submission again is refused by Junie as a repeat.
    return _tool_call(len(sent), "submit", {"solution_summary": f"{SUMMARY} (step {len(sent)})"})


#: The stand-in's one model as a LiteLLM proxy lists it (``/v1/model/info``): Junie reads ``model_name``.
LISTING = {"data": [{
    "model_name": MODEL, "litellm_params": {"model": f"openai/{MODEL}"},
    "model_info": {"id": MODEL, "mode": "chat", "max_input_tokens": 200000, "max_output_tokens": 8192,
                   "supports_function_calling": True}}]}


def _model(record: Path, read: dict, term: str) -> ThreadingHTTPServer:
    return hermes_leg._model(record, functools.partial(_answer, read=read, term=term), LISTING)


def _env(home: Path, work: Path) -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), "TERM": "dumb",
            # Junie takes its home from the system's user record, not from HOME: without user.home it creates
            # <the real home>/.junie/instances even with JUNIE_HOME set (measured on 26.11.4).
            "JUNIE_HOME": str(home / ".junie"),
            "JUNIE_JVM_OPTIONS": f"-Djava.io.tmpdir={work / 'tmp'} -Duser.home={home}",
            "AI_COUNCIL_HOOK_LOG_FILE": str(work / "hooks.log")}


def _version(work: Path) -> str:
    """The version Junie's first run printed — not a run of its own: one outside the sandbox's
    environment would write into the real home."""
    said = hermes_leg._read(work, "junie-first.log")
    return next((line.strip() for line in said.splitlines() if line.startswith("Junie version:")), "")


def _first_run(junie: str, work: Path, home: Path) -> int:
    """Junie's first run: it writes its own state into its home."""
    for place in (work / "cwd", work / "tmp"):
        place.mkdir(parents=True, exist_ok=True)
    with (work / "junie-first.log").open("w") as log:
        return subprocess.run([junie, "--version"], cwd=str(work / "cwd"), env=_env(home, work),  # noqa: S603
                              stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, timeout=120,
                              check=False).returncode


def _install(origin: str, work: Path, home: Path, key: str) -> int:
    installer = work / "install-hooks.sh"
    with urllib.request.urlopen(f"{origin}/install-hooks.sh", timeout=30) as answer:  # noqa: S310
        installer.write_bytes(answer.read())
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CONFIG_DIR", "AI_COUNCIL_MCP_URL", "XDG_CONFIG_HOME")}
    env.update(HOME=str(home), JUNIE_HOME=str(home / ".junie"), AI_COUNCIL_URL=origin, AI_COUNCIL_API_TOKEN=key)
    with (work / "install.log").open("w") as log:
        return subprocess.run(["bash", str(installer)], cwd=str(work), env=env, stdout=log,  # noqa: S603, S607
                              stderr=subprocess.STDOUT, timeout=600, check=False).returncode


#: The hook each break takes out of Junie's config, by the marker it reddens.
BREAKS = {"no-marker": "session-marker", "no-gate": "kb-gate", "no-context": "context",
          "no-recall": "recall-trigger"}


def _break_registration(home: Path, broken: str) -> None:
    config = home / ".junie" / "config.json"
    dropped = BREAKS.get(broken)
    if dropped and config.is_file():
        leg_hooks.drop(config, dropped)
    if broken not in ("registration", "no-agent", "claude-channels") or not config.is_file():
        return
    text = config.read_text(encoding="utf-8")
    if broken == "registration":
        text = text.replace("/ai-council-bin/council-hooks", "/ai-council-bin/no-such-program")
    elif broken == "no-agent":
        text = text.replace(" --agent junie ", " ")
    else:
        text = text.replace(" --agent junie context", " --agent claude-code context")
    config.write_text(text, encoding="utf-8")


def _materials(marker: str) -> list[dict]:
    """The leg's entries on ``SUBJECT``: Cyrillic, each ending on a line of its own
    (``<marker>-end-<n>``) that only a body handed over whole carries."""
    line = f"{marker}: проверка ноги 16zzh — контекст файла доходит до Junie целиком, рядом с вызовом.\n"
    return [leg_knowledge.material(f"16zzh-{n}", "smoke-junie-leg", SUBJECT, marker, line * 40 + f"{marker}-end-{n}\n")
            for n in range(ENTRIES)]


def _project(origin: str, token: str, work: Path) -> tuple[str, str, str]:
    """The smoke's analysed project — its id, a git copy of its tree, its name — or three "" when the
    smoke gave none (``JUNIE_LEG_PROJECT_ID``, ``JUNIE_LEG_TREE``) or the tree lacks ``SUBJECT`` or the
    folder the gate's search walks."""
    project_id, tree = leg_tree.analysed("JUNIE_LEG", SUBJECT)
    if not project_id or not (Path(tree) / GATE_SUBJECT).is_dir():
        return "", "", ""
    name = str(hermes_leg._call(origin, "GET", f"/api/v1/projects/{project_id}", token).get("name", ""))
    return project_id, leg_tree.git_copy(tree, work / "tree", SUBJECT, "16zzh"), name


def _plant_notice(home: Path, broken: str) -> str:
    notice = f"smoke-junie-notice-{uuid.uuid4().hex[:12]}"
    if broken != "no-notice":
        (home / ".claude" / "hooks").mkdir(parents=True, exist_ok=True)
        (home / ".claude" / "hooks" / ".ai-council-update-notice").write_text(notice)
    return notice


#: What the recording proxy between Council's MCP bridge and the stand wrote down (``leg_mcp_recorder``).
MCP_SEEN = "mcp-seen.jsonl"


def _bridge(work: Path, home: Path, broken: str) -> ThreadingHTTPServer | None:
    config = home / ".junie" / "mcp" / "mcp.json"
    if broken == "http-mcp":
        leg_mcp_recorder.unbridge(config, url_key="url")
    return leg_mcp_recorder.record_bridge(config, work / MCP_SEEN)


def _run_junie(junie: str, work: Path, home: Path, port: int, project: tuple[str, str] = ("", "")) -> int:
    """Junie in a copy of the analysed project's tree, so its shell reads that project's file; the
    project's name reaches the hooks through Junie's own environment, which its hooks inherit. Without a
    project, a git folder of its own: a working tree for Council's bridge to name, as a person's project is
    one. ``--trust-project``: Junie starts an MCP server in an untrusted project's stead in a temporary folder."""
    tree, name = project
    if not tree:
        subprocess.run(["git", "init", "-q", str(work / "cwd")], check=False)  # noqa: S603, S607
    argv = [junie, "--trust-project", "--skip-update-check", "--share-anonymous-statistics=false",
            "--provider", "litellm", "--litellm-url", f"http://127.0.0.1:{port}", "--litellm-api-key", "smoke",
            "--model", MODEL, "--task", PROMPT]
    with (work / "junie.out").open("w") as out, (work / "junie.log").open("w") as log:
        env = {**_env(home, work), "AI_COUNCIL_PROJECT_NAME": name}
        return subprocess.run(argv, cwd=tree or str(work / "cwd"), env=env, stdin=subprocess.DEVNULL,  # noqa: S603
                              stdout=out, stderr=log, timeout=300, check=False).returncode


def _bridged_junie(junie: str, work: Path, home: Path, broken: str, run: tuple[int, str, str]) -> tuple[int, bool]:
    """Junie's run with the recording proxy in front of Council's bridge; its exit and whether the proxy
    recorded. ``run`` is the stand-in's port, the project's tree and its name."""
    port, tree, name = run
    recorder = _bridge(work, home, broken)
    try:
        return _run_junie(junie, work, home, port, (tree, name)), recorder is not None
    finally:
        if recorder:
            recorder.shutdown()


def _seed_all(origin: str, token: str, project_id: str, sought: tuple[str, str, dict, dict]) -> list[str]:
    """The leg's entries on ``SUBJECT`` and its recall entry — their fqns. ``sought`` is the marker, the
    recall term, the model's read and its recall record: the read takes the shell command when the smoke's
    project holds the file, and the record takes the entry's fqn and whether the base answers the term."""
    marker, term, read, recall = sought
    if not project_id:
        return []
    fqns = [leg_knowledge.seed(origin, token, project_id, entry) for entry in _materials(marker)]
    recall["fqn"], recall["searchable"] = leg_knowledge.seed_recall(origin, token, project_id, LEG, term)
    read["command"] = READ
    return fqns


def _prepare(junie: str, origin: str, places: tuple[Path, Path], install: tuple[str, str]) -> tuple[int, int, str]:
    """Junie's first run, Council installed with the key (unless broken so), the break applied and the
    notice planted: the first run's exit, the installer's and the notice. ``places`` is the work and Junie's
    home; ``install`` is the key and the break's name."""
    work, home = places
    key, broken = install
    first_rc = _first_run(junie, work, home)
    install_rc = 0 if broken == "no-install" else _install(origin, work, home, key)
    _break_registration(home, broken)
    return first_rc, install_rc, _plant_notice(home, broken)


def drive(origin: str, work: Path) -> dict:
    junie = os.environ.get("SMOKE_JUNIE_BIN") or shutil.which("junie") or ""
    if not junie:
        return {"skipped": "junie is not on this machine (SMOKE_JUNIE_BIN)"}
    broken, token, home = os.environ.get("SMOKE_JUNIE_BREAK", ""), os.environ["AIC_SESSION_TOKEN"], work / "home"
    minted = hermes_leg._call(origin, "POST", f"/api/v1/profile/api-keys?name={KEY_NAME}", token)
    marker, read, project_id, fqns = f"smoke-junie-context-{uuid.uuid4().hex[:12]}", {}, "", []
    term = "Ledger" + "".join(chr(ord("a") + int(c, 16)) for c in uuid.uuid4().hex[:8]).capitalize() + "Junie"
    recall = {"fqn": "", "searchable": False}
    model = _model(work / "model", read, term)
    try:
        project_id, tree, name = _project(origin, token, work)
        fqns = _seed_all(origin, token, project_id, (marker, term, read, recall))
        first_rc, install_rc, notice = _prepare(junie, origin, (work, home), (minted["raw_key"], broken))
        junie_rc, recorded = _bridged_junie(junie, work, home, broken, (model.server_address[1], tree, name))
        self_update = hermes_leg.self_update_status(home)
    finally:
        model.shutdown()
        for fqn in [*fqns, recall["fqn"]]:
            leg_knowledge.unseed(origin, token, project_id, fqn)
        leg_machine.forget(origin, token, home)
        hermes_leg._revoke(origin, token, minted)
    return {"break": broken, "version": _version(work), "first_rc": first_rc, "install_rc": install_rc,
            "junie_rc": junie_rc, "notice": notice, "self_update": self_update, "mcp_recorded": recorded,
            "context_marker": marker if fqns and all(fqns) else "",
            "gate_project": bool(read.get("command")),
            "recall_term": term if recall["searchable"] else "",
            "recall_fqn": leg_knowledge.short(str(recall["fqn"])) if recall["searchable"] else "",
            "sessions": leg_mcp_recorder.sessions_named(home, ".junie/sessions/session-*")}


def _requests(work: Path) -> list[dict]:
    files = sorted((work / "model").glob("request-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    return [json.loads(p.read_text(encoding="utf-8", errors="replace") or "{}") for p in files]


def _said_by(requests: list[dict], role: str) -> list[str]:
    """Every string of the requests' messages of ``role``."""
    return [text for body in requests for message in body.get("messages", []) if message.get("role") == role
            for text in leg_context.strings(message.get("content"))]


def _context(answers: list[str], marker: str) -> str:
    """The verdict on the file's context: every body of the leg's entries reached the model whole, in
    the answers of its calls."""
    if not marker:
        return (f"not verified: the smoke gave no analysed project with {SUBJECT}, "
                "or Council refused the leg's entries about it")
    said = "\n".join(answers)
    missing = [n for n in range(ENTRIES) if f"{marker}-end-{n}" not in said]
    return hermes_leg._seen(not missing, f"the bodies of the leg's entries {missing} on {SUBJECT} did not reach "
                                         "the model whole: the context hook did not deliver them")


def _recall(answers: list[str], term: str, fqn: str) -> str:
    """The verdict on recall: a call's answer — the text Junie adds beside it — carried the hint naming the
    leg's term and its entry, once the model's own words reached the threshold."""
    if not term:
        return ("not verified: the smoke gave no analysed project, Council refused the leg's recall entry, or "
                "the base did not answer its term in time")
    hinted = [text for text in answers
              if f'[Recall] You have used "{term}"' in text and f'get_knowledge("{fqn}")' in text]
    return hermes_leg._seen(bool(hinted), f"no call's answer carried a hint naming {term} and {fqn}: the recall "
                                          "hook did not count the model's own words in Junie's record, or the text "
                                          "beside a call reaches nothing")


def judge(work: Path) -> dict:
    evidence = json.loads((work / "evidence.json").read_text(encoding="utf-8"))
    if "error" in evidence:
        return dict.fromkeys(("installed", "hook", "call", "self_update", "skill", "rules", "context", "gate",
                              "recall", "tree", "attributed"),
                             evidence["error"])
    requests, log = _requests(work), hermes_leg._read(work, "install.log")
    answers, seen, notice = _said_by(requests, "tool"), hermes_leg._seen, evidence["notice"]
    return {
        "installed": seen(evidence["install_rc"] == 0 and bool(REPORTED.search(log)),
                          f"install exit {evidence['install_rc']}; no line naming Junie with hooks, "
                          "mcp, skill, rules"),
        "hook": seen(bool(notice) and any(notice in text for text in _said_by(requests, "user")),
                     "the planted update notice did not reach the model with the task: "
                     "Council's Junie hook did not run"),
        "call": seen(any("<projects" in answer for answer in answers),
                     f"Council's list_projects did not answer the model: {' | '.join(answers)[:160]!r}"),
        "self_update": hermes_leg.self_update_verdict(evidence),
        "skill": leg_context.skill(requests, None),
        "rules": leg_context.rules(requests, RULES_NAME),
        "context": _context(answers, evidence.get("context_marker", "")),
        "gate": leg_handover.gate(requests, bool(evidence.get("gate_project")), ("bash", GATE_READ),
                                  GATE_SUBJECT),
        "recall": _recall(answers, str(evidence.get("recall_term") or ""),
                          str(evidence.get("recall_fqn") or "")),
        "tree": leg_mcp_recorder.names_a_tree(work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Junie"),
        "attributed": leg_mcp_recorder.carries_the_session(
            work / MCP_SEEN, bool(evidence.get("mcp_recorded")), "Junie", evidence.get("sessions") or []),
    }


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "drive":
        work = Path(argv[3])
        leg_evidence.record(work, drive(argv[2].rstrip("/"), work))
        return 0
    if len(argv) == 3 and argv[1] == "judge":
        print(json.dumps(judge(Path(argv[2]))))
        return 0
    print("usage: junie_leg.py drive <origin> <work> | judge <work>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
