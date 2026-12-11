"""A knowledge WRITE never guesses its branch — and, since HK-D25, never refuses over it; the list is derived.

A knowledge entry's branch anchor is set when the entry is created, and an EDIT never moves it; only a deliberate
move by its author or an admin does (ADR-116). So a branch filled in wrongly is not a typo that fixes itself: it is
a misfiling that reads as healthy from every surface until somebody notices.

Measured 2026-08-25 (AF-345): with the tree on `fix/agent-memory-adoption-defects` and the argument omitted, an entry
landed on `stable`, reported in the confident shape of an observation. The answer then was to refuse; HK-D25 (owner,
2026-12-04) replaced the refusal: a lost entry is the worst harm, so an unmeasured NEW entry is written as knowledge of
the project, marked "the writer's branch was not measured", and held when it turns out tied to code
(`mcp_server.tools.unmeasured_write`). The refusal stays where it still protects something — a MOVE, which has nowhere
to put an entry when nothing was measured.

## Why the population is derived rather than listed

The author who forgets the rule on a second write path is the same author who would write the list of write paths.
So this walks the tool modules and asks which functions call `_prepare_entry` — that call IS what makes a function a
knowledge write — and requires each to apply the writer rule and none to refuse. A third write tool added tomorrow is
covered without anyone remembering this file exists.

It reads the file from disk rather than `inspect.getsource`, which resolves by a line number frozen at import and can
quote a neighbouring function after a live edit (`knowledge/decision/e9482629ac7b41469ab9a4a9f52a4191`).
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest
from mcp_server.tools import knowledge_tool
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.branch_placement import _branch_refusal


def _prescribes_touching_a_file(refusal: str) -> bool:
    """Whether this refusal tells the caller to make the hook fire on a file.

    The PROPERTY, not the sentence. Which verb carries it is settled by what
    `context.sh` is registered on, and that has already moved once — the exact
    permitted vocabulary is derived from `HOOK_DEFS` in
    `test_the_branch_refusal_prescribes_an_action_the_hook_fires_on.py`. Here the
    question is only WHICH of the three causes offers the remedy at all, so the
    check stays deliberately coarse: any of the tool names that make the hook run.
    """
    return any(verb in refusal for verb in ("READ", "READING", "Edit", "Editing"))

#: The file of the module that is IMPORTED, so a mutation applied to a copy on `PYTHONPATH` is the
#: file this gate reads — a path computed from this test's own location would read the shared tree.
_MODULE = Path(knowledge_tool.__file__)

#: The call that makes a function a knowledge write.
_PREPARE = "_prepare_entry"
#: The call that would refuse a branch it could not establish — a move's, never a new entry's (HK-D25).
_REFUSAL = "_branch_refusal"
#: The call that applies HK-D25's writer rule to a new entry.
_RULE = "placement_fields"


def _called_names(node: ast.AST) -> set[str]:
    """Every plain function name called anywhere inside ``node``."""
    return {
        child.func.id
        for child in ast.walk(node)
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
    }


def _functions(path: Path) -> dict[str, set[str]]:
    """Every function of a module, mapped to the calls it makes ITSELF.

    A nested writer's calls belong to the nested writer, not to whatever encloses it:
    `batch_store_knowledge` does its writing in an inner `_store_one`, and attributing that to
    the outer function would let a refusal placed anywhere in a large tool body satisfy a check
    about a specific write.
    """
    found: dict[str, set[str]] = {}
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
            continue
        own: set[str] = set()
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, ast.AsyncFunctionDef | ast.FunctionDef):
                own |= _called_names(child)
        found[node.name] = own
    return found


def _reachable(calls: set[str], table: dict[str, set[str]]) -> set[str]:
    """``calls`` and everything they reach through the functions in ``table``."""
    seen, pending = set(calls), list(calls)
    while pending:
        for name in table.get(pending.pop(), ()):
            if name not in seen:
                seen.add(name)
                pending.append(name)
    return seen


def _write_paths() -> dict[str, set[str]]:
    """Functions that prepare a knowledge entry, mapped to everything their write path calls.

    Every tool module is walked, because a write is whatever calls `_prepare_entry` and the
    files tool lives in a module of its own. The refusal counts when the write path REACHES it
    through this module's functions or its own — the single-entry tools share one tail,
    `_store_prepared`, and a refusal there guards every one of them. `_prepare_entry` itself
    never calls it, so a writer that prepares and then writes by itself is still caught.
    """
    shared = _functions(_MODULE)
    found: dict[str, set[str]] = {}
    for path in sorted(_MODULE.parent.glob("*.py")):
        own = _functions(path)
        table = {**shared, **own}
        for name, calls in own.items():
            if _PREPARE in calls:
                found[name if path == _MODULE else f"{path.stem}.{name}"] = _reachable(calls, table)
    return found


class TestThePopulationItself:
    def test_the_walk_finds_the_writes_it_is_supposed_to_judge(self) -> None:
        """A gate over an empty population passes vacuously and proves nothing.

        Two is the floor, not a target: `_prepare_entry` was extracted precisely so
        the single-entry and batch tools would share one preparation, so anything
        below two means the walk stopped matching the code rather than that the code
        lost a write path.
        """
        paths = _write_paths()
        assert len(paths) >= 2, (
            f"only {sorted(paths)} look like knowledge writes — the walk has stopped "
            f"matching the module, so its verdict below means nothing"
        )


@pytest.mark.parametrize("name", sorted(_write_paths()))
def test_no_knowledge_write_refuses_an_unmeasured_branch(name: str) -> None:
    assert _REFUSAL not in _write_paths()[name], (
        f"{name}() refuses a new entry over its branch. HK-D25: a lost entry is the worst harm — an "
        f"unmeasured one is written as knowledge of the project and marked, never refused."
    )


@pytest.mark.parametrize("name", sorted(_write_paths()))
def test_every_knowledge_write_applies_the_writer_rule(name: str) -> None:
    assert _RULE in _write_paths()[name], (
        f"{name}() prepares a knowledge entry without HK-D25's writer rule: an unmeasured entry would go out "
        f"unmarked, and one tied to code from a person who codes elsewhere would not be held."
    )


class TestWhatTheRefusalSays:
    def test_a_known_branch_is_not_refused(self) -> None:
        """The control. A gate that refuses everything is not a gate."""
        assert _branch_refusal(AnchorResolution(anchors=[], branch_unknown=False)) is None

    def test_an_unknown_branch_names_the_way_out(self) -> None:
        """A refusal that does not say what to do instead is a wall."""
        message = _branch_refusal(AnchorResolution(anchors=[], branch_unknown=True))

        assert message is not None
        assert "was NOT moved" in message, (
            "only a move is refused now (HK-D25); a caller who reads this as a warning would think the entry moved"
        )
        assert "git rev-parse --abbrev-ref HEAD" in message
        assert "an edit never moves that anchor" in message, (
            "the reason has to travel with the refusal: without it this reads as "
            "pedantry about an argument rather than as a misfiling nothing reports"
        )

    def test_a_move_is_refused_in_its_own_words(self) -> None:
        """The move is the refusal's one caller (ADR-116, HK-D25); it must not say "NOT written" about a
        call that was never going to write a body."""
        message = _branch_refusal(
            AnchorResolution(anchors=[], branch_unknown=True), action="moved",
        )

        assert message is not None
        assert "was NOT moved" in message
        assert "NOT written" not in message

    def test_the_three_causes_get_three_diagnoses(self) -> None:
        """Wrong advice in a refusal costs more than none at all.

        Three states reach this message and their remedies are different — one of
        them opposite to the others. Told the wrong one, the caller either does
        nothing useful or loops.

        * nothing measured        -> touch a file; the hook reports the tree by itself
        * nothing measured AND
          no session named        -> the same remedy, but say why narrowing failed,
                                     so the caller does not read the answer as
                                     specific to their own tree (AF-347)
        * two trees disagree      -> touching MORE files does not help; one of the
                                     trees has to stop or expire

        Asserted through `_prescribes_touching_a_file`, not against the literal
        sentence. This test used to pin the exact string "Edit any file", and on
        2026-09-10 that string became WRONG: `context.sh` also runs on
        `PostToolUse(Read)`, so a read is sufficient, and prescribing the edit
        demanded the one thing the caller who hit this refusal could not do — the
        AI-chat bridge reads a root-owned clone it cannot write. Pinning the
        spelling meant the correct repair failed this test while any incorrect one
        that kept the words would have passed it.
        """
        ambiguous = _branch_refusal(
            AnchorResolution(
                anchors=[], branch_unknown=True,
                ambiguous_branches=["feature/x", "feature/y"],
            ),
        )
        unattributed = _branch_refusal(
            AnchorResolution(
                anchors=[], branch_unknown=True, session_unattributed=True,
            ),
        )
        never_edited = _branch_refusal(
            AnchorResolution(
                anchors=[], branch_unknown=True, session_unattributed=False,
            ),
        )

        assert ambiguous is not None
        assert unattributed is not None
        assert never_edited is not None

        assert "feature/x, feature/y" in ambiguous, (
            "naming the branches is the whole remedy: the caller has to recognise "
            "which of them is not theirs"
        )
        assert not _prescribes_touching_a_file(ambiguous), (
            "touching one more file is the WRONG advice here — it adds a third "
            "observation without removing either of the two that conflict"
        )
        assert "names no session" in unattributed
        assert _prescribes_touching_a_file(unattributed), (
            "the remedy is the same as for a session that never touched a file; "
            "what differs is the explanation of why the answer could not be narrowed"
        )
        assert "Nothing has been measured yet" in never_edited
        assert _prescribes_touching_a_file(never_edited), (
            "this is the case the remedy was written for; without it the refusal "
            "is a wall"
        )

        # None of the three may offer an argument. There is no longer one to offer,
        # and a refusal that names a parameter the tool does not accept is worse
        # than one that names nothing: it sends the reader looking for a door that
        # was removed precisely because it was the defect.
        for message in (ambiguous, unattributed, never_edited):
            assert "Pass `branch=`" not in message


@pytest.mark.asyncio
class TestTheBucketNoLongerPlacesAWrite:
    """AF-347's notice `branch_not_narrowed` is gone with the bucket it warned about (HK-D25 rule 3).

    It told a writer whose client names no session that the entry sat on "the most recent report from any checkout of
    YOUR OWN" — another session's reading. A new entry no longer takes that reading, so the notice has nothing left to
    say: an unmeasured entry carries `branch_not_measured` instead
    (`test_an_unmeasured_new_entry_is_written_not_refused`).
    """

    async def test_a_write_measured_by_its_own_tree_says_nothing_of_the_bucket(self) -> None:
        from mcp_server.tools import knowledge_tool as kt

        rendered = await kt._render_stored(
            _FakeGateway(),  # type: ignore[arg-type] — structural stand-in
            "proj",
            {"fqn": "p::knowledge/note/h1", "linked_count": 1,
             "anchored_branches": ["feat/x"]},
            title="t", content="c", entry_type="note", patterns=[],
            resolution=AnchorResolution(
                anchors=[{"repo_id": "r", "branch": "feat/x", "commit_sha": ""}],
                derived_branch="feat/x", derived_source="tree", session_unattributed=True,
            ),
        )

        assert "branch_not_narrowed" not in rendered
        assert "branch_not_measured" not in rendered
        assert 'branch_derived branch="feat/x"' in rendered


class _FakeGateway:
    """Structural stand-in for the gateway client `_render_stored` reaches for."""

    async def find_similar_knowledge(self, *_a: object, **_k: object) -> dict[str, Any]:
        return {"results": []}


class TestNoWriteToolOffersABranchArgument:
    """The gate that keeps the defect from being reintroduced.

    Until 2026-08-26 every knowledge tool took a `branch` argument, and measured over
    one tag family with four authors, nine entries of ten carried a branch the tree
    had not been on for two days. The argument is not deprecated — it is gone, and a
    test that merely checked the derivation would stay green if somebody added it
    back "for the caller who really knows".

    Derived from the tool signatures rather than from a list, so a write tool added
    next month is judged without anyone remembering this file.
    """

    def test_no_knowledge_write_tool_accepts_a_branch(self) -> None:
        import inspect

        from mcp_server.tools import knowledge_tool as kt

        offenders = []
        for name in sorted(_write_paths()):
            fn = getattr(kt, name, None)
            if fn is None:
                continue
            # Unwrapped: an MCP tool is a wrapper object, and reading the WRAPPER's
            # signature answers a question about FastMCP rather than about the tool.
            if "branch" in inspect.signature(_fn(fn)).parameters:
                offenders.append(name)

        assert offenders == [], (
            f"{offenders} accept a `branch` argument. A branch stated by a caller is "
            "a recollection; the anchor it produces is permanent. The tree is the "
            "only source — see resolve_anchors."
        )


def _fn(tool: object) -> Any:  # noqa: ANN401 — the tool's own signature varies
    """The plain coroutine behind an MCP tool, wrapped or not."""
    return getattr(tool, "fn", tool)


class TestTheRefusalNamesWhatWasObservedNotWhatWasInferred:
    """The ambiguity message may state readings, never a count of working trees.

    Found by a peer on 2026-08-26, reading the wording rather than the code. The memo
    holds VALUES, and the message asserted TREES — a claim about the world that the
    gateway is in no position to make. It was also wrong in the case that matters: keyed
    on the branch name, one tree's `git checkout` left both names alive for the whole
    twelve-hour window, so an ordinary switch refused every knowledge write for half a day
    while blaming a second working tree that did not exist.

    Keying the memo on the tree removes the false case. This test keeps the SENTENCE
    honest, because the two are independent: a message can overstate its evidence again
    the next time somebody rewrites it, and no test of the key would notice.
    """

    def test_it_does_not_assert_how_many_trees_exist(self) -> None:
        refusal = _branch_refusal(
            AnchorResolution(
                anchors=[], branch_unknown=True,
                ambiguous_branches=["feature/x", "feature/y"],
            ),
        )

        assert refusal is not None
        assert "Two working trees" not in refusal, (
            "the memo observed two VALUES; how many checkouts produced them is not "
            "something this side can see"
        )
        assert "feature/x, feature/y" in refusal, (
            "positive control: the readings themselves are what the caller acts on, "
            "so a message that dropped them would pass the assertion above vacuously"
        )
        assert "branches" in refusal
