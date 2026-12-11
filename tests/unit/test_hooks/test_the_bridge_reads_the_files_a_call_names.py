"""The bridge reads the files a `store_knowledge_files` call names, and refuses what may not leave.

The text of a file must not pass through the model, so the bridge — running where the files lie — reads
them and puts them beside the call (`council-hooks/src/bridge/local_files.rs`). It reads what the agent
could already Read and retype, wherever it lies, and nothing narrower is asked of anyone. It is also the
last place a secret can be stopped before it reaches the shared base, so it refuses by name, by size, by
encoding and by content — whoever asks — and names the rule, never the value.

The real bridge — the hook program's `council-hooks mcp-bridge` (HK-3.4; a mutated copy through
`AI_COUNCIL_TEST_BRIDGE`, `test_mcp_bridge.bridge_command`) — as a subprocess, real files on disk, and
what the server RECEIVED. The limits come from `ai_council_shared.mcp_config`; the program's mirror of
them is held equal by the crate's `tests/bridge.rs`.

WHAT TURNS THESE RED, each seen on a copy: the files read for every tool, not only this one; a file
outside the working tree refused; the confident scan off; the forbidden rules checked on the path as
asked only; the call budget not charged; the token name rule applied to code and prose; the message
limit not checked; a note's length counted in bytes; a dangling link not followed.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.mcp_config import (
    KNOWLEDGE_FILE_MAX_BYTES,
    KNOWLEDGE_FILES_CALL_MAX_BYTES,
    KNOWLEDGE_FILES_META,
    KNOWLEDGE_FILES_TOOL,
)

from tests.unit.test_hooks.test_mcp_bridge import (  # noqa: F401
    _run_bridge,
    _write_marker,
    recorder,
)

#: A key in the shape the confident pattern knows. Built at run time so no scanner reads this file as one.
KEY = "sk-" + "ant-" + "api03-" + "A" * 40


def _git_repo(root: Path) -> Path:
    root.mkdir(parents=True)
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, timeout=30)  # noqa: S603, S607
    return root


def _call(files: list[dict[str, Any]], tool: str = KNOWLEDGE_FILES_TOOL) -> str:
    return json.dumps({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": tool, "arguments": {"project": "p", "files": files}},
    })


class _Run:
    def __init__(self, rec: Any, tmp_path: Path) -> None:  # noqa: ANN401
        self.rec = rec
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.markers = tmp_path / "markers"
        self.markers.mkdir()
        _write_marker(self.markers, "session-from-hook")
        self.tree = _git_repo(self.home / "projects" / "work")
        self.bench = self.home / "projects" / "bench"
        self.bench.mkdir()
        self.outside = tmp_path / "elsewhere"
        self.outside.mkdir()

    def sent(self, files: list[dict[str, Any]], *, tool: str = KNOWLEDGE_FILES_TOOL) -> dict[str, Any]:
        """What the server received for this call's files; {} when the bridge attached nothing."""
        env = {"HOME": str(self.home), "GIT_CEILING_DIRECTORIES": str(self.home.parent)}
        _run_bridge(self.rec.url, [_call(files, tool)], marker_dir=self.markers, cwd=self.tree, extra_env=env)
        params = json.loads(self.rec.requests[-1]["body"])["params"]
        return params.get("_meta", {}).get(KNOWLEDGE_FILES_META, {})

    def body(self) -> str:
        return str(self.rec.requests[-1]["body"])


@pytest.fixture
def run(recorder: Any, tmp_path: Path) -> _Run:  # noqa: ANN401, F811
    return _Run(recorder, tmp_path)


def _write(path: Path, data: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


class TestAFileIsReadWhereItLies:
    def test_a_file_in_the_working_tree_arrives_with_the_digest_of_its_bytes(self, run: _Run) -> None:
        data = "{\"цена\": 112.88}\n".encode()
        path = _write(run.tree / "measures" / "run.json", data)

        sent = run.sent([{"path": path}])

        assert sent == {path: {
            "shown": "~/projects/work/measures/run.json", "text": data.decode(), "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(), "notes": [],
        }}

    def test_a_file_outside_the_working_tree_is_read_and_a_relative_path_is_from_the_tree(self, run: _Run) -> None:
        """No directory is asked about: the agent could Read these files, and the tool only spares the retype."""
        bench = _write(run.bench / "series" / "B3.txt", b"x\n")
        elsewhere = _write(run.outside / "x.txt", b"elsewhere\n")
        _write(run.tree / "notes.md", b"y\n")

        sent = run.sent([{"path": bench}, {"path": elsewhere}, {"path": "notes.md"}])

        assert sent[bench]["text"] == "x\n"
        assert sent[elsewhere]["text"] == "elsewhere\n"
        assert sent["notes.md"]["shown"] == "~/projects/work/notes.md"

    @pytest.mark.parametrize("name", [
        "TokenManagementAcceptanceTest.java", "token.go", "test_access_token.py", "credentials-design.md",
    ])
    def test_code_or_prose_named_after_tokens_is_read(self, run: _Run, name: str) -> None:
        """The name rule is for files that store a token; code about tokens is what a reader would store."""
        path = _write(run.tree / "src" / name, b"class Probe {}\n")

        assert run.sent([{"path": path}])[path]["text"] == "class Probe {}\n"

    def test_code_named_after_tokens_still_has_its_content_scanned(self, run: _Run) -> None:
        path = _write(run.tree / "src" / "TokenStore.java", f"String k = \"{KEY}\";\n".encode())

        entry = run.sent([{"path": path}])[path]

        assert entry["refused"]["rule"] == "secret:anthropic-key" and KEY not in run.body()

    def test_a_diff_part_sends_both_files(self, run: _Run) -> None:
        new = _write(run.tree / "after.java", b"a\nc\n")
        old = _write(run.tree / "before.java", b"a\nb\n")

        sent = run.sent([{"path": new, "mode": "diff", "against": old}])

        assert set(sent) == {new, old}

    def test_another_tool_s_files_are_never_read(self, run: _Run) -> None:
        """The control: reading files is a contract with one tool, not a shape of arguments."""
        path = _write(run.tree / "run.json", b"{}\n")

        assert run.sent([{"path": path}], tool="store_knowledge") == {}

    def test_an_uncertain_secret_is_a_note_with_two_characters_of_its_value(self, run: _Run) -> None:
        path = _write(run.tree / "config.py", b"x = 1\npassword = \"hunter2-not-real\"\n")

        notes = run.sent([{"path": path}])[path]["notes"]

        assert notes == [{"line": 2, "pattern": "assignment:password", "length": 16, "starts": "hu"}]

    def test_a_note_measures_its_value_in_characters(self, run: _Run) -> None:
        """A Cyrillic value is 19 characters and 36 bytes; the note says what a reader would count."""
        path = _write(run.tree / "settings.py", "password = \"пароль-не-настоящий\"\n".encode())

        notes = run.sent([{"path": path}])[path]["notes"]

        assert notes == [{"line": 1, "pattern": "assignment:password", "length": 19, "starts": "па"}]

    def test_a_relative_path_climbing_out_of_the_tree_is_shown_where_it_lands(self, run: _Run) -> None:
        _write(run.bench / "x.txt", b"x\n")

        sent = run.sent([{"path": "../bench/x.txt"}])

        assert sent["../bench/x.txt"]["shown"] == "~/projects/bench/x.txt"
        assert sent["../bench/x.txt"]["text"] == "x\n"


class TestWhatMayNotLeaveTheMachineDoesNot:
    @pytest.mark.parametrize(("relative", "rule"), [
        (".ssh/id_ed25519", "forbidden-path"),
        (".claude/.credentials.json", "forbidden-path"),
        ("projects/work/server.pem", "forbidden-name"),
        ("projects/work/deploy.key", "forbidden-name"),
        ("projects/work/.env", "forbidden-name"),
        ("projects/work/prod.env", "forbidden-name"),
        ("projects/work/.git/config", "forbidden-name"),
        ("projects/work/api_token.txt", "forbidden-name"),
        ("projects/work/credentials.json", "forbidden-name"),
        ("projects/work/token", "forbidden-name"),
        (".aws/credentials", "forbidden-name"),
        ("projects/work/github-token.yml", "forbidden-name"),
    ])
    def test_a_forbidden_path_is_refused_by_its_rule(self, run: _Run, relative: str, rule: str) -> None:
        path = _write(run.home / relative, b"private\n")

        entry = run.sent([{"path": path}])[path]

        assert entry["refused"]["rule"] == rule
        assert "text" not in entry and "private" not in run.body()

    def test_a_link_to_a_forbidden_file_is_refused_by_where_it_leads(self, run: _Run) -> None:
        secret = _write(run.home / ".ssh" / "id_rsa", b"private\n")
        link = run.tree / "innocent.txt"
        link.symlink_to(secret)

        entry = run.sent([{"path": str(link)}])[str(link)]

        assert entry["refused"]["rule"] == "forbidden-path" and "private" not in run.body()

    def test_a_dangling_link_is_judged_by_where_it_leads(self, run: _Run) -> None:
        """`os.path.realpath` follows a link whose target is missing; the forbidden place is what is named."""
        (run.home / ".ssh").mkdir()
        link = run.tree / "innocent.txt"
        link.symlink_to(run.home / ".ssh" / "id_missing")

        assert run.sent([{"path": str(link)}])[str(link)]["refused"]["rule"] == "forbidden-path"

    def test_a_file_the_user_cannot_read_is_refused_in_the_system_s_words(self, run: _Run) -> None:
        path = run.tree / "locked.txt"
        path.write_bytes(b"locked\n")
        path.chmod(0)
        try:
            entry = run.sent([{"path": str(path)}])[str(path)]
        finally:
            path.chmod(0o600)

        assert entry["refused"] == {"rule": "unreadable", "detail": "Permission denied"}

    def test_a_confident_secret_names_its_line_and_never_its_value(self, run: _Run) -> None:
        path = _write(run.tree / "run.log", f"start\nkey={KEY}\n".encode())

        entry = run.sent([{"path": path}])[path]

        assert entry["refused"] == {"rule": "secret:anthropic-key", "detail": "line 2"}
        assert KEY not in run.body() and "api03" not in run.body()

    @pytest.mark.parametrize("data", [b"\x89PNG\r\n\x1a\n\x00\x00", b"caf\xe9\n"], ids=["nul", "latin-1"])
    def test_a_binary_file_is_refused(self, run: _Run, data: bytes) -> None:
        path = _write(run.tree / "blob.bin", data)

        assert run.sent([{"path": path}])[path]["refused"]["rule"] == "binary"

    def test_a_file_past_the_limit_is_refused_before_it_is_read(self, run: _Run) -> None:
        path = run.tree / "huge.log"
        with path.open("wb") as handle:
            handle.truncate(KNOWLEDGE_FILE_MAX_BYTES + 1)  # sparse: nothing is written

        assert run.sent([{"path": str(path)}])[str(path)]["refused"]["rule"] == "file-limit"

    def test_the_call_s_budget_is_shared_by_its_files(self, run: _Run) -> None:
        each = KNOWLEDGE_FILES_CALL_MAX_BYTES // 3 + 1
        assert each <= KNOWLEDGE_FILE_MAX_BYTES, "three files that each fit must together not"
        paths = [_write(run.tree / f"{n}.txt", n.encode() * each) for n in "abc"]

        sent = run.sent([{"path": p} for p in paths])

        assert "text" in sent[paths[0]] and "text" in sent[paths[1]]
        assert sent[paths[2]]["refused"]["rule"] == "call-limit"

    def test_a_call_too_large_once_encoded_is_refused_in_words(self, run: _Run) -> None:
        """Control bytes are text, and JSON writes each as six: within every file limit, past the server's body."""
        size = 6 * 1024 * 1024
        path = _write(run.tree / "control.log", b"\x01" * size)

        entry = run.sent([{"path": path}])[path]

        assert entry["refused"]["rule"] == "message-limit" and "split the files" in entry["refused"]["detail"]
        assert len(run.body()) < 1024 * 1024, "the refused call goes out small, not as the 36 MB it would be"

    def test_ordinary_text_of_the_same_size_is_sent(self, run: _Run) -> None:
        """The control: the size alone is not what the limit refuses."""
        path = _write(run.tree / "plain.log", b"a" * (6 * 1024 * 1024))

        assert "text" in run.sent([{"path": path}])[path]

    def test_a_missing_file_is_named(self, run: _Run) -> None:
        path = str(run.tree / "gone.txt")

        assert run.sent([{"path": path}])[path]["refused"]["rule"] == "not-a-file"

    def test_a_refusal_still_reaches_the_server(self, run: _Run) -> None:
        """The call is never dropped here: the server refuses it in words the agent reads."""
        path = str(run.tree / "gone.txt")

        run.sent([{"path": path}])

        assert json.loads(run.body())["params"]["name"] == KNOWLEDGE_FILES_TOOL


def test_what_the_bridge_sends_is_what_the_server_takes(run: _Run) -> None:
    """The seam itself: the server's own check, fed what the real bridge produced, accepts it whole."""
    from mcp_server.knowledge_files import FilePart
    from mcp_server.tools.knowledge_files_tool import _check

    new = _write(run.tree / "after.json", b"{\"a\": 2}\n")
    old = _write(run.tree / "before.json", b"{\"a\": 1}\n")

    arrived = _check([FilePart(path=new, mode="diff", against=old)], run.sent([{"path": new, "mode": "diff",
                                                                                "against": old}]))

    assert not arrived.problems
    assert {p: f.text for p, f in arrived.read.items()} == {new: "{\"a\": 2}\n", old: "{\"a\": 1}\n"}


def test_home_comes_from_the_environment_the_client_gave(run: _Run) -> None:
    """`~` is the agent's home, as the client's environment says — the same one `shown` is printed from."""
    path = _write(run.tree / "x.txt", b"x\n")

    shown = run.sent([{"path": "~/projects/work/x.txt"}])["~/projects/work/x.txt"]["shown"]

    assert shown == "~/projects/work/x.txt" and os.path.exists(path)
