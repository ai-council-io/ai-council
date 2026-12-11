"""A stand-in stand for smoke leg 16zze (`scripts/internal/branch-writes-leg.sh`), called as `smoke_curl`.

It answers the routes the leg uses and keeps its state in a JSON file between calls. Branches come
from the leg's REAL repository (`git for-each-ref`); an entry is visible from a line when it lives
on that line or on the default branch both siblings were cut from — the shape of the leg's history,
not a restatement of `graph_service.domain.visibility`. What the product does with a write out of
sight is modelled, and that is where the mutations live (`mode`).

Usage: python branch_writes_leg_stand.py <state.json> <curl arguments…>
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

DEFAULT = "main"
REPO_ID = "repo-bw"
PREFIX = "/api/v1/projects/p-bw/knowledge"

#: The product's broken versions, one promise each.
MODES = {
    "works",
    "edit-unchecked",      # the writer's line is not judged on an edit (BR-1.2's check removed)
    "title-unscoped",      # a store by title searches the whole project (BR-1.3's narrowing removed)
    "unseen-unnamed",      # the store writes a new entry and does not say which one it left alone
    "refuses-everything",  # every edit is refused, seen or not
    "sibling-visible",     # a reader on one sibling is given the other's knowledge
}


def _branches(repo: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", repo, "for-each-ref", "refs/heads", "--format=%(refname:short)"],
        check=True, capture_output=True, text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def _sees(state: dict, line: str, entry: dict) -> bool:
    return state["mode"] == "sibling-visible" or entry["branch"] in (line or DEFAULT, DEFAULT)


def _store(state: dict, line: str, body: dict) -> tuple[int, dict]:
    branch = body["anchors"][0]["branch"]
    namesakes = [e for e in state["entries"] if e["title"] == body["title"]] if body.get("upsert_by_title") else []
    seen = [e for e in namesakes if state["mode"] == "title-unscoped" or _sees(state, line, e)]
    if seen:
        seen[0]["content"] = body["content"]
        return 200, {"fqn": seen[0]["fqn"], "anchored_branches": [seen[0]["branch"]]}
    fqn = f"p-bw::knowledge/note/{len(state['entries']) + 1}"
    state["entries"].append({"fqn": fqn, "title": body["title"], "content": body["content"], "branch": branch})
    answer: dict = {"fqn": fqn, "anchored_branches": [branch]}
    if namesakes and state["mode"] != "unseen-unnamed":
        answer["upsert_unseen"] = {"reason": "unseen", "entries": [{"fqn": e["fqn"], "branches": [e["branch"]]}
                                                                    for e in namesakes]}
    return 201, answer


def _edit(state: dict, line: str, fqn: str, body: dict) -> tuple[int, dict]:
    entry = next((e for e in state["entries"] if e["fqn"] == fqn), None)
    if entry is None:
        return 404, {"detail": "not found"}
    if state["mode"] == "refuses-everything" or (state["mode"] != "edit-unchecked" and not _sees(state, line, entry)):
        return 409, {"detail": f"{fqn} lives on {entry['branch']}; the writer's line {line} does not see it"}
    entry["content"] = body["content"]
    return 200, {"fqn": fqn}


def _route(state: dict, method: str, url: object, body: dict) -> tuple[int, dict]:
    path = unquote(url.path)  # type: ignore[attr-defined]
    query = parse_qs(url.query)  # type: ignore[attr-defined]
    line = query.get("branch", [""])[0]
    if method == "POST" and path.endswith("/api/v1/projects"):
        return 201, {"id": "p-bw"}
    if method == "POST" and path.endswith("/branches/sync"):
        return 200, {"run_id": "run-1", "still_running": False, "errors": [], "refused": []}
    if path.endswith("/branches"):
        return 200, {"branches": [{"name": n, "repo_id": REPO_ID} for n in _branches(state["repo"])]}
    if method == "POST" and path == PREFIX:
        return _store(state, line, body)
    if method == "GET" and path == PREFIX:
        word = query.get("name_match", [""])[0]
        return 200, {"total": sum(1 for e in state["entries"] if word in e["title"] and _sees(state, line, e))}
    if path.startswith(PREFIX + "/"):
        fqn = path[len(PREFIX) + 1:]
        if method == "PUT":
            return _edit(state, line, fqn, body)
        entry = next((e for e in state["entries"] if e["fqn"] == fqn), None)
        return (200, entry) if entry else (404, {"detail": "not found"})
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
