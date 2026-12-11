"""What an overlay's CONTENT depends on, declared so a change to it can invalidate.

A branch overlay's freshness was decided by two commits — the branch tip and the
base tip. Both are facts about WHERE the line stands. Neither is a fact about HOW
the overlay was built, so a change to the building code moved no sha, marked no
overlay stale, and never reached the data. Measured twice in one week:

* the D2 rooting shift — a branch overlay was analysed against the exported repo
  tree while the base graph is analysed against the project root, so their paths
  differed by one segment. Fixing the rooting changes what a FUTURE overlay holds
  and would have left every existing node on the old coordinates, mixed into one
  layer with the new ones — worse than the uniform shift it replaces, which is
  why the fix was blocked until this axis existed. **Shipped 2026-09-02 with the
  bump to recipe "2"**, which is this module doing the job it was built for: the
  invalidation the fix needed is now a consequence of the constant, not of anyone
  remembering.
* `merge_layer_results` replacing a node instead of merging its properties
  (`knowledge/note/0dc46333ce8a4cba9a79ca0d5d12aca8`). Fixed 2026-09-01, and its
  own entry closes with "the live graph has not been re-measured and cannot be: overlays
  are rewritten only by a recompute" — the fix cannot reach the data.

Both are the same missing axis, and this project has already solved it twice:
`_POINT_FORMAT` (a declared constant naming what a Qdrant point CONTAINS, with a
gate that patches it and requires the identity to move) and `RESULT_FORMAT` in
review-service. AF-221 measured the cost of the omission there — a ceiling lived
outside the identity, so changing it moved no hash and nothing looked stale.

## When to bump

Bump when a change makes an EXISTING overlay's content differ from what today's
code would produce for the same two commits. That covers:

* which root the analysis is aimed at, and therefore the shape of every path-
  derived fqn (`branch_overlay.run_branch_overlay_analysis`);
* how layers are folded before the write (`storage.merge_layer_results`);
* which nodes and edges the overlay keeps (`store_task_overlay`'s keep rule).

Do NOT bump for a change that cannot alter content: logging, a refactor with the
same output, a new caller. A bump costs a full recompute of every overlay, and a
gate that fires on things it need not fire on gets edited until it fires on
nothing.

## What it is NOT

Not a schema version and not a code version. Two releases that build byte-
identical overlays share a recipe; one line that changes a path prefix does not.
Deriving it from a git sha or a release number would invalidate everything on
every deploy, which is the same as having no axis at all — a signal that always
fires carries no information.

## Direction of error, stated because the project has chosen it twice

An unrecognised recipe reads as STALE, never as fresh. An overlay written before
this constant existed carries no recipe at all, and that absence is answered
"recompute" rather than "assume it matches" — the 291 288 nodes above are exactly
that population, and assuming they match is the claim this module exists to stop
anyone making. Over-invalidating costs a recompute the sweep's budget already
paces; under-invalidating leaves a wrong answer nothing can detect.
"""

from __future__ import annotations

from typing import Final

#: The current recipe. Bumped under the rule in this module's docstring, and
#: never derived from a version, a sha or a timestamp — see "What it is NOT".
#:
#: 1 -> 2, 2026-09-02: the D2 rooting shift. `export_branch_tree` now exports
#: into `<dest>/<repo.name>` and `plan_overlay_recompute` prefixes `keep` and
#: `rescan` with the same segment, so a branch overlay computed from here on
#: carries the project's coordinates instead of the repository's. Every overlay
#: already in the graph was computed the other way, and no commit moved — which
#: is exactly the case the two older axes cannot see. Measured on the live graph
#: the day of the bump, largest project, non-stub overlay `:File`:
#:
#:     33 132 overlay paths, 0 matching a base path verbatim,
#:     30 800 (92.9%) matching after ONE repository segment is added
#:
#: The 7.1% residue is the branch's own new files, which main does not have.
#:
#: 2 -> 3, 2026-10-23 (KR-17): an overlay's stub is written create-only and a real node clears the
#: stub mark (`analysis_worker.storage.overlay_row`). Every overlay already in the graph was written
#: the other way, and the marks it left on real nodes sit in files no later pass rescans — measured
#: the day of the bump, `MATCH (n:Entity) WHERE n.project_id CONTAINS '::overlay/' AND
#: n.overlay_stub = 'true' AND (n.ast_fingerprint IS NOT NULL OR n.file_path IS NOT NULL OR n.path IS
#: NOT NULL)`: 79 060 such nodes on ai_council's overlays, about 400 000 on the stand. Only a FULL pass
#: rewrites them, which is what `RECIPE_CHANGED` buys (`sync_branches._rescan_set`).
OVERLAY_RECIPE: Final = "3"

#: The staleness reason graph-service gives an overlay built under another recipe, as the wire
#: carries it (`branches.OVERLAY_RECIPE_CHANGED`, pinned equal by a test): the overlay planner reads
#: it to rescan the overlay's WHOLE difference — an incremental pass would rewrite only what the
#: commits touched and leave every other file under the old recipe, two recipes in one overlay.
RECIPE_CHANGED: Final = "recipe_changed"

__all__ = ["OVERLAY_RECIPE"]
