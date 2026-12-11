"""A stand-in stand for smoke leg 16zzq (`scripts/internal/revision-writes-leg.sh`), called as `smoke_curl`.

It answers the routes the leg uses and keeps its state in a JSON file between calls. The history comes
from the leg's REAL repository: each branch pass observes every line's tip into that line's journal and
finds each other branch's fork with `git merge-base`; a branch git says the default branch holds is
recorded as merged, and the pass takes a number of its own for it. An entry is a list of texts — the
head and the revisions an edit left — and what a reader is given, what it is told is a rival, and what
the sweep then raises, follow ADR-233 for the shape of this history only (nearest line first, then the
later arrival; the first text of another line at that distance is the rival): it is not a restatement of
`graph_service.domain.revision_select`, and the product's broken versions are the `mode`s.

The two searches (`/semantic-search`, `/knowledge-similar`) answer one row per TEXT whose body is the
query, filtered the way `ai_council_shared.knowledge_visibility.admitted` filters a point: a reader is
handed the text it gets and no other, so a revision of another line never reaches it by its body or its
rank. That filter is this stand's own reading of the promise, not the product's code.

Usage: python revision_writes_leg_stand.py <state.json> <curl arguments…>
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

DEFAULT = "main"
REPO_ID = "repo-rw"
PROJECT = "/api/v1/projects/p-rw"

#: The product's broken versions, one promise each.
MODES = {
    "works",
    "edit-in-place",     # an edit from any line rewrites the head, keeping no text of its own line
    "no-prior-text",     # an edit of the head's own line drops the text before it instead of keeping it
    "merge-unread",      # a merged branch's text never reaches the default line
    "no-conflict",       # two branches' texts are read without a rival, and the sweep raises no pair
    "pair-not-raised",   # the rival is named, and the sweep raises no review request about it
    "vector-leaks",      # a search hands the point of any text, without asking which text its reader gets
}


def _git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout.strip()


def _holds(repo: str, older: str, newer: str) -> bool:
    return subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", older, newer], check=False).returncode == 0


def _branches(repo: str) -> list[str]:
    return [b for b in _git(repo, "for-each-ref", "refs/heads", "--format=%(refname:short)").splitlines() if b]


def _observe(state: dict, line: str, sha: str) -> None:
    journal = state["journal"].setdefault(line, [])
    if sha and (not journal or journal[-1]["sha"] != sha):
        state["seq"] += 1
        journal.append({"seq": state["seq"], "sha": sha})


def _at(state: dict, line: str, sha: str) -> int | None:
    """The number of the first observation of <line> whose tip is <sha> — ADR-233's point (BR-D1)."""
    return next((o["seq"] for o in state["journal"].get(line, []) if o["sha"] == sha), None)


def _pass(state: dict) -> None:
    repo = state["repo"]
    _observe(state, DEFAULT, _git(repo, "rev-parse", DEFAULT))
    for branch in _branches(repo):
        if branch == DEFAULT:
            continue
        _observe(state, branch, _git(repo, "rev-parse", branch))
        fork = _git(repo, "merge-base", branch, DEFAULT)
        seen = next((o for o in state["journal"][DEFAULT] if _holds(repo, fork, o["sha"])), None)
        state["forks"][branch] = {"seq": seen["seq"], "tip": bool(seen and seen["sha"] == fork)} if seen else None
        if state["mode"] != "merge-unread" and branch not in state["merged"] and _holds(repo, branch, DEFAULT):
            state["seq"] += 1
            state["merged"][branch] = state["seq"]
    for entry in state["entries"]:
        for text in entry["texts"]:
            if text["line"] in state["merged"]:
                text["merge"] = state["merged"][text["line"]]
            if text["point"] is None and text["over"]:
                text["point"] = _at(state, text["line"], text["over"])


def _cut(state: dict, line: str) -> dict | None:
    """The cut a reader on <line> reads the default line at, or None for all of it."""
    if line in ("", DEFAULT):
        return None
    return state["forks"].get(line)


def _place(state: dict, text: dict, line: str) -> tuple[int, int]:
    """How far the text's line is from the reader's (0 — its own line, which holds the lines merged into
    it), and how late the text reached it: an observation's number, or a merge's."""
    if line in ("", DEFAULT) and int(text["merge"] or 0) > 0:
        return 0, int(text["merge"])
    return (0 if text["line"] in ("", line) else 1), int(text["point"] or 0)


def _ranked(state: dict, entry: dict, line: str) -> list[dict]:
    """Every text of the entry a reader on <line> sees, nearest line first, then the later arrival."""
    cut = _cut(state, line)
    visible = []
    for text in entry["texts"]:
        same_line = text["line"] in ("", line)
        through_cut = text["line"] in ("", DEFAULT) and line not in ("", DEFAULT) and (
            cut is None
            or (text["point"] is not None
                and (text["point"] < cut["seq"] or (text["point"] == cut["seq"] and cut["tip"])))
        )
        merged = line in ("", DEFAULT) and int(text["merge"] or 0) > 0
        if same_line or through_cut or merged:
            visible.append(text)
    return sorted(visible, key=lambda text: (_place(state, text, line)[0], -_place(state, text, line)[1]))


def _rival(state: dict, entry: dict, line: str) -> tuple[dict, dict | None]:
    """The text a reader on <line> is given, and the first text of ANOTHER line at its distance — the two
    ADR-233 calls a conflict when neither was edited from the other (this history keeps no `based_on`, so
    texts of two lines at one distance are the conflicts here)."""
    ranked = _ranked(state, entry, line)
    if not ranked:
        return {}, None
    won = ranked[0]
    hops = _place(state, won, line)[0]
    if state["mode"] == "no-conflict":
        return won, None
    rival = next((text for text in ranked[1:]
                  if text["line"] != won["line"] and _place(state, text, line)[0] == hops), None)
    return won, rival


def _sweep(state: dict) -> None:
    """The hourly sweep's raise: one review request per (entry, rival text) a served line reads as a
    conflict. The default line is the repository's base line, which every pass serves."""
    if state["mode"] in ("no-conflict", "pair-not-raised"):
        return
    standing = {row["key"] for row in state["raised"]}
    for entry in state["entries"]:
        won, rival = _rival(state, entry, DEFAULT)
        if rival is None:
            continue
        key = f"{entry['fqn']} {won['addr']} {rival['addr']}"
        if key not in standing:
            state["raised"].append({"key": key, "reason": "revision_conflict", "entry": entry["fqn"]})


def _revision_of(text: dict) -> str:
    """What a point of this text carries in ``REVISION_FIELD``: its address, and nothing for the entry's own
    text — the spelling `knowledge_visibility.point_revision` reads (ADR-233, BR-D7)."""
    return "" if text["addr"].endswith("@head") else text["addr"]


def _admits(state: dict, row: dict, line: str) -> bool:
    """`knowledge_visibility.admitted`: a point passes only to the reader that gets its text. The reader is
    handed one text of the entry (its own line first, then the later arrival), and a point of any other text is
    a body, a title and a rank it may not have."""
    entry = next((e for e in state["entries"] if e["fqn"] == row["fqn"]), None)
    if entry is None:
        return False
    won, _ = _rival(state, entry, line)
    return bool(won) and _revision_of(won) == row["metadata"].get("revision", "")


def _vector(state: dict, route: str, query: dict) -> tuple[int, dict]:
    """A search of `q` as a reader on `branch` gets it: one row per TEXT whose body is the query, the way an
    index built from the texts answers a query that is one of them."""
    asked, line = query.get("q", [""])[0], query.get("branch", [""])[0]
    rows = [
        {"fqn": entry["fqn"], "text": text["content"], "score": 0.9, "collection": "architecture_insights",
         "metadata": {**({"revision": _revision_of(text)} if _revision_of(text) else {})}}
        for entry in state["entries"] for text in entry["texts"] if text["content"] == asked
    ]
    if state["mode"] != "vector-leaks":
        rows = [row for row in rows if _admits(state, row, line)]
    if route == "semantic-search":
        return 200, {"results": rows, "total": len(rows), "query": asked}
    return 200, {"results": rows, "total": len(rows), "model": "stand", "floor": None}



def _store(state: dict, body: dict) -> tuple[int, dict]:
    fqn = f"p-rw::knowledge/note/{len(state['entries']) + 1}"
    state["entries"].append({
        "fqn": fqn, "title": body["title"],
        "texts": [{"addr": fqn + "@head", "line": DEFAULT, "content": body["content"], "over": "", "point": None,
                   "merge": 0}],
    })
    return 201, {"fqn": fqn, "anchored_branches": [DEFAULT]}


def _edit(state: dict, line: str, fqn: str, body: dict) -> tuple[int, dict]:
    entry = next((e for e in state["entries"] if e["fqn"] == fqn), None)
    if entry is None:
        return 404, {"detail": "not found"}
    head = next(text for text in entry["texts"] if text["addr"] == fqn + "@head")
    if line in ("", DEFAULT) or state["mode"] == "edit-in-place":
        if state["mode"] != "no-prior-text":
            entry["texts"].append({**head, "addr": f"{fqn}@{len(entry['texts'])}", "over": ""})
        head["content"] = body["content"]
        head["over"] = ""
        head["point"] = None
        return 200, {"fqn": fqn, "revision": fqn}
    revision = f"{fqn}@{len(entry['texts'])}"
    entry["texts"].append({"addr": revision, "line": line, "content": body["content"], "over": "", "point": None,
                           "merge": 0})
    return 200, {"fqn": fqn, "revision": revision}


def _route(state: dict, method: str, url: object, body: dict) -> tuple[int, dict]:
    path = unquote(url.path)  # type: ignore[attr-defined]
    query = parse_qs(url.query)  # type: ignore[attr-defined]
    line = query.get("branch", [""])[0]
    if method == "POST" and path.endswith("/api/v1/projects"):
        return 201, {"id": "p-rw"}
    if method == "POST" and path == f"{PROJECT}/branches/sync":
        _pass(state)
        return 200, {"run_id": "run-1", "still_running": False, "errors": [], "refused": []}
    if method == "POST" and path == "/sweep":
        state["swept"] = True
        _sweep(state)
        return 200, {"raised": len(state["raised"])}
    if method == "GET" and path.rsplit("/", 1)[-1] in ("semantic-search", "knowledge-similar"):
        return _vector(state, path.rsplit("/", 1)[-1], query)
    if path == "/api/v1/admin/knowledge-review":
        # A project no sweep has reached has no row on the page at all (KR-37: a project without a pass
        # is not measured), and nothing has been raised on it.
        counts: dict[str, int] = {}
        for row in state["raised"]:
            counts[row["reason"]] = counts.get(row["reason"], 0) + 1
        projects = [{"project_id": "p-rw", "raised_by_reason": counts}] if state.get("swept") else []
        return 200, {"projects": projects, "window_seconds": 86400}
    if path == f"{PROJECT}/branches":
        return 200, {"branches": [{"name": n, "repo_id": REPO_ID} for n in _branches(state["repo"])]}
    if method == "POST" and path == f"{PROJECT}/knowledge-tree":
        # A reading names the texts a write produced: an entry's fqn for its head, `<entry>@<n>` for a revision.
        addresses = {name if "@" in name else name + "@head" for name in body["fqns"]}
        for entry in state["entries"]:
            for text in entry["texts"]:
                if text["addr"] in addresses:
                    text["over"] = body["tree"]["head"]
        return 200, {"recorded": len(body["fqns"])}
    if method == "POST" and path == f"{PROJECT}/knowledge":
        return _store(state, body)
    if path.startswith(f"{PROJECT}/knowledge/"):
        fqn = path[len(f"{PROJECT}/knowledge/"):]
        entry = next((e for e in state["entries"] if e["fqn"] == fqn), None)
        if entry is None:
            return 404, {"detail": "not found"}
        if method == "PUT":
            return _edit(state, line, fqn, body)
        won, rival = _rival(state, entry, line)
        if not won:
            return 404, {"detail": f"no text of {fqn} is visible from {line or DEFAULT}"}
        return 200, {"fqn": fqn, "title": entry["title"], "content": won["content"],
                     "revision": won["addr"], "revision_conflict": rival["addr"] if rival else ""}
    return 404, {"detail": "Not Found"}


def main() -> None:
    state_file = Path(sys.argv[1])
    args = sys.argv[2:]
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state.setdefault("raised", [])
    state.setdefault("swept", False)
    assert state["mode"] in MODES, f"unknown stand mode {state['mode']!r}"
    method = args[args.index("-X") + 1] if "-X" in args else "GET"
    body = json.loads(args[args.index("-d") + 1]) if "-d" in args else {}
    url = urlparse(next(a for a in args if a.startswith("http")))
    code, answer = _route(state, method, url, body)
    state_file.write_text(json.dumps(state), encoding="utf-8")
    print(json.dumps(answer) + (f"\n{code}" if "-w" in args else ""))


if __name__ == "__main__":
    main()
