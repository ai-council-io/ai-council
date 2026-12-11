"""Smoke leg 16zj (brief by class name) must go red when a class's brief speaks only for itself, names
no file, or does not open its file's place in the KB-first gate.

The defect is `knowledge/note/8c78851ce7374f6e95e88c81f5ac2622` (keycloak, 2026-10-27); why no gate
saw it is `knowledge/note/3fb42d91139f4f6186486b1faf4d31d7`. The REAL leg is ``source``-d under the
smoke's ``set -euo pipefail`` and drives the REAL marker and gate (``council-hooks kb-marker``,
``council-hooks kb-gate``). Two things are
stood in for, each answering in the producer's own terms:

* the gateway (``curl`` on PATH): knowledge writes and deletes, the body parsed with the route's own
  ``KnowledgeCreate``;
* the MCP server (a thread holding its own socket, ``SMOKE_MCP_URL``): ``brief_me_on`` answered by
  the REAL formatter, ``mcp_server.tools.enforcement._fmt_brief``, over the gateway's own
  ``BriefMeOnResponse`` — so the ``file="…"`` attribute and the titles the leg reads are the ones the
  product prints.

    control — a product that keeps its promise            six PASS
    the brief names no file                               FAIL names-its-file, opens-its-place not judged
    the class does not speak for its file                 FAIL carries-its-file
    the class does not speak for its methods              FAIL carries-its-methods
    the class speaks for itself alone (the old product)   FAIL carries-its-file and carries-its-methods
    the file's brief carries nothing                      FAIL path-brief-carries-both, the class's two not judged
    a gate that lets everything through                   FAIL gate-refuses-unasked
    a marker hook that never reads a brief                FAIL opens-its-place
    the material binds to nothing                         WARN naming it, no marker, nothing left behind
    no analysed tree                                      WARN naming what was not verified
    switched off                                          SKIP naming what was not verified
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from api_gateway.schemas.enforcement import BriefMeOnResponse, KnowledgeItemSchema
from api_gateway.schemas.knowledge import KnowledgeCreate
from mcp_server.tools.enforcement import _fmt_brief

from tests.council_hooks_program import program as council_hooks_program
from tests.hook_invocation_gate import hook_isolation_env

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "brief-by-name-leg.sh"

_PROJECT = "55555555-5555-5555-5555-555555555555"
#: Where the smoke's project stores the fixture: under the directory `run-tests.sh` copies it to.
_STORED = ".ai-council-smoke/inventory/models.py"
SUBJECT = "inventory/models.py"
METHOD = "inventory.models.Item.needs_restock"
MARKERS = (
    "brief-by-name[path-brief-carries-both]", "brief-by-name[names-its-file]",
    "brief-by-name[carries-its-file]", "brief-by-name[carries-its-methods]",
    "brief-by-name[gate-refuses-unasked]", "brief-by-name[opens-its-place]",
)

# The stand-in gateway: one process per call, state in a file, bodies parsed with the route's model.
_GATEWAY = """\
import json, os, sys, uuid
from pathlib import Path

sys.path[:0] = json.loads(os.environ["STUB_SYS_PATH"])
from api_gateway.schemas.knowledge import KnowledgeCreate

state = Path(os.environ["STUB_STATE"])
args = sys.argv[1:]
method, data, out, write_code, url = "GET", "", "", False, ""
i = 0
while i < len(args):
    a = args[i]
    if a == "-X":
        method = args[i + 1]; i += 2; continue
    if a in ("-d", "--data"):
        data = args[i + 1]; i += 2; continue
    if a == "-o":
        out = args[i + 1]; i += 2; continue
    if a == "-w":
        write_code = True; i += 2; continue
    if a in ("-H", "--connect-timeout", "--max-time", "--retry", "--retry-delay", "-m"):
        i += 2; continue
    if a.startswith("http"):
        url = a
    i += 1
path = "/" + url.split("://", 1)[-1].split("/", 1)[-1].split("?", 1)[0]
known_file = state / "knowledge.json"
known = json.loads(known_file.read_text()) if known_file.exists() else []
code, body = 404, "{}"
if method == "POST" and path == "/api/v1/projects/" + os.environ["STUB_PROJECT"] + "/knowledge":
    entry = KnowledgeCreate(**json.loads(data))
    fqn = os.environ["STUB_PROJECT"] + f"::knowledge/{entry.type}/{uuid.uuid4().hex}"
    known.append({"fqn": fqn, "type": entry.type, "title": entry.title, "content": entry.content,
                  "patterns": entry.affected_patterns or []})
    known_file.write_text(json.dumps(known))
    linked = 0 if os.environ.get("STUB_MUTATION") == "binds-nothing" else 1
    code, body = 201, json.dumps({"fqn": fqn, "linked_count": linked})
elif method == "DELETE" and "/knowledge/" in path:
    gone = path.rsplit("/knowledge/", 1)[-1]
    known_file.write_text(json.dumps([e for e in known if e["fqn"] != gone]))
    code, body = 204, ""
if out and out != "/dev/null":
    Path(out).write_text(body)
elif not out:
    sys.stdout.write(body)
if write_code:
    sys.stdout.write(str(code))
"""


def _brief(state: Path, mutation: str, target: str) -> str:
    """What the product answers `brief_me_on(target)` with, through the gateway's model and the real
    formatter. The mutation is the product's defect, not the leg's."""
    known = json.loads((state / "knowledge.json").read_text()) if (state / "knowledge.json").exists() else []
    on_file = [e for e in known if SUBJECT in e["patterns"]]
    on_method = [e for e in known if METHOD in e["patterns"]]
    if target == SUBJECT:
        entries = [] if mutation == "path-carries-nothing" else on_file + on_method
        target_fqn, target_type, target_file = f"file/{_STORED}", "File", _STORED
    else:
        entries = {
            "class-without-holders": on_method, "class-without-contents": on_file,
            "class-speaks-for-itself": [],
        }.get(mutation, on_method + on_file)
        target_fqn, target_type = "python_class/.ai-council-smoke.inventory.models.Item", "Class"
        target_file = "" if mutation == "brief-names-no-file" else _STORED
    response = BriefMeOnResponse(
        target_fqn=target_fqn, target_type=target_type, target_file=target_file,
        knowledge=[KnowledgeItemSchema(fqn=e["fqn"], type=e["type"], title=e["title"], content=e["content"],
                                       matched_by=e["patterns"]) for e in entries],
    )
    return _fmt_brief(response.model_dump())


@pytest.fixture
def mcp(tmp_path: Path) -> Iterator[tuple[str, Path, dict[str, str]]]:
    """A stand-in MCP server keeping its own socket; `brief_me_on` only, as the leg calls it."""
    state = tmp_path / "gateway"
    state.mkdir()
    settings: dict[str, str] = {"mutation": ""}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — the stdlib's name
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            params = request["params"]
            assert params["name"] == "brief_me_on", params
            assert params["arguments"]["project"] == _PROJECT, params
            text = _brief(state, settings["mutation"], params["arguments"]["target"])
            body = json.dumps({"jsonrpc": "2.0", "id": request["id"],
                               "result": {"content": [{"type": "text", "text": text}]}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the stdlib's name
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/mcp", state, settings
    finally:
        server.shutdown()
        server.server_close()


def _run(tmp_path: Path, mcp: tuple[str, Path, dict[str, str]], *, mutation: str = "",
         switch: str | None = None, analysed_tree: bool = True,
         program: Path | None = None) -> str:
    url, state, settings = mcp
    settings["mutation"] = mutation
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "gateway.py").write_text(_GATEWAY)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(f'#!/bin/bash\nexec "{sys.executable}" "{tmp_path / "gateway.py"}" "$@"\n')
    (bin_dir / "curl").chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SMOKE_", "STUB_"))}
    env.update(hook_isolation_env())
    env.update({
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path / "home"),
        "STUB_STATE": str(state), "STUB_MUTATION": mutation, "STUB_PROJECT": _PROJECT,
        "STUB_SYS_PATH": json.dumps(sys.path),
        "SMOKE_MCP_URL": url,
    })
    (tmp_path / "home").mkdir()
    if analysed_tree:
        tree = tmp_path / "analysed"
        (tree / SUBJECT).parent.mkdir(parents=True)
        (tree / SUBJECT).write_text("class Item:\n    def needs_restock(self) -> bool:\n        return True\n")
        env["SMOKE_REPO_HOST_PATH"] = str(tree)
    if switch is not None:
        env["SMOKE_BRIEF_BY_NAME_LEG"] = switch
    # The gate runs on the hook program: the one built from this tree, unless a case brings its own.
    env["SMOKE_HOOK_PROGRAM"] = str(program if program is not None else council_hooks_program())
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        BASE="http://stub"
        TOKEN="smoke-token"
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        source {LEG}
        brief_by_name_leg {_PROJECT}
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """))
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["/bin/bash", str(driver)], cwd=str(REPO), capture_output=True, text=True,
        timeout=180, env=env, check=False,
    )
    assert proc.returncode == 0, f"the leg must never end the gate:\n{proc.stdout}\n{proc.stderr}"
    return proc.stdout


def _verdicts(out: str) -> dict[str, str]:
    verdicts: dict[str, str] = {}
    for line in out.splitlines():
        words = line.split()
        if len(words) >= 2 and words[0] in ("PASS", "FAIL"):
            marker = words[1].rstrip(":")
            if marker in MARKERS:
                verdicts[marker] = words[0]
    return verdicts


def _flat(out: str) -> str:
    return " ".join(out.split())


def _left_behind(mcp: tuple[str, Path, dict[str, str]]) -> list[dict]:
    known = mcp[1] / "knowledge.json"
    return json.loads(known.read_text()) if known.exists() else []


def test_control_a_product_that_keeps_its_promise_is_green(tmp_path: Path, mcp) -> None:
    out = _run(tmp_path, mcp)
    assert _verdicts(out) == dict.fromkeys(MARKERS, "PASS"), out
    assert "TOTALS pass=6 fail=0 warn=0" in out, out
    assert _left_behind(mcp) == [], "the leg must take back what it planted"


def test_a_brief_that_names_no_file_reddens_names_its_file(tmp_path: Path, mcp) -> None:
    out = _run(tmp_path, mcp, mutation="brief-names-no-file")
    verdicts = _verdicts(out)
    assert verdicts["brief-by-name[names-its-file]"] == "FAIL", out
    assert "FAIL brief-by-name[names-its-file]" in _flat(out)
    assert "brief-by-name[opens-its-place]" not in verdicts, "judged without a file to open"
    assert "opens-its-place is UNVERIFIED" in out, out
    assert all(v == "PASS" for m, v in verdicts.items() if m != "brief-by-name[names-its-file]"), out


@pytest.mark.parametrize(("mutation", "marker"), [
    ("class-without-holders", "brief-by-name[carries-its-file]"),
    ("class-without-contents", "brief-by-name[carries-its-methods]"),
])
def test_a_class_that_drops_one_side_reddens_exactly_that_marker(
    tmp_path: Path, mcp, mutation: str, marker: str,
) -> None:
    out = _run(tmp_path, mcp, mutation=mutation)
    verdicts = _verdicts(out)
    assert set(verdicts) == set(MARKERS), out
    assert [m for m, v in verdicts.items() if v == "FAIL"] == [marker], out


def test_the_carries_markers_are_reddened_literally(tmp_path: Path, mcp) -> None:
    """The gate of smoke markers reads the red lines as literals."""
    holders = _flat(_run(tmp_path / "a", mcp, mutation="class-without-holders"))
    contents = _flat(_run(tmp_path / "b", mcp, mutation="class-without-contents"))
    assert "FAIL brief-by-name[carries-its-file]" in holders
    assert "FAIL brief-by-name[carries-its-methods]" in contents


def test_the_old_product_a_class_speaking_for_itself_reddens_both(tmp_path: Path, mcp) -> None:
    """ADR-186 before its 2026-10-27 amendment: the keycloak answer, "No saved knowledge"."""
    out = _run(tmp_path, mcp, mutation="class-speaks-for-itself")
    verdicts = _verdicts(out)
    assert verdicts["brief-by-name[carries-its-file]"] == "FAIL", out
    assert verdicts["brief-by-name[carries-its-methods]"] == "FAIL", out
    assert verdicts["brief-by-name[path-brief-carries-both]"] == "PASS", out


def test_a_file_brief_that_carries_nothing_reddens_the_control_alone(tmp_path: Path, mcp) -> None:
    """Without the control, a class brief with no entries could mean "the material never landed"."""
    out = _run(tmp_path, mcp, mutation="path-carries-nothing")
    verdicts = _verdicts(out)
    assert verdicts["brief-by-name[path-brief-carries-both]"] == "FAIL", out
    assert "FAIL brief-by-name[path-brief-carries-both]" in _flat(out)
    assert "brief-by-name[carries-its-file]" not in verdicts, out
    assert "brief-by-name[carries-its-methods]" not in verdicts, out
    assert "carries-its-file and carries-its-methods are UNVERIFIED" in out, out


def test_a_gate_that_lets_everything_through_reddens_its_control(tmp_path: Path, mcp) -> None:
    """The gate is the hook program since HK-3.2: one that reads its payload and says nothing."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    silent = tmp_path / "silent-program"
    silent.write_text("#!/bin/sh\ncat >/dev/null\nexit 0\n")
    silent.chmod(0o755)
    out = _run(tmp_path, mcp, program=silent)
    verdicts = _verdicts(out)
    assert verdicts["brief-by-name[gate-refuses-unasked]"] == "FAIL", out
    assert "FAIL brief-by-name[gate-refuses-unasked]" in _flat(out)
    assert "brief-by-name[opens-its-place]" not in verdicts, "judged against a gate that refuses nothing"


def test_a_marker_hook_that_never_reads_a_brief_reddens_opens_its_place(tmp_path: Path, mcp) -> None:
    """The hook as it was before 2026-10-27: it knew only that the base was asked, not about what.

    The marker is the hook program since HK-3.3, so the mutation is a program that hands
    `kb-marker` its payload without the tool's answer and runs the real program on it.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    blind = tmp_path / "blind-marker-program"
    blind.write_text(textwrap.dedent(f"""\
        #!/bin/bash
        if [ "${{3:-}}" = kb-marker ]; then
          payload="$("{sys.executable}" -c 'import json, sys
        body = json.load(sys.stdin); body.pop("tool_response", None); print(json.dumps(body))')"
          exec "{council_hooks_program()}" "$@" <<<"$payload"
        fi
        exec "{council_hooks_program()}" "$@"
    """))
    blind.chmod(0o755)
    out = _run(tmp_path, mcp, program=blind)
    verdicts = _verdicts(out)
    assert [m for m, v in verdicts.items() if v == "FAIL"] == ["brief-by-name[opens-its-place]"], out
    assert "FAIL brief-by-name[opens-its-place]" in _flat(out)


def test_material_that_binds_to_nothing_is_declared_and_taken_back(tmp_path: Path, mcp) -> None:
    out = _run(tmp_path, mcp, mutation="binds-nothing")
    assert _verdicts(out) == {}, out
    assert "could not plant its material" in out and "bound to nothing" in out, out
    assert "UNVERIFIED" in out
    assert _left_behind(mcp) == [], "an entry that binds to nothing is taken back at once"


def test_without_an_analysed_tree_it_says_what_was_not_verified(tmp_path: Path, mcp) -> None:
    out = _run(tmp_path, mcp, analysed_tree=False)
    assert _verdicts(out) == {}, out
    assert "WARN" in out and "UNVERIFIED" in out, out


def test_switched_off_it_says_what_was_not_verified(tmp_path: Path, mcp) -> None:
    out = _run(tmp_path, mcp, switch="0")
    assert "SKIP" in out and "NOT verified" in out, out
    assert _verdicts(out) == {}


def test_the_stand_ins_answer_with_the_producers_own_models() -> None:
    """The keys the stand-ins fill come from the producer: a renamed field breaks here, not on the stand."""
    assert "target_file" in BriefMeOnResponse.model_fields
    assert "affected_patterns" in KnowledgeCreate.model_fields
    tag = _fmt_brief(BriefMeOnResponse(target_fqn="python_class/x.Item", target_type="Class",
                                       target_file=_STORED).model_dump()).splitlines()[0]
    assert f'file="{_STORED}"' in tag, tag
