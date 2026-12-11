"""A session that read an entry cannot silently overwrite another session's later edit of it.

## What was wrong (defect `knowledge/note/bf68d547d1864a81b6a9ad360f004b32`)

Session A reads an entry, session B edits it, session A writes `update_knowledge(content=…)` composed
from what it read and passes no `expected_content_hash`. The write landed and B's edit was gone, with
no error for either. Same for `tags=` / `affected_patterns=`: both replace the whole field. The
server's compare-and-set was sound; nothing remembered which version the session had read, so
nothing asked it. The owner's requirement (2026-11-30): warn the session that the entry changed after
its read, and overwrite only after it confirms.

## What this drives

The real server under profile `dev`, in a subprocess (importing `mcp_server.server` applies the
profile to the process' registry), reached by the SDK's own clients: two `legacy` clients — one
`Connection` each, as a stateful HTTP session or the stdio bridge gets — and one `2026-07-28`
client, which has no session. The gateway is a store whose compare-and-set is graph-service's own
`content_hash_guard` over the real `knowledge_content_hash`, and whose refusal is rendered by the
gateway's own code (`gateway_refusal`), so the 409 the tool meets is the one it meets in production.

## What it cannot see

The HTTP transport and the stdio bridge in front of the server; a restart of mcp-server (the memory
lives on the connection and dies with it — the receipt then says the write was not checked). Writers
outside MCP (REST, UI) are not touched by this mechanism.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
from typing import Any

_PROBE = """
import asyncio, json
import mcp_server.server as s
import mcp_server.tools.knowledge_tool as kt
from mcp.client import Client
from ai_council_shared.content_hash import knowledge_content_hash
from graph_service.domain.hash_guard import content_hash_guard
from grpclib.const import Status
from tests.unit.test_mcp_server.gateway_refusal import gateway_refusal

s._init_mode_manager()
FQN = "p-id::knowledge/note/shared"
FIELDS = ("title", "content", "format", "tags", "affected_patterns")


class Store:
    def __init__(self):
        self.e = {"type": "note", "title": "Shared note", "content": "Body as first written.\\n",
                  "format": "markdown", "tags": ["alpha"], "affected_patterns": ["svc/x.py"],
                  "updated_at": "2026-12-01T10:00:00Z"}
        self.writes = 0
        self.sent = []

    def hash(self):
        e = self.e
        return knowledge_content_hash(entry_type=e["type"], title=e["title"], content=e["content"],
                                      fmt=e["format"], tags=e["tags"],
                                      affected_patterns=e["affected_patterns"])

    async def get_knowledge(self, project_id, fqn, branch=None, **_):
        return {**self.e, "tags": list(self.e["tags"]),
                "affected_patterns": list(self.e["affected_patterns"]),
                "fqn": FQN, "content_hash": self.hash()}

    async def update_knowledge(self, project_id, fqn, data, *, line):
        self.sent.append(str(data.get("expected_content_hash") or ""))
        guard = content_hash_guard(stored=self.hash(),
                                   expected=str(data.get("expected_content_hash") or ""))
        if guard.conflict is not None:
            raise await gateway_refusal(Status.ABORTED, guard.conflict)
        for key in FIELDS:
            if key in data:
                self.e[key] = data[key]
        self.writes += 1
        self.e["updated_at"] = "2026-12-01T10:%02d:00Z" % self.writes
        return {"fqn": FQN, "type": "note", "title": self.e["title"], "format": self.e["format"],
                "tags": list(self.e["tags"]), "linked_count": 0, "updated": True,
                "content_hash": self.hash()}


store = Store()


async def _project(*_a, **_k):
    return "p-id"


async def _branch(*_a, **_k):
    return ""


kt.get_client = lambda: store
kt.resolve_project = _project
kt.measured_branch = _branch


def text(result):
    return result.content[0].text if result.content else ""


async def call(client, tool, **args):
    got = await client.call_tool(tool, {"fqn": "knowledge/note/shared", "project": "p", **args})
    return {"is_error": bool(got.is_error), "text": text(got),
            "body": store.e["content"], "tags": list(store.e["tags"]), "hash": store.hash(),
            "expected_sent": store.sent[-1] if store.sent else None}


async def main():
    out = {}
    async with Client(s.mcp, mode="legacy") as a, Client(s.mcp, mode="legacy") as b, \\
            Client(s.mcp, mode="legacy") as c:
        out["a_read"] = await call(a, "get_knowledge")
        out["b_read"] = await call(b, "get_knowledge")
        out["b_edits"] = await call(b, "update_knowledge", content="Body B rewrote.\\n",
                                    tags=["alpha", "from-b"])
        out["a_stale_content"] = await call(a, "update_knowledge", content="Body A composed.\\n")
        out["a_repeats_blindly"] = await call(a, "update_knowledge", content="Body A composed.\\n")
        current = store.hash()
        out["a_confirms"] = await call(a, "update_knowledge", content="Body A composed.\\n",
                                       expected_content_hash=current)
        out["a_again"] = await call(a, "update_knowledge", content="Body A, second pass.\\n")
        out["b_stale_tags"] = await call(b, "update_knowledge", tags=["alpha", "from-b", "more"])
        out["b_stale_piece"] = await call(b, "update_knowledge", old_text="second pass",
                                          new_text="second pass, B's piece")
        out["b_rereads"] = await call(b, "get_knowledge")
        out["b_fresh_tags"] = await call(b, "update_knowledge", tags=["alpha", "from-b", "more"])
        out["c_unread"] = await call(c, "update_knowledge", content="Body C never read.\\n")
    async with Client(s.mcp, mode="2026-07-28") as modern:
        out["sessionless"] = await call(modern, "update_knowledge", content="Body with no session.\\n")
    print(json.dumps(out))


asyncio.run(main())
"""


@functools.lru_cache(maxsize=1)
def _run() -> dict[str, Any]:
    env = {
        **os.environ,
        "AI_COUNCIL_MCP_TOOL_PROFILE": "dev",
        "AI_COUNCIL_MCP_CONTEXT": "standalone",
        "AI_COUNCIL_API_TOKEN": "",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
    }
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True, text=True, env=env, check=False, timeout=180,
    )
    if done.returncode != 0:
        msg = f"the two-session probe did not run:\n{done.stderr[-3000:]}"
        raise AssertionError(msg)
    answer: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return answer


def test_the_probe_reads_a_real_server() -> None:
    """The control: B, who read the current version, writes — every refusal below is not a store
    that refuses everything."""
    out = _run()
    assert not out["a_read"]["is_error"], out["a_read"]["text"]
    assert 'content_hash="' in out["a_read"]["text"]
    assert not out["b_edits"]["is_error"], out["b_edits"]["text"]
    assert out["b_edits"]["body"] == "Body B rewrote.\n"


def test_a_whole_body_write_over_another_session_s_edit_is_refused() -> None:
    step = _run()["a_stale_content"]
    assert step["is_error"] or "<knowledge_conflict" in step["text"], step["text"]
    assert step["body"] == "Body B rewrote.\n", "B's body was overwritten"
    assert "from-b" in step["tags"], "B's tag was overwritten"


def test_the_refusal_says_what_changed_since_the_read_and_how_to_confirm() -> None:
    out = _run()
    text = out["a_stale_content"]["text"]
    assert 'kind="changed_since_your_read"' in text, text
    assert "from-b" in text, "the refusal names the tag another session added"
    assert "2026-12-01T10:01:00Z" in text, "the refusal says when the entry was last written"
    current = out["b_edits"]["hash"]
    assert f'expected_content_hash="{current}"' in text, "the refusal hands over the confirmation"


def test_a_refusal_is_not_a_confirmation() -> None:
    """The refusal read the entry to say what moved; that read must not count as the session's,
    or the same call sent again would overwrite with nobody having confirmed anything."""
    step = _run()["a_repeats_blindly"]
    assert 'kind="changed_since_your_read"' in step["text"], step["text"]
    assert step["body"] == "Body B rewrote.\n"


def test_a_repeat_with_the_current_hash_is_the_confirmation() -> None:
    step = _run()["a_confirms"]
    assert "<knowledge_conflict" not in step["text"], step["text"]
    assert step["body"] == "Body A composed.\n"
    assert 'checked_against="your_hash"' in step["text"], step["text"]


def test_a_session_s_own_write_counts_as_read() -> None:
    step = _run()["a_again"]
    assert "<knowledge_conflict" not in step["text"], step["text"]
    assert step["body"] == "Body A, second pass.\n"
    assert 'checked_against="your_read"' in step["text"], step["text"]


def test_a_tags_write_over_a_stale_read_is_refused_too() -> None:
    step = _run()["b_stale_tags"]
    assert 'kind="changed_since_your_read"' in step["text"], step["text"]
    assert "more" not in step["tags"]


def test_a_piece_replacement_is_composed_over_the_current_body_and_lands() -> None:
    """`old_text` reads the body in the same call that writes, so a stale earlier read loses
    nothing: decision `knowledge/decision/07df752b741446399523d91c3483e2a5` keeps it unchecked
    against the session's read."""
    step = _run()["b_stale_piece"]
    assert "<knowledge_conflict" not in step["text"], step["text"]
    assert step["body"] == "Body A, second pass, B's piece.\n"
    assert 'checked_against="this_call_read"' in step["text"], step["text"]


def test_a_write_after_a_fresh_read_lands_without_a_warning() -> None:
    step = _run()["b_fresh_tags"]
    assert "<knowledge_conflict" not in step["text"], step["text"]
    assert "more" in step["tags"]
    assert 'checked_against="your_read"' in step["text"], step["text"]


def test_a_session_that_never_read_writes_as_before_and_is_told_so() -> None:
    step = _run()["c_unread"]
    assert "<knowledge_conflict" not in step["text"], step["text"]
    assert step["expected_sent"] == ""
    assert 'checked_against="nothing"' in step["text"], step["text"]
    assert "did not read" in step["text"], step["text"]


def test_a_sessionless_write_says_there_was_no_session_to_remember_a_read() -> None:
    step = _run()["sessionless"]
    assert "<knowledge_conflict" not in step["text"], step["text"]
    assert 'checked_against="nothing"' in step["text"], step["text"]
    assert "no MCP session" in step["text"], step["text"]
