"""Which refusals of a review a person's request waits out (ADR-184).

**What this does NOT do.** It keeps, serves and closes nothing: review-service records a person's
press it could not start, the MR sweep asks again for it each tick, state-service stores it. It
names the ONE fact the first two act on — which refusals of ``ReviewBranch`` are repaired by
waiting — so the servicer that keeps a request and the sweep that closes it cannot disagree about
the same refusal. Two copies of this set would drift, and the drift would read as a request kept
open for a day about a review nothing can start, or closed about one a pass would have started.

Names, not proto values: the sweep reads the refusal off an activity result and the store keeps
it as ``last_answer``, both as the enum's NAME. `test_a_press_that_cannot_start_yet_is_kept_as_a_request.py`
holds every name here to a member of ``ReviewNotStarted``, so a renamed value fails a test instead
of quietly leaving the set.
"""

from __future__ import annotations

#: Each is repaired by waiting: an analysis that lands (the line unknown to the graph yet, or not
#: analysed at the head asked for), a graph or a settings store that answers again. Every other
#: refusal is left out on purpose — the base line, a line gone from the forge, a reviewer nobody
#: offers, a deployment not wired for the road: none of those changes by waiting.
REPAIRED_BY_WAITING = frozenset({
    "LINE_UNKNOWN",
    "LINE_NOT_ANALYSED",
    "GRAPH_UNREADABLE",
    "SETTINGS_UNREADABLE",
})
