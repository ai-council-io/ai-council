"""A knowledge write reports what its working tree held (R-KR-55, KC-2.22).

The hook program's `knowledge-tree` runs after store_knowledge, update_knowledge and
batch_store_knowledge. It reads which entries the write produced and hands the reading to a detached
copy of itself (`knowledge-tree --send`), which reads what git calls dirty in the writer's tree and
POSTs it to `/knowledge-tree`, where graph-service keeps the dirty files each entry is about. These
run the real program, the real git and a real HTTP server on a loopback port; the body is checked
against the gateway's model and graph-service's reader — the two parties that read it next — rather
than against a shape written here. The program's own tests (`council-hooks/tests/tree.rs`,
`knowledge_tree.rs`, `knowledge_tree_hook.rs`) hold the ceilings, the large file and the parsing.

WHAT TURNS THESE RED: a neighbour's or a correction's fqn taken for a written entry; the entry sent where the
write answered with the revision it recorded (ADR-233); a batch's later
entries dropped; a renamed file's old name lost; an unreadable tree sent as a clean "read"; a ceiling
the program and graph-service disagree on; a hook that sends nothing, or a body either reader refuses.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from ai_council_plugins.ast_fingerprint_stamp import span_fingerprint
from api_gateway.routes.knowledge import KnowledgeTreeRecord
from graph_service.domain import uncommitted

from tests.council_hooks_program import CRATE, program
from tests.hook_invocation_gate import hook_isolation_env
from tests.waiting import wait_until_blocking

pytestmark = pytest.mark.requirement("R-KR-55")


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],  # noqa: S607
        cwd=str(tree), capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A checkout with history: three committed files, then work on top of it."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "install.sh").write_text("#!/bin/bash\n", encoding="utf-8")
    (root / "old_name.py").write_text("x = 1\n", encoding="utf-8")
    (root / "gone.md").write_text("bye\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


class _Recorder(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 — the stdlib names it
        self._answer(b'{"repositories": []}')

    def do_POST(self) -> None:  # noqa: N802 — the stdlib names it
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.server.seen.append((self.path, body))  # type: ignore[attr-defined]
        self._answer(b"{}")

    def _answer(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — the base's name
        return


@pytest.fixture
def server() -> Iterator[ThreadingHTTPServer]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    httpd.seen = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd
    finally:
        httpd.shutdown()
        httpd.server_close()


def _env(tmp_path: Path, url: str, tree: Path) -> dict[str, str]:
    (tmp_path / "home").mkdir(exist_ok=True)
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(tmp_path / "home"), **hook_isolation_env(),
        "CLAUDE_PROJECT_DIR": str(tree), "AI_COUNCIL_URL": url, "AI_COUNCIL_API_TOKEN": "tok",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
    }


def _sent(server: ThreadingHTTPServer) -> tuple[str, bytes]:
    wait_until_blocking(lambda: bool(server.seen), "the reading to reach the server")  # type: ignore[attr-defined]
    return server.seen[0]  # type: ignore[attr-defined, no-any-return]


def _send(tmp_path: Path, server: ThreadingHTTPServer, cwd: Path, *fqns: str) -> KnowledgeTreeRecord:
    """The detached copy, run in the foreground: what it POSTs, read by the gateway's model."""
    url = f"http://127.0.0.1:{server.server_address[1]}"
    done = subprocess.run(  # noqa: S603 — the program under test
        [str(program()), "--agent", "claude-code", "knowledge-tree", "--send", str(cwd), "p", *fqns],
        capture_output=True, text=True, check=False, timeout=60, env=_env(tmp_path, url, cwd),
    )
    assert done.returncode == 0, done.stderr
    path, raw = _sent(server)
    assert path == "/api/v1/projects/p/knowledge-tree"
    return KnowledgeTreeRecord.model_validate_json(raw)


def _reading(record: KnowledgeTreeRecord) -> uncommitted.TreeState:
    return uncommitted.TreeState.from_payload(json.loads(record.tree.model_dump_json()))


class TestTheReading:
    def test_work_on_top_of_a_commit(self, tmp_path: Path, tree: Path, server: ThreadingHTTPServer) -> None:
        head = _git(tree, "rev-parse", "HEAD")
        (tree / "scripts" / "install.sh").write_text("#!/bin/bash\nuv sync\n", encoding="utf-8")
        (tree / "new_module.py").write_text("y = 2\n", encoding="utf-8")
        _git(tree, "mv", "old_name.py", "new_name.py")
        (tree / "gone.md").unlink()

        record = _send(tmp_path, server, tree / "scripts", "p::knowledge/note/x")

        got = _reading(record)
        assert got.state == "read" and got.head == head and got.root == str(tree)
        assert set(got.dirty) == {
            "scripts/install.sh", "new_module.py", "new_name.py", "old_name.py", "gone.md",
        }, "both names of a rename are dirty"
        script = (tree / "scripts" / "install.sh").read_bytes().splitlines()
        assert got.fingerprints["scripts/install.sh"] == span_fingerprint(script, 1, len(script)), (
            "the working copy is fingerprinted by the line's own rule"
        )
        assert got.fingerprints["gone.md"] == "" and got.fingerprints["old_name.py"] == "", "deleted"

    def test_a_clean_tree_is_read_and_holds_nothing(
        self, tmp_path: Path, tree: Path, server: ThreadingHTTPServer,
    ) -> None:
        got = _reading(_send(tmp_path, server, tree, "p::knowledge/note/x"))

        assert (got.state, got.dirty) == ("read", ())

    def test_a_directory_that_is_no_tree_is_unknown_not_clean(
        self, tmp_path: Path, server: ThreadingHTTPServer,
    ) -> None:
        outside = tmp_path / "plain"
        outside.mkdir()

        record = _send(tmp_path, server, outside, "p::knowledge/note/x")

        assert json.loads(record.tree.model_dump_json(exclude_none=True))["state"] == "unknown"
        assert _reading(record).state == "unknown"


def _constant(source: Path, name: str) -> int:
    found = re.search(rf"pub const {name}: \w+ = ([0-9_]+);", source.read_text(encoding="utf-8"))
    assert found, f"{source} declares no {name}"
    return int(found.group(1).replace("_", ""))


def test_its_ceilings_are_the_ones_graph_service_holds() -> None:
    assert _constant(CRATE / "src" / "tree.rs", "MAX_DIRTY_PATHS") == uncommitted.MAX_DIRTY_PATHS
    assert _constant(CRATE / "src" / "hooks" / "knowledge_tree.rs", "MAX_ENTRIES") == (
        uncommitted.MAX_ENTRIES_PER_READING
    )


def _hook(tmp_path: Path, server: ThreadingHTTPServer, tree: Path, answer: str) -> subprocess.CompletedProcess[str]:
    """The hook as Claude Code runs it, with the config naming the tree's project."""
    url = f"http://127.0.0.1:{server.server_address[1]}"
    env = _env(tmp_path, url, tree) | {"AI_COUNCIL_PROJECT_NAME": "the-project"}
    hooks = tmp_path / "hooks"
    (hooks / "ai-council-conventions").mkdir(parents=True, exist_ok=True)
    (hooks / "ai-council-conventions" / "config.json").write_text(
        json.dumps({"api_url": url, "projects": {"the-project": "p"}}), encoding="utf-8")
    (hooks / "ai-council-bin").mkdir(exist_ok=True)
    placed = hooks / "ai-council-bin" / "council-hooks"
    placed.write_bytes(program().read_bytes())
    placed.chmod(0o755)
    payload = {
        "hook_event_name": "PostToolUse", "session_id": "sess-" + uuid.uuid4().hex[:8], "cwd": str(tree),
        "tool_name": "mcp__ai-council__store_knowledge", "tool_response": answer,
    }
    return subprocess.run(  # noqa: S603 — the program under test, placed as an install places it
        [str(placed), "--agent", "claude-code", "knowledge-tree"],
        input=json.dumps(payload), capture_output=True, text=True, check=False, timeout=60, cwd=str(tree), env=env,
    )


class TestTheHookAsClaudeCodeRunsIt:
    def test_a_stored_entry_and_not_the_neighbours_its_answer_names(
        self, tmp_path: Path, tree: Path, server: ThreadingHTTPServer,
    ) -> None:
        (tree / "scripts" / "install.sh").write_text("#!/bin/bash\nuv sync\n", encoding="utf-8")
        answer = (
            '<knowledge_stored fqn="p::knowledge/note/new" linked_count="1">\n'
            '  <similar fqn="p::knowledge/note/neighbour"/>\n'
            '  <corrects fqn="p::knowledge/note/older"/>\n</knowledge_stored>'
        )

        done = _hook(tmp_path, server, tree, json.dumps({"result": answer}))

        assert done.returncode == 0 and done.stdout == "", done.stderr
        path, raw = _sent(server)
        assert path == "/api/v1/projects/p/knowledge-tree"
        record = KnowledgeTreeRecord.model_validate_json(raw)
        assert record.fqns == ["p::knowledge/note/new"]
        reading = _reading(record)
        assert reading.state == "read" and reading.dirty == ("scripts/install.sh",)
        script = (tree / "scripts" / "install.sh").read_bytes().splitlines()
        assert reading.fingerprints == {"scripts/install.sh": span_fingerprint(script, 1, len(script))}
        assert reading.head == _git(tree, "rev-parse", "HEAD") and reading.root == str(tree)

    def test_every_entry_of_a_batch_and_an_escaped_update(
        self, tmp_path: Path, tree: Path, server: ThreadingHTTPServer,
    ) -> None:
        answer = (
            '<batch_knowledge_stored total="3" succeeded="2" failed="1">\n'
            '  <knowledge_stored fqn="p::knowledge/note/a">\n  </knowledge_stored>\n'
            '  <knowledge_updated fqn=\\"p::knowledge/note/b\\">\n'
            '  <failed title="c">refused</failed>\n</batch_knowledge_stored>'
        )

        assert _hook(tmp_path, server, tree, answer).returncode == 0

        record = KnowledgeTreeRecord.model_validate_json(_sent(server)[1])
        assert record.fqns == ["p::knowledge/note/a", "p::knowledge/note/b"]

    def test_an_edit_recorded_on_the_writer_s_branch_reports_the_revision_it_wrote(
        self, tmp_path: Path, tree: Path, server: ThreadingHTTPServer,
    ) -> None:
        """The answer is the MCP tool's own receipt: an edit from another branch is a revision of it (ADR-233), and
        the reading belongs to that text — graph-service finds it by the address, not by the entry (BR-4.3b-2)."""
        from mcp_server.tools import knowledge_tool  # noqa: PLC0415 — the renderer whose receipt the hook reads

        asked = knowledge_tool.UpdateAsked(how="updated", appended=False, patterns=[], patterns_given=False)
        written = {"fqn": "p::knowledge/note/e", "revision": "p::knowledge/note/e@3", "title": "t", "linked_count": 0}
        receipt = "\n".join(knowledge_tool._update_receipt("p::knowledge/note/e", written, asked))  # noqa: SLF001

        assert _hook(tmp_path, server, tree, json.dumps({"result": receipt})).returncode == 0

        record = KnowledgeTreeRecord.model_validate_json(_sent(server)[1])
        assert record.fqns == ["p::knowledge/note/e@3"]

    def test_a_refusal_produced_nothing_and_sends_nothing(
        self, tmp_path: Path, tree: Path, server: ThreadingHTTPServer,
    ) -> None:
        done = _hook(tmp_path, server, tree, "Entry NOT written: branch unknown")

        assert done.returncode == 0
        log = Path(hook_isolation_env()["AI_COUNCIL_HOOK_LOG_FILE"]).read_text(encoding="utf-8")
        assert "the answer names no entry the write produced" in log
        assert server.seen == []  # type: ignore[attr-defined]
