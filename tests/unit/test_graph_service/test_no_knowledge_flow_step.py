"""Guard: merging must never grow a "now copy the knowledge across" step.

ADR-061 §3 and B3.4. After an ordinary merge the source's commits are ancestors
of the target, so its knowledge appears there by reachability — the edge
appearing IS the flow. The requirement "knowledge must reach the target on
merge" is a consequence of the model, not a mechanism anyone triggers.

The failure this guards against is invisible while it happens: someone adds a
well-meaning copy step, every test still passes, and the model quietly acquires
a second mechanism for the same fact. Two mechanisms for one fact disagree
eventually, and the disagreement surfaces as knowledge appearing where nobody
put it.

There IS one legitimate anchor write on merge — the squash/rebase repair
(ADR-061 §8), where the source's commits no longer exist and the recorded commit
stops resolving. It is allowed by name, and only by that name.
"""

from __future__ import annotations

import ast
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
BRANCHES = (
    REPO_ROOT / "services" / "graph-service" / "src" / "graph_service"
    / "domain" / "branches.py"
)

#: The only anchor-writing call the merge path may make, and why.
_ALLOWED = "reanchor_onto_merge_commit"

#: Anything that binds an entry to a branch.
_ANCHOR_WRITES = ("anchor_entry(", "reanchor_onto_merge_commit(")


def _merge_path_source() -> str:
    """Source of ``sync_branches`` — the one place merges are recorded."""
    source = BRANCHES.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "sync_branches"
        ):
            return ast.get_source_segment(source, node) or ""
    raise AssertionError("sync_branches moved — this guard no longer watches it")


def test_the_merge_path_writes_no_anchors_beyond_the_squash_repair() -> None:
    body = _merge_path_source()
    unexpected = [
        call for call in _ANCHOR_WRITES
        if call in body and not call.startswith(_ALLOWED)
    ]

    assert not unexpected, (
        f"the merge path now writes anchors via {unexpected}. After a plain "
        "merge the target already sees the source's knowledge by reachability "
        "(ADR-061 §3); a second mechanism for the same fact will eventually "
        "disagree with the first."
    )


def test_the_squash_repair_is_gated_on_a_rewriting_merge() -> None:
    """It must not fire for an ordinary merge, whose commits are still there."""
    body = _merge_path_source()

    assert "_REWRITING_MERGES" in body, (
        "the repair is no longer gated by merge kind — an ordinary merge would "
        "be 'repaired' onto a commit it never lost"
    )
    assert "merge.merge_commit_sha" in body, (
        "without a merge commit the repair would trade a stale commit for none"
    )


def test_the_guard_actually_reads_the_merge_path() -> None:
    """A guard that parses nothing passes forever."""
    body = _merge_path_source()
    assert "RECORD_MERGES" in body
