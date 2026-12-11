"""An absolute path reaches a project only on evidence, never because its end looks familiar.

Before this, `check_conventions_before_editing` and `brief_me_on` handed an absolute path to the
server, and the server compared its tail with what it stores: a keycloak file got ai_council's
entries, and a new file at the top of a repository, in a checkout named otherwise, could not be placed
at all (knowledge/note/620c5d5d4a3a41b987b3235681e7b473).

Only the gateway is faked here. The facts have the shape the real bridge sends: the gate on the wire
name is in `council-hooks/tests/bridge.rs`, and the producer's shape is pinned at the bottom of this file.

WHAT TURNS THESE RED, each seen on a copy: trusting `same_repository` for another project's call;
reading the tree before the facts; a remote's digest not compared; the tree's digest not checked.
"""
from __future__ import annotations

import ast
import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from ai_council_shared.mcp_config import PATH_FACTS_META, TREE_HEADER
from ai_council_shared.repo_identity import identity_digest
from mcp_server.caller_paths import (
    ANOTHER_PROJECT_S_SESSION,
    NO_EVIDENCE,
    NOT_ONE_OF_THIS_PROJECT_S,
    OUTSIDE_THE_TREE,
    REPOSITORIES_UNREADABLE,
    OutsidePath,
    path_below_tree,
    place_caller_paths,
)
from mcp_server.incoming import _CONTEXT, _REQUEST
from mcp_server.tools import enforcement, knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.writer_line import ReaderLine

from tests.unit.test_hooks.test_mcp_bridge import recorder  # noqa: F401 — the fixture the bridge reports to
from tests.unit.test_hooks.test_the_bridge_says_what_git_knows_about_a_path import _call as _bridge_call
from tests.unit.test_hooks.test_the_bridge_says_what_git_knows_about_a_path import _Run as _BridgeRun

PID = "a1000000-0000-4000-8000-000000000001"
OTHER_PID = "a1000000-0000-4000-8000-000000000002"
OURS = identity_digest("gl.example.test/group/ours")
SECOND = identity_digest("gl.example.test/group/second")
FOREIGN = identity_digest("github.example.test/someone/else")


def _digest(directory: str) -> str:
    return hashlib.sha256(directory.encode()).hexdigest()[:16]


class _Gateway:
    def __init__(self, *, session_projects: list[str] | None = None, unreadable: bool = False) -> None:
        self.session_projects = session_projects or []
        self.unreadable = unreadable
        self.project_reads = 0
        self.checked: list[str] | None = None
        self.briefed: str | None = None
        self.nearby_paths: str | None = None

    async def get_project(self, project_id: str) -> dict[str, Any]:
        self.project_reads += 1
        if self.unreadable:
            raise OSError("gateway away")
        return {"id": project_id, "repositories": [
            {"name": "ours", "canonical_url": "https://gl.example.test:443/group/ours.git"},
            {"name": "second", "canonical_url": "git@gl.example.test:group/second.git"},
            {"name": "no-address", "canonical_url": ""},
        ]}

    async def get_session_projects(self, *, session_id: str = "", tree: str = "") -> dict[str, Any]:
        return {"projects": self.session_projects, "source": "session" if self.session_projects else ""}

    async def check_conventions_before_editing(self, project_id: str, paths: list[str], **_: Any) -> dict[str, Any]:  # noqa: ANN401
        self.checked = list(paths)
        return {"results": [{"path": path, "conventions": []} for path in paths]}

    async def find_similar_knowledge(self, project_id: str, query: str, **_: Any) -> dict[str, Any]:  # noqa: ANN401
        self.nearby_paths = query
        return {"results": []}

    async def brief_me_on(self, project_id: str, target: str, **_: Any) -> dict[str, Any]:  # noqa: ANN401
        self.briefed = target
        return {"target_fqn": f"file/{target}", "target_type": "File"}


@contextmanager
def _call(*, facts: dict[str, Any] | None = None, tree: str = "", session: str = "") -> Iterator[None]:
    headers = {}
    if tree:
        headers[TREE_HEADER] = tree
    if session:
        headers["X-AI-Council-Session-ID"] = session
    request_token = _REQUEST.set(SimpleNamespace(headers=headers))  # type: ignore[arg-type]
    meta = {PATH_FACTS_META: facts} if facts is not None else None
    context_token = _CONTEXT.set(SimpleNamespace(meta=meta))  # type: ignore[arg-type]
    try:
        yield
    finally:
        _CONTEXT.reset(context_token)
        _REQUEST.reset(request_token)


async def _place(gateway: _Gateway, paths: list[str], **call: Any) -> Any:  # noqa: ANN401
    with _call(**call):
        return await place_caller_paths(gateway, PID, paths)


class TestARelativePathCostsNothing:
    async def test_it_passes_as_written_with_no_question_asked(self) -> None:
        gateway = _Gateway()

        placed = await _place(gateway, ["services/x.py", "docs/a.md"])

        assert placed.asked == ("services/x.py", "docs/a.md")
        assert placed.outside == ()
        assert gateway.project_reads == 0

    async def test_each_is_asked_once_in_the_caller_s_order(self) -> None:
        placed = await _place(_Gateway(), ["b.py", "a.py", "b.py"])

        assert placed.asked == ("b.py", "a.py")


class TestWhatTheBridgeSays:
    async def test_a_new_file_at_the_top_of_the_repository_is_placed_under_its_repository(self) -> None:
        """The case a tail can never answer: no segment of the path says where the repository begins."""
        path = "/home/u/checkout_named_otherwise/notes.md"

        placed = await _place(_Gateway(), [path], facts={
            path: {"repo_path": "notes.md", "same_repository": "worktree", "remote": OURS},
        })

        assert placed.asked == ("ours/notes.md",)

    async def test_another_repository_of_the_project_is_named_for_itself(self) -> None:
        path = "/elsewhere/lib/y.py"

        placed = await _place(_Gateway(), [path], facts={path: {"repo_path": "lib/y.py", "remote": SECOND}})

        assert placed.asked == ("second/lib/y.py",)

    @pytest.mark.parametrize("how", ["worktree", "remote", "history", "directory"])
    async def test_the_session_s_own_repository_with_no_listed_remote(self, how: str) -> None:
        """A fork the project was not registered from, or a local project with no address at all."""
        path = "/w/copy/services/x.py"

        placed = await _place(_Gateway(), [path], facts={path: {"repo_path": "services/x.py", "same_repository": how}})

        assert placed.asked == ("services/x.py",)

    async def test_a_foreign_repository_with_the_same_names_gets_nothing(self) -> None:
        """The measured `keycloak/.gitignore`."""
        path = "/home/u/projects/keycloak/.gitignore"

        placed = await _place(_Gateway(), [path], facts={path: {"repo_path": ".gitignore", "remote": FOREIGN}})

        assert placed.asked == ()
        assert placed.outside == (OutsidePath(path, NOT_ONE_OF_THIS_PROJECT_S),)

    async def test_a_file_of_no_repository_keeps_the_bridge_s_reason(self) -> None:
        path = "/tmp/probe/services/x.py"

        placed = await _place(_Gateway(), [path], facts={path: {"why": "it is in no git tree"}})

        assert placed.outside == (OutsidePath(path, "it is in no git tree"),)

    async def test_a_repository_with_nothing_to_compare_keeps_the_bridge_s_reason(self) -> None:
        path = "/s/x.py"
        why = "it is in another repository, with no remote to compare and no history in common"

        placed = await _place(_Gateway(), [path], facts={path: {"repo_path": "x.py", "why": why}})

        assert placed.outside == (OutsidePath(path, why),)

    async def test_the_session_s_repository_does_not_speak_for_a_project_it_does_not_work_in(self) -> None:
        """An agent in ai_council asking keycloak about ai_council's own file."""
        path = "/w/ours/.gitignore"

        placed = await _place(_Gateway(session_projects=[OTHER_PID]), [path], session="s1", facts={
            path: {"repo_path": ".gitignore", "same_repository": "worktree", "remote": FOREIGN},
        })

        assert placed.outside == (OutsidePath(path, ANOTHER_PROJECT_S_SESSION),)

    async def test_it_does_speak_for_the_project_the_session_works_in(self) -> None:
        """CONTROL for the one above."""
        path = "/w/ours/.gitignore"

        placed = await _place(_Gateway(session_projects=[OTHER_PID, PID]), [path], session="s1", facts={
            path: {"repo_path": ".gitignore", "same_repository": "worktree", "remote": FOREIGN},
        })

        assert placed.asked == (".gitignore",)

    async def test_an_unreadable_project_is_not_called_foreign(self) -> None:
        path = "/w/second/y.py"

        placed = await _place(_Gateway(unreadable=True), [path], facts={path: {"repo_path": "y.py", "remote": SECOND}})

        assert placed.outside == (OutsidePath(path, REPOSITORIES_UNREADABLE),)

    async def test_an_unreadable_project_does_not_silence_the_session_s_own_repository(self) -> None:
        path = "/w/copy/y.py"

        placed = await _place(_Gateway(unreadable=True), [path], facts={
            path: {"repo_path": "y.py", "same_repository": "history"},
        })

        assert placed.asked == ("y.py",)

    async def test_the_project_is_read_once_for_many_paths(self) -> None:
        gateway = _Gateway()
        paths = [f"/w/f{index}.py" for index in range(5)]

        await _place(gateway, paths, facts={path: {"repo_path": path[3:], "remote": OURS} for path in paths})

        assert gateway.project_reads == 1

    async def test_the_facts_outrank_a_tree_that_went_stale(self) -> None:
        """A bridge is spawned once, so its tree can be where the session no longer is."""
        path = "/w/ours/.claude/worktrees/slot/services/x.py"

        placed = await _place(_Gateway(), [path], tree=_digest("/w/ours"), facts={
            path: {"repo_path": "services/x.py", "same_repository": "worktree", "remote": OURS},
        })

        assert placed.asked == ("ours/services/x.py",), "the tree alone would have named .claude/worktrees/…"


class TestWhatTheTreeSays:
    """A client with no bridge: a task on a VM names its tree in its MCP config."""

    @pytest.mark.parametrize(("path", "below"), [
        ("/work/task-1/notes.md", "notes.md"),
        ("/work/task-1/services/x.py", "services/x.py"),
        ("/work/task-1/services/new/deep/y.py", "services/new/deep/y.py"),
    ])
    async def test_a_path_under_it_is_exact(self, path: str, below: str) -> None:
        placed = await _place(_Gateway(), [path], tree=_digest("/work/task-1"))

        assert placed.asked == (below,)

    async def test_a_path_elsewhere_is_outside_however_familiar_its_end(self) -> None:
        path = "/home/u/projects/keycloak/services/x.py"

        placed = await _place(_Gateway(), [path], tree=_digest("/work/task-1"))

        assert placed.outside == (OutsidePath(path, OUTSIDE_THE_TREE),)

    async def test_the_session_s_tree_does_not_speak_for_a_project_it_does_not_work_in(self) -> None:
        path = "/work/task-1/x.py"

        placed = await _place(_Gateway(session_projects=[OTHER_PID]), [path], tree=_digest("/work/task-1"), session="s")

        assert placed.outside == (OutsidePath(path, ANOTHER_PROJECT_S_SESSION),)

    def test_a_nested_tree_is_the_nearer_one(self) -> None:
        assert path_below_tree("/a/b/c/d.py", _digest("/a/b/c")) == "d.py"
        assert path_below_tree("/a/b/c/d.py", _digest("/a/b")) == "c/d.py"
        assert path_below_tree("/a/b/c/d.py", _digest("/x")) is None


class TestAClientThatSaysNothing:
    async def test_the_end_of_a_path_is_not_evidence(self) -> None:
        path = "/home/u/projects/ai-council/services/x.py"

        placed = await _place(_Gateway(), [path])

        assert placed.asked == ()
        assert placed.outside == (OutsidePath(path, NO_EVIDENCE),)
        assert "name it from its repository's root" in NO_EVIDENCE, "the refusal says how to ask"

    async def test_a_relative_path_beside_it_still_goes_through(self) -> None:
        placed = await _place(_Gateway(), ["/abs/x.py", "services/y.py"])

        assert placed.asked == ("services/y.py",)
        assert [item.path for item in placed.outside] == ["/abs/x.py"]


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> _Gateway:
    fake = _Gateway()

    async def _project(_project_name: str | None) -> str:
        return PID

    async def _repo(_pid: str, _repo_name: str | None) -> str:
        return ""

    async def _line(*_: Any, **__: Any) -> ReaderLine:  # noqa: ANN401
        return ReaderLine()

    monkeypatch.setattr(enforcement, "get_client", lambda: fake)
    monkeypatch.setattr(enforcement, "resolve_project", _project)
    monkeypatch.setattr(enforcement, "resolve_repo", _repo)
    monkeypatch.setattr(enforcement, "read_line", _line)
    return fake


class TestCheckConventionsBeforeEditing:
    async def test_it_asks_about_the_file_the_path_names(self, gateway: _Gateway) -> None:
        path = "/home/u/checkout/notes.md"

        with _call(facts={path: {"repo_path": "notes.md", "same_repository": "worktree", "remote": OURS}}):
            answer = await enforcement.check_conventions_before_editing([path])

        assert gateway.checked == ["ours/notes.md"]
        assert "not_this_project" not in answer

    async def test_a_foreign_file_is_named_in_the_answer_beside_the_rest(self, gateway: _Gateway) -> None:
        foreign = "/home/u/keycloak/.gitignore"

        with _call(facts={foreign: {"repo_path": ".gitignore", "remote": FOREIGN}}):
            answer = await enforcement.check_conventions_before_editing([foreign, "services/x.py"])

        assert gateway.checked == ["services/x.py"]
        assert f'path="{foreign}"' in answer
        assert "not one of this project" in answer
        assert "<convention_check>" in answer, "control: the rest was answered"

    async def test_only_foreign_files_ask_the_project_nothing_and_say_why(self, gateway: _Gateway) -> None:
        foreign = "/opt/nowhere/notes.md"

        with _call(facts={foreign: {"why": "it is in no git tree"}}):
            answer = await enforcement.check_conventions_before_editing([foreign])

        assert gateway.checked is None
        assert gateway.nearby_paths is None, "the safety net would answer about a file that is not ours"
        assert "it is in no git tree" in answer
        assert "<convention_check>" in answer

    async def test_a_relative_path_is_untouched(self, gateway: _Gateway) -> None:
        with _call():
            await enforcement.check_conventions_before_editing(["services/x.py"])

        assert gateway.checked == ["services/x.py"]


class TestBriefMeOn:
    async def test_it_briefs_on_the_file_the_path_names(self, gateway: _Gateway) -> None:
        path = "/home/u/checkout/services/x.py"

        with _call(facts={path: {"repo_path": "services/x.py", "same_repository": "worktree", "remote": OURS}}):
            await enforcement.brief_me_on(path)

        assert gateway.briefed == "ours/services/x.py"

    async def test_a_foreign_file_gets_a_brief_that_says_so_and_no_lookup(self, gateway: _Gateway) -> None:
        path = "/home/u/keycloak/.gitignore"

        with _call(facts={path: {"repo_path": ".gitignore", "remote": FOREIGN}}):
            answer = await enforcement.brief_me_on(path)

        assert gateway.briefed is None
        assert answer.startswith("<brief ")
        assert "not one of this project" in answer

    @pytest.mark.parametrize("target", ["services/x.py", "file/ai-council/services/x.py", "GraphServiceImpl"])
    async def test_a_name_or_a_relative_path_is_untouched(self, gateway: _Gateway, target: str) -> None:
        with _call():
            await enforcement.brief_me_on(target)

        assert gateway.briefed == target


class TestACitedFile:
    """`store_knowledge(cited_files=…)`: the road a named file takes to a `TOUCHED` edge."""

    async def _prepare(self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch, cited: list[str]) -> Any:  # noqa: ANN401
        async def _anchors(*_: Any, **__: Any) -> Any:  # noqa: ANN401
            return AnchorResolution(anchors=[])

        monkeypatch.setattr("mcp_server.tools.origin_line.resolve_anchors", _anchors)
        return await knowledge_tool._prepare_entry(  # noqa: SLF001
            cast("Any", gateway), PID, type="note", title="t", content="c", format="markdown",
            tags=None, affected_patterns=None, cited_files=cited, repo_id="",
        )

    async def test_it_is_cited_by_the_file_it_names(self, monkeypatch: pytest.MonkeyPatch) -> None:
        path = "/home/u/checkout/services/x.py"

        with _call(facts={path: {"repo_path": "services/x.py", "same_repository": "worktree", "remote": OURS}}):
            prepared = await self._prepare(_Gateway(), monkeypatch, [path])

        assert prepared.data["cited_files"] == ["ours/services/x.py"]
        assert prepared.cited_outside == ()

    async def test_a_foreign_file_links_nothing_and_the_report_says_so(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The measured false edge, by the other road: named by the author instead of by the session."""
        path = "/home/u/keycloak/docs/setup-guide.md"

        with _call(facts={path: {"repo_path": "docs/setup-guide.md", "remote": FOREIGN}}):
            prepared = await self._prepare(_Gateway(), monkeypatch, [path, "services/x.py"])

        assert prepared.data["cited_files"] == ["services/x.py"]
        report = knowledge_tool._with_citations_outside(prepared, "<knowledge_stored />")  # noqa: SLF001
        assert report.startswith("<knowledge_stored />")
        assert path in report
        assert "not one of this project" in report

    async def test_nothing_but_foreign_files_leaves_the_citation_unsaid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An empty list would record "this entry cites nothing", a claim nobody made."""
        path = "/opt/nowhere/x.py"

        with _call(facts={path: {"why": "it is in no git tree"}}):
            prepared = await self._prepare(_Gateway(), monkeypatch, [path])

        assert "cited_files" not in prepared.data


class TestEveryToolArgumentThatNamesAFile:
    """A new tool that takes a file path and skips the placement re-opens the defect, silently."""

    #: Arguments that hold a path by their documentation (`Args:`), each with what reads it.
    _PATH_WORDS = ("file path", "file paths", "files this claim")

    def test_each_goes_through_the_placement(self) -> None:
        tools_dir = Path(enforcement.__file__).parent
        unplaced: list[str] = []
        found: list[str] = []
        for module in sorted(tools_dir.glob("*.py")):
            tree = ast.parse(module.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.AsyncFunctionDef):
                    continue
                decorators = node.decorator_list
                if not any(isinstance(d, ast.Call) and getattr(d.func, "attr", "") == "tool" for d in decorators):
                    continue
                documented = ast.get_docstring(node) or ""
                named = [
                    arg.arg for arg in [*node.args.args, *node.args.kwonlyargs]
                    if any(
                        line.strip().startswith(f"{arg.arg}:")
                        and any(word in line.lower() for word in self._PATH_WORDS)
                        for line in documented.splitlines()
                    )
                ]
                if not named:
                    continue
                found.append(node.name)
                source = ast.get_source_segment(module.read_text(encoding="utf-8"), node) or ""
                if "place_caller_paths" not in source and "_prepare_entry" not in source:
                    unplaced.append(f"{module.name}::{node.name}({', '.join(named)})")
        assert {"brief_me_on", "check_conventions_before_editing", "store_knowledge"} <= set(found), (
            f"control: the scan must find the tools it was written for, found {found}"
        )
        assert not unplaced, f"these take a file path and do not place it: {unplaced}"


def test_the_shape_read_here_is_the_shape_the_bridge_produces(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401, F811
    """The facts above are hand-built, so the producer — the hook program's stdio bridge — is run once
    on a real repository and its `_meta` is read through the same names."""
    run = _BridgeRun(recorder, tmp_path)
    path = str(run.session / "notes.md")

    facts = run.facts(_bridge_call({"paths": [path]}))

    assert facts == {path: {"repo_path": "notes.md", "same_repository": "worktree", "remote": OURS}}


async def test_what_the_bridge_says_without_git_places_nothing(recorder: Any, tmp_path: Path) -> None:  # noqa: ANN401, F811
    """The real bridge on a machine with no git, its facts read by the real placement: no path reaches
    the project — not even the session's own file — and each is named with the bridge's reason."""
    run = _BridgeRun(recorder, tmp_path)
    own = str(run.session / "services/x.py")
    elsewhere = str(tmp_path / "elsewhere" / "notes.md")
    no_git = tmp_path / "no-git"
    no_git.mkdir()

    sent = run.sent(_bridge_call({"paths": [own, elsewhere]}), path=str(no_git))
    facts = sent["params"]["_meta"][PATH_FACTS_META]
    placed = await _place(_Gateway(session_projects=[PID]), [own, elsewhere], facts=facts)

    assert placed.asked == ()
    assert {item.path for item in placed.outside} == {own, elsewhere}
    assert {item.why for item in placed.outside} == {"git could not be run here"}
