"""A stand-in stand for smoke leg 16zzl (`scripts/internal/commit-reads-leg.sh`), called as `smoke_curl`.

It answers the routes the leg uses and keeps its state in a JSON file between calls. History comes
from the leg's REAL repository: each branch pass observes main's tip into a journal, finds each other
branch's fork with `git merge-base`, and puts each entry whose tree was reported at the first
observation of that commit. What a reader is given follows ADR-233 for the shape of the leg's history
only (one default line, readers on it, on a branch cut from it, or nowhere with a base) — it is not a
restatement of `graph_service.domain.visibility`. The product's broken versions are the `mode`s.

Usage: python commit_reads_leg_stand.py <state.json> <curl arguments…>
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

DEFAULT = "main"
REPO_ID = "repo-cr"
PROJECT = "/api/v1/projects/p-cr"

#: The product's broken versions, one promise each.
MODES = {
    "works",
    "cut-ignored",      # a reader below main is given all of main (the cutoff removed)
    "base-dropped",     # the reader's base never reaches the rule: a reader nowhere gets all of main
    "tip-unread",       # a fork at an observation's tip is read as "before it" (is_tip ignored)
    "point-at-tip",     # an entry gets the observation current at the pass, not the one holding its commit
    "fork-stale",       # a branch that moved keeps the fork found before it moved
    "reading-refused",  # the knowledge-tree reading is refused
}


def _git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout.strip()


def _holds(repo: str, older: str, newer: str) -> bool:
    return subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", older, newer], check=False).returncode == 0


def _branches(repo: str) -> list[str]:
    return [b for b in _git(repo, "for-each-ref", "refs/heads", "--format=%(refname:short)").splitlines() if b]


def _pass(state: dict) -> None:
    repo, journal = state["repo"], state["journal"]
    tip = _git(repo, "rev-parse", DEFAULT)
    if not journal or journal[-1]["sha"] != tip:
        journal.append({"seq": len(journal) + 1, "sha": tip})
    for branch in _branches(repo):
        if branch == DEFAULT or (state["mode"] == "fork-stale" and branch in state["forks"]):
            continue
        fork = _git(repo, "merge-base", branch, DEFAULT)
        seen = next((o for o in journal if _holds(repo, fork, o["sha"])), None)
        state["forks"][branch] = {"seq": seen["seq"], "tip": seen["sha"] == fork} if seen else None
    for entry in state["entries"]:
        if entry["point"] is None and entry["over"]:
            if state["mode"] == "point-at-tip":
                entry["point"] = journal[-1]["seq"]
            else:
                entry["point"] = next((o["seq"] for o in journal if o["sha"] == entry["over"]), None)


def _cut(state: dict, line: str, base: str) -> tuple[dict | None, str]:
    """The cut a reader reads main at, or None for all of main; then why it read main whole."""
    mode = state["mode"]
    if line == DEFAULT or mode == "cut-ignored":
        return None, ""
    if line in state["forks"]:
        fork = state["forks"][line]
        return (fork, "") if fork else (None, f"the fork of {line} with main is not known")
    if base and mode != "base-dropped":
        seen = next((o for o in state["journal"] if o["sha"] == base), None)
        return ({"seq": seen["seq"], "tip": True}, "") if seen else (None, f"the base {base[:8]} is not in the journal")
    return None, ""


def _given(state: dict, entry: dict, cut: dict | None) -> bool:
    """Main read whole gives everything on it; read at a cut, only what was observed before it."""
    if cut is None:
        return True
    point = entry["point"]
    if point is None:
        return False
    at_tip = cut["tip"] and state["mode"] != "tip-unread"
    return point < cut["seq"] or (point == cut["seq"] and at_tip)


def _route(state: dict, method: str, url: object, body: dict) -> tuple[int, dict]:
    path = unquote(url.path)  # type: ignore[attr-defined]
    query = parse_qs(url.query)  # type: ignore[attr-defined]
    if method == "POST" and path.endswith("/api/v1/projects"):
        return 201, {"id": "p-cr"}
    if method == "POST" and path == f"{PROJECT}/branches/sync":
        _pass(state)
        return 200, {"run_id": f"run-{len(state['journal'])}", "still_running": False, "errors": [], "refused": []}
    if path == f"{PROJECT}/branches":
        return 200, {"branches": [{"name": n, "repo_id": REPO_ID} for n in _branches(state["repo"])]}
    if method == "POST" and path == f"{PROJECT}/knowledge-tree":
        if state["mode"] == "reading-refused":
            return 400, {"detail": "a reading this entry could not have come from"}
        for entry in state["entries"]:
            if entry["fqn"] in body["fqns"]:
                entry["over"] = body["tree"]["head"]
        return 200, {"recorded": len(body["fqns"])}
    if method == "POST" and path == f"{PROJECT}/knowledge":
        fqn = f"p-cr::knowledge/note/{len(state['entries']) + 1}"
        state["entries"].append({"fqn": fqn, "title": body["title"], "over": "", "point": None})
        return 201, {"fqn": fqn, "anchored_branches": [DEFAULT]}
    if method == "GET" and path == f"{PROJECT}/knowledge":
        line, base = query.get("branch", [""])[0], query.get("base", [""])[0]
        word = query.get("name_match", [""])[0]
        cut, why = _cut(state, line, base)
        total = sum(1 for e in state["entries"] if word in e["title"] and _given(state, e, cut))
        return 200, {"total": total, "cutoff_unknown": why}
    return 404, {"detail": "Not Found"}


def main() -> None:
    state_file = Path(sys.argv[1])
    args = sys.argv[2:]
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["mode"] in MODES, f"unknown stand mode {state['mode']!r}"
    method = args[args.index("-X") + 1] if "-X" in args else "GET"
    body = json.loads(args[args.index("-d") + 1]) if "-d" in args else {}
    url = urlparse(next(a for a in args if a.startswith("http")))
    code, answer = _route(state, method, url, body)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps(answer) + (f"\n{code}" if "-w" in args else ""))


if __name__ == "__main__":
    main()
