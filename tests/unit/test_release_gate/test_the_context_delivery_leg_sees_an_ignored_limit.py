"""Smoke leg 16za (context delivery) must go red when a person's limit is not honoured (ADR-149).

The REAL leg is ``source``-d under the smoke's ``set -euo pipefail`` and runs the REAL prompt hook;
only the network is replaced — ``smoke_curl`` (the admin's calls) and ``curl`` on PATH (the
member's calls and the hook's) both reach one stand-in gateway, whose answers are built with the
routes' own models (``ContextDeliveryLimits``, ``MemberResponse``) so the keys the leg and the hook
read are the keys the gateway emits. The stand-in mcp-server applies the person's limits with
mcp-server's own code (`under_limits`, HK-1.2), and holds them as mcp-server does: a read the hook
does not ask to be fresh gets the limits the first read saw — the leg runs inside one minute.

    control — a gateway that keeps its promise         seven PASS
    the write answers 500 though it stored             FAIL limits[stored], the rest PASS
    the administrator's route reads another key        FAIL limits[admin-reads-the-same], the rest PASS
    a rulebook smaller than the limit                  FAIL limits[control-unbounded], the rest PASS
    a hook that names another channel                  FAIL limits[prompt-bounded], the rest PASS
    a rules route that ignores the person's limits     FAIL limits[prompt-bounded], the rest PASS
    a server that never withholds a repeat             FAIL limits[window-control], the rest PASS
    a server that does not add the person's window     FAIL limits[window-honoured], the rest PASS
    a Read hook that does not send what it holds       FAIL limits[window-control], the rest PASS
    a server that withholds what it RETURNED           FAIL limits[unseen-not-held], the rest PASS
    a hook that records a quote as held                FAIL limits[unseen-not-held], the rest PASS
    a hop that drops the window on the way             FAIL limits[window-honoured], the rest PASS
    no analysed tree visible from this host            WARN naming what was not verified, four PASS
    switched off                                       SKIP naming what was not verified

The redelivery window (ADR-157) is the one limit that crosses a proto field — mcp-server → gateway
query parameter → `ConventionsForPathRequest` → graph-service — so the stand-in answers `context-for-path`
through the REAL road's own code: the gateway's parser of what the reader holds (`_held_from_query`)
and graph-service's own withholding (`held_within`, `without_held`, KC-0.1). There is no ledger on
the server side any more: what the reader holds is the hook's evidence, sent as `held`, and a window
the stand-in was never sent is the installation's, as there.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from api_gateway.schemas.companies import MemberResponse
from api_gateway.schemas.knowledge import KnowledgeCreate
from api_gateway.schemas.users import ContextDeliveryLimits

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "context-delivery-leg.sh"
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"

_PROJECT = "22222222-2222-2222-2222-222222222222"
_COMPANY = "33333333-3333-3333-3333-333333333333"
_MEMBER = "44444444-4444-4444-4444-444444444444"
MARKERS = (
    "limits[stored]", "limits[admin-reads-the-same]",
    "limits[control-unbounded]", "limits[prompt-bounded]", "prompt[first-project]",
    "limits[window-control]", "limits[window-honoured]", "limits[unseen-not-held]",
)
#: What a run without an analysed tree must still prove.
PROMPT_MARKERS = MARKERS[:5]
#: graph-service's own default for a reader who names no window (`knowledge_redelivery_window_minutes`).
INSTALLATION_WINDOW = 20
#: The file of the smoke fixture the leg's entry is anchored to.
SUBJECT = "reporting/service.py"

# The stand-in gateway: one process per call, state in files, answers from the real models.
_GATEWAY = """\
import json, os, sys, uuid
from pathlib import Path
from urllib.parse import parse_qs, urlencode

sys.path[:0] = json.loads(os.environ["STUB_SYS_PATH"])
import hashlib
from api_gateway.routes.conventions import _held_from_query
from api_gateway.schemas.companies import MemberResponse
from api_gateway.schemas.knowledge import KnowledgeCreate
from api_gateway.schemas.users import ContextDeliveryLimits
from graph_service.domain.redelivery import held_within, without_held
from ai_council_shared.knowledge_redelivery import delivery_key
from mcp_server.hook_delivery import file_context, project_rules
from mcp_server.hook_delivery.person_limits import DeliveryLimits, account_from_wire

state = Path(os.environ["STUB_STATE"])
mutation = os.environ.get("STUB_MUTATION", "")
args = sys.argv[1:]
method, data, out, write_code, url = "GET", "", "", False, ""
i = 0
while i < len(args):
    a = args[i]
    if a == "-X":
        method = args[i + 1]; i += 2; continue
    if a in ("-d", "--data", "--data-binary"):
        data = args[i + 1]; i += 2
        if data.startswith("@"):
            data = Path(data[1:]).read_text()
        continue
    if a == "-o":
        out = args[i + 1]; i += 2; continue
    if a == "-w":
        write_code = True; i += 2; continue
    if a in ("-H", "-D", "--connect-timeout", "--max-time", "--retry", "--retry-delay", "-m"):
        i += 2; continue
    if a.startswith("http"):
        url = a
    i += 1
host = url.split("://", 1)[-1].split("/", 1)[0]
path = "/" + url.split("://", 1)[-1].split("/", 1)[-1].split("?", 1)[0]
query = parse_qs(url.split("?", 1)[1]) if "?" in url else {}
with open(state / "calls.log", "a") as log:
    log.write(f"{method} {host}{path}\\n")
if host == "127.0.0.1:9":
    # The leg's "nowhere" (CD_NO_MCP_URL): what curl does there — no answer, "couldn't connect".
    if write_code:
        sys.stdout.write("000")
    sys.exit(7)

def read_json(name: str, default):
    try:
        return json.loads((state / name).read_text())
    except (OSError, ValueError):
        return default

def stored() -> dict:
    return read_json("limits.json", {})

def person_limits(body: dict) -> DeliveryLimits:
    # mcp-server holds a person's limits for a minute (`LimitsCache`), and the leg runs inside one:
    # a read the hook does not ask to be fresh gets what the first read saw.
    if body.get("limits_max_age_s") == 0 or not (state / "server-limits.json").exists():
        (state / "server-limits.json").write_text(json.dumps(stored()))
    return DeliveryLimits.from_profile(read_json("server-limits.json", {}))

project_path = "/api/v1/projects/" + os.environ["STUB_PROJECT"]

def context_for_path(query: dict) -> dict:
    # The gateway's parser and graph-service's own withholding (KC-0.1): what the reader holds is
    # what its hook sent as `held`; the window is the reader's, or the installation's when none
    # was sent. No server-side ledger and no clock: the hook ages its own showings.
    sent = query.get("redelivery_window_minutes")
    if sent and mutation != "drops-the-window":
        window = int(sent[0])
    else:
        window = int(os.environ["STUB_INSTALLATION_WINDOW"])
    file_path = query.get("path", [""])[0]
    entries = [
        {"type": e["type"], "title": e["title"], "fqn": e["fqn"], "content": e["content"],
         "content_hash": e["content_hash"], "matched_by": [file_path]}
        for e in read_json("knowledge.json", []) if file_path in e["patterns"]
    ]
    held = _held_from_query(query.get("held", [""])[0])
    keys = frozenset() if mutation == "never-withholds" else held_within(held, window)
    if mutation == "withholds-what-it-returned":
        # The server before KC-0.1: what it RETURNED to the session is what it withholds.
        reader = query.get("session_id", [""])[0] + "|" + query.get("agent_id", [""])[0]
        ledger = read_json("returned.json", {})
        returned = set(ledger.get(reader, [])) if window else set()
        kept = [e for e in entries if e["fqn"] not in returned]
        withheld = [{"fqn": e["fqn"], "title": e["title"], "type": e["type"]}
                    for e in entries if e["fqn"] in returned]
        ledger.setdefault(reader, []).extend(e["fqn"] for e in kept)
        (state / "returned.json").write_text(json.dumps(ledger))
    else:
        kept, withheld = without_held(entries, keys)
    return {
        "conventions": [], "knowledge": kept, "withheld": withheld,
        "withheld_knowledge": len(withheld), "knowledge_candidates": len(entries),
    }


code, body = 404, "{}"
if method == "GET" and path == "/api/v1/projects/" + os.environ["STUB_PROJECT"]:
    code, body = 200, json.dumps({"id": os.environ["STUB_PROJECT"], "name": "limits-fixture",
                                  "company_id": os.environ["STUB_COMPANY"]})
elif method == "POST" and path.endswith("/members"):
    code, body = 201, MemberResponse(user_id=os.environ["STUB_MEMBER"],
                                     company_id=os.environ["STUB_COMPANY"],
                                     is_company_manager=True, status="active").model_dump_json()
elif method == "POST" and path == "/api/v1/auth/login":
    code, body = 200, json.dumps({"access_token": "member-token", "token_type": "bearer"})
elif method == "PUT" and path == "/api/v1/profile/context-delivery":
    (state / "limits.json").write_text(data)
    code = 500 if mutation == "write-answers-500" else 200
    body = ContextDeliveryLimits(**json.loads(data)).model_dump_json()
elif method == "GET" and path == "/api/v1/profile/context-delivery":
    code, body = 200, ContextDeliveryLimits(**stored()).model_dump_json()
elif method == "GET" and path.endswith("/context-delivery") and "/members/" in path:
    limits = {} if mutation == "admin-reads-another-key" else stored()
    code, body = 200, ContextDeliveryLimits(**limits).model_dump_json()
elif method == "POST" and path.endswith("/mcp/hooks/project-rules"):
    # mcp-server's own render of the rulebook the gateway would serve it (HK-1.2).
    size = 2 if mutation == "small-rulebook" else 20
    rulebook = [
        {"name": f"rule-{n}", "severity": "must", "scope": "project",
         "fqn": f"convention/rule-{n:02d}", "description": f"R{n:02d} " + "r" * 400}
        for n in range(size)
    ]
    sent = json.loads(data)
    if sent.get("session_id") and mutation != "lost-prompt-project":
        (state / "prompt.json").write_text(json.dumps(sent))
    if mutation == "hook-names-another-channel" and sent.get("channel") == "rules_per_prompt":
        sent["channel"] = "rulebook_at_start"
    _, rules_request = project_rules.request_from_wire(sent)
    person = DeliveryLimits() if mutation == "rules-route-ignores-the-limits" else person_limits(sent)
    limited = project_rules.under_limits(rules_request, person, account_from_wire(sent).spent)
    code, body = 200, json.dumps(limited.answer(rulebook))
elif method == "POST" and path.rstrip("/") == "/mcp":
    import asyncio
    from mcp_server.project_scope import ProjectScope, note_project, with_project_scope
    prompt = read_json("prompt.json", {})
    params = json.loads(data)["params"]
    assert params["name"] == "get_project_overview" and params["arguments"] == {}
    @with_project_scope
    async def overview():
        if prompt.get("session_id") == os.environ["STUB_SESSION"]:
            note_project(ProjectScope(prompt["project"], "fixture", "session"))
        return "overview"
    code, body = 200, json.dumps({"result": {"content": [{"text": asyncio.run(overview())}]}})
elif method == "POST" and path == project_path + "/knowledge":
    # Parsed with the route's own request model: a body the real route would refuse fails here.
    entry = KnowledgeCreate(**json.loads(data))
    fqn = os.environ["STUB_PROJECT"] + f"::knowledge/{entry.type}/{uuid.uuid4().hex}"
    known = read_json("knowledge.json", [])
    known.append({"fqn": fqn, "type": entry.type, "title": entry.title,
                  "content": entry.content, "patterns": entry.affected_patterns or [],
                  "content_hash": hashlib.sha256(entry.content.encode()).hexdigest()})
    (state / "knowledge.json").write_text(json.dumps(known))
    code, body = 201, json.dumps({"fqn": fqn, "linked_count": 1})
elif method == "GET" and path == project_path + "/context-for-path":
    code, body = 200, json.dumps(context_for_path(query))
elif method == "POST" and path.endswith("/mcp/hooks/file-context"):
    # mcp-server's own render of what the gateway would answer it, asked with the hook's own query and
    # the person's window (HK-1.2). A render that keys an entry it showed only by title says the
    # reader holds it.
    sent = json.loads(data)
    if mutation == "hook-sends-no-held":
        query.pop("held", None)
    project, file_request = file_context.request_from_wire(sent)
    limited = file_context.under_limits(file_request, person_limits(sent), account_from_wire(sent).spent)
    hook_query = [(k, v) for k, values in query.items() for v in values]
    forwarded = hook_query if mutation == "server-drops-the-window" else limited.context_query(hook_query)
    ctx = context_for_path(parse_qs(urlencode(forwarded)))
    reader = file_context.ReportAddress(session_id=query.get("session_id", [""])[0], project_id=project)
    answer = limited.answer(ctx, reader)
    if mutation == "keys-what-it-only-titled":
        hashes = {e["fqn"]: e["content_hash"] for e in ctx["knowledge"]}
        answer["knowledge_shown"] = [[f, k or (delivery_key(f, hashes[f]) if f in hashes else k)]
                                     for f, k in answer["knowledge_shown"]]
    code, body = 200, json.dumps(answer)
elif method == "DELETE":
    # The product's soft delete: the entry stops applying to anything.
    gone = path.rsplit("/knowledge/", 1)[-1]
    known = [e for e in read_json("knowledge.json", []) if not e["fqn"].endswith(gone)]
    (state / "knowledge.json").write_text(json.dumps(known))
    code, body = 204, ""

if out and out != "/dev/null":
    Path(out).write_text(body)
elif not out:
    sys.stdout.write(body)
if write_code:
    sys.stdout.write(str(code))
"""


class _Http:
    """The stand-in gateway over HTTP, for the Read hook: it runs on the program (HK-3.2), which asks
    mcp-server itself rather than through `curl`. Each request is handed to the same stand-in a `curl`
    call runs, as that call's arguments, so both roads meet one stand."""

    def __init__(self, gateway: Path, env: dict[str, str], scratch: Path) -> None:
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _forwarding(gateway, env, scratch))
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.mcp_url = f"http://127.0.0.1:{self._server.server_address[1]}/mcp"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _forwarding(gateway: Path, env: dict[str, str], scratch: Path) -> type[BaseHTTPRequestHandler]:
    class Forward(BaseHTTPRequestHandler):
        def _forward(self, method: str) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            sent, answer = scratch / f"sent-{uuid.uuid4().hex}", scratch / f"answer-{uuid.uuid4().hex}"
            sent.write_bytes(body)
            code = subprocess.run(  # noqa: S603 — the stand-in, as a curl call runs it
                [sys.executable, str(gateway), "-X", method, "-d", f"@{sent}", "-o", str(answer),
                 "-w", "%{http_code}", f"http://{self.headers.get('Host', 'stub')}{self.path}"],
                capture_output=True, text=True, check=False, timeout=60,
                env={**env, "STUB_SESSION": self.headers.get("X-AI-Council-Session-ID", "")},
            ).stdout.strip()
            reply = answer.read_bytes() if answer.exists() else b""
            self.send_response(int(code) if code.isdigit() else 502)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def do_GET(self) -> None:  # noqa: N802 — the stdlib's name
            self._forward("GET")

        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            self._forward("POST")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
            """Quiet."""

    return Forward


def _run(tmp_path: Path, *, mutation: str = "",
         switch: str | None = None, analysed_tree: bool = True, mcp: bool = True,
         hook_program: str | None = None) -> str:
    state = tmp_path / "gateway"
    state.mkdir()
    (tmp_path / "gateway.py").write_text(_GATEWAY)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(
        f'#!/bin/bash\nexec "{sys.executable}" "{tmp_path / "gateway.py"}" "$@"\n',
    )
    (bin_dir / "curl").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SMOKE_", "STUB_"))}
    env.update(hook_isolation_env())
    env.update({
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path / "home"),
        "STUB_STATE": str(state),
        "STUB_MUTATION": mutation,
        "STUB_PROJECT": _PROJECT,
        "STUB_COMPANY": _COMPANY,
        "STUB_MEMBER": _MEMBER,
        "STUB_SYS_PATH": json.dumps(sys.path),
        "STUB_INSTALLATION_WINDOW": str(INSTALLATION_WINDOW),
        "SMOKE_CONTEXT_DELIVERY_LIMIT": "1500",
        "SMOKE_HOOK_PROGRAM": str(program()) if hook_program is None else hook_program,
        # The stand-in starts a Python process per request; on a loaded gate that can outlast the
        # hook's 5 s default and put the service in the machine's away memory for 30 s.
        "AI_COUNCIL_TIMEOUT": "30",
    })
    http = _Http(tmp_path / "gateway.py", env, state)
    if mcp:
        env["SMOKE_MCP_URL"] = http.mcp_url
    (tmp_path / "home").mkdir()
    if analysed_tree:
        # The smoke's analysed fixture, as the host sees it: the Read hook asks about a file in it.
        tree = tmp_path / "analysed"
        (tree / SUBJECT).parent.mkdir(parents=True)
        (tree / SUBJECT).write_text("def report() -> int:\n    return 1\n")
        env["SMOKE_REPO_HOST_PATH"] = str(tree)
    if switch is not None:
        env["SMOKE_CONTEXT_DELIVERY_LEG"] = switch
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        BASE="http://stub"
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        smoke_curl() {{ curl "$@"; }}
        source {LEG}
        context_delivery_leg {_PROJECT}
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    try:
        proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["/bin/bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
            timeout=180, env=env, check=False,
        )
    finally:
        http.close()
    assert proc.returncode == 0, f"the leg must never end the gate:\n{proc.stdout}\n{proc.stderr}"
    return proc.stdout


def _verdicts(out: str) -> dict[str, str]:
    verdicts: dict[str, str] = {}
    for line in out.splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] in ("PASS", "FAIL") and words[1] in MARKERS:
            verdicts[words[1]] = words[0]
    return verdicts


def _only_red(out: str, marker: str) -> None:
    verdicts = _verdicts(out)
    assert set(verdicts) == set(MARKERS), out
    assert verdicts[marker] == "FAIL", out
    assert all(verdicts[m] == "PASS" for m in MARKERS if m != marker), out


def test_control_a_gateway_that_keeps_its_promise_is_green(tmp_path: Path) -> None:
    out = _run(tmp_path)
    assert _verdicts(out) == dict.fromkeys(MARKERS, "PASS"), out
    assert "TOTALS pass=8 fail=0 warn=0" in out


def test_a_prompt_without_its_project_reddens_the_first_call(tmp_path: Path) -> None:
    out = _run(tmp_path, mutation="lost-prompt-project")
    _only_red(out, "prompt[first-project]")
    assert "FAIL  prompt[first-project]" in out or "FAIL prompt[first-project]" in out


def test_a_remote_gate_without_its_mcp_endpoint_says_the_prompt_markers_are_not_verified(
    tmp_path: Path,
) -> None:
    """The prompt hook and the Read hook have their texts rendered by mcp-server (HK-1.2). Aimed at a
    remote install with no SMOKE_MCP_URL, the leg must not let a hook ask the mcp-server of this
    machine — that would judge another stand — and must not read the silence as a pass."""
    out = _run(tmp_path, mcp=False)

    verdicts = _verdicts(out)
    rendered_there = ("prompt[first-project]", "limits[control-unbounded]", "limits[prompt-bounded]",
                      "limits[window-control]", "limits[window-honoured]", "limits[unseen-not-held]")
    assert not set(rendered_there) & set(verdicts), out
    assert all(verdicts[m] == "PASS" for m in verdicts), out
    assert len(verdicts) == len(MARKERS) - len(rendered_there), out
    assert "SMOKE_MCP_URL is not set" in out and "limits[window-control], limits[window-honoured]" in out, out
    calls = (tmp_path / "gateway" / "calls.log").read_text().splitlines()
    assert any(ln.endswith("/api/v1/profile/context-delivery") for ln in calls), "control: the leg ran"
    asked = [ln for ln in calls if "/mcp/hooks/" in ln and not ln.startswith("POST 127.0.0.1:9/")]
    assert asked == [], f"a hook asked a render of a stand the leg cannot name: {asked}"


def test_a_write_that_answers_500_reddens_stored(tmp_path: Path) -> None:
    out = _run(tmp_path, mutation="write-answers-500")
    _only_red(out, "limits[stored]")
    assert "FAIL  limits[stored]" in out or "FAIL limits[stored]" in out


def test_an_administrator_route_reading_another_key_reddens_its_marker(tmp_path: Path) -> None:
    out = _run(tmp_path, mutation="admin-reads-another-key")
    _only_red(out, "limits[admin-reads-the-same]")
    assert "FAIL limits[admin-reads-the-same]" in " ".join(out.split())


def test_a_rulebook_smaller_than_the_limit_reddens_the_control(tmp_path: Path) -> None:
    """Without it the bounded run cannot tell a limit from a small rulebook."""
    out = _run(tmp_path, mutation="small-rulebook")
    _only_red(out, "limits[control-unbounded]")
    assert "FAIL limits[control-unbounded]" in " ".join(out.split())


def test_a_hook_that_names_another_channel_reddens_prompt_bounded(tmp_path: Path) -> None:
    """The prompt hook is the program (HK-3.3), so the mutation is its request on the wire: the
    route reads the body a hook naming the rulebook's channel would have sent. That the program
    names its own channel is held by `council-hooks/tests/project_conventions.rs` and by
    `tests/unit/test_hooks/test_the_hooks_send_their_window_to_the_rules_route.py`."""
    out = _run(tmp_path, mutation="hook-names-another-channel")
    _only_red(out, "limits[prompt-bounded]")
    assert "FAIL limits[prompt-bounded]" in " ".join(out.split())


def test_a_server_that_ignores_the_person_s_limits_reddens_prompt_bounded(tmp_path: Path) -> None:
    out = _run(tmp_path, mutation="rules-route-ignores-the-limits")
    _only_red(out, "limits[prompt-bounded]")
    assert "FAIL limits[prompt-bounded]" in " ".join(out.split())


def test_a_server_that_never_withholds_reddens_the_window_control(tmp_path: Path) -> None:
    """Without the control, "a window of 0 re-delivers" passes on a server that re-delivers anyway."""
    out = _run(tmp_path, mutation="never-withholds")
    _only_red(out, "limits[window-control]")
    assert "FAIL limits[window-control]" in " ".join(out.split())


def test_a_server_that_does_not_add_the_person_s_window_reddens_window_honoured(tmp_path: Path) -> None:
    """mcp-server adds the person's window to the Read hook's query (HK-1.2); dropping it there
    leaves graph-service with the installation's."""
    out = _run(tmp_path, mutation="server-drops-the-window")
    _only_red(out, "limits[window-honoured]")
    assert "FAIL limits[window-honoured]" in " ".join(out.split())


def test_a_read_hook_that_does_not_send_what_it_holds_reddens_the_window_control(
    tmp_path: Path,
) -> None:
    """KC-0.1: the reader's evidence rides `held`; a hook that stops sending it is withheld nothing.

    The query arrives at the stand without `held`, as it does from such a hook. That the program sends
    it is held in `council-hooks/tests/render_parity.rs` (what a reader holds, said as
    `hook_held_query` says it) and `council-hooks/tests/context_hook.rs`."""
    out = _run(tmp_path, mutation="hook-sends-no-held")
    _only_red(out, "limits[window-control]")
    assert "FAIL limits[window-control]" in " ".join(out.split())


def test_a_server_that_withholds_what_it_returned_reddens_unseen_not_held(tmp_path: Path) -> None:
    """The defect KC-0.1 removes: the server withheld every entry it had RETURNED to the session, and
    an entry the reader saw only by name was withheld as one it held."""
    out = _run(tmp_path, mutation="withholds-what-it-returned")
    _only_red(out, "limits[unseen-not-held]")
    assert "FAIL limits[unseen-not-held]" in " ".join(out.split())


def test_a_render_that_records_a_title_as_held_reddens_unseen_not_held(tmp_path: Path) -> None:
    """The render names what it showed WHOLE with its version's key; one that keyed an entry it showed
    only by title and address (the middle tier, a quote until KC-1.1) would have the hook record that
    the reader holds it."""
    out = _run(tmp_path, mutation="keys-what-it-only-titled")
    _only_red(out, "limits[unseen-not-held]")
    assert "FAIL limits[unseen-not-held]" in " ".join(out.split())


def test_a_hop_that_drops_the_window_reddens_window_honoured(tmp_path: Path) -> None:
    """The class the marker exists for: a new field lost between the hook and graph-service."""
    out = _run(tmp_path, mutation="drops-the-window")
    _only_red(out, "limits[window-honoured]")
    assert "FAIL limits[window-honoured]" in " ".join(out.split())


def test_without_a_hook_program_the_leg_says_its_hooks_cannot_run(tmp_path: Path) -> None:
    """The prompt and Read hooks run on the program (HK-3.3, HK-3.2): with none to be had, the leg
    names that as a FAIL of its own instead of reading the hooks' silence as a limit or a withheld
    repeat."""
    out = _run(tmp_path, hook_program=str(tmp_path / "no-such-program"))
    assert "FAIL limits[hook-program]" in " ".join(out.split()), out
    assert "no hook program to run the prompt and Read hooks with" in " ".join(out.split()), out


def test_without_an_analysed_tree_the_window_is_declared_unverified(tmp_path: Path) -> None:
    """A skip the leg declares, and one whose condition is the stand's, not the window's."""
    out = _run(tmp_path, analysed_tree=False)
    assert _verdicts(out) == dict.fromkeys(PROMPT_MARKERS, "PASS"), out
    assert "WARN" in out and "redelivery window" in out and "NOT verified" in out, out


@pytest.mark.parametrize("switch", ["0"])
def test_switched_off_it_says_what_was_not_verified(tmp_path: Path, switch: str) -> None:
    out = _run(tmp_path, switch=switch)
    assert "SKIP" in out and "NOT verified" in out
    assert _verdicts(out) == {}


def test_the_stand_in_answers_with_the_routes_own_models() -> None:
    """The fixture's keys come from the producer: a renamed field breaks here, not on the stand."""
    assert "rules_per_prompt" in ContextDeliveryLimits.model_fields
    assert "knowledge_redelivery_minutes" in ContextDeliveryLimits.model_fields
    assert "user_id" in MemberResponse.model_fields
    assert "affected_patterns" in KnowledgeCreate.model_fields
