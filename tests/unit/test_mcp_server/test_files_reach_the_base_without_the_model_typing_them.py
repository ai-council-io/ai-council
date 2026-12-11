"""`store_knowledge_files`: what the bridge read reaches the base byte for byte, and every gap says so.

The tool is driven whole — its real body, the real `_prepare_entry` / `_store_prepared` / `_send_update`
road — against a gateway double that keeps what it was asked to store and answers reads with it. The
one outside thing faked is what the stdio bridge puts in `params._meta`: its shape is the bridge's,
pinned from the bridge's side in `tests/unit/test_hooks/test_the_bridge_reads_the_files_a_call_names.py`.

The double's read answers with the fields the real entry read carries (`type`, `title`, `format`,
`tags`, `affected_patterns`, `content`, `content_hash` — the keys `knowledge_tool._format_knowledge_entry`
reads off the same route) and signs the body with the server's own function.

WHAT TURNS THESE RED, each seen on a copy: the file text decoded with `from_xml` on its way to the
store; the bridge's digest not rechecked; a refused file assembled anyway; `dry_run` writing; the
read-back comparison always true.
"""
from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import Any

import pytest
from ai_council_shared.content_hash import knowledge_content_hash
from ai_council_shared.mcp_config import KNOWLEDGE_FILES_META
from mcp_server.knowledge_files import EntryHead, FilePart, ReadFile, render_entry
from mcp_server.tools import knowledge_files_tool as kft
from mcp_server.tools import knowledge_tool as kt

from tests.unit.test_mcp_server.test_write_paths_are_one_path import _FakeClient

FQN = "p::knowledge/note/1"
FILE = "/home/u/bench/run.json"
BASE = "/home/u/bench/before.json"
#: A file that says `&lt;` literally. Decoded as typed text, it would be stored as `<`.
TEXT = '{"cmp": "a &lt; b", "ok": true}\n'
OLD = '{"cmp": "a < b"}\n'


class _Gateway(_FakeClient):
    """Keeps the entry it was asked to store, and reads it back as the server holds it."""

    def __init__(self) -> None:
        super().__init__()
        self.updated: list[dict[str, Any]] = []
        self.stored: dict[str, Any] = {}
        #: What the store does to a body on the way in — identity unless a test says otherwise.
        self.on_store: Any = lambda body: body

    async def create_knowledge(self, project_id: str, data: dict[str, Any], *, line: object) -> dict[str, Any]:
        await super().create_knowledge(project_id, data, line=line)
        self._keep({**data, "affected_patterns": data.get("affected_patterns") or []})
        return {"fqn": FQN, "title": data["title"], "linked_count": 0, "anchored_branches": ["feature/x"]}

    async def update_knowledge(self, _pid: str, _fqn: str, data: dict[str, Any], *, line: object) -> dict[str, Any]:
        self.updated.append(data)
        self._keep({**self.stored, **data})
        return {"fqn": FQN, "title": self.stored["title"], "linked_count": 0}

    async def get_knowledge(self, _pid: str, _fqn: str, **_k: object) -> dict[str, Any]:
        return dict(self.stored)

    def _keep(self, data: dict[str, Any]) -> None:
        entry = {
            "type": data.get("type", "note"), "title": data["title"], "format": data.get("format", "markdown"),
            "tags": list(data.get("tags") or []), "affected_patterns": list(data.get("affected_patterns") or []),
            "content": self.on_store(data["content"]),
        }
        entry["content_hash"] = knowledge_content_hash(
            entry_type=entry["type"], title=entry["title"], content=entry["content"], fmt=entry["format"],
            tags=entry["tags"], affected_patterns=entry["affected_patterns"],
        )
        self.stored = entry


def _sent(*files: tuple[str, str]) -> dict[str, Any]:
    """What the bridge puts in `_meta` for files it read: the text and the digest of its bytes."""
    return {
        path: {"shown": path.replace("/home/u", "~"), "text": text, "bytes": len(text.encode()),
               "sha256": hashlib.sha256(text.encode()).hexdigest(), "notes": []}
        for path, text in files
    }


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    fake = _Gateway()

    async def _project(_p: str) -> str:
        return "proj"

    async def _repo(_pid: str, r: str) -> str:
        return r

    for module in (kft, kt):
        monkeypatch.setattr(module, "get_client", lambda: fake)
        monkeypatch.setattr(module, "resolve_project", _project)
        monkeypatch.setattr(module, "resolve_repo", _repo)
    monkeypatch.setattr(kt, "current_task_id", lambda: "task-1")
    _bridge(monkeypatch, _sent((FILE, TEXT)))
    return fake


def _bridge(monkeypatch: pytest.MonkeyPatch, sent: dict[str, Any] | None, source: str = "hook") -> None:
    meta = {} if sent is None else {KNOWLEDGE_FILES_META: sent}
    monkeypatch.setattr(kft, "incoming_context", lambda: SimpleNamespace(meta=meta))
    monkeypatch.setattr(kft, "caller_identity", lambda: SimpleNamespace(session_source=source))


HEADER = {"title": "Raw data", "lead": "Moved from disk unedited.", "about": "One run.", "refs": "`knowledge/note/x`",
          "tags": ["raw-data"], "affected_patterns": []}


async def _call(files: list[dict[str, Any]] | None = None, **over: Any) -> str:  # noqa: ANN401
    tool = getattr(kft.store_knowledge_files, "fn", kft.store_knowledge_files)
    return await tool(
        project="proj", header=kft.EntryHeader(**{**HEADER, **over.pop("header", {})}),
        files=[kft.KnowledgeFile(**f) for f in (files or [{"path": FILE}])], **over,
    )


def _expected(*files: tuple[str, str], parts: list[FilePart] | None = None) -> str:
    read = {p: ReadFile(shown=p.replace("/home/u", "~"), text=t, sha256=hashlib.sha256(t.encode()).hexdigest())
            for p, t in files}
    head = EntryHead(lead=HEADER["lead"], about=HEADER["about"], refs=HEADER["refs"])
    return render_entry(head, parts or [FilePart(path=FILE)], read)


@pytest.mark.asyncio
class TestWhatIsStoredIsWhatWasRead:
    async def test_the_body_is_stored_as_assembled_and_proven_by_reading_it_back(self, gateway: _Gateway) -> None:
        out = await _call()

        assert gateway.created[0]["content"] == _expected((FILE, TEXT))
        assert "a &lt; b" in gateway.stored["content"], "a file's text is never decoded as typed text"
        assert 'body_matches="true"' in out
        assert f'content_hash="{gateway.stored["content_hash"]}"' in out
        assert f'rendered_hash="{gateway.stored["content_hash"]}"' in out
        assert "<knowledge_stored" in out, "the store receipt the hooks read is part of the answer"

    async def test_a_store_that_changes_the_body_is_reported_not_trusted(self, gateway: _Gateway) -> None:
        gateway.on_store = lambda body: body.replace("&lt;", "<")

        out = await _call()

        assert 'body_matches="false"' in out and "WARNING" in out

    async def test_one_changed_byte_on_disk_changes_the_hash_it_answers_with(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        first = await _call(dry_run=True)
        _bridge(monkeypatch, _sent((FILE, TEXT.replace("true", "tru3"))))

        second = await _call(dry_run=True)

        assert _attr(first, "rendered_hash") != _attr(second, "rendered_hash")

    async def test_a_diff_part_is_assembled_from_both_files(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _bridge(monkeypatch, _sent((FILE, TEXT), (BASE, OLD)))

        await _call([{"path": FILE, "mode": "diff", "against": BASE}])

        assert gateway.created[0]["content"] == _expected(
            (FILE, TEXT), (BASE, OLD), parts=[FilePart(path=FILE, mode="diff", against=BASE)],
        )

    async def test_the_answer_names_every_part_a_file_plays(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A file whole AND as a diff is both; the file a diff is taken against is that, not a raw part."""
        _bridge(monkeypatch, _sent((FILE, TEXT), (BASE, OLD)))

        out = await _call([{"path": FILE}, {"path": FILE, "mode": "diff", "against": BASE}], dry_run=True)

        assert 'path="~/bench/run.json" mode="raw,diff"' in out
        assert 'path="~/bench/before.json" mode="against"' in out


@pytest.mark.asyncio
class TestNothingIsWrittenOnAGap:
    async def test_a_digest_that_does_not_match_the_text_is_refused(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sent = _sent((FILE, TEXT))
        sent[FILE]["text"] = TEXT.replace("ok", "no")
        _bridge(monkeypatch, sent)

        out = await _call()

        assert "does not hash to the sha256" in out and not gateway.created

    async def test_a_file_the_bridge_refused_refuses_the_call_with_its_rule(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _bridge(monkeypatch, {FILE: {"shown": "~/bench/run.json",
                                     "refused": {"rule": "secret:sk-ant", "detail": "line 3"}}})

        out = await _call()

        assert "secret:sk-ant" in out and "line 3" in out and not gateway.created

    async def test_a_path_the_bridge_did_not_send_is_named(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _bridge(monkeypatch, {})

        out = await _call()

        assert f"did not send {FILE}" in out and not gateway.created

    async def test_a_path_the_call_does_not_name_is_refused(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _bridge(monkeypatch, _sent((FILE, TEXT), ("/etc/other", "x\n")))

        out = await _call()

        assert "which no part of this call names" in out and not gateway.created

    @pytest.mark.parametrize(("source", "says"), [
        ("", "without the AI Council bridge"),
        ("spawner", "without the AI Council bridge"),
        ("hook", "predates this tool"),
        ("none", "predates this tool"),
    ])
    async def test_a_call_no_bridge_read_says_why_in_words(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, source: str, says: str,
    ) -> None:
        _bridge(monkeypatch, None, source=source)

        out = await _call()

        assert says in out and "Nothing was written" in out and not gateway.created

    async def test_a_dry_run_writes_nothing_and_names_the_hash(self, gateway: _Gateway) -> None:
        out = await _call(dry_run=True)

        expected = knowledge_content_hash(entry_type="note", title="Raw data", content=_expected((FILE, TEXT)),
                                          fmt="markdown", tags=["raw-data"], affected_patterns=[])
        assert not gateway.created and not gateway.updated
        assert f'rendered_hash="{expected}"' in out

    async def test_a_body_past_the_limit_is_refused_with_its_size(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(kft, "ENTRY_BODY_LIMIT_BYTES", 100)

        out = await _call()

        assert "over the limit of 100" in out and not gateway.created

    async def test_a_new_entry_needs_a_title(self, gateway: _Gateway) -> None:
        out = await _call(header={"title": ""})

        assert "needs header.title" in out and not gateway.created


@pytest.mark.asyncio
class TestAnExistingEntryIsWrittenThroughTheUpdateRoad:
    async def test_a_replace_carries_the_hash_it_was_read_at(self, gateway: _Gateway) -> None:
        await _call()

        await _call(target=kft.UpdateTarget(fqn=FQN, expected_content_hash="h-read"), header={"title": ""})

        assert gateway.updated[-1]["content"] == _expected((FILE, TEXT))
        assert gateway.updated[-1]["expected_content_hash"] == "h-read"
        assert "title" not in gateway.updated[-1], "an empty title keeps the entry's own"

    async def test_an_append_lands_after_the_body_it_read(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _call()
        before = gateway.stored["content"]
        read_at = gateway.stored["content_hash"]
        _bridge(monkeypatch, _sent((FILE, OLD)))

        out = await _call(target=kft.UpdateTarget(fqn=FQN, append=True), header={"title": ""})

        assert gateway.updated[-1]["content"] == before + "\n" + _expected((FILE, OLD))
        assert gateway.updated[-1]["expected_content_hash"] == read_at
        assert 'body_matches="true"' in out and "<knowledge_updated" in out

    async def test_an_append_already_at_the_tail_writes_nothing(self, gateway: _Gateway) -> None:
        await _call()

        out = await _call(target=kft.UpdateTarget(fqn=FQN, append=True), header={"title": ""})

        assert "already the tail" in out and not gateway.updated


def _attr(out: str, name: str) -> str:
    return out.split(f'{name}="', 1)[1].split('"', 1)[0]
