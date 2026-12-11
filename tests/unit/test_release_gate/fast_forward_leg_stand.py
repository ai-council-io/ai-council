"""A stand-in stand for smoke leg 16zl (`scripts/internal/fast-forward-leg.sh`), called as `smoke_curl`.

It answers the five routes the leg uses and keeps its state in a JSON file between calls. The merge
decision is NOT restated here: every branch pass reads the leg's REAL repository with git and judges
it with the orchestrator's own `branch_witness` functions, so the stand cannot disagree with the
product about the rule. Only what the product does WITH the verdict — record a merge, hide an
entry, name an unproven branch — is modelled, and that is where the mutations live (`mode`).

Usage: python fast_forward_leg_stand.py <state.json> <curl arguments…>
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.branch_witness import (
    BranchHistory,
    fast_forward_into_default,
    merge_proof,
    own_work_seen,
)

DEFAULT = "main"
REPO_ID = "repo-ff"

#: The product's broken versions, one promise each.
MODES = {
    "works",
    "no-fast-forward",       # the witness is recorded, the merge never is (the defect of 2026-10-28)
    "seen-ahead-is-visible",  # a branch seen ahead is read from the default before anything merged it
    "descent-is-merge",       # D12 dropped: any tip on the default's chain is merged, witness or not
    "unproven-unnamed",       # the reader is not told which hiding branch is unproven
    "root-unprepared",        # a pass on a project nobody analysed cannot read it (defect 973083ff)
}


def _git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout


def _refs(repo: str) -> list[BranchRef]:
    out = _git(repo, "for-each-ref", "refs/heads", "--format=%(refname:short) %(objectname)")
    return [BranchRef(name=line.split()[0], tip_sha=line.split()[1]) for line in out.splitlines() if line]


def _pass(state: dict, repo: str) -> None:
    refs = _refs(repo)
    tips = {ref.name: ref.tip_sha for ref in refs}
    holders = set(
        _git(repo, "for-each-ref", "refs/heads", "--contains", tips[DEFAULT], "--format=%(objectname)").split(),
    )
    for name, sha in own_work_seen(refs, DEFAULT, holders).items():
        state["witness"].setdefault(name, [])
        if sha not in state["witness"][name]:
            state["witness"][name].append(sha)
    trunk = set(_git(repo, "rev-list", "--first-parent", tips[DEFAULT]).split())
    own_work = {name: frozenset(shas) for name, shas in state["witness"].items()}
    for ref in refs:
        if ref.name == DEFAULT:
            continue
        merged = fast_forward_into_default(ref.name, DEFAULT, DEFAULT, trunk, own_work)
        if state["mode"] == "descent-is-merge":
            merged = ref.tip_sha in trunk
        if merged and state["mode"] != "no-fast-forward" and ref.name not in state["merged"]:
            state["merged"].append(ref.name)
    verdicts = merge_proof(refs, DEFAULT, BranchHistory(trunks={DEFAULT: trunk}, own_work=own_work)) or {}
    state["unproven"] = sorted(n for n, v in verdicts.items() if v == "unproven" and n not in state["merged"])


def _visible_from_default(state: dict, branch: str) -> bool:
    if branch == DEFAULT or branch in state["merged"]:
        return True
    return state["mode"] == "seen-ahead-is-visible" and branch in state["witness"]


def _listing(state: dict, query: dict[str, list[str]]) -> dict:
    word = query.get("name_match", [""])[0]
    matching = [e for e in state["entries"] if word in e["title"]]
    hidden = [e for e in matching if not _visible_from_default(state, e["branch"])]
    branches = sorted({e["branch"] for e in hidden})
    unproven = [] if state["mode"] == "unproven-unnamed" else [b for b in branches if b in state["unproven"]]
    out_of_scope = {"total": len(hidden), "branches": branches, "unproven": unproven} if hidden else {}
    return {"total": len(matching) - len(hidden), "out_of_scope": out_of_scope}


def main() -> None:
    state_file = Path(sys.argv[1])
    args = sys.argv[2:]
    state = json.loads(state_file.read_text(encoding="utf-8"))
    method = args[args.index("-X") + 1] if "-X" in args else "GET"
    body = json.loads(args[args.index("-d") + 1]) if "-d" in args else {}
    # By its shape, not its place: the leg puts `-d` after the address in one call and before it in another.
    url = urlparse(next(a for a in args if a.startswith("http")))
    assert state["mode"] in MODES, f"unknown stand mode {state['mode']!r}"
    path = url.path
    if method == "POST" and path.endswith("/api/v1/projects"):
        answer: dict = {"id": "p-ff"}
    elif method == "POST" and path.endswith("/branches/sync") and state["mode"] == "root-unprepared":
        answer = {"run_id": "run-1", "still_running": False, "refused": [],
                  "errors": ["ff: could not read the repository — no directory at /clones/p-ff/ff"]}
    elif method == "POST" and path.endswith("/branches/sync"):
        _pass(state, state["repo"])
        state["passes"] += 1
        answer = {"run_id": f"run-{state['passes']}", "still_running": False, "errors": [], "refused": []}
    elif path.endswith("/branches"):
        answer = {"branches": [{"name": ref.name, "repo_id": REPO_ID} for ref in _refs(state["repo"])]}
    elif method == "POST" and path.endswith("/knowledge"):
        state["entries"].append({"title": body["title"], "branch": body["anchors"][0]["branch"]})
        answer = {"fqn": f"p-ff::knowledge/note/{len(state['entries'])}"}
    elif path.endswith("/knowledge"):
        answer = _listing(state, parse_qs(url.query))
    else:
        answer = {"detail": "Not Found"}
    state_file.write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
