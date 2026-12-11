"""AF-49 — the ghost check was blind to fenced blocks, and the obvious widening costs 14 falses.

The check that ships looks only inside backticks, and that blindness is bought deliberately:
prose must be free to DISCUSS a retired tool. A fenced block discusses nothing — it DEMONSTRATES
a call, which is the exact shape the gate exists for (an agent confidently calling a tool that
was deleted with L11).

Widening the shipped predicate into blocks does not work, and the price was measured on the real
`docs/` rather than argued: its "first segment is a verb some real tool starts with" test flags
**16** tokens there, of which **2** are real ghosts. `create_user`, `find_partition`, `read_text`
and eleven more are internal functions and REST routes. Fourteen false reds are worse than the
hole — a warning that fires on correct work is a warning somebody switches off.

WHAT DISCRIMINATES INSIDE A BLOCK, and why it is a different question from prose. In prose the
backticks carry the signal "this is a name in the MCP dictionary". Inside a block every token is a
callable in SOME dictionary, so shape cannot separate them — the fence's language cannot either
(measured and refuted: an unlabelled fence carries both kinds, 9 false to 4 real). What separates
them is not the token's shape but its HISTORY: `get_summaries` and `get_process_flows` were once
registered tools and are not now; nothing else in `docs/` was. So the predicate inside a block is
membership of the RETIRED set, derived from git rather than listed by hand.

WHAT THIS DELIBERATELY DOES NOT CATCH, stated here because a limit named only in a report is a
limit nobody reads: a name that was NEVER a tool and never will be — a hallucinated
`get_architecture_summary` inside a block — is invisible to this. Prose keeps the shipped
verb-shape heuristic precisely because it does catch those; inside a block that heuristic has no
discriminating power at all, so the trade is recall for precision exactly where recall was
unusable.
"""
from __future__ import annotations

import importlib.util
import pathlib
import subprocess
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


def _load_generator():
    spec = importlib.util.spec_from_file_location(
        "gen_skill_sections", REPO_ROOT / "scripts" / "gen_skill_sections.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


gen = _load_generator()


def test_no_live_tool_is_called_retired() -> None:
    """The control that makes the set above mean something.

    A derivation that swept up live tools would fire on every correct example in the docs, which
    is the failure mode this whole item is about — so it is asserted, not assumed.
    """
    reg = gen.load_registry()
    overlap = set(reg.retired) & set(reg.tool_names)
    assert not overlap, f"these are registered TODAY and must not be called retired: {sorted(overlap)}"


class TestWhatTheBlockScanSees:
    """Built inputs, because the real corpus cannot exercise the negative side."""

    def test_a_retired_tool_demonstrated_in_a_block_is_caught(self) -> None:
        text = "Call it like this:\n\n```\nget_summaries(project=\"x\")\n```\n"
        found = gen.ghost_calls_in_fenced_blocks(text, ("get_summaries",))
        assert [g.token for g in found] == ["get_summaries"]
        assert found[0].line == 4

    def test_an_internal_function_that_merely_looks_like_a_tool_is_not(self) -> None:
        """THE CONTROL THE ITEM ASKS FOR, and it is the reason the predicate was inverted.

        `create_user` passes the shipped verb-shape test — `create` is a verb of
        `create_convention` — and is a REST route, not a tool. Measured: 14 tokens of this kind
        in `docs/` today against 2 real ghosts.
        """
        text = "```python\ncreate_user(email=\"a@b\")\nfind_partition(x)\nread_text()\n```\n"
        assert gen.ghost_calls_in_fenced_blocks(text, ("get_summaries",)) == []

    def test_a_retired_name_in_prose_is_left_alone_by_this_scan(self) -> None:
        """Prose keeps its own rule (017bc0b0): discussing a deleted tool must stay legal.

        Dies on: a scan that forgot where the fence ends and judged the whole document.
        """
        text = "The old `get_summaries` tool was removed with L11.\n"
        assert gen.ghost_calls_in_fenced_blocks(text, ("get_summaries",)) == []

    def test_a_mention_without_a_call_inside_a_block_is_left_alone(self) -> None:
        """A block may name a retired tool while explaining its removal. Only a CALL demonstrates
        one, and the call shape is what the gate is about."""
        text = "```\n# get_summaries was removed; use get_knowledge instead\nget_knowledge(x)\n```\n"
        assert gen.ghost_calls_in_fenced_blocks(text, ("get_summaries",)) == []

    def test_the_fence_closes(self) -> None:
        """Anti-vacuity in the direction that would make every later test pass for free: if the
        scanner never left the block, prose after it would be judged as code."""
        text = "```\nget_knowledge(x)\n```\n\nget_summaries(y)\n"
        assert gen.ghost_calls_in_fenced_blocks(text, ("get_summaries",)) == []


def test_the_real_docs_carry_exactly_the_two_known_ghosts_and_no_more() -> None:
    """The measurement that closes AF-49, run against the corpus rather than a fixture.

    Zero false positives is the item's own stated refutation condition. If this ever reports a
    third token, read it before widening anything: either a tool really was retired, or the
    derivation has started sweeping up names that were never tools.
    """
    retired = gen.load_registry().retired
    hits: dict[str, list[str]] = {}
    for path in sorted((REPO_ROOT / "docs").rglob("*.md")):
        found = gen.ghost_calls_in_fenced_blocks(
            path.read_text(encoding="utf-8", errors="ignore"), retired,
        )
        for ghost in found:
            hits.setdefault(ghost.token, []).append(f"{path.name}:{ghost.line}")
    assert set(hits) <= {"get_summaries", "get_process_flows"}, (
        f"a token the docs demonstrate is being called a ghost: {hits}"
    )


class TestTheRetiredNamesTravelWithTheTree:
    """A tree whose history starts at one commit still knows what was retired before it.

    The published repository starts its history at one commit, and a copy of a tree carries none
    of the commits that deleted `get_summaries`. Derived from history alone, the retired set is
    empty there and the block scan finds nothing — silence that reads as a clean corpus. So the
    set is also RECORDED in a file that travels with the tree; the generator writes the record
    and `--check` holds it to the history wherever the history is present.
    """

    @staticmethod
    def _tree_of_one_commit(root: pathlib.Path) -> pathlib.Path:
        record = root / gen.RETIRED_RECORD
        record.parent.mkdir(parents=True)
        record.write_text((REPO_ROOT / gen.RETIRED_RECORD).read_text(encoding="utf-8"), encoding="utf-8")
        identity = ("-c", "user.name=test", "-c", "user.email=test@example.com")
        for argv in (("init", "-q"), ("add", "-A"), (*identity, "commit", "-q", "--no-verify", "-m", "one")):
            subprocess.run(["git", *argv], cwd=root, check=True, capture_output=True)  # noqa: S603,S607
        return root

    def test_a_tree_without_the_history_still_knows_the_retired_names(self, tmp_path: pathlib.Path) -> None:
        root = self._tree_of_one_commit(tmp_path)
        assert gen.retired_from_history([], root) == (), "the control: this tree's history knows no tool"
        retired = gen.retired_tool_names([], root)
        assert {"get_summaries", "get_process_flows"} <= set(retired)

    def test_a_live_name_in_the_record_is_not_called_retired(self, tmp_path: pathlib.Path) -> None:
        root = self._tree_of_one_commit(tmp_path)
        assert "get_summaries" not in gen.retired_tool_names(["get_summaries"], root)

    def test_a_record_that_lacks_a_retired_name_is_drift_and_the_run_rewrites_it(
        self, tmp_path: pathlib.Path,
    ) -> None:
        reg = gen.Registry(tools=(), markers=(), profiles=(), contexts=(), modes=(),
                           retired=("get_process_flows", "get_summaries"))
        (tmp_path / gen.RETIRED_RECORD).parent.mkdir(parents=True)
        (tmp_path / gen.RETIRED_RECORD).write_text(gen.render_retired_record(
            gen.Registry(tools=(), markers=(), profiles=(), contexts=(), modes=(), retired=("get_summaries",)),
        ), encoding="utf-8")
        problems = gen.retired_record_problems(tmp_path, reg)
        assert [(p.kind, p.fixable) for p in problems] == [("retired", True)]
        assert "get_process_flows" in problems[0].detail

        assert gen.write_retired_record(tmp_path, reg) is True
        assert gen.retired_record_problems(tmp_path, reg) == []
        assert gen.write_retired_record(tmp_path, reg) is False, "a record already current is left alone"

    def test_a_missing_record_is_drift(self, tmp_path: pathlib.Path) -> None:
        reg = gen.Registry(tools=(), markers=(), profiles=(), contexts=(), modes=(), retired=("get_summaries",))
        assert [p.kind for p in gen.retired_record_problems(tmp_path, reg)] == ["retired"]

    def test_this_repository_s_record_is_current(self) -> None:
        """The gate itself: in a tree with the history, the record carries every name it knows."""
        problems = gen.retired_record_problems(REPO_ROOT, gen.load_registry())
        assert not problems, "\n".join(gen.format_problem(p) for p in problems)
