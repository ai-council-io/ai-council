"""Smoke leg 16zzm, driven offline: green on a register that works, red on each way it can break — and red, one
marker at a time, under the leg's own knob `SMOKE_DEFECT_REGISTER_BREAK` on the register that works.

The leg is sourced for real and talks through the gate's real MCP client (`smoke_mcp_call`) and real curl. Only the
stand is a stand-in, and it is built from the product's own pieces rather than from a belief about them: the tag
composition, the transition rule, the tag swap and the register's rendering are `mcp_server.tools.defects_tool`'s
functions, and the rule on a defect's tags is graph-service's `defect_tags_refusal`. What the stand writes itself is
the glue those tools put around them — the receipts' first lines, which the leg reads.

The search for commits that say they fix a defect (DF-7.5) is the orchestrator's own activity, run on the git
repository the leg builds in its fixture directory, and printed by mcp-server's own block. The stand's branch pass only
links Council's clone slot to that directory, as the product's pass does for a local repository — before it, the
search reads nothing there.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import textwrap
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest
from graph_service.domain.knowledge.defect_tags import defect_tags_refusal, register_counts, title_status
from mcp_server.tools import defects_tool as dt
from mcp_server.tools.defect_fix_commits import FixSearch, FixSearchUnread
from mcp_server.xml_text import from_xml
from orchestrator_service.activities import defect_fix_commits as fix_activity
from orchestrator_service.activities.sync_branches import ReposToSync, RepoToSync

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "defect-register-leg.sh"
PROJECT = "p-defects"
#: The leg's repository as the product names a local one: its directory without the leading dot.
FIX_REPO = "ai-council-smoke-defect-fix"

MARKERS = (
    "defects[filed]", "defects[counted-open]", "defects[vocabulary-read]", "defects[fix-commit-named]",
    "defects[moved-tags-kept]", "defects[fixed-needs-evidence]", "defects[statusless-refused]",
    "defects[status-title-refused]", "defects[literal-text-preserved]",
)


@dataclass
class Register:
    """The stand's store and its behaviour; `mode` names the one way it is broken, "works" when it is not."""

    mode: str = "works"
    entries: dict[str, dict[str, Any]] = field(default_factory=dict)
    project_answer: int = 201
    #: The leg's fixture directory (it builds its repository there) and Council's clones root.
    host: Path = Path()
    clones: Path = Path()

    def refusal(self, tags: list[str], title: str | None = None) -> dict[str, Any] | None:
        if self.mode == "invariant-lifted":  # DF-3.1's rule on the tags lifted; DF-7.2's on the title kept
            return defect_tags_refusal(tags, title=title) if title and title_status(title) else None
        if self.mode == "title-unread":  # the check asked without the title — the shape the road gate forbids
            return defect_tags_refusal(tags)
        return defect_tags_refusal(tags, title=title)

    def store(self, title: str, content: str, tags: list[str]) -> str:
        refused = self.refusal(tags, title)
        if refused:
            return f"<knowledge_error>\n{refused['error']}\n</knowledge_error>"
        fqn = f"{PROJECT}::knowledge/note/{len(self.entries) + 1:08x}aaaabbbbccccdddd"
        self.entries[fqn] = {"fqn": fqn, "title": title, "content": content, "tags": tags,
                             "created_at": datetime.now(UTC).isoformat()}
        return f'<knowledge_stored fqn="{fqn}" upserted="false">\n  "{title}" (note) stored.\n</knowledge_stored>'

    def create_defect(self, args: dict[str, Any]) -> str:
        if args.get("severity") not in dt.SEVERITIES:
            return "Error executing tool create_defect: 1 validation error for create_defectArguments severity"
        tags = [dt.DEFECT, f"{dt.STATUS_PREFIX}open", f"{dt.SEVERITY_PREFIX}{args['severity']}",
                f"{dt.COMPONENT_PREFIX}{dt.component_slug(args['component'])}"]
        if self.mode == "files-without-status":
            tags = [t for t in tags if not t.startswith(dt.STATUS_PREFIX)]
        return self.store(args["title"], dt.defect_body(args["symptom"], args.get("observed", "")), tags)

    def update_defect(self, args: dict[str, Any]) -> str:
        entry = self.entries[args["fqn"]]
        change = dt.StatusChange(args["status"], args.get("note", ""), args.get("evidence", ""),
                                 args.get("severity") or "")
        if self.mode == "moves-severity-too":
            change = dt.StatusChange(change.status, change.note, change.evidence, "major")
        if set(dt.changed_tags(entry["tags"], change)) == set(entry["tags"]):
            return "<knowledge_unchanged>nothing was written</knowledge_unchanged>"
        refused = "" if self.mode == "fixes-without-evidence" else dt.change_refusal(dt.DefectTags.of(entry["tags"]),
                                                                                   change)
        if refused:
            return f"<defect_error>{refused}</defect_error>"
        tags = dt.changed_tags(entry["tags"], change)
        graph = self.refusal(tags)
        if graph:
            return f"<knowledge_error>\n{graph['error']}\n</knowledge_error>"
        before = dt.DefectTags.of(entry["tags"]).status_label
        entry["tags"] = tags
        entry["content"] = dt.appended(entry["content"], dt.status_section(before, change, "2026-12-04"))
        return f'<knowledge_updated fqn="{entry["fqn"]}">\n  status {before} → {change.status}.\n</knowledge_updated>'

    def list_defects(self, args: dict[str, Any]) -> str:
        rows = [e for e in self.entries.values() if dt.DEFECT in e["tags"]]
        # As `list_defects` does: the search asks about the open defects of the rows READ, before any rendering.
        active = sorted(dt.short_id(e["fqn"]) for e in rows if dt.DefectTags.of(e["tags"]).status in dt.ACTIVE)
        computed = dt.Computed(self.vocabulary(), self.fix_search(active) if active else None)
        if self.mode == "forgets-in-the-count":  # the register loses the entry it read
            rows = []
        register = {"counts": register_counts(e["tags"] for e in rows), "rows": rows}  # GetDefectRegister (DF-7.7)
        return dt.render_defects(register, dt.RowFilter(args.get("status", "active"), "", ""), offset=0,
                                 today=datetime.now(UTC), computed=computed)

    def fix_search(self, ids: list[str]) -> FixSearch:
        """The orchestrator's activity on Council's clone slot of the leg's repository — or the ways it can break."""
        if self.mode == "fix-search-unread":
            return FixSearchUnread("the gateway answered 503")
        if self.mode == "fix-search-asks-another-id":
            ids = ["0123abcd"]
        return asyncio.run(fix_activity.find_defect_fix_commits(PROJECT, "", "", ids))

    def branch_pass(self) -> None:
        """What the product's pass does for a local repository nobody analysed: link its clone slot to the tree."""
        if self.mode == "pass-prepares-nothing":
            return
        slot = self.clones / PROJECT / FIX_REPO
        slot.parent.mkdir(parents=True, exist_ok=True)
        if not slot.exists():
            slot.symlink_to(self.host)

    def vocabulary(self) -> dt.Vocabulary:
        """The leg's project is never analysed; `analysed` is the race where an analysis got there first."""
        if self.mode == "vocabulary-unread":
            return dt.VocabularyUnread("graph-service is unavailable")
        if self.mode == "analysed":
            return {"analysed": True, "groups": [], "path_segments": ["services"], "components": ["services"]}
        return {"analysed": False}

    def list_knowledge(self, args: dict[str, Any]) -> str:
        found = [e for e in self.entries.values() if args.get("tags") in e["tags"]]
        return f'<knowledge shown="{len(found)}" total="{len(found)}"></knowledge>'

    def store_knowledge(self, args: dict[str, Any]) -> str:
        title, content = args["title"], args["content"]
        if self.mode == "decodes-literal-text":
            title, content = from_xml(title), from_xml(content)
        return self.store(title, content, list(args.get("tags") or []))

    def tool(self, name: str) -> Callable[[dict[str, Any]], str]:
        return {"create_defect": self.create_defect, "update_defect": self.update_defect,
                "list_defects": self.list_defects, "store_knowledge": self.store_knowledge,
                "list_knowledge": self.list_knowledge}[name]


def _handler(register: Register) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base class names it
            return

        def _send(self, code: int, payload: object) -> None:
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path == "/api/v1/projects":
                self._send(register.project_answer, {"id": PROJECT} if register.project_answer == 201 else {})
                return
            if self.path == f"/api/v1/projects/{PROJECT}/branches/sync":
                register.branch_pass()
                self._send(200, {"run_id": "pass-1", "still_running": False, "errors": []})
                return
            params = body["params"]
            text = register.tool(params["name"])(params["arguments"])
            result = {"content": [{"type": "text", "text": text}]}
            self._send(200, {"jsonrpc": "2.0", "id": body["id"], "result": result})

        def do_GET(self) -> None:
            path, _, query = self.path.partition("?")
            if path == f"/api/v1/projects/{PROJECT}/knowledge":
                word = parse_qs(query).get("name_match", [""])[0]
                found = [e for e in register.entries.values() if word and word in e["title"]]
                self._send(200, {"entries": found, "total": len(found)})
                return
            fqn = path.removeprefix(f"/api/v1/projects/{PROJECT}/knowledge/")
            entry = register.entries.get(fqn)
            self._send(200 if entry else 404, entry or {"detail": "not found"})

    return Handler


@pytest.fixture
def stand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Register, str]]:
    host = tmp_path / "projects" / ".ai-council-smoke-defect-fix"
    host.mkdir(parents=True)
    register = Register(host=host, clones=tmp_path / "clones")

    async def project_repos(project_id: str, requester: str, *, deadline: float | None = None) -> ReposToSync:
        del project_id, requester, deadline
        return ReposToSync(repos=[RepoToSync(name=FIX_REPO, repo_id="repo-fix", default_branch="main")])

    monkeypatch.setattr(fix_activity, "_resolve_repos", project_repos)
    monkeypatch.setattr(fix_activity.settings, "clones_dir", str(register.clones))
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(register))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield register, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _run(stand: tuple[Register, str], env: dict[str, str] | None = None) -> str:
    """Source the real leg against the stand; return what it printed, the totals and the exit status."""
    register, url = stand
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""; BASE="{url}"; TOKEN=t; AUTH="Authorization: Bearer t"
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "  WARN  $1"; echo "        $2"; WARN=$((WARN + 1)); }}
        smoke_curl() {{ curl -H "$AUTH" "$@"; }}
        source {LEG}
        smoke_own_project() {{ echo "OWNED $1 $2"; }}
        defect_register_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("SMOKE_")}
    environment.update({
        "SMOKE_MCP_URL": f"{url}/mcp", "SMOKE_REPO_PATH": "/projects/smoke",
        "SMOKE_DEFECT_FIX_HOST_PATH": str(register.host),
        "SMOKE_DEFECT_FIX_REPO_PATH": "/projects/.ai-council-smoke-defect-fix",
    })
    environment.update(env or {})
    proc = subprocess.run(["bash", "-c", driver], cwd=str(REPO), env=environment, capture_output=True, text=True,
                          timeout=120, check=False)
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def _verdicts(out: str) -> dict[str, str]:
    return {m: v for v, m in re.findall(r"(PASS|FAIL|WARN)\s+(defects\[[a-z-]+\])", out)}


def test_a_register_that_works_passes_every_marker(stand: tuple[Register, str]) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    out = _run(stand)

    assert _verdicts(out) == dict.fromkeys(MARKERS, "PASS"), out
    assert "TOTALS pass=9 fail=0 warn=0" in out, out
    assert f"OWNED {PROJECT} smoke-defects-" in out, "the project the leg makes is owned until it is gone"
    assert "exit=0" in out, out


def _only_red(out: str, marker: str) -> None:
    verdicts = _verdicts(out)
    assert verdicts.get(marker) == "FAIL", out
    assert all(v == "PASS" for m, v in verdicts.items() if m != marker), (
        f"only {marker} may be red; red from a neighbour reads the same: {out}"
    )
    assert "exit=0" in out, "a red marker must not end the gate"


def test_a_create_that_writes_no_status_fails_only_the_filed_marker(stand: tuple[Register, str]) -> None:
    """graph-service refuses the entry, nothing is filed — and the four markers that need it are not judged."""
    register, _ = stand
    register.mode = "files-without-status"
    out = _run(stand)

    assert "FAIL  defects[filed]" in out, out
    assert "create_defect filed nothing" in out, out
    assert "TOTALS pass=0 fail=1 warn=8" in out, out


def test_a_register_that_forgets_an_entry_in_its_count_fails_only_the_count_marker(
    stand: tuple[Register, str],
) -> None:
    register, _ = stand
    register.mode = "forgets-in-the-count"
    out = _run(stand)

    assert "FAIL  defects[counted-open]" in out, out
    assert "'0/0/0/absent', not 1/1/0/open" in out, out
    _only_red(out, "defects[counted-open]")


def test_a_register_that_cannot_read_the_vocabulary_fails_only_the_vocabulary_marker(
    stand: tuple[Register, str],
) -> None:
    """DF-7.3: "the vocabulary could not be read" is a true sentence and still not the answer the stand should give."""
    register, _ = stand
    register.mode = "vocabulary-unread"
    out = _run(stand)

    assert "FAIL  defects[vocabulary-read]" in out, out
    assert "reads 'unread'" in out, out
    _only_red(out, "defects[vocabulary-read]")


def test_an_analysis_that_got_there_first_still_passes_the_vocabulary_marker(stand: tuple[Register, str]) -> None:
    """The leg's component is no group and no directory of the project, so an analysed project names it foreign."""
    register, _ = stand
    register.mode = "analysed"
    out = _run(stand)

    assert "names smoke-leg as foreign" in out, out
    assert _verdicts(out) == dict.fromkeys(MARKERS, "PASS"), out


def test_a_status_change_that_touches_another_tag_fails_only_the_tags_kept_marker(
    stand: tuple[Register, str],
) -> None:
    register, _ = stand
    register.mode = "moves-severity-too"
    out = _run(stand)

    assert "FAIL  defects[moved-tags-kept]" in out, out
    assert "defect-severity-major" in out, out
    _only_red(out, "defects[moved-tags-kept]")


def test_a_fix_taken_without_evidence_fails_only_the_evidence_marker(stand: tuple[Register, str]) -> None:
    register, _ = stand
    register.mode = "fixes-without-evidence"
    out = _run(stand)

    assert "FAIL  defects[fixed-needs-evidence]" in out, out
    assert "to 'defect-status-fixed'" in out, out
    _only_red(out, "defects[fixed-needs-evidence]")


def test_a_product_without_the_tag_invariant_fails_only_the_statusless_marker(stand: tuple[Register, str]) -> None:
    """DF-3.1's rule lifted: the defect without a status is written, and the register counts it with no status."""
    register, _ = stand
    register.mode = "invariant-lifted"
    out = _run(stand)

    assert "FAIL  defects[statusless-refused]" in out, out
    assert "holds '1' entries by its title, not 0" in out, out
    _only_red(out, "defects[statusless-refused]")


def test_a_product_that_never_reads_the_title_fails_only_the_status_title_marker(
    stand: tuple[Register, str],
) -> None:
    """DF-7.2's rule unasked: a defect titled with its status is written whole."""
    register, _ = stand
    register.mode = "title-unread"
    out = _run(stand)

    assert "FAIL  defects[status-title-refused]" in out, out
    assert "holds '1' entries by its title, not 0" in out, out
    _only_red(out, "defects[status-title-refused]")


def test_decoding_literal_text_fails_only_the_roundtrip_marker(stand: tuple[Register, str]) -> None:
    register, _ = stand
    register.mode = "decodes-literal-text"
    out = _run(stand)
    assert "FAIL  defects[literal-text-preserved]" in out, out
    _only_red(out, "defects[literal-text-preserved]")


@pytest.mark.parametrize("case", [m.removeprefix("defects[").removesuffix("]") for m in MARKERS[1:]])
def test_each_knob_reddens_its_own_marker_on_the_register_that_works(
    stand: tuple[Register, str], case: str,
) -> None:
    """The knob changes what the leg asks, never the product: a register that is right answers it as a failure."""
    out = _run(stand, {"SMOKE_DEFECT_REGISTER_BREAK": case})

    _only_red(out, f"defects[{case}]")


def test_the_filed_knob_reddens_filed_and_judges_nothing_else(stand: tuple[Register, str]) -> None:
    out = _run(stand, {"SMOKE_DEFECT_REGISTER_BREAK": "filed"})

    assert "FAIL  defects[filed]" in out, out
    assert "validation error" in out, out
    assert "TOTALS pass=0 fail=1 warn=8" in out, out


@pytest.mark.parametrize(
    ("env", "project_answer", "said"),
    [
        ({"SMOKE_DEFECT_REGISTER_LEG": "0"}, 201, "SKIP  defect register leg (SMOKE_DEFECT_REGISTER_LEG=0)"),
        ({"SMOKE_REPO_PATH": ""}, 201, "WARN  defect register leg skipped"),
        ({}, 500, "WARN  defect register leg: its project could not be created (HTTP 500)"),
    ],
    ids=["switched-off", "no-repository-path", "no-project"],
)
def test_a_leg_that_cannot_run_says_so_and_asserts_nothing(
    stand: tuple[Register, str], env: dict[str, str], project_answer: int, said: str,
) -> None:
    register, _ = stand
    register.project_answer = project_answer
    out = _run(stand, env)

    assert said in out, out
    assert "PASS" not in out and "FAIL" not in out, out
    assert "exit=0" in out, out


def test_a_fix_search_that_could_not_run_fails_only_the_fix_commit_marker(stand: tuple[Register, str]) -> None:
    """DF-7.5: "the search did not run" is a true sentence and still not a commit named."""
    register, _ = stand
    register.mode = "fix-search-unread"
    out = _run(stand)

    assert "FAIL  defects[fix-commit-named]" in out, out
    assert "'unread:the gateway answered 503'" in out, out
    _only_red(out, "defects[fix-commit-named]")


def test_a_fix_search_that_asks_for_another_defect_fails_only_the_fix_commit_marker(
    stand: tuple[Register, str],
) -> None:
    """The commit is in the repository and the search ran; it was asked about the wrong defect, so it names none."""
    register, _ = stand
    register.mode = "fix-search-asks-another-id"
    out = _run(stand)

    assert "FAIL  defects[fix-commit-named]" in out, out
    assert "after the commit" in out, out
    _only_red(out, "defects[fix-commit-named]")


def test_a_search_with_no_clone_to_read_is_no_control_and_fails_only_the_fix_commit_marker(
    stand: tuple[Register, str],
) -> None:
    """The control of the marker: before the commit the search must have READ the repository. A search that read
    nothing finds nothing either, and that zero proves nothing about the commit the leg makes next."""
    register, _ = stand
    register.mode = "pass-prepares-nothing"
    out = _run(stand)

    assert "FAIL  defects[fix-commit-named]" in out, out
    assert "before the commit" in out, out
    _only_red(out, "defects[fix-commit-named]")


def test_the_commit_is_made_in_the_leg_s_own_repository(stand: tuple[Register, str]) -> None:
    """The leg builds its history where it was handed an empty directory, and the fix commit names its defect."""
    register, _ = stand
    out = _run(stand)

    log = subprocess.run(["git", "-C", str(register.host), "log", "--format=%s", "main"], capture_output=True,
                         text=True, check=True).stdout.splitlines()
    fqn = next(iter(register.entries))
    assert len(log) == 2, out
    assert log[0].startswith(f"Fixes {dt.short_id(fqn)}"), log


def test_without_its_repository_the_leg_skips_the_fix_commit_marker_and_judges_the_rest(
    stand: tuple[Register, str],
) -> None:
    out = _run(stand, {"SMOKE_DEFECT_FIX_HOST_PATH": ""})

    verdicts = _verdicts(out)
    assert verdicts.pop("defects[fix-commit-named]") == "WARN", out
    assert verdicts == {m: "PASS" for m in MARKERS if m != "defects[fix-commit-named]"}, out
    assert "SMOKE_DEFECT_FIX_HOST_PATH is unset" in out, out


def test_a_directory_that_holds_something_is_refused_as_the_leg_s_repository(stand: tuple[Register, str]) -> None:
    """Refused rather than cleared: a path from the environment that holds something may be anybody's."""
    register, _ = stand
    (register.host / "somebody-else.txt").write_text("not the leg's\n")
    out = _run(stand)

    assert "FAIL  defects[fix-commit-named]" in out, out
    assert "is not an empty directory" in out, out
    _only_red(out, "defects[fix-commit-named]")
    assert (register.host / "somebody-else.txt").read_text() == "not the leg's\n"
