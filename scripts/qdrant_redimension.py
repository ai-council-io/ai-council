#!/usr/bin/env python3
"""The operator path for moving a collection to a model of another vector width (AF-273).

WHAT THIS DOES NOT DO — read this before the rest
-------------------------------------------------
* It does not REBUILD anything. It drops a collection; the content comes back on its own,
  and ``status`` prints which mechanism does it for that collection. Naming a rebuild this
  tool cannot perform would be the defect it was written to fix.
* It does not decide WHICH model a collection should use. That lives in
  ``ai_council_shared.embedding_model._MODEL_BY_COLLECTION`` and is a code change with a
  measurement attached, deliberately not a deployment knob.
* It does not scope to a project. A Qdrant collection is shared by every project on the
  installation, so a drop costs all of them and every one of them rebuilds. ``status``
  prints the per-project breakdown so that cost is a number rather than a surprise.
* It reads Qdrant directly rather than through vector-service. Not for convenience: the one
  moment this tool is needed is the moment vector-service is REFUSING to write, and a
  diagnosis that depends on the refusing component being healthy is the wrong dependency.
  ``scripts/qdrant_migrate.py`` already speaks to the store this way for the same reason.

WHY IT EXISTS
-------------
``QdrantRepository.ensure_collection`` refuses to write into a collection whose live vector
width is not the one the collection's model produces (AF-270). That refusal is correct and
must not be softened: without it every ``Upsert`` is rejected by Qdrant with a 400,
``analysis_worker.storage`` catches it as best-effort, and the analysis **reports success
having written zero vectors** while search keeps answering from the old model's vectors at
the old model's cosines. Nothing about that is visible from outside.

What was wrong was that the refusal named an action nobody could perform. Measured
2026-08-27: ``DeleteCollection`` existed on the proto and in vector-service with ZERO
callers anywhere, and "rebuild it from the graph" is not one recipe but two, owned by two
different components. This script is the missing half.

WHY THE REGISTRY IS IMPORTED AND NOT RESTATED
---------------------------------------------
The set of collections and the width each one expects are read from ``ai_council_shared``.
A copy here would be the hand-maintained registry this project keeps finding at the bottom
of its defects — and this exact set has already been written by hand four times and
disagreed with itself all four (see ``vector_collections``'s own docstring:
``architecture_insights`` was missing from every one of them). Importing costs a ``uv run``
and cannot drift.

That import is affordable because of who runs this: changing a model is a code change, so
whoever needs this tool has the repository. ``qdrant_migrate.py`` is stdlib-only for the
opposite reason — it ships into an air-gapped image where the repository is not present.

USAGE
    uv run python scripts/qdrant_redimension.py status
    uv run python scripts/qdrant_redimension.py drop --collection NAME --confirm NAME

    # a store that is not on this host
    uv run python scripts/qdrant_redimension.py status --url http://192.168.56.104:6333
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any

from ai_council_shared.embedding_model import model_for
from ai_council_shared.vector_collections import SEARCHABLE_COLLECTIONS, collection_kind

TIMEOUT_S = 120

#: Verdicts a collection can carry. Declared rather than counted: each one is a different
#: thing for the operator to do, and an `else` branch is not a value.
OK = "OK"
MISMATCH = "MISMATCH"
ABSENT = "ABSENT"
UNREADABLE = "UNREADABLE"
UNDECLARED = "UNDECLARED"


def _request(url: str, method: str = "GET", body: object = None) -> dict[str, Any]:
    """One Qdrant call. Raises with the server's own text — an operator reads this at 2am."""
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:400]
        msg = f"{method} {url} -> HTTP {exc.code}: {detail}"
        raise RuntimeError(msg) from exc
    except urllib.error.URLError as exc:
        msg = f"{method} {url} -> unreachable: {exc.reason}"
        raise RuntimeError(msg) from exc


def live_names(base: str) -> list[str]:
    """Every collection the store actually holds."""
    payload = _request(f"{base}/collections")
    return [c["name"] for c in payload["result"]["collections"]]


def live_width(base: str, name: str) -> int | None:
    """The collection's vector width, or None when the config cannot be read.

    A width that cannot be READ is not a mismatch — the same distinction
    ``_refuse_a_mismatched_collection`` makes, and for the same reason: an unreadable config
    is a Qdrant problem, and calling it "your model is wrong" sends the reader after the
    wrong thing. Here it additionally means the drop guard must REFUSE rather than proceed,
    because a guard cannot be satisfied by evidence it failed to obtain.
    """
    try:
        info = _request(f"{base}/collections/{name}")
    except RuntimeError:
        return None
    vectors = info["result"]["config"]["params"].get("vectors")
    if isinstance(vectors, dict):
        # A single unnamed vector carries `size` directly; a named-vector collection carries
        # one config per name. This product only ever writes the unnamed shape, so the named
        # one is reported as unreadable rather than guessed at.
        size = vectors.get("size")
        return size if isinstance(size, int) else None
    return None


def exact_count(base: str, name: str) -> int | None:
    """EXACT point count. Never ``points_count``.

    Qdrant's ``points_count`` is an estimate, and it has reported healthy numbers for a store
    that had lost 99% of its data (``qdrant_migrate.py`` carries the same warning). An
    operator about to delete something is owed the real number.
    """
    try:
        payload = _request(f"{base}/collections/{name}/points/count", "POST", {"exact": True})
        return int(payload["result"]["count"])
    except (RuntimeError, KeyError, ValueError, TypeError):
        return None


def projects(base: str, name: str) -> list[tuple[str, int]]:
    """(project_id, exact points) for each project holding points here, biggest first.

    Read by facet rather than by scrolling: ``code_elements`` holds 160k+ points on this
    stand, and an operator waiting on a status page will not wait for that. An older Qdrant
    without the facet endpoint yields an empty list — the totals above are still exact, and
    a missing breakdown is better than a fabricated one.
    """
    try:
        facet = _request(
            f"{base}/collections/{name}/facet",
            "POST",
            {"key": "project_id", "limit": 50, "exact": True},
        )
    except RuntimeError:
        return []
    hits = facet.get("result", {}).get("hits", [])
    return sorted(((str(h["value"]), int(h["count"])) for h in hits), key=lambda r: -r[1])


#: What rebuilds a collection, keyed by the KIND `vector_collections` gives it — measured,
#: not assumed. Both producers self-heal because a MISSING point is counted stale on both
#: sides, and that was verified at line level rather than taken from a docstring:
#:
#:     knowledge   `KnowledgeIndexer.stale_fqns` — "An entry with NO stored hash is stale"
#:     pipeline    `analysis_worker.storage._store_vectors` under full_sync compares
#:                 `(existing.get(p.id) or (None, None))[1] != point_hash[p.id]`, and a
#:                 missing point yields None, which differs from any hash
#:
#: So the drop is the whole of the operator's work and the content comes back by itself.
#: That pair of comparisons is what makes this tool small, and what to re-check if either
#: side ever changes.
#:
#: Three kinds name the same producer rather than sharing one fall-through branch, because a
#: fall-through would hand a NEW kind the analysis pipeline's recipe silently — and the new
#: kind is exactly the one nobody would think to check.
_REBUILD_BY_KIND: dict[str, tuple[str, str]] = {
    "knowledge": (
        "rag_service.knowledge_index.reindex, run by the vector index reconcile",
        "next reconcile pass (hourly, schedule vector-index-reconcile) — a knowledge read "
        "deliberately does NOT re-index",
    ),
    "code": (
        "analysis_worker.storage.vectorize_project_from_graph, at the end of an analysis",
        "next analysis of each project — nightly, or started from the project page",
    ),
    "structure": (
        "analysis_worker.storage.vectorize_project_from_graph, at the end of an analysis",
        "next analysis of each project — nightly, or started from the project page",
    ),
    "finding": (
        "analysis_worker.storage.vectorize_project_from_graph, at the end of an analysis",
        "next analysis of each project — nightly, or started from the project page",
    ),
}


def rebuild_recipe(name: str) -> tuple[str, str]:
    """(what rebuilds this collection, when it happens), or a refusal if nothing is known.

    A declared collection whose kind has no recipe REFUSES rather than guessing. Guessing is
    the whole failure this tool exists to end: the previous state of the world was a refusal
    naming an action nobody could take, and printing a plausible-but-wrong producer would be
    the same defect with better manners.
    """
    if name not in SEARCHABLE_COLLECTIONS:
        return (
            "nothing in this product — it is not a collection the product declares",
            "whatever wrote it, which this tool cannot name",
        )
    kind = collection_kind(name)
    if kind not in _REBUILD_BY_KIND:
        msg = (
            f"{name!r} is declared with kind {kind!r}, and this tool has no rebuild recipe for "
            f"that kind. Refusing rather than printing the analysis pipeline's recipe, which "
            f"would be a guess. Add the kind to _REBUILD_BY_KIND in this file, naming what "
            f"actually writes that collection."
        )
        raise SystemExit(msg)
    return _REBUILD_BY_KIND[kind]


def rows(base: str) -> list[dict[str, Any]]:
    """One row per collection: everything the product declares, plus whatever else is there.

    Collections the product does not declare are listed rather than filtered out. A leftover
    probe collection sitting in the store is exactly the kind of thing an operator
    re-dimensioning a model wants to see, and a tool that showed only the four it knows about
    would be describing a store other than the one in front of it.
    """
    live = live_names(base)
    out: list[dict[str, Any]] = []
    for name in SEARCHABLE_COLLECTIONS:
        expected = model_for(name).dim
        if name not in live:
            out.append({"name": name, "expected": expected, "live": None,
                        "verdict": ABSENT, "points": None})
            continue
        width = live_width(base, name)
        if width is None:
            verdict = UNREADABLE
        elif width == expected:
            verdict = OK
        else:
            verdict = MISMATCH
        out.append({"name": name, "expected": expected, "live": width,
                    "verdict": verdict, "points": exact_count(base, name)})
    for name in sorted(set(live) - set(SEARCHABLE_COLLECTIONS)):
        out.append({"name": name, "expected": None, "live": live_width(base, name),
                    "verdict": UNDECLARED, "points": exact_count(base, name)})
    return out


def cmd_status(args: argparse.Namespace) -> int:
    base = args.url.rstrip("/")
    table = rows(base)
    models = {name: model_for(name).name for name in SEARCHABLE_COLLECTIONS}

    print(f"{'collection':<24}{'verdict':<12}{'wanted':>8}{'live':>7}{'points':>12}   model")
    print("-" * 98)
    for row in table:
        expected = "—" if row["expected"] is None else str(row["expected"])
        width = "—" if row["live"] is None else str(row["live"])
        points = "—" if row["points"] is None else f"{row['points']:,}"
        model = models.get(row["name"], "not declared by this product")
        print(f"{row['name']:<24}{row['verdict']:<12}{expected:>8}{width:>7}{points:>12}   {model}")

    mismatched = [r for r in table if r["verdict"] == MISMATCH]
    if not mismatched:
        print("\nNo collection needs re-dimensioning. A MISMATCH row would mean the live width")
        print("is not what that collection's model produces, which is what makes")
        print("ensure_collection refuse every write into it.")
        return 0

    print(f"\n{len(mismatched)} collection(s) need re-dimensioning. For each one:")
    for row in mismatched:
        owner, trigger = rebuild_recipe(row["name"])
        points = "unknown" if row["points"] is None else f"{row['points']:,}"
        print(f"\n  {row['name']}  ({row['live']} live, {row['expected']} wanted, {points} points)")
        for project_id, count in projects(base, row["name"])[:10]:
            print(f"      project {project_id}  {count:,} points")
        print("      1. drop     uv run python scripts/qdrant_redimension.py drop \\")
        print(f"                    --collection {row['name']} --confirm {row['name']}")
        print(f"      2. rebuild  {owner}")
        print(f"                  happens on the {trigger}")
    print("\nOrder matters: nothing can rebuild while the collection refuses writes, so the drop")
    print("comes first. The drop costs nothing that was not already lost — a model change folds")
    print("model.identity into every content hash, so every vector in a mismatched collection is")
    print("stale by construction and was going to be recomputed anyway.")
    return 0


def cmd_drop(args: argparse.Namespace) -> int:
    base = args.url.rstrip("/")
    name = args.collection

    if args.confirm != name:
        print(f"REFUSED: --confirm {args.confirm!r} does not match --collection {name!r}.",
              file=sys.stderr)
        return 2

    if name not in live_names(base):
        # No evidence, no action. An absent collection is not a no-op worth reporting as
        # success: it means the operator is looking at a different store than they think.
        print(f"REFUSED: collection {name!r} does not exist at {base}.", file=sys.stderr)
        print("Nothing was deleted. Check --url, or run `status` to see what is there.",
              file=sys.stderr)
        return 2

    width = live_width(base, name)
    expected = model_for(name).dim if name in SEARCHABLE_COLLECTIONS else None
    points = exact_count(base, name)

    if width is None:
        print(f"REFUSED: cannot read the vector width of {name!r}.", file=sys.stderr)
        print("An unreadable config is a Qdrant problem, not a width mismatch, and this tool",
              file=sys.stderr)
        print("does not delete on evidence it failed to obtain.", file=sys.stderr)
        return 2

    # The second oracle, and the whole safety of this command: the STORE decides whether a
    # drop is warranted, not the operator who typed the name. An irreversible action resting
    # only on the argument it was given has one oracle, and this project has already paid for
    # that shape once — `council-agent-reap.sh` deleted a live task's 4.3 GB docker store.
    if expected is not None and width == expected and not args.force:
        lost = f"{points:,} points" if points is not None else "its points"
        print(f"REFUSED: {name!r} is {width} dimensions, which is what its model produces.",
              file=sys.stderr)
        print(f"There is nothing to re-dimension, so dropping it would destroy {lost} for",
              file=sys.stderr)
        print("no reason. If you are dropping it for some OTHER reason, pass --force and say",
              file=sys.stderr)
        print("so in the change that made you.", file=sys.stderr)
        return 2

    if expected is None and not args.force:
        print(f"REFUSED: {name!r} is not a collection this product declares.", file=sys.stderr)
        print("This tool re-dimensions the product's own collections. Dropping anything else",
              file=sys.stderr)
        print("needs --force, and needs you to know what wrote it.", file=sys.stderr)
        return 2

    owner, trigger = rebuild_recipe(name)
    print(f"About to DELETE collection {name!r} at {base}")
    tail = f"   (this collection's model produces {expected})" if expected is not None else ""
    print(f"  live width      {width}{tail}")
    print(f"  points lost     {points:,}" if points is not None else "  points lost     unknown")
    for project_id, count in projects(base, name)[:10]:
        print(f"      project {project_id}  {count:,} points")
    print(f"  rebuilt by      {owner}")
    print(f"  which runs on   {trigger}")
    if args.force:
        print("  --force         the width check was skipped by request")
    print()

    _request(f"{base}/collections/{name}", "DELETE")

    # Verify by asking the store, not by trusting the status of the call that changed it.
    if name in live_names(base):
        print(f"FAILED: {name!r} is still present after the delete.", file=sys.stderr)
        return 1

    print(f"Deleted {name!r}.")
    print("It is re-created at the width its model produces by the first write —")
    print("ensure_collection creates an ABSENT collection and only refuses a mismatched one.")
    print(f"Content returns via {owner}, on the {trigger}.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--url", default="http://localhost:6333", help="Qdrant base URL")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status", help="which collections need re-dimensioning, and what rebuilds each")

    drop = sub.add_parser("drop", help="delete one collection so it is re-created at the new width")
    drop.add_argument("--collection", required=True)
    drop.add_argument("--confirm", required=True, help="repeat the collection name")
    drop.add_argument("--force", action="store_true",
                      help="skip the width check (say why in the change that made you)")

    args = parser.parse_args()
    try:
        return cmd_status(args) if args.command == "status" else cmd_drop(args)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
