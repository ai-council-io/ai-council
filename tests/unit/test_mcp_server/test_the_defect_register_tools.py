"""The defect register's three tools (ADR-234, decision 10) against a gateway that records what was sent.

The subject of `update_defect` is the one thing `update_knowledge(tags=...)` gets wrong by construction: it replaces
the WHOLE tag list, so a status change written that way drops every other tag the entry carries. The test of that
(`test_a_status_change_keeps_every_other_tag`) was seen red on exactly that naive tool. The subject of `list_defects`
is the line no count may lose: how many entries carry `defect` with no status, printed at zero too.

The rule on the tags themselves is graph-service's (`defect_tags`), not these tools': the vocabulary test below pins
that the tools offer the words graph-service accepts, and nothing here re-judges a tag set.
"""

from __future__ import annotations

import typing
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from graph_service.domain.knowledge import defect_tags
from mcp_server.tools import defects_tool as dt
from mcp_server.tools import knowledge_tool as kt

_FQN = "p::knowledge/note/1a2b3c4d5e6f"
_HASH = "f" * 64


def _entry(tags: list[str], content: str = "## Symptom\n\nthe list is empty\n") -> dict[str, Any]:
    return {"fqn": _FQN, "title": "Defect: the list is empty — graph-service", "type": "note", "format": "markdown",
            "content": content, "content_hash": _HASH, "tags": tags, "affected_patterns": []}


class _Gateway:
    """Answers the reads it is given and records every write; a write it was not given is a failure."""

    def __init__(self, entry: dict[str, Any] | None = None, listing: list[dict[str, Any]] | None = None,
                 similar: list[str] | None = None, vocabulary: dict[str, Any] | None = None,
                 fixes: dict[str, Any] | BaseException | None = None) -> None:
        self.vocabulary = vocabulary if vocabulary is not None else {"analysed": False, "components": []}
        self.fixes = fixes if fixes is not None else {"commits": [], "repositories": []}
        self.fix_asks: list[dict[str, Any]] = []
        self.entry = entry or {}
        self.listing = listing or []
        self.similar = similar or []
        self.updated: dict[str, Any] | None = None
        self.created: dict[str, Any] | None = None
        #: Counts the server sends instead of its own over ``listing`` — to tell a reprint from a recount.
        self.counts: dict[str, Any] | None = None
        self.register_reads = 0

    async def get_knowledge(self, _pid: str, _fqn: str, **_kw: object) -> dict[str, Any]:
        return self.entry

    async def get_session_branch(self, _pid: str, **_kw: object) -> dict[str, Any]:
        """The caller's tree is measured on `stable`, as the hook reports it."""
        return {"branch": "stable", "source": "tree"}

    async def update_knowledge(self, _pid: str, _fqn: str, data: dict[str, Any], *, line: object) -> dict[str, Any]:
        self.updated = dict(data)
        return {"fqn": _FQN, "title": self.entry.get("title", ""), "linked_count": 0, "tags": data.get("tags", [])}

    async def defect_register(self, _pid: str, *, line: object, rows: bool) -> dict[str, Any]:
        """graph-service's answer, counted by graph-service's own function over the rows it would send."""
        assert rows, "list_defects prints rows, so it asks for them"
        self.register_reads += 1
        counts = defect_tags.register_counts(row.get("tags") or [] for row in self.listing)
        return {"counts": self.counts if self.counts is not None else counts, "rows": self.listing}

    async def get_component_vocabulary(self, _pid: str) -> dict[str, Any]:
        if isinstance(self.vocabulary.get("fail"), BaseException):
            raise self.vocabulary["fail"]
        return self.vocabulary

    async def find_defect_fix_commits(self, _pid: str, ids: list[str], **kw: object) -> dict[str, Any]:
        self.fix_asks.append({"ids": list(ids), **kw})
        if isinstance(self.fixes, BaseException):
            raise self.fixes
        return self.fixes

    async def find_similar_knowledge(self, _pid: str, _q: str, **_kw: object) -> dict[str, Any]:
        return {"results": [{"fqn": f, "score": 0.9} for f in self.similar]}

    async def create_knowledge(self, _pid: str, data: dict[str, Any], *, line: object) -> dict[str, Any]:
        self.created = dict(data)
        return {"fqn": "p::knowledge/note/new0000000", "title": data["title"], "linked_count": 0, "created": True}


def _tool(name: str) -> Any:  # noqa: ANN401 — a FastMCP-wrapped or bare tool, read off the object
    tool = getattr(dt, name)
    return getattr(tool, "fn", tool)


async def _run(gateway: _Gateway, name: str, **kw: Any) -> str:
    with (
        patch.object(dt, "resolve_project", AsyncMock(return_value="p")),
        patch.object(dt, "resolve_repo", AsyncMock(return_value="")),
        patch.object(dt, "get_client", return_value=gateway),
    ):
        return await _tool(name)(**kw)


_WHOLE = ["defect", "defect-status-open", "defect-severity-major", "defect-component-graph-service",
          "graph-service", "br-1"]


class TestUpdateDefect:
    @pytest.mark.asyncio
    async def test_a_status_change_keeps_every_other_tag(self) -> None:
        """THE SUBJECT: only the status tag is swapped; severity, component and the entry's own tags stay."""
        gateway = _Gateway(_entry(_WHOLE))
        await _run(gateway, "update_defect", fqn=_FQN, status="in-progress", note="started")

        assert gateway.updated is not None
        sent = gateway.updated["tags"]
        assert "defect-status-in-progress" in sent and "defect-status-open" not in sent
        assert set(_WHOLE) - {"defect-status-open"} <= set(sent), f"a tag was lost: {sent}"
        assert "title" not in gateway.updated, "the title of a defect never changes"

    @pytest.mark.asyncio
    async def test_the_change_is_appended_to_the_body_under_the_hash_it_was_read_at(self) -> None:
        gateway = _Gateway(_entry(_WHOLE))
        await _run(gateway, "update_defect", fqn=_FQN, status="fixed", note="guarded the empty page",
                   evidence="test_x red on the old code, green on the new")

        assert gateway.updated is not None
        body = gateway.updated["content"]
        assert body.startswith(_entry(_WHOLE)["content"]), "the old body survives verbatim"
        assert "## Status " in body and "open → fixed" in body and "Evidence: test_x red" in body
        assert gateway.updated.get("expected_content_hash") == _HASH, "an edit made in between must be refused"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("status", "why"), [
        ("fixed", "fixed needs evidence"),
        ("duplicate", "duplicate needs evidence"),
        ("wontfix", "wontfix needs a note"),
    ])
    async def test_a_close_without_its_reason_writes_nothing(self, status: str, why: str) -> None:
        gateway = _Gateway(_entry(_WHOLE))
        out = await _run(gateway, "update_defect", fqn=_FQN, status=status)

        assert why in out and gateway.updated is None

    @pytest.mark.asyncio
    async def test_a_closed_defect_only_reopens(self) -> None:
        closed = ["defect", "defect-status-fixed", "defect-severity-minor", "defect-component-ui"]
        refused = _Gateway(_entry(closed))
        out = await _run(refused, "update_defect", fqn=_FQN, status="in-progress")
        assert "cannot become in-progress" in out and refused.updated is None

        reopened = _Gateway(_entry(closed))
        await _run(reopened, "update_defect", fqn=_FQN, status="open", note="came back on the stand")
        assert reopened.updated is not None and "defect-status-open" in reopened.updated["tags"]

    @pytest.mark.asyncio
    async def test_an_entry_with_no_status_takes_one_with_its_missing_groups(self) -> None:
        """The migration road: an old defect gets its status, severity and component in one write."""
        gateway = _Gateway(_entry(["defect", "open-defect", "mcp-server"]))
        await _run(gateway, "update_defect", fqn=_FQN, status="fixed", evidence="live run on the stand",
                   severity="minor", component="mcp_server")

        assert gateway.updated is not None
        sent = gateway.updated["tags"]
        assert {"defect-status-fixed", "defect-severity-minor", "defect-component-mcp-server"} <= set(sent)
        assert {"open-defect", "mcp-server"} <= set(sent), "tags the register does not own are not its to drop"
        assert "none → fixed" in gateway.updated["content"]

    @pytest.mark.asyncio
    async def test_an_entry_not_tagged_defect_is_refused(self) -> None:
        gateway = _Gateway(_entry(["incident"]))
        out = await _run(gateway, "update_defect", fqn=_FQN, status="open")

        assert "not tagged defect" in out and gateway.updated is None

    @pytest.mark.asyncio
    async def test_the_same_change_twice_writes_once(self) -> None:
        first = _Gateway(_entry(_WHOLE))
        await _run(first, "update_defect", fqn=_FQN, status="in-progress", note="started")
        assert first.updated is not None

        again = _Gateway(_entry(first.updated["tags"], first.updated["content"]))
        out = await _run(again, "update_defect", fqn=_FQN, status="in-progress", note="started")
        assert "knowledge_unchanged" in out and again.updated is None

    @pytest.mark.asyncio
    async def test_the_status_it_already_has_writes_nothing_wherever_the_tag_stands(self) -> None:
        """Tags come back in the order the store keeps; a status tag that is not last is still the same status."""
        tags = ["defect", "defect-status-in-progress", "graph-service", "defect-severity-major",
                "defect-component-graph-service"]
        gateway = _Gateway(_entry(tags))
        out = await _run(gateway, "update_defect", fqn=_FQN, status="in-progress", note="started")

        assert "knowledge_unchanged" in out and gateway.updated is None


def _row(fqn_hash: str, tags: list[str], created: str = "2026-12-01T10:00:00Z") -> dict[str, Any]:
    return {"fqn": f"p::knowledge/note/{fqn_hash}", "title": f"Defect: {fqn_hash}", "tags": ["defect", *tags],
            "created_at": created}


_REGISTER = [
    _row("aaaaaaaa11", ["defect-status-open", "defect-severity-major", "defect-component-ui"]),
    _row("bbbbbbbb22", ["defect-status-in-progress", "defect-severity-blocker", "defect-component-ui"]),
    _row("cccccccc33", ["defect-status-fixed", "defect-severity-minor", "defect-component-scripts"]),
    _row("dddddddd44", ["open-defect"]),
    _row("eeeeeeee55", ["defect-status-open", "defect-status-fixed"]),
]


class TestListDefects:
    @pytest.mark.asyncio
    async def test_the_counts_and_the_entries_without_a_status(self) -> None:
        out = await _run(_Gateway(listing=_REGISTER), "list_defects", project="p")

        assert 'total="5" open="1" in_progress="1" open_total="2"' in out
        assert 'no_status="1" several_statuses="1"' in out
        assert '<no_status count="1" several="1">' in out
        assert 'open_by_severity blocker="1" major="1"' in out
        assert 'id="aaaaaaaa"' in out and 'id="bbbbbbbb"' in out
        assert 'id="cccccccc"' not in out, "active lists open and in-progress only"

    @pytest.mark.asyncio
    async def test_the_line_without_a_status_is_printed_at_zero(self) -> None:
        """A quiet zero and an absent count read the same; the line says which it is."""
        out = await _run(_Gateway(listing=_REGISTER[:3]), "list_defects", project="p", status="all")

        assert '<no_status count="0">' in out and "the open count is whole" in out
        assert 'id="cccccccc"' in out

    @pytest.mark.asyncio
    async def test_a_filter_narrows_the_rows_and_never_the_counts(self) -> None:
        out = await _run(_Gateway(listing=_REGISTER), "list_defects", project="p", status="none")

        assert 'id="dddddddd"' in out and 'id="aaaaaaaa"' not in out
        assert 'total="5" open="1" in_progress="1"' in out

    @pytest.mark.asyncio
    async def test_a_component_outside_the_vocabulary_is_named(self) -> None:
        """DF-7.3: a top directory no group covers (`ui`, the control) is in; a made-up name is out."""
        listing = [
            _row("aaaaaaa1", ["defect", "defect-status-open", "defect-severity-major", "defect-component-ui"]),
            _row("aaaaaaa2", ["defect", "defect-status-fixed", "defect-severity-major",
                              "defect-component-graph-service"]),
            _row("aaaaaaa3", ["defect", "defect-status-open", "defect-severity-minor", "defect-component-nowhere"]),
            _row("aaaaaaa4", ["defect", "defect-status-fixed", "defect-severity-minor", "defect-component-nowhere"]),
        ]
        vocabulary = {"analysed": True, "components": ["graph-service", "ui"]}
        out = await _run(_Gateway(listing=listing, vocabulary=vocabulary), "list_defects", project="p")

        assert '<components_outside_vocabulary count="1" entries="2">' in out
        assert "nowhere (2)" in out
        assert "ui (" not in out and "graph-service (" not in out

    @pytest.mark.asyncio
    async def test_every_component_in_the_vocabulary_says_so_at_zero(self) -> None:
        listing = [_row("aaaaaaa1", ["defect", "defect-status-open", "defect-severity-major", "defect-component-ui"])]
        out = await _run(_Gateway(listing=listing, vocabulary={"analysed": True, "components": ["ui"]}),
                         "list_defects", project="p")

        assert '<components_outside_vocabulary count="0" entries="0">' in out

    @pytest.mark.asyncio
    async def test_a_project_nobody_analysed_has_no_vocabulary_rather_than_all_foreign(self) -> None:
        listing = [_row("aaaaaaa1", ["defect", "defect-status-open", "defect-severity-major", "defect-component-ui"])]
        out = await _run(_Gateway(listing=listing, vocabulary={"analysed": False, "components": []}),
                         "list_defects", project="p")

        assert '<component_vocabulary analysed="false">' in out and "not been analysed" in out
        assert "components_outside_vocabulary" not in out

    @pytest.mark.asyncio
    async def test_a_vocabulary_that_could_not_be_read_is_not_a_zero(self) -> None:
        listing = [_row("aaaaaaa1", ["defect", "defect-status-open", "defect-severity-major", "defect-component-ui"])]
        failing = {"fail": httpx.HTTPStatusError(
            "boom", request=httpx.Request("GET", "http://gw"), response=httpx.Response(503),
        )}
        out = await _run(_Gateway(listing=listing, vocabulary=failing), "list_defects", project="p")

        assert '<component_vocabulary read="false">' in out and "503" in out
        assert 'total="1" open="1"' in out, "the register still answers"

    def test_age_is_counted_from_the_entry_s_creation(self) -> None:
        today = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        register = {"counts": defect_tags.register_counts(r["tags"] for r in _REGISTER[:1]), "rows": _REGISTER[:1]}
        out = dt.render_defects(
            register, dt.RowFilter("all", "", ""), offset=0, today=today, computed=dt.Computed({"analysed": False}),
        )

        assert 'age_days="3"' in out

    @pytest.mark.asyncio
    async def test_the_counts_are_graph_service_s_and_are_not_recounted(self) -> None:
        """DF-7.7: the counts come from graph-service's one function; the tool prints them as sent. A tool that
        recounted its rows would print 1 open here, where the server counted 7."""
        gateway = _Gateway(listing=_REGISTER[:1])
        gateway.counts = {
            "total": 9,
            "by_status": {"open": 6, "in-progress": 1, "fixed": 2, "wontfix": 0, "duplicate": 0, "none": 0,
                          "several": 0},
            "open_by_severity": {"blocker": 1, "major": 5, "minor": 1, "none": 0, "several": 0},
        }
        out = await _run(gateway, "list_defects", project="p")

        assert 'total="9" open="6" in_progress="1" open_total="7"' in out
        assert '<open_by_severity blocker="1" major="5" minor="1"' in out
        assert gateway.register_reads == 1, "one read of the register, not a listing beside it"


_REPO = {"repo_id": "r1", "repo_name": "ai-council", "searched": "branch stable", "shallow": False, "reason": ""}
_FIX = {"repo_id": "r1", "sha": "0123456789abcdef0123", "subject": "Guard the empty page", "defect_ids": ["aaaaaaaa"]}


class TestFixCommits:
    """DF-7.5: the commits on the reader's line that say they fix an open defect — computed, printed, never written."""

    @pytest.mark.asyncio
    async def test_a_fix_commit_is_named_as_a_proposal_and_nothing_is_written(self) -> None:
        gateway = _Gateway(listing=_REGISTER, fixes={"commits": [_FIX], "repositories": [_REPO]})
        out = await _run(gateway, "list_defects", project="p")

        assert gateway.fix_asks == [{"ids": ["aaaaaaaa", "bbbbbbbb"], "branch": "stable", "base": ""}], (
            "only the open ones are asked about, on the measured line"
        )
        assert '<fix_commits found="1" searched="ai-council: branch stable">' in out
        assert '<commit defects="aaaaaaaa" sha="0123456789ab" repo="ai-council">Guard the empty page</commit>' in out
        assert "not evidence" in out and 'update_defect(status="fixed"' in out
        assert gateway.updated is None and gateway.created is None, "a found commit closes nothing"

    @pytest.mark.asyncio
    async def test_no_fix_commit_is_said_at_zero_with_what_was_searched(self) -> None:
        out = await _run(_Gateway(listing=_REGISTER, fixes={"commits": [], "repositories": [_REPO]}),
                         "list_defects", project="p")

        assert '<fix_commits found="0" searched="ai-council: branch stable">' in out
        assert "No commit on your line says it fixes" in out

    @pytest.mark.asyncio
    async def test_a_repository_not_searched_and_a_shallow_one_are_named(self) -> None:
        unread = {**_REPO, "repo_id": "r2", "repo_name": "ui", "searched": "", "reason": "no directory at /clones/p/ui"}
        shallow = {**_REPO, "shallow": True}
        out = await _run(_Gateway(listing=_REGISTER, fixes={"commits": [], "repositories": [shallow, unread]}),
                         "list_defects", project="p")

        assert '<not_searched repo="ui">no directory at /clones/p/ui</not_searched>' in out
        assert '<shallow repo="ai-council">' in out

    @pytest.mark.asyncio
    async def test_nothing_searched_is_not_said_as_no_commit(self) -> None:
        unread = {**_REPO, "searched": "", "reason": "no directory at /clones/p/ai-council"}
        out = await _run(_Gateway(listing=_REGISTER, fixes={"commits": [], "repositories": [unread]}),
                         "list_defects", project="p")

        assert 'searched="nothing"' in out and "No repository could be searched" in out
        assert "No commit on your line" not in out

    @pytest.mark.asyncio
    async def test_a_search_that_failed_is_not_a_zero_and_the_rows_survive(self) -> None:
        fail = httpx.HTTPStatusError("boom", request=httpx.Request("GET", "http://g"),
                                     response=httpx.Response(503, request=httpx.Request("GET", "http://g")))
        out = await _run(_Gateway(listing=_REGISTER, fixes=fail), "list_defects", project="p")

        assert '<fix_commits unread="the gateway answered 503">' in out and "nothing is known" in out
        assert 'found="0"' not in out
        assert 'id="aaaaaaaa"' in out

    @pytest.mark.asyncio
    async def test_every_branch_is_asked_as_every_branch(self) -> None:
        gateway = _Gateway(listing=_REGISTER)
        await _run(gateway, "list_defects", project="p", all_branches=True)

        assert gateway.fix_asks[0]["branch"] == "*"

    @pytest.mark.asyncio
    async def test_no_open_defect_asks_nothing(self) -> None:
        gateway = _Gateway(listing=[_REGISTER[2]])
        out = await _run(gateway, "list_defects", project="p")

        assert gateway.fix_asks == [] and "<fix_commits" not in out

    @pytest.mark.asyncio
    async def test_a_defect_left_open_is_answered_with_its_fix_commit(self) -> None:
        fix = {**_FIX, "defect_ids": ["1a2b3c4d"]}
        gateway = _Gateway(_entry(_WHOLE), fixes={"commits": [fix], "repositories": [_REPO]})
        out = await _run(gateway, "update_defect", fqn=_FQN, status="in-progress", note="started")

        assert gateway.updated is not None and gateway.fix_asks[0]["ids"] == ["1a2b3c4d"]
        assert '<commit defects="1a2b3c4d"' in out

    @pytest.mark.asyncio
    async def test_a_closing_change_does_not_search(self) -> None:
        gateway = _Gateway(_entry(_WHOLE))
        await _run(gateway, "update_defect", fqn=_FQN, status="fixed", note="n", evidence="test red then green")

        assert gateway.updated is not None and gateway.fix_asks == []


class TestCreateDefect:
    _ARGS: typing.ClassVar[dict[str, Any]] = {
        "title": "Defect: the list is empty — ui", "component": "ui", "severity": "major",
        "symptom": "the defects page shows nothing", "project": "p", "observed": "opened it on the stand",
    }

    @pytest.mark.asyncio
    async def test_a_similar_open_defect_is_shown_and_nothing_is_filed(self) -> None:
        gateway = _Gateway(listing=_REGISTER, similar=["p::knowledge/note/aaaaaaaa11", "p::knowledge/note/cccccccc33"])
        out = await _run(gateway, "create_defect", **self._ARGS)

        assert 'filed="false"' in out and 'id="aaaaaaaa"' in out
        assert 'id="cccccccc"' not in out, "a fixed defect is not one to update"
        assert gateway.created is None

    @pytest.mark.asyncio
    async def test_confirmed_new_is_filed_with_the_register_s_tags_and_template(self) -> None:
        gateway = _Gateway(listing=_REGISTER, similar=["p::knowledge/note/aaaaaaaa11"])
        with patch.object(kt, "_render_stored", AsyncMock(return_value="<knowledge_stored/>")):
            await _run(gateway, "create_defect", confirm_new=True, **self._ARGS)

        assert gateway.created is not None
        assert {"defect", "defect-status-open", "defect-severity-major", "defect-component-ui"} <= set(
            gateway.created["tags"])
        assert gateway.created["content"].startswith("## Symptom\n\nthe defects page shows nothing")
        assert "## Observed" in gateway.created["content"]


def test_the_tools_offer_the_words_graph_service_accepts() -> None:
    """One vocabulary: the tools' closed sets are graph-service's, so a status the tool offers is never refused."""
    assert dt.STATUSES == defect_tags.STATUSES
    assert dt.SEVERITIES == defect_tags.SEVERITIES
    assert typing.get_args(dt.Status) == defect_tags.STATUSES
    assert typing.get_args(dt.Severity) == defect_tags.SEVERITIES
    assert (dt.STATUS_PREFIX, dt.SEVERITY_PREFIX, dt.COMPONENT_PREFIX) == (
        defect_tags.STATUS_PREFIX, defect_tags.SEVERITY_PREFIX, defect_tags.COMPONENT_PREFIX)
    assert set(dt.NEXT_STATUS) == {"", *defect_tags.STATUSES}
