"""The knowledge entry an agent leg writes on a file of the smoke's project, so the file's context has
something of a known size and a known marker to carry to the model; and its removal.

Also the entry a leg's recall must name (``recall_material``, ``seed_recall``): about a term the model says
in its own words, on a file the model never reads, written and then waited for until the base answers the
term with it as the recall hook asks — the index is another service.

What it does not do: decide the size — each leg sizes its entry against its agent's channel — or keep
the entry: the leg removes it in its ``finally``, beside revoking its key.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

#: The fixture's file a recall entry is anchored on: one no leg's model touches, so the context hook never
#: hands that entry over and recall's "already met" does not swallow it.
RECALL_ANCHOR = "inventory/models.py"
#: How long a leg waits for its recall entry to become searchable, in tries a second apart.
RECALL_TRIES = 30


def _call(origin: str, method: str, path: str, token: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{origin}{path}", data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310 — the smoke's own origin
        text = answer.read().decode()
    return json.loads(text) if text else {}


def material(leg: str, tag: str, subject: str, marker: str, content: str) -> dict:
    """Leg ``leg``'s entry on ``subject``, tagged ``tag``: ``content``, which names ``marker``."""
    return {"type": "note", "title": f"smoke {leg} material on {subject} {marker}", "content": content,
            "format": "markdown", "tags": [tag], "affected_patterns": [subject]}


def seed(origin: str, token: str, project_id: str, entry: dict) -> str:
    """The entry's fqn, or "" with the reason on stderr: no project, or the write was refused."""
    if not project_id:
        return ""
    try:
        return str(_call(origin, "POST", f"/api/v1/projects/{project_id}/knowledge", token, entry).get("fqn", ""))
    except urllib.error.HTTPError as exc:
        print(f"writing the leg's entry answered {exc.code}", file=sys.stderr)
        return ""


def unseed(origin: str, token: str, project_id: str, fqn: str) -> None:
    if fqn:
        try:
            _call(origin, "DELETE", f"/api/v1/projects/{project_id}/knowledge/{fqn}", token)
        except urllib.error.HTTPError as exc:
            print(f"deleting the leg's entry {fqn} answered {exc.code}", file=sys.stderr)


def recall_material(leg: str, tag: str, term: str) -> dict:
    """Leg ``leg``'s entry recall must name: about ``term``, on ``RECALL_ANCHOR``."""
    content = (f"{term} is how the smoke's ledger settles one window of entries before a report reads it.\n"
               f"Leg {leg} names {term} in the model's own words five times; recall must answer with this.\n")
    return material(f"{leg}-recall", tag, RECALL_ANCHOR, term, content)


def seed_recall(origin: str, token: str, project_id: str, leg: tuple[str, str], term: str) -> tuple[str, bool]:
    """Leg ``leg`` (its number and tag)'s recall entry about ``term`` — its fqn, or "" — and whether the base
    answers ``term`` with it in time."""
    fqn = seed(origin, token, project_id, recall_material(*leg, term))
    return fqn, bool(fqn) and _searchable(origin, token, project_id, term, fqn)


def _searchable(origin: str, token: str, project_id: str, term: str, fqn: str) -> bool:
    """Whether the base answers ``term`` with the entry ``fqn``, asked as recall asks it, within the wait."""
    query = urllib.parse.urlencode({"q": term, "must_mention": term, "bar": "relevance", "limit": 5})
    for _ in range(RECALL_TRIES):
        try:
            found = _call(origin, "GET", f"/api/v1/projects/{project_id}/knowledge-similar?{query}", token)
        except urllib.error.HTTPError:
            found = {}
        if any(short(str(r.get("fqn", ""))) == short(fqn) for r in found.get("results") or []):
            return True
        time.sleep(1)
    return False


def short(fqn: str) -> str:
    """An entry's address without its project: what the recall hook names."""
    return fqn.split("::")[-1]
