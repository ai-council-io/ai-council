"""Every consumer of a vendor-CLI stream is classified: does its text become MACHINE INPUT?

A model's reply enters this product in two ways, and only one of them is dangerous.

* **Streamed to a person.** The worker's own turn in the workspace chat, the AI-chat bridge.
  A human reading "I'm sorry, I can't help with that" knows exactly what happened. Nothing to
  check.
* **Consumed by the product.** A commit-message draft, the live mentor's notes (which go into
  the WORKER's next prompt), a git branch name, a job's JSON summary. Here a refusal that is not
  NAMED becomes content — and every one of these sites had shipped without saying so at least
  once: the branch namer laundered "I'm sorry, I can't help with that." into the legal ref
  ``i-m-sorry-i-can-t-help-with-that`` and reported «draft ready» over it.

This test does ONE thing: it makes sure no such site exists that nobody has classified. It
derives the list from the code — every call to ``runner.run_turn(...)`` or
``collect_assistant_text(...)`` under a ``src/`` tree — and fails when the code has a site the
table below does not, or the table has one the code does not. Adding the fourth runner consumer
therefore cannot be done silently; it can only be done with an answer to "who reads this next?".

## What it does NOT prove

That the check WORKS. A structural assertion ("the module imports the boundary rule") passes on
code that imports it and then ignores it — the same hole this project found in a grep for
``deadline_for_budget``. Behaviour is pinned per site, against one shared corpus, by
``tests/unit/test_claude_bridge/test_commit_message.py``,
``tests/unit/test_council_agent/test_mentor_output_boundary.py`` and
``tests/unit/test_agent_job_worker/test_activity_branch_name.py``. This gate answers
enumeration; those answer effect.

## Why a table here is not the registry the project forbids

"Correctness must not depend on a hand-maintained registry" is about a list that decides what
EXISTS. This one does not: existence is read out of the AST, and an unlisted site fails the run.
The hand-written half is the verdict — which a machine cannot derive, because "who reads this
text next" is not in the syntax — and a missing verdict is loud rather than silent. Same shape
as the PII gate, which reads its subjects off the live tool registry and refuses the tool that
has no extractor.
"""
from __future__ import annotations

import ast
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

#: The boundary module every machine-consuming site must go through.
BOUNDARY_MODULE = "claude_bridge.llm_output"

#: How a runner's output reaches a caller. ``run_turn`` is the streaming protocol shared by the
#: three vendor runners; ``collect_assistant_text`` is the host worker's stdout collector for
#: ``claude -p --output-format stream-json``; ``_structured_output`` is that stream's RAW answer
#: under ``--json-schema`` — an OBJECT, which a refusal can arrive as (an empty one) or not
#: arrive at all, so its reader owes the same judgement of the words as a text reader.
#:
#: The raw object reader is private on purpose. Jobs read a schema answer through
#: `agent_runner.schema_answer`, which judges the words where the stream is read — so the
#: judgement travels with the object rather than being a duty each job must remember. The
#: first version exported the raw reader and left the judgement to two validators; the live
#: review of that change named the third job that would have skipped it (2026-09-23).
#: A new intake shape is added here.
STREAM_CONSUMERS = frozenset({"run_turn", "collect_assistant_text", "_structured_output"})

CHECKED_HERE = "checked-here"
HUMAN_STREAM = "human-stream"


def _checked_in(module_path: str) -> str:
    """The site hands the stream to another module, and THAT module does the checking."""
    return f"checked-in:{module_path}"


#: site -> verdict. The key is ``<path relative to the repo>::<enclosing function>``.
#:
#: Every entry carries WHY in a comment, because the verdict is the whole content of this table:
#: without the reason the next reader can only copy the neighbour.
SITES: dict[str, str] = {
    # The mentor's five jobs. Its notes are pasted into the WORKER's prompt and its triage
    # verdict is shown to a human as a decision — the sharpest machine-input site in the product.
    "services/council-agent/src/council_agent/mentor_supervisor.py::_ask": CHECKED_HERE,
    # The workspace's "Generate Message" button. The extractor two modules over is where the
    # stream becomes text, so that is where the check has to be.
    "services/council-agent/src/council_agent/handlers/suggest_commit_message.py::_generate": (
        _checked_in("services/claude-bridge/src/claude_bridge/commit_message.py")
    ),
    # Branch naming: the answer becomes a git ref. Its valid answers are far shorter than any
    # length rule, which is why the refusal half is asked for on its own.
    "services/agent-job-worker/src/agent_job_worker/activities/branch_name.py::extract_branch_name": CHECKED_HERE,
    "services/agent-job-worker/src/agent_job_worker/activities/branch_name.py::validate_branch_name": CHECKED_HERE,
    # Every host job run under ``--json-schema`` — today the automatic code review and its
    # second pass — reads its answer HERE, and this is where a refusal is named. Under a schema
    # a declining model must still emit a schema-valid object, and the only one it can emit is
    # the empty one: for the reviewer that reads "checked, nothing wrong", for the second pass
    # it reads "nothing refuted", which authorises publishing without a person. So the words
    # are judged beside the object, once, and the job gets an answer that already says whether
    # it is one. The two validators used to do this themselves; the judgement moved here so a
    # third schema job cannot receive the object without it. Downstream,
    # `review_service.domain.turn.record_turn` and
    # `review_service.domain.second_pass_reply.read_second_pass_reply` decide the unit's
    # OUTCOME and the verdict's existence off the same shared detector — different questions,
    # not second copies of this rule.
    "services/agent-job-worker/src/agent_job_worker/agent_runner.py::schema_answer": CHECKED_HERE,
    # Host jobs (ingest, distillation, the contradiction judge). Their contract is JSON, which a
    # refusal fails on its own — but the parsing of it is the same boundary rule.
    "services/agent-job-worker/src/agent_job_worker/agent_runner.py::find_summary": CHECKED_HERE,
    "services/agent-job-worker/src/agent_job_worker/agent_runner.py::_regenerate_prompt": CHECKED_HERE,
    "services/agent-job-worker/src/agent_job_worker/agent_runner.py::_prompt": CHECKED_HERE,
    # The worker's OWN turn, streamed to the person watching it in the workspace chat. A refusal
    # here is the worker declining out loud, which is information the user must see verbatim —
    # naming it as an error would hide it.
    "services/council-agent/src/council_agent/turn/legs.py::_leg_stream": HUMAN_STREAM,
    # The read-only AI-chat bridge: model prose to the browser, unchanged, by design.
    "services/claude-bridge/src/claude_bridge/main.py::_run_claude_and_stream": HUMAN_STREAM,
}


class _SiteVisitor(ast.NodeVisitor):
    """Collect ``<enclosing function>`` for every stream-consuming call in one module."""

    def __init__(self) -> None:
        self.sites: set[str] = set()
        self._stack: list[str] = []

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._stack.append(node.name)
        self.generic_visit(node)
        self._stack.pop()

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._stack.append(node.name)
        self.generic_visit(node)
        self._stack.pop()

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in STREAM_CONSUMERS:
            # Innermost function: the mentor's intake is a closure inside a builder, and naming
            # the builder would hide which of its inner turns actually reads the stream.
            self.sites.add(self._stack[-1] if self._stack else "<module>")
        self.generic_visit(node)


def _module_imports_boundary(path: pathlib.Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == BOUNDARY_MODULE:
            return True
        if isinstance(node, ast.Import) and any(a.name == BOUNDARY_MODULE for a in node.names):
            return True
    return False


def _discover_sites() -> dict[str, pathlib.Path]:
    """``{site key: file}`` for every stream-consuming call under a first-party ``src/`` tree."""
    discovered: dict[str, pathlib.Path] = {}
    for root in ("services", "packages"):
        for path in sorted((REPO_ROOT / root).glob("*/src/**/*.py")):
            visitor = _SiteVisitor()
            visitor.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
            rel = path.relative_to(REPO_ROOT).as_posix()
            for function in visitor.sites:
                discovered[f"{rel}::{function}"] = path
    return discovered


class TestEveryRunnerStreamConsumerIsClassified:
    def test_no_site_is_unclassified(self) -> None:
        """A new consumer of a vendor-CLI stream must state who reads its text next."""
        discovered = _discover_sites()

        unlisted = sorted(set(discovered) - set(SITES))

        assert not unlisted, (
            "These read a vendor CLI's output and are not classified in SITES:\n  "
            + "\n  ".join(unlisted)
            + f"\n\nDecide who reads that text NEXT. A person → {HUMAN_STREAM!r} (say why in a "
            f"comment). The product → route it through {BOUNDARY_MODULE} and mark it "
            f"{CHECKED_HERE!r}, or _checked_in('<module that does the check>')."
        )

    def test_no_entry_outlives_its_site(self) -> None:
        """A stale row would quietly exempt a site that no longer exists — or worse, mask one
        that moved into a differently named function."""
        discovered = _discover_sites()

        stale = sorted(set(SITES) - set(discovered))

        assert not stale, (
            "SITES lists sites that no longer exist (renamed or removed):\n  "
            + "\n  ".join(stale)
        )

    def test_machine_input_sites_go_through_the_boundary_rule(self) -> None:
        """Structural, and deliberately so — the EFFECT is pinned by the per-site behaviour
        tests named in this module's docstring. What this catches is the site that was moved,
        rewritten or copied and lost the import on the way."""
        discovered = _discover_sites()

        for site, verdict in sorted(SITES.items()):
            if verdict == HUMAN_STREAM:
                continue
            if verdict == CHECKED_HERE:
                checked = discovered[site]
            else:
                checked = REPO_ROOT / verdict.removeprefix("checked-in:")
                assert checked.is_file(), f"{site}: delegate {checked} does not exist"

            assert _module_imports_boundary(checked), (
                f"{site}: {checked.relative_to(REPO_ROOT)} turns a model's reply into machine "
                f"input without importing {BOUNDARY_MODULE}. A refusal and an empty reply are "
                "not answers, and un-named they become content."
            )
